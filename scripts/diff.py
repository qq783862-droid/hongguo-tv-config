"""上游情报源的字段级参数 diff。

抽取规则来自前面调研验证过的两组真实对比（上游 22261adf ↔ fork 完全一致；
上游 ↔ 下游 vendor 字段级差异 0，41 行变更全在播放层逻辑）。

关键结论（决定了本脚本的行为）：
  - 只出报告，不自动覆盖 config.json。参数不是唯一答案
    （71332 / 71532 / 72232 / 73932 四套身份都跑得通）。
  - 常量层 → 参数快照逐字段比较；逻辑层 → unified diff 仅作参考。
  - NOTICE.md / CHANGELOG.md 的变更往往比源码 diff 更早暴露协议动向。

用法：
  python3 scripts/diff.py                 # 拉 4 个源、出 reports/YYYY-MM-DD.md
  python3 scripts/diff.py --self-test    # 离线自测
  python3 scripts/diff.py --offline      # 只用本地已存快照做 diff，不联网
"""
from __future__ import annotations

import argparse
import base64
import json
import re
import sys
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import REPORTS, ROOT, dump_json, load_json, now_iso  # noqa: E402

HISTORY = ROOT / "history"
SNAPSHOT = HISTORY / "upstream_params.json"

# 定案第 8 章的 4 个 watch
WATCH = [
    ("woshishiq1/drpys", "spider/js/红果果[短].js", "上游参数基线（GPL-3.0，pin 22261adf）"),
    ("zzfeed/hongguoTV2", "server/vendor/hongguo.cjs", "下游 vendor + 本地修复记录"),
    ("zzfeed/hongguoTV2", "server/vendor/NOTICE.md", "NOTICE：比源码 diff 更早暴露动向"),
    ("N3urda/hongguoTV", "kotlin-tv/core/src/main/kotlin/com/hongguotv/core/Signer.kt", "Kotlin 移植版签名"),
    ("N3urda/hongguoTV", "kotlin-tv/NOTICE.md", "移植溯源声明 + 协议动向"),
    ("zhenyong97/hongguo-downloader", "src/native/hongguo.js", "独立实现，交叉验证参数"),
]


def extract_params(text: str) -> dict:
    """把一份源文件抽成字段级参数快照。

    覆盖前面调研确认过的四组参数：端点 / 设备身份 / 签名常量 / 版本串。
    只抽客观常量，不涉及算法逻辑。
    """
    out: dict[str, object] = {}

    # 1) const NAME = '...' 字符串常量
    #    只取全大写常量名（SITE / VIDEO_API / VIDEO_UA / APP_UA ...）。
    #    函数内的局部变量（query / url / text）不是协议参数，抽进来只会制造
    #    假 P0 —— 首次实测正是它们把报告刷成了 101 处变更。
    for m in re.finditer(
        r"\b(?:const|val|let|var)\s+([A-Z][A-Z0-9_]{1,})\s*=\s*(['\"])(.*?)\2",
        text,
    ):
        out["const:" + m.group(1)] = m.group(3)[:200]

    # 2) DEVICE / APP_DEVICE 对象里的 key: 'val'（单行与多行写法都支持）
    for obj in ("DEVICE", "APP_DEVICE", "appDevice", "device"):
        m = re.search(
            r"(?:const|val|let|var)\s+%s\s*=\s*\{(.*?)\}" % obj, text, re.S
        )
        if m:
            for k, v in re.findall(r"(\w+)\s*:\s*['\"]([^'\"]*)['\"]", m.group(1)):
                out[f"{obj}.{k}"] = v

    # 3) 长 hex 字面量（密钥 / IV / SBOX）
    out["__hex__"] = sorted(set(re.findall(r"['\"]([0-9a-fA-F]{16,})['\"]", text)))

    # 4) 0x 魔数：只盯「日期型」协议魔数（如 0x20220420 / 0x20230928）。
    #    签名算法里还有 150+ 个 32 位 SBOX/轮常量，全抽出来会把 P0 报告淹没，
    #    因此它们只记数量作为弱信号，不逐值比对。
    all_magic = set(re.findall(r"0x[0-9a-fA-F]{6,}", text))
    out["__magic__"] = sorted(m for m in all_magic if re.match(r"0x20\d{6}$", m))
    out["__algo_constant_count__"] = len(all_magic) - len(out["__magic__"])

    # 5) 版本串 / SDK tag / UA 里的版本
    out["__version__"] = sorted(set(re.findall(
        r"['\"](v?\d{2}\.\d{2}\.\d{2}[^'\"]{0,40}|com\.phoenix\.read/\d+[^'\"]{0,60})['\"]", text)))

    # 6) 接口域名与路径
    out["__urls__"] = sorted(set(re.findall(
        r"https?://[a-zA-Z0-9._-]+\.(?:com|cn|net)[a-zA-Z0-9/._?=&%-]*", text)))[:40]

    # 7) version_code / aid / device_type 等显式赋值（含 = / : / => 多种写法）
    for key in ("version_code", "versionCode", "aid", "device_type", "deviceType", "iid", "device_id"):
        vals = sorted(set(re.findall(r"%s['\"]?\s*[:=]\s*['\"]?(\d+)" % key, text)))
        if vals:
            out["scalar:" + key] = vals

    return out


def flatten_params(snap: dict) -> dict:
    """把 params 快照拍平成可逐字段比较的 {key: 规范字符串}。"""
    flat = {}
    for k, v in snap.items():
        if isinstance(v, list):
            flat[k] = json.dumps(v, ensure_ascii=False, sort_keys=True)
        elif isinstance(v, dict):
            flat[k] = json.dumps(v, ensure_ascii=False, sort_keys=True)
        else:
            flat[k] = str(v)
    return flat


def fetch_source(repo: str, path: str) -> str:
    """通过 GitHub contents API 取文件（前面调研验证过 API 比 raw 稳定）。"""
    import ssl
    import urllib.request

    url = "https://api.github.com/repos/%s/contents/%s" % (
        repo, urllib.parse.quote(path, safe="/"))
    req = urllib.request.Request(url, headers={
        "User-Agent": "HongguoConfigDiff/1.0",
        "Accept": "application/vnd.github+json",
    })
    token = __import__("os").environ.get("GITHUB_TOKEN")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, timeout=25,
                                context=ssl.create_default_context()) as r:
        d = json.load(r)
    return base64.b64decode(d["content"]).decode("utf-8", "replace")


def collect() -> dict:
    """拉取所有 watch，返回 {label: params_snapshot}。失败的单源不阻塞其它源。"""
    result = {}
    for repo, path, note in WATCH:
        label = f"{repo}:{path}"
        try:
            text = fetch_source(repo, path)
            # 文档类文件（NOTICE/CHANGELOG）不做参数抽取，只留 sha 指纹
            if path.endswith(".md"):
                import hashlib
                result[label] = {"__doc_sha__": hashlib.sha256(text.encode()).hexdigest()[:16],
                                 "__lines__": text.count("\n"), "_note": note}
            else:
                result[label] = {**extract_params(text), "_note": note}
            print(f"  ok   {label}")
        except Exception as e:
            result[label] = {"__error__": repr(e), "_note": note}
            print(f"  FAIL {label}: {e!r}")
    return result


def param_severity(key: str) -> str:
    """上游 params 快照字段 → 严重度。

    注意不能复用 common.severity_of：那是按 config.json 的路径前缀
    （endpoints./sign./identity./playback.）设计的，而这里抽出来的是
    const:XXX / DEVICE.xxx / __magic__ / __hex__ 这类源码级字段名。
    """
    k = key.lower()
    # 设备对象里的字段（host_abi / device_type / resolution 等）一律 P1：
    # 它们是设备指纹模板，不是接口端点。之前 "host" 子串把 host_abi 误判成 P0。
    if key.startswith(("DEVICE.", "APP_DEVICE.", "appDevice.", "device.", "scalar:")):
        return "P1"
    # 签名常量、密钥、魔数、端点常量 = 协议改版信号
    if any(t in k for t in ("magic", "hex", "key", "secret", "sbox", "digest",
                            "medusa", "sign", "endpoint", "base_url", "api_host")):
        return "P0"
    if key.startswith("__urls__") or key.startswith("const:") and \
            any(t in k for t in ("api", "site", "host", "endpoint")):
        return "P0"
    # 设备身份、版本串 = 可能只是换了设备模板，不一定必须跟
    if any(t in k for t in ("device", "version", "sdk", "ua", "scalar:", "const:")):
        return "P1"
    return "P2"


# 以 __ 开头但属于**关键监控字段**、必须参与 diff 的白名单。
# 注意：不能用 `not k.startswith("_")` 一刀切过滤私有字段——
# __magic__ / __hex__ / __urls__ / __version__ 恰恰是最该盯的协议参数，
# 一刀切会把它们全部漏掉（实测踩过这个坑）。
KEY_SNAPSHOT_FIELDS = ("__magic__", "__hex__", "__urls__", "__version__",
                       "__algo_constant_count__")


def _diffable(snap: dict) -> dict:
    return {k: v for k, v in snap.items()
            if k in KEY_SNAPSHOT_FIELDS or not k.startswith("_")}


def diff_snapshots(old: dict, new: dict) -> list[dict]:
    """字段级差异，按源分别比对，产出结构化变更列表。"""
    changes = []
    for label, snap in new.items():
        prev = old.get(label, {})
        a, b = flatten_params(_diffable(prev)), flatten_params(_diffable(snap))
        for key in sorted(set(a) | set(b)):
            va, vb = a.get(key), b.get(key)
            if va == vb:
                continue
            changes.append({
                "source": label,
                "field": key,
                "severity": param_severity(key),
                "old": (va or "")[:160],
                "new": (vb or "")[:160],
                "kind": "added" if va is None else ("removed" if vb is None else "changed"),
            })
    return changes


def render_report(changes: list[dict], sources: dict, baseline: bool = False) -> str:
    today = __import__("datetime").datetime.now().strftime("%Y-%m-%d")
    lines = [
        f"# 上游参数 diff 报告 · {today}",
        "",
        f"- 生成时间：{now_iso()}",
        f"- watch 源数：{len(sources)}（成功 {sum(1 for v in sources.values() if '__error__' not in v)}）",
    ]
    if baseline:
        lines += [
            "- **本次为首次运行：建立基线快照，不计差异**",
            "",
            "> 首次没有上一版快照，把「从无到有」当成变更会刷出上百条假警报。",
            "> 本次只落 `history/upstream_params.json` 作为基线，从下一次起才做字段级 diff。",
            "",
            "## 基线字段清单",
            "",
            "| 源 | 抽出的关键字段数 | 日期型魔数 |",
            "|---|---|---|",
        ]
        for label, snap in sources.items():
            if "__error__" in snap:
                continue
            n = len([k for k in snap if not k.startswith("_") or k in ("__magic__", "__urls__")])
            magic = ", ".join(snap.get("__magic__", [])[:4]) or "—"
            lines.append(f"| `{label}` | {n} | `{magic}` |")
        lines += ["", "---", "",
                  "后续每次运行：只出报告，**不自动覆盖 `config.json`**。",
                  "四套 version_code 都能跑通，上游换参数不代表要跟；",
                  "采纳前必须本地跑通 `probe.py` L2/L3。"]
        return "\n".join(lines) + "\n"

    lines += [
        f"- 字段级差异：**{len(changes)} 处**",
        "",
        "> 本报告**只供人判断，不自动覆盖 `config.json`**。四套 version_code 都能跑通，",
        "> 上游换参数不代表要跟；采纳前必须本地跑通 `probe.py` L2/L3。",
        "",
    ]
    p0 = [c for c in changes if c["severity"] == "P0"]
    if p0:
        lines += ["## ⚠️ P0（端点 / 签名常量变化 = 协议改版信号）", "",
                  "| 源 | 字段 | 旧 | 新 |", "|---|---|---|---|"]
        for c in p0:
            lines.append(f"| `{c['source']}` | `{c['field']}` | `{c['old']}` | `{c['new']}` |")
        lines.append("")
    others = [c for c in changes if c["severity"] != "P0"]
    if others:
        lines += ["## 其它字段变化（P1 身份 / P2 播放 / P3 参考）", "",
                  "| 级别 | 源 | 字段 | 旧 | 新 |", "|---|---|---|---|---|"]
        for c in others:
            lines.append(f"| {c['severity']} | `{c['source']}` | `{c['field']}` | "
                         f"`{c['old']}` | `{c['new']}` |")
        lines.append("")
    if not changes:
        lines += ["## 无字段级差异", "",
                  "上游参数未变。若客户端同期仍在修播放协议，改的是**逻辑层兼容**",
                  "（CENC fourcc 还原 / Content-Range 解析等），不是常量——这属正常，",
                  "不要据此触发配置改动。", ""]
    errors = {k: v["__error__"] for k, v in sources.items() if "__error__" in v}
    if errors:
        lines += ["## 抓取失败的源", ""]
        for k, e in errors.items():
            lines.append(f"- `{k}`：{e}")
        lines.append("")
    lines += ["---", "",
              "采纳流程：人看报告 → 改 `config.candidate.json` → 候选闸门跑探针 → ",
              "通过才合并发布 → 按 `NOTICE.md` 模板记录 pin / 日期 / 本地改了什么 / 为什么。"]
    return "\n".join(lines) + "\n"


def self_test() -> int:
    old_src = "const MAGIC = 0x20230928; const VERSION = 'v04.06.04-ml-android';\n" \
              "const DEVICE = { version_code: '71332', aid: '8662' };\n"
    new_src = "const MAGIC = 0x20230928; const VERSION = 'v04.06.06-ml-android';\n" \
              "const DEVICE = { version_code: '73932', aid: '8662' };\n"
    a, b = extract_params(old_src), extract_params(new_src)
    assert "0x20230928" in a["__magic__"]
    ch = diff_snapshots({"x": a}, {"x": b})
    fields = {c["field"] for c in ch}
    assert "scalar:version_code" in fields or any("version_code" in f for f in fields), fields
    assert any("VERSION" in c["field"] for c in ch), fields
    assert len(ch) >= 2
    print("self-test OK: extract / diff / render")
    render_report(ch, {"x": b})
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--offline", action="store_true", help="只用已存快照，不联网")
    ap.add_argument("--out-dir", default=str(REPORTS))
    args = ap.parse_args()

    if args.self_test:
        return self_test()

    try:
        old = load_json(SNAPSHOT)
    except Exception:
        old = {}

    if args.offline:
        sources = old
        print("offline: 复用已存快照，无新拉取")
    else:
        print("拉取上游情报源：")
        sources = collect()

    baseline = not old  # 首次运行：没有上一版快照
    if not args.offline:
        dump_json(SNAPSHOT, sources)

    changes = [] if baseline else diff_snapshots(old, sources)
    today = __import__("datetime").datetime.now().strftime("%Y-%m-%d")
    out = Path(args.out_dir) / f"{today}.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_report(changes, sources, baseline=baseline), encoding="utf-8")
    if baseline:
        print(f"报告：{out}（首次运行，建立基线，不计差异）")
    else:
        print(f"报告：{out}（{len(changes)} 处字段差异）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
