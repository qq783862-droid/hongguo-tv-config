#!/bin/bash
# 双击即可上云（会在「终端」里打开，按提示粘贴 GitHub token）。
cd "$(dirname "$0")" || exit 1
bash scripts/setup_github.sh
echo ""
echo "—— 窗口可以关闭了 ——"
read -r _
