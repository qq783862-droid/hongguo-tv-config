#!/usr/bin/env bash
# 一键把配置仓库推到 GitHub 并激活 Actions 定时探针。
#
# 在本机「终端 App」里执行（本会话沙箱无法与 GitHub 交互 / 无法 push）：
#   bash scripts/setup_github.sh
#
# 前置：一个 GitHub Personal Access Token（classic，勾 repo + workflow）
#   生成页（已预填权限与名称，打开后滚到最底点 Generate token）：
#   https://github.com/settings/tokens/new?scopes=repo,workflow&description=hongguo-tv-config
#
# 脚本会：校验 token → 取用户名 → 自动建公开仓库（已存在则跳过）→ 设 remote
#        → push → 手动触发一次 workflow → 打印 Actions 页面链接。
# token 只在本次进程内使用，不写进 .git/config、不入库；用完可在 GitHub 设置里撤销。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
REPO="${HG_REPO_NAME:-hongguo-tv-config}"
API="https://api.github.com"
PY=/usr/bin/python3

# 1) token：优先环境变量 HG_TOKEN，否则不回显交互输入（不进 shell history）
if [ -z "${HG_TOKEN:-}" ]; then
    printf '粘贴 GitHub Personal Access Token（输入不显示）: '
    read -rs HG_TOKEN
    printf '\n'
fi
if [ -z "$HG_TOKEN" ]; then echo "token 为空，已取消" >&2; exit 1; fi

AUTH=(-H "Authorization: Bearer $HG_TOKEN"
      -H 'Accept: application/vnd.github+json'
      -H 'X-GitHub-Api-Version: 2022-11-28')

# 2) 校验 token + 取用户名
echo "校验 token ..."
USER_JSON=$(curl -fsS "${AUTH[@]}" "$API/user") || { echo "token 无效或权限不足" >&2; exit 1; }
GH_USER=$(printf '%s' "$USER_JSON" | "$PY" -c 'import json,sys; print(json.load(sys.stdin)["login"])')
echo "  GitHub 用户: $GH_USER"

# 3) 建仓：201 新建 / 422 已存在都算成功
echo "确保公开仓库 $GH_USER/$REPO 存在 ..."
CODE=$(curl -sS -o /tmp/hg_create_repo.json -w '%{http_code}' -X POST "${AUTH[@]}" \
    "$API/user/repos" \
    -d "{\"name\":\"$REPO\",\"private\":false,\"description\":\"火龙果短剧 Apple TV 客户端远程配置与协议探针\"}")
case "$CODE" in
    201) echo "  已创建（Public）" ;;
    422) echo "  已存在，直接使用" ;;
    *)  echo "  建仓失败 HTTP $CODE:"; cat /tmp/hg_create_repo.json 2>/dev/null; exit 1 ;;
esac

# 等仓库可访问（新建后偶有短暂传播延迟）
for _ in $(seq 1 10); do
    [ "$(curl -sS -o /dev/null -w '%{http_code}' "${AUTH[@]}" "$API/repos/$GH_USER/$REPO")" = "200" ] && break
    /bin/sleep 1
done

# 4) remote（先清旧的）
git remote remove origin 2>/dev/null || true
CLEAN_URL="https://github.com/$GH_USER/$REPO.git"
git remote add origin "$CLEAN_URL"

# 5) push：临时把 token 放进 URL，trap 保证一定改回干净地址（token 不落盘）
PUSH_URL="https://$GH_USER:$HG_TOKEN@github.com/$GH_USER/$REPO.git"
restore() { git remote set-url origin "$CLEAN_URL" 2>/dev/null || true; }
trap restore EXIT
git remote set-url origin "$PUSH_URL"
echo "推送 main → GitHub ..."
if ! GIT_TERMINAL_PROMPT=0 git push -u origin main; then
    restore
    trap - EXIT
    echo "" >&2
    echo "推送失败。若建仓时勾选了 README / LICENSE，先删掉它们再重试；" >&2
    echo "或执行： git pull --rebase origin main --allow-unrelated-histories" >&2
    exit 1
fi
restore
trap - EXIT
echo "  ✅ 推送完成（remote 已恢复为不含 token 的干净地址）"

# 6) 手动触发一次 workflow：让 schedule 立即注册，同时验证链路真的能跑
echo "手动触发一次 config-sync ..."
DISPATCH=$(curl -sS -o /tmp/hg_dispatch.json -w '%{http_code}' -X POST "${AUTH[@]}" \
    "$API/repos/$GH_USER/$REPO/actions/workflows/config-sync.yml/dispatches" \
    -d '{"ref":"main"}')
case "$DISPATCH" in
    204) echo "  ✅ 已触发" ;;
    *)  echo "  触发返回 HTTP $DISPATCH（可稍后在 Actions 页手动点 Run workflow）"
        cat /tmp/hg_dispatch.json 2>/dev/null || true ;;
esac

echo ""
echo "=== 完成 ==="
echo "仓库:    https://github.com/$GH_USER/$REPO"
echo "Actions: https://github.com/$GH_USER/$REPO/actions/workflows/config-sync.yml"
echo "端点:    https://guotv.uuyun.cn/config.json"
echo ""
echo "定时：每小时第 17、47 分自动跑（cron 按 UTC，+8 后分钟不变，北京时间同样是 :17 / :47）。"
echo "注意：只有 Public 仓库的 schedule 才会按时执行；新建仓库首次可能延后几分钟。"
echo "告警：未配 NOTIFY_WEBHOOK 时失败只显示为 Actions 红色 job；"
echo "      在 Settings → Secrets and variables → Actions 加 NOTIFY_WEBHOOK 可推送到群。"
