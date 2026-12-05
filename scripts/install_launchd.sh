#!/bin/bash
# 把配置探针注册为当前用户的 launchd 定时任务（每小时 :17 / :47，即每半小时一次）。
#
# 在 macOS 自带的「终端 App」里执行（不要在本会话/远程沙箱里跑）：
#   bash scripts/install_launchd.sh                 # 安装 / 重载
#   bash scripts/install_launchd.sh --status       # 查看状态与最近日志
#   bash scripts/install_launchd.sh --uninstall    # 停用并卸载
#
# 说明：plist 位于 ~/Library/LaunchAgents/，注销重新登录 macOS 也会自动加载它。
set -uo pipefail

LABEL="cn.uuyun.guotv.configprobe"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
ROOT="/Users/caofang/WorkBuddy/2026-11-28-15-06-08/hongguo-tv-config"
LOG="$ROOT/reports/launchd-probe.log"
DOMAIN="gui/$(id -u)"

# --uninstall 只依赖 label，不要求 plist 仍在（停用后 plist 会被改名为 .disabled）
if [ "${1:-}" != "--uninstall" ] && [ ! -f "$PLIST" ]; then
    echo "找不到 plist: $PLIST" >&2; exit 1
fi

lines() { wc -l < "$LOG" 2>/dev/null | tr -d ' ' || echo 0; }

case "${1:-}" in
    --uninstall)
        launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || launchctl unload -w "$PLIST" 2>/dev/null || true
        echo "已卸载定时任务（plist 保留，随时可再执行本脚本装回）"
        exit 0 ;;
    --status)
        echo "=== 任务状态 ==="
        launchctl list "$LABEL" 2>&1 | head -12
        echo "=== 最近日志 ==="
        tail -5 "$LOG" 2>/dev/null || echo "  暂无日志"
        echo "=== 告警标记 ==="
        if [ -f "$ROOT/reports/ALERT.txt" ]; then cat "$ROOT/reports/ALERT.txt"; else echo "  无告警"; fi
        exit 0 ;;
esac

echo "注册 $LABEL 到 $DOMAIN ..."
launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
if ! launchctl bootstrap "$DOMAIN" "$PLIST" 2>/dev/null; then
    if ! launchctl load -w "$PLIST" 2>/dev/null; then
        echo "" >&2
        echo "注册失败。常见原因：不是在本机「终端 App」里执行（远程/沙箱会话会报 Input/output error）。" >&2
        echo "最省事的替代：注销并重新登录 macOS，系统会自动加载 ~/Library/LaunchAgents/ 里的这个 plist。" >&2
        exit 1
    fi
fi
echo "  ✅ 已注册"

echo "立即触发一次，验证任务真的能执行 ..."
BEFORE=$(lines)
launchctl kickstart "$DOMAIN/$LABEL" 2>/dev/null || true
for _ in $(seq 1 20); do
    [ "$(lines)" -gt "$BEFORE" ] && break
    /bin/sleep 1
done

echo ""
echo "=== 最近日志 ==="
tail -3 "$LOG" 2>/dev/null || echo "  暂无日志，稍后可执行 bash scripts/install_launchd.sh --status 查看"
echo ""
echo "=== 任务状态（PID 为 - 表示未在跑，LastExitStatus=0 表示上次成功） ==="
launchctl list "$LABEL" 2>&1 | head -12
echo ""
echo "完成。之后每小时第 17、47 分自动跑一次，登录状态下持续有效。"
echo "查看结果：bash scripts/install_launchd.sh --status"
echo "停用：    bash scripts/install_launchd.sh --uninstall"
