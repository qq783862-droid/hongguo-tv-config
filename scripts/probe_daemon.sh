#!/bin/bash
# 无人值守配置探针 —— 由 launchd 每半小时（每小时 :17 / :47）调用一次。
#
# 与手工脚本 run_probe_local.sh 的区别：
#   - 只跑 probe.py，不跑 diff / gate / publish，也不自动 commit：
#     无人值守绝不碰发布链路，避免把候选配置悄悄推到服务器。
#   - 不用 set -e：probe.py 返回 1 表示「故障连续复现、已升级告警」，
#     这是正常结果，不是脚本失败，后面还要写告警文件。
#   - 结果必须写回同一个 status.json，否则「连续 2 次才告警」的去抖会失效。
#   - 有原子锁防重叠、日志轮转、告警落盘，并尽力发一条 macOS 通知。
set -uo pipefail

ROOT="/Users/caofang/WorkBuddy/2026-11-28-15-06-08/hongguo-tv-config"
PY="/usr/bin/python3"
LOG="$ROOT/reports/launchd-probe.log"
ALERT="$ROOT/reports/ALERT.txt"
LOCK="$ROOT/reports/.probe.lock"

cd "$ROOT" || { echo "ROOT 不存在: $ROOT" >&2; exit 2; }

# 防重叠：mkdir 是原子操作；超过 20 分钟视为上次崩溃残留，清掉重来
if [ -d "$LOCK" ]; then
    mtime=$(stat -f %m "$LOCK" 2>/dev/null || echo 0)
    age=$(( $(date +%s) - mtime ))
    if [ "$age" -gt 1200 ]; then
        rmdir "$LOCK" 2>/dev/null || true
    else
        echo "$(date '+%F %T') SKIP 上次探针未结束（锁已存在 ${age}s）" >> "$LOG"
        exit 0
    fi
fi
mkdir "$LOCK" 2>/dev/null || { echo "$(date '+%F %T') SKIP 抢锁失败" >> "$LOG"; exit 0; }
trap 'rmdir "$LOCK" 2>/dev/null || true' EXIT

# 日志轮转：超过 512 KB 只保留最后 400 行
if [ -f "$LOG" ] && [ "$(stat -f %z "$LOG" 2>/dev/null || echo 0)" -gt 524288 ]; then
    tail -400 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
fi

TS=$(date '+%F %T')
OUT=$("$PY" scripts/probe.py --config config/config.json --out status.json 2>&1)
RC=$?

echo "[$TS] rc=$RC $OUT" >> "$LOG"

if [ "$RC" -ne 0 ]; then
    {
        echo "时间: $TS"
        echo "状态: 故障连续复现，已升级告警 (verdict=alert)"
        echo "探针输出: $OUT"
        echo ""
        echo "排查: 查看 $LOG"
        echo "      或手动执行 bash scripts/run_probe_local.sh 看各层明细"
        echo "恢复: 修好后连续两次探针正常，本文件会自动删除"
    } > "$ALERT"
    # 设 HG_PROBE_NO_NOTIFY=1 可只落盘告警、不弹系统通知（测试 / 不想被打扰时用）
    if [ "${HG_PROBE_NO_NOTIFY:-0}" != "1" ]; then
        /usr/bin/osascript -e 'display notification "配置探针连续两次检测到故障，详见 reports/ALERT.txt" with title "火龙果短剧 · 配置探针"' >/dev/null 2>&1 || true
    fi
else
    [ -f "$ALERT" ] && rm -f "$ALERT"
fi

exit 0
