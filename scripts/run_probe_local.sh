#!/usr/bin/env bash
# 本地模拟探针：不需要服务器、不需要签名 sidecar、不需要 Xcode。
#
# 用法（在 hongguo-tv-config 目录下执行）：
#   bash scripts/run_probe_local.sh
#
# 会依次做：语法自检 → 三个离线自检 → 上游参数 diff → 真实探针 L0~L3 → 端点探活。
# L2/L3 需要 medusa 动态签名，没有 HG_SIGNER_URL 时会明确标记 skipped，
# 这不是失败，脚本也不会把 skipped 当成通过。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

echo "=== 1/5 脚本语法自检 ==="
python3 -m py_compile scripts/*.py
echo "      OK"

echo "=== 2/5 三个离线自检（不联网） ==="
python3 scripts/probe.py --self-test
python3 scripts/diff.py --self-test
python3 scripts/gate.py --self-test

echo "=== 3/5 上游参数 diff（离线，只用已存快照） ==="
python3 scripts/diff.py --offline

echo "=== 4/5 真实探针 L0 / L0P / L1~L3（会联网，L2/L3 无签名器时 skipped） ==="
python3 scripts/probe.py --config config/config.json --out status.json
python3 - <<'PY'
import json
d = json.load(open('status.json'))
print('      verdict  :', d.get('verdict'))
print('      hard_fail:', d.get('hard_fail'))
print('      skipped  :', d.get('skipped'))
for k, v in d.get('layers', {}).items():
    print('      %s: ok=%s  %s' % (k, v.get('ok'), (v.get('note') or '')[:70]))
PY

echo "=== 5/5 端点探活（直连，不走代理） ==="
if curl -sS --noproxy '*' -m 8 -o /dev/null -w '      HTTP %{http_code}\n' https://guotv.uuyun.cn/config.json; then
  :
else
  echo "      端点不可达或尚未发布（404 = 还没传 config.json）"
fi

echo "完成。status.json 是本次探针结果，reports/ 是 diff 报告。"
