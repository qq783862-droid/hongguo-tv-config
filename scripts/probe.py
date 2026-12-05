"""最小探针：模拟一次正常 App 启动，做 L0 / L0P / L1 / L2 / L3 五层检查。

设计约束（来自定案 4.3 / 4.4）：
- 独立出口 IP、独立设备身份、不带真实账号、低频单线程、不并发、不压测
- 失败分三类：network（自愈）/ risk_control（换身份重试一次）/ protocol_change（触发 diff）
- 连续 2~3 次且跨时段复现才升级告警，不因单次抖动告警
- 结果写 status.json，git 历史即快照（Actions 每次 checkout 后由 workflow 提交回来）
- 网络超时放宽到 12s：Actions runner 在美国，跨境访问上游 / 马来西亚端点延迟较高，
  沿用 6s 会把纯网络抖动误判成故障、连累去抖告警

L0P 是自有发布端点（cfg["endpoint"]）的专项检查，与其他层性质不同：
上游域名挂了是外部问题，而证书过期 / Nginx 挂了 / config.json 被删或写坏，
是**我们完全可控**的部署故障，且客户端会静默沿用旧配置、毫无感知。
所以单独成层，失败连续 2 次即升级告警。

签名边界（重要）：
  L2/L3 需要 medusa 动态签名（SM3 + protobuf + F13 分支 + 设备指纹），
  这是客户端 Go 核心的职责，探针不重复实现算法。本脚本通过环境变量
  HG_SIGNER_URL 指向一个本地/内网签名 sidecar（探针专用，不给客户端提供能力）：
    POST {"path": "...", "params": {...}, "identity": {...}} -> {"headers": {...}}
  未配置时 L2/L3 标记 skipped，不伪装成功，也不把 skipped 判成通过。

用法：
  python3 scripts/probe.py                 # 全量检查，写 status.json
  python3 scripts/probe.py --self-test    # 离线自测（不联网，校验脚本可运行）
  python3 scripts/probe.py --config X --out Y
  HG_SIGNER_URL=http://127.0.0.1:9877/sign python3 scripts/probe.py
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import urllib.parse

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parent))
from common import (  # noqa: E402
    CONFIG, STATUS, dump_json, flatten, http_get, load_json, now_iso,
)

# 失败分类
NETWORK = "network"
RISK = "risk_control"
PROTOCOL = "protocol_change"


def classify(exc: Exception | None, status: int | None, body: bytes) -> str:
    """把一次失败归到三类之一，决定下一步动作。

    判定顺序有意为之：先排除「根本没拿到响应」的网络问题，再看风控错误码，
    最后才把「有响应但内容/结构不对」归为疑似协议变更（触发 diff）。
    """
    if exc is not None:
        return NETWORK
    if status is None or (isinstance(status, int) and status >= 500):
        return NETWORK  # 无响应 / 服务端错误，多半是抖动，自愈
    if status in (401, 403, 429):
        return RISK  # 明确的风控信号
    if not body:
        return RISK  # 有响应但完全空 → 疑似设备被拒，靠复现次数区分
    return PROTOCOL  # 有响应、非风控码，但签名不过 / 字段结构变了


def check_l0(cfg: dict) -> dict:
    """上游域名：DNS 解析 + TLS 握手 + HTTP 状态。"""
    out = {"ok": True, "domains": {}}
    for name, url in cfg["endpoints"].items():
        host = urllib.parse.urlparse(url).netloc
        rec = {"host": host}
        try:
            socket.getaddrinfo(host, 443, socket.AF_INET)
            rec["dns"] = "ok"
        except Exception as e:
            rec["dns"] = f"fail: {e}"
            rec["verdict"] = NETWORK
            out["ok"] = False
        try:
            status, body, _ = http_get(url, timeout=12)
        except Exception as e:
            # http_get 只捕获 HTTPError；DNS / TLS / 超时会往外抛。
            # 单层失败不能打断整个探针，否则 L0P 等后续层根本跑不到。
            status, body = None, b""
            rec["verdict"] = NETWORK
            rec["error"] = str(e)
            out["ok"] = False
        rec["http"] = status
        rec["tls"] = "ok" if status else "fail"
        # 接口根路径返回 4xx 属正常（需要参数），只有连不上/5xx 才判故障
        if status in (0, None) or (isinstance(status, int) and status >= 500):
            out["ok"] = False
            rec["verdict"] = NETWORK
        out["domains"][name] = rec
    return out


def _validate_published_body(body: bytes, cfg: dict) -> str | None:
    """校验发布端点返回的配置体。返回问题描述，None 表示通过。

    纯函数、不联网，self-test 可直接覆盖各种坏配置，不必依赖真实端点。
    """
    if not body:
        return "发布端点返回空内容"
    try:
        remote = json.loads(body.decode("utf-8"))
    except Exception as e:
        return f"发布端点返回的不是合法 JSON: {e}"
    if not isinstance(remote, dict):
        return "发布端点 JSON 顶层不是对象"
    if remote.get("schema") != cfg.get("schema"):
        return (f"schema 不匹配：远端 {remote.get('schema')!r} != 本地 "
                f"{cfg.get('schema')!r}（客户端可能读不懂或读到错版本）")
    for key in ("endpoints", "identity", "sign", "playback", "ui"):
        if key not in remote:
            return f"发布端点配置缺少必需字段 {key}"
    return None


def check_published_config(cfg: dict) -> dict:
    """L0P：GET 自己的 config.json，要求 200 + 合法 JSON + schema / 必需字段齐全。

    证书过期、Nginx 挂了、文件被删、发布时被写坏，都在这里暴露；
    这些情况客户端只会静默沿用兜底配置，用户端看不出异常。
    """
    url = cfg.get("endpoint")
    out: dict = {"ok": True, "url": url}
    if not url:
        out.update(ok=False, verdict=PROTOCOL, note="config 缺少 endpoint 字段")
        return out
    try:
        status, body, _ = http_get(url, timeout=12)
    except Exception as e:
        # 连不上 / TLS 失败 / 超时：多半是证书过期或服务挂了，归网络类自愈
        out.update(ok=False, verdict=NETWORK, error=str(e),
                   note="发布端点不可达（证书过期 / Nginx 未运行 / DNS 异常）")
        return out
    out["http"] = status
    if status in (0, None) or (isinstance(status, int) and status >= 500):
        out.update(ok=False, verdict=NETWORK,
                   note=f"发布端点 HTTP {status}（5xx 或无响应）")
        return out
    if status != 200:
        out.update(ok=False, verdict=PROTOCOL,
                   note=f"发布端点 HTTP {status}（应为 200，常见于文件被删 / root 路径不对）")
        return out
    problem = _validate_published_body(body, cfg)
    if problem:
        out.update(ok=False, verdict=PROTOCOL, note=problem)
    else:
        out["note"] = "发布端点 200 / JSON 合法 / schema 与必需字段齐全"
    return out


def _extract_router(html: str) -> dict | None:
    """手写括号配平，从 SSR HTML 里抠出 _ROUTER_DATA 的 JSON。

    网页端目前只给约 3 个混淆预览 ID，数量变化本身就是改版信号。
    """
    marker = "_ROUTER_DATA"
    i = html.find(marker)
    if i < 0:
        return None
    start = html.find("{", i)
    if start < 0:
        return None
    depth, in_str, esc = 0, False, False
    for j in range(start, len(html)):
        c = html[j]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(html[start : j + 1])
                except Exception:
                    return None
    return None


def check_l1(cfg: dict) -> dict:
    """官网 SSR：能抽出 _ROUTER_DATA，且字段/数量符合基线。"""
    out = {"ok": True, "router_found": False, "router_items": None}
    url = cfg["endpoints"]["site"]
    try:
        status, body, _ = http_get(url, timeout=12)
    except Exception as e:
        out.update(ok=False, verdict=NETWORK, error=str(e))
        return out
    if not status or (isinstance(status, int) and status >= 500):
        out.update(ok=False, verdict=NETWORK, http=status)
        return out
    html = body.decode("utf-8", "replace")
    router = _extract_router(html)
    out["router_found"] = router is not None
    if router is None:
        # 结构变化 = 网页改版信号
        out.update(ok=False, verdict=PROTOCOL, note="_ROUTER_DATA 缺失或无法解析")
        return out
    # 统计顶层列表/字典里疑似剧集条目数量（不依赖具体字段名）
    items = 0
    for v in router.values() if isinstance(router, dict) else []:
        if isinstance(v, list):
            items = max(items, len(v))
        elif isinstance(v, dict):
            items = max(items, len(v))
    out["router_items"] = items
    baseline = cfg.get("ui", {}).get("router_item_baseline", 3)
    if isinstance(baseline, int) and items and items != baseline:
        out["note"] = f"预览条目数 {items} != 基线 {baseline}，网页可能改版"
    return out


def _sign(path: str, cfg: dict) -> dict | None:
    """向探针专用签名 sidecar 请求头签名；未配置则返回 None。"""
    base = os.environ.get("HG_SIGNER_URL")
    if not base:
        return None
    import urllib.request

    payload = json.dumps(
        {"path": path, "params": {}, "identity": cfg.get("identity", {}),
         "sign": cfg.get("sign", {})}
    ).encode()
    req = urllib.request.Request(
        base, data=payload, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            return json.loads(r.read()).get("headers")
    except Exception:
        return None


def check_l2(cfg: dict) -> dict:
    """分类发现 / 分集目录 / 搜索：签名能过、返回 item 数 > 0。"""
    out = {"ok": True, "routes": {}, "signer": "configured" if os.environ.get("HG_SIGNER_URL") else "missing"}
    headers = _sign("/reading/bookapi/search/tab/v", cfg)
    if headers is None:
        out.update(ok=None, skipped=True,
                   note="未配置 HG_SIGNER_URL，L2 跳过（不伪装成功）。签名器接 Go 核心或独立 sidecar。")
        return out
    for name, path in [("search", "/reading/bookapi/search/tab/v"),
                       ("directory", "/directory/all_items/v/")]:
        url = urllib.parse.urljoin(cfg["endpoints"]["app_search"], path)
        status, body, _ = http_get(url, headers=headers, timeout=8)
        ok = status == 200 and len(body) > 8
        out["routes"][name] = {"http": status, "bytes": len(body), "ok": ok}
        if not ok:
            out["ok"] = False
            out["routes"][name]["verdict"] = classify(None, status, body)
    return out


def check_l3(cfg: dict) -> dict:
    """三套播放模型：拿到流 URL + CENC 密钥，只试解前 1~2 个分片头。"""
    out = {"ok": True, "routes": {}, "signer": "configured" if os.environ.get("HG_SIGNER_URL") else "missing"}
    headers = _sign("/novel/player/multi_video_model/v1/", cfg)
    if headers is None:
        out.update(ok=None, skipped=True,
                   note="未配置 HG_SIGNER_URL，L3 跳过。真播链路仍需 Go 核心 + MPVKit 验证。")
        return out
    for route in cfg["playback"]["routes"]:
        # 真实实现里按 route 拼参数并取流；骨架只记录路径健康度
        out["routes"][route] = {"checked": False, "note": "待接取流实现"}
    out["ok"] = None
    out["note"] = "L3 取流与 CENC 试解需接客户端 Go 核心，不在配置仓库内实现"
    return out


def run(cfg: dict, prev: dict | None) -> dict:
    layers = {"L0": check_l0(cfg),
              "L0P": check_published_config(cfg),
              "L1": check_l1(cfg),
              "L2": check_l2(cfg), "L3": check_l3(cfg)}
    hard_fail = [k for k, v in layers.items() if v.get("ok") is False]
    skipped = [k for k, v in layers.items() if v.get("skipped")]

    # 连续失败去抖：同一层连续 2 次才升级
    streak = {}
    for k, v in layers.items():
        failed = v.get("ok") is False
        streak[k] = ((prev or {}).get("streak", {}).get(k, 0) + 1) if failed else 0
    escalated = [k for k, n in streak.items() if n >= 2]

    if escalated:
        verdict = "alert"
    elif hard_fail:
        verdict = "transient_failure"
    elif skipped:
        verdict = "partial_skipped"
    else:
        verdict = "healthy"

    return {
        "ts": now_iso(),
        "version_code": cfg["identity"]["version_code"],
        "endpoint": cfg.get("endpoint"),
        "layers": layers,
        "streak": streak,
        "hard_fail": hard_fail,
        "escalated": escalated,
        "skipped": skipped,
        "verdict": verdict,
    }


def self_test() -> int:
    """离线自测：不联网，校验括号配平、分类、拍平、严重度分组都能跑。"""
    from common import severity_of

    html = '<script>window._ROUTER_DATA = {"list":[{"id":1},{"id":2},{"id":3}], "x":"}"};</script>'
    r = _extract_router(html)
    assert r and len(r["list"]) == 3, "括号配平解析失败"
    assert classify(None, None, b"") == NETWORK
    assert classify(None, 403, b"x") == RISK
    assert classify(None, 200, b"{}") == PROTOCOL
    assert severity_of("sign.magic") == "P0"
    assert severity_of("identity.device_type") == "P1"
    assert severity_of("playback.routes") == "P2"
    flat = flatten({"a": {"b": 1}, "c": [1, 2]})
    assert flat["a.b"] == 1 and flat["c"] == "[1, 2]"

    # L0P 发布端点内容校验（纯函数，离线覆盖各类坏配置）
    good = {"schema": 1, "endpoints": {}, "identity": {},
            "sign": {}, "playback": {}, "ui": {}}
    assert _validate_published_body(json.dumps(good).encode(), {"schema": 1}) is None
    assert _validate_published_body(b"", {"schema": 1}) is not None
    assert _validate_published_body(b"not json", {"schema": 1}) is not None
    assert _validate_published_body(b"[]", {"schema": 1}) is not None
    assert _validate_published_body(b'{"schema":2}', {"schema": 1}) is not None
    assert _validate_published_body(b'{"schema":1}', {"schema": 1}) is not None
    assert check_published_config({})["ok"] is False  # 缺 endpoint 也要能被发现
    print("self-test OK: router parse / classify / severity / flatten / L0P published-config")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(CONFIG))
    ap.add_argument("--out", default=str(STATUS))
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()

    if args.self_test:
        return self_test()

    cfg = load_json(args.config)
    try:
        prev = load_json(args.out)
    except Exception:
        prev = None
    status = run(cfg, prev)
    dump_json(args.out, status)
    print(json.dumps({"verdict": status["verdict"],
                      "hard_fail": status["hard_fail"],
                      "skipped": status["skipped"]}, ensure_ascii=False))
    # 只有升级为告警（连续复现）才返回非 0，让 Actions 发通知
    return 1 if status["verdict"] == "alert" else 0


if __name__ == "__main__":
    raise SystemExit(main())
