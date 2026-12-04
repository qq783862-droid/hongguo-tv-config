"""候选闸门：把「改完自动上传」和「不盲目全量」同时做成自动化。

流程（定案 4.4 / 第 5 章）：
  config.candidate.json 与 config.json 有差异
        ↓
  判断改动范围：仅 ui 段 → 低风险；涉及 endpoints/sign/identity/playback → 协议类
        ↓
  用候选配置跑 probe.py（协议类改动**要求 L2/L3 真正跑通**，skipped 不放行）
        ↓ 通过
  旧配置备份到 history/<sha>.json → 合并候选到 config.json → 输出待发布标记

硬规则：
  1. 协议类改动若 HG_SIGNER_URL 未配置、L2/L3 被跳过 → **拒绝发布**。
     否则等于没验证就全量推，一次错配打挂所有客户端。
  2. 探针连续复现失败（verdict=alert）→ 拒绝发布。
  3. 不自动同步上游参数（diff.py 只出报告）；本闸门只处理人工写好的 candidate。
  4. 任何合并都留 history 快照 + NOTICE 记录，可 revert。

用法：
  python3 scripts/gate.py                  # 正常闸门
  python3 scripts/gate.py --self-test     # 离线自测
  python3 scripts/gate.py --dry-run       # 只判断、不写文件
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (  # noqa: E402
    BUNDLED, CANDIDATE, CONFIG, HISTORY, ROOT, dump_json, flatten, load_json, now_iso,
)

PROTOCOL_PREFIXES = ("endpoints.", "sign.", "identity.", "playback.")
SCRIPT_DIR = Path(__file__).resolve().parent


def changed_fields(a: dict, b: dict) -> list[str]:
    fa, fb = flatten(a), flatten(b)
    return sorted(k for k in set(fa) | set(fb) if fa.get(k) != fb.get(k))


def is_protocol_change(fields: list[str]) -> bool:
    return any(k.startswith(PROTOCOL_PREFIXES) for k in fields)


def run_probe_with(cfg_path: str, out_path: str) -> tuple[int, dict]:
    env = dict(os.environ)
    proc = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "probe.py"), "--config", cfg_path, "--out", out_path],
        env=env, capture_output=True, text=True, timeout=180,
    )
    try:
        status = load_json(out_path)
    except Exception:
        status = {"verdict": "unknown", "layers": {}}
    return proc.returncode, status


def decide(current: dict, candidate: dict) -> dict:
    fields = changed_fields(current, candidate)
    protocol = is_protocol_change(fields)
    signer = bool(os.environ.get("HG_SIGNER_URL"))
    verdict = {
        "ts": now_iso(),
        "changed_fields": fields,
        "is_protocol_change": protocol,
        "signer_configured": signer,
        "decision": "no_change",
        "reason": "",
    }
    if not fields:
        verdict["reason"] = "候选与当前配置一致，无需发布"
        return verdict
    if protocol and not signer:
        verdict.update(decision="reject",
                       reason="协议类改动但 HG_SIGNER_URL 未配置，L2/L3 无法验证；"
                              "拒绝发布（避免一次错配打挂所有客户端）")
        return verdict
    # 有改动、且不属于「必须签名才能验证」的情形 → 交给 main 跑探针后定夺
    verdict.update(decision="pending_probe",
                   reason="检测到改动，待探针验证后决定 publish / reject")
    return verdict


def self_test() -> int:
    a = load_json(CONFIG)
    b = json.loads(json.dumps(a))
    assert decide(a, b)["decision"] == "no_change"
    b["ui"]["first_run_hint_seconds"] = 5
    d = decide(a, b)
    assert d["decision"] != "no_change" and not d["is_protocol_change"], d
    b2 = json.loads(json.dumps(a))
    b2["identity"]["version_code"] = "73932"
    d2 = decide(a, b2)
    assert d2["is_protocol_change"], d2
    if not os.environ.get("HG_SIGNER_URL"):
        assert d2["decision"] == "reject", d2
    print("self-test OK: change detection / protocol classification / signer gate")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--self-test", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--probe-out", default=str(ROOT / "status.candidate.json"))
    args = ap.parse_args()

    if args.self_test:
        return self_test()

    current = load_json(CONFIG)
    candidate = load_json(CANDIDATE)
    v = decide(current, candidate)
    # 任何分支都先落一份结果，workflow 才能稳定读到决策
    if not args.dry_run:
        dump_json(ROOT / "gate_result.json", v)

    if v["decision"] == "no_change":
        print(json.dumps(v, ensure_ascii=False))
        return 0
    if v["decision"] == "reject":
        print(json.dumps(v, ensure_ascii=False))
        return 2  # 签名器缺失时不联网白跑一次探针

    # 用候选配置跑一遍探针
    rc, status = run_probe_with(str(CANDIDATE), args.probe_out)
    v["probe_verdict"] = status.get("verdict")
    v["probe_skipped"] = status.get("skipped", [])
    v["probe_hard_fail"] = status.get("hard_fail", [])

    if status.get("verdict") == "alert":
        v.update(decision="reject", reason="探针连续复现失败（alert），拒绝发布")
    elif v["is_protocol_change"] and status.get("skipped"):
        v.update(decision="reject",
                 reason="协议类改动但 L2/L3 被跳过或未接签名器，验证不完整，拒绝发布")
    elif v["is_protocol_change"] and status.get("verdict") != "healthy":
        v.update(decision="reject",
                 reason=f"协议类改动探针未达 healthy（{status.get('verdict')}），拒绝发布")
    else:
        v.update(decision="publish", reason="验证通过")

    if args.dry_run:
        v["dry_run"] = True
        print(json.dumps(v, ensure_ascii=False))
        return 0 if v["decision"] == "publish" else 2

    dump_json(ROOT / "gate_result.json", v)
    if v["decision"] != "publish":
        print(json.dumps(v, ensure_ascii=False))
        return 2

    # 留快照再合并
    HISTORY.mkdir(parents=True, exist_ok=True)
    sha = hashlib.sha256(json.dumps(current, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:12]
    dump_json(HISTORY / f"{sha}.json", {"archived_at": now_iso(), "config": current})
    dump_json(CONFIG, candidate)
    # 内置兜底副本随主配置同步：它代表「下次发版应内置的兜底参数」，
    # 不同步会让兜底越用越旧，端点全挂时用户回退到过期协议。
    dump_json(BUNDLED, candidate)
    v["archived_snapshot"] = f"history/{sha}.json"
    dump_json(ROOT / "gate_result.json", v)
    print(json.dumps(v, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
