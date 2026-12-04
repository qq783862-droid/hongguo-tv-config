"""共享工具：配置读写、字段严重度分组、快照落盘、轻量 HTTP。

刻意只用 Python 标准库：GitHub Actions 里无需 pip install，本地 python3 直接跑。
"""
from __future__ import annotations

import datetime as _dt
import json
import os
import ssl
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONFIG = ROOT / "config" / "config.json"
CANDIDATE = ROOT / "config" / "config.candidate.json"
STATUS = ROOT / "status.json"
REPORTS = ROOT / "reports"
HISTORY = ROOT / "history"
BUNDLED = ROOT / "config" / "bundled_config.json"

UA = "Mozilla/5.0 (compatible; HongguoConfigProbe/1.0; low-frequency-single-thread)"
TIMEOUT = 8

# 字段级 diff 的严重度分组：路径前缀 → 级别
# P0 端点/签名常量变化 = 协议改版信号；P1 设备身份 = 可能只是换模板；P2 播放策略
SEVERITY = [
    ("endpoints.", "P0"),
    ("sign.headers", "P0"),
    ("sign.digest", "P0"),
    ("sign.magic", "P0"),
    ("sign.branch", "P0"),
    ("sign.sdk_tag", "P0"),
    ("sign.keys", "P0"),
    ("identity.", "P1"),
    ("playback.", "P2"),
    ("ui.", "P3"),
]


def now_iso() -> str:
    return _dt.datetime.now(_dt.timezone(_dt.timedelta(hours=8))).isoformat(timespec="seconds")


def load_json(path) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def dump_json(path, data) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=False)
        f.write("\n")


def flatten(obj, prefix="") -> dict:
    """把嵌套 dict 拍平成 {a.b.c: value}，list/dict 值转成可比较的规范字符串。"""
    out = {}
    if isinstance(obj, dict):
        for k, v in obj.items():
            key = f"{prefix}.{k}" if prefix else k
            out.update(flatten(v, key))
    elif isinstance(obj, list):
        out[prefix] = json.dumps(obj, ensure_ascii=False, sort_keys=True)
    else:
        out[prefix] = obj
    return out


def severity_of(key: str) -> str:
    for prefix, level in SEVERITY:
        if key.startswith(prefix):
            return level
    return "P3"


def http_get(url: str, headers: dict | None = None, timeout: int = TIMEOUT):
    """返回 (status, body_bytes, headers_dict)。不跟随无关重定向以外的花活。"""
    req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
    ctx = ssl.create_default_context()
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            return resp.status, resp.read(), dict(resp.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers or {})
