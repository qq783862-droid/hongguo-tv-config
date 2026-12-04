#!/usr/bin/env bash
# 发布到自有服务器 guotv.uuyun.cn —— 只做静态托管，绝不中转内容。
#
# 安全边界：
#   - 私钥由 GitHub Actions Secrets 注入（DEPLOY_SSH_KEY），绝不进客户端包、绝不进仓库
#   - 走 SSH 22 端口，不受内地 80/443 备案拦截影响
#   - 先传 .tmp 再 mv 原子替换，避免客户端读到半个文件
#   - 目录里只放 config.json，独立子域名 + 独立站点
#
# 环境变量（由 Actions 注入）：
#   DEPLOY_HOST      默认 guotv.uuyun.cn
#   DEPLOY_USER      SSH 用户
#   DEPLOY_DIR       服务器静态目录，默认 /var/www/guotv-config
#   DEPLOY_SSH_KEY   私钥文件路径
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$ROOT/config/config.json"
HOST="${DEPLOY_HOST:-guotv.uuyun.cn}"
USER="${DEPLOY_USER:-deploy}"
DIR="${DEPLOY_DIR:-/var/www/guotv-config}"
KEY="${DEPLOY_SSH_KEY:-$HOME/.ssh/id_ed25519}"

# 发布前最后一道校验：必须是合法 JSON
python3 -c 'import json,sys; json.load(open(sys.argv[1]))' "$SRC"

SCP=(scp -i "$KEY" -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15)
SSH=(ssh -i "$KEY" -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15)

echo "[publish] 上传 $SRC → ${USER}@${HOST}:${DIR}/config.json.tmp"
"${SCP[@]}" "$SRC" "${USER}@${HOST}:${DIR}/config.json.tmp"

echo "[publish] 原子替换 + 设定权限"
"${SSH[@]}" "${USER}@${HOST}" "
  set -e
  install -d -m 0755 '$DIR' '$DIR/history'
  mv -f '$DIR/config.json.tmp' '$DIR/config.json'
  chmod 0644 '$DIR/config.json'
  # 按 commit sha 留一份服务端快照（便于回滚），只保留最近 30 份
  if [ -n \"\${GITHUB_SHA:-}\" ]; then
    cp '$DIR/config.json' \"$DIR/history/\${GITHUB_SHA:0:12}.json\"
    ls -1t '$DIR/history'/*.json 2>/dev/null | tail -n +31 | xargs -r rm -f
  fi
"

echo "[publish] 验证端点返回"
curl -fsS -o /dev/null -w "  HTTP %{http_code} / %{time_total}s\n" "https://${HOST}/config.json"
echo "[publish] 完成"
