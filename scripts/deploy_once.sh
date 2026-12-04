#!/usr/bin/env bash
# 一次性发布：把 config.json 传到服务器并验证端点。
#
# 前提：服务器 Nginx 站点、域名、HTTPS 证书都已配好（用户已确认）。
#       所以默认【只传 config.json 这一个文件】，不碰已有 Nginx 配置。
#
# 用法（在 hongguo-tv-config 目录下执行）：
#   DEPLOY_USER=root bash scripts/deploy_once.sh
#   DEPLOY_USER=ubuntu DEPLOY_HOST=47.250.160.101 DEPLOY_DIR=/var/www/guotv-config bash scripts/deploy_once.sh
#
# 可选：
#   WITH_NGINX=1   同时上传 deploy/nginx.conf 并 reload（仅当站点还没配时才用）
#   DEPLOY_SSH_KEY 指定私钥路径，默认 ~/.ssh/id_ed25519
#
# 需要：本机到服务器的 SSH 免密（或 ssh-agent 里已有可用密钥）。
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SRC="$ROOT/config/config.json"
HOST="${DEPLOY_HOST:-guotv.uuyun.cn}"
USER="${DEPLOY_USER:-root}"
DIR="${DEPLOY_DIR:-/var/www/guotv-config}"
KEY="${DEPLOY_SSH_KEY:-$HOME/.ssh/id_ed25519}"

echo "[0/5] 目标：${USER}@${HOST}:${DIR}/config.json"
python3 -c 'import json,sys; json.load(open(sys.argv[1]))' "$SRC"
echo "      config.json 是合法 JSON"

SCP=(scp -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15)
SSH=(ssh -o StrictHostKeyChecking=accept-new -o ConnectTimeout=15)
if [ -f "$KEY" ]; then SCP+=(-i "$KEY"); SSH+=(-i "$KEY"); else echo "      未找到 $KEY，改用 ssh-agent / 默认密钥"; fi

echo "[1/5] 检查 SSH 连通"
if ! "${SSH[@]}" "${USER}@${HOST}" "echo ok" >/dev/null 2>&1; then
  echo "!! SSH 连不上 ${USER}@${HOST}。请先确认："
  echo "   1) 服务器 IP / 用户名对不对（DEPLOY_USER / DEPLOY_HOST）"
  echo "   2) 本机公钥是否已加进服务器 ~/.ssh/authorized_keys"
  echo "   3) 云厂商安全组是否放行 22 端口"
  exit 1
fi

echo "[2/5] 在服务器建目录（若不存在）"
"${SSH[@]}" "${USER}@${HOST}" "install -d -m 0755 '$DIR'"

echo "[3/5] 上传临时文件并原子替换"
"${SCP[@]}" "$SRC" "${USER}@${HOST}:${DIR}/config.json.tmp"
"${SSH[@]}" "${USER}@${HOST}" "
  set -e
  mv -f '$DIR/config.json.tmp' '$DIR/config.json'
  chmod 0644 '$DIR/config.json'
"

if [ "${WITH_NGINX:-0}" = "1" ]; then
  echo "[可选] 上传 Nginx 配置并 reload"
  "${SCP[@]}" "$ROOT/deploy/nginx.conf" "${USER}@${HOST}:/etc/nginx/conf.d/guotv-config.conf.tmp"
  "${SSH[@]}" "${USER}@${HOST}" "
    set -e
    mv -f /etc/nginx/conf.d/guotv-config.conf.tmp /etc/nginx/conf.d/guotv-config.conf
    nginx -t
    systemctl reload nginx
  "
fi

echo "[4/5] 验证端点"
curl -sS -o /dev/null -w "      HTTP %{http_code}  %{time_total}s\n" "https://${HOST}/config.json"

echo "[5/5] 读回内容确认"
curl -sS "https://${HOST}/config.json" | python3 -c '
import json, sys
d = json.load(sys.stdin)
print("      schema =", d.get("schema"))
print("      endpoint =", d.get("endpoint"))
print("      version_code =", d.get("identity", {}).get("version_code"))
'
echo "完成。若 HTTP 仍是 404，说明 Nginx 的 root 指向的不是 ${DIR}，请把 DEPLOY_DIR 改成实际目录再跑一次。"
