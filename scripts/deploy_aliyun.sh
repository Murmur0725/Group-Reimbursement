#!/usr/bin/env bash
# 把当前工作区的代码同步到阿里云 ECS（aliyun-murmur）并重启服务。
# 只同步代码，不覆盖服务器上的 .env 与 data/（数据库和附件）。
set -euo pipefail

REMOTE="${REMOTE:-aliyun-murmur}"
APP_DIR="${APP_DIR:-/opt/group-reimbursement}"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT_DIR"

echo "==> 打包代码"
tar czf /tmp/gr-code.tgz \
  --no-xattrs --no-mac-metadata \
  --exclude='.git' \
  --exclude='.venv' \
  --exclude='__pycache__' \
  --exclude='.pytest_cache' \
  --exclude='.ruff_cache' \
  --exclude='data' \
  --exclude='.env' \
  --exclude='.DS_Store' \
  --exclude='._*' \
  .

echo "==> 上传到 $REMOTE"
scp -o BatchMode=yes /tmp/gr-code.tgz "$REMOTE:/tmp/gr-code.tgz"

echo "==> 解包并重启服务"
ssh -o BatchMode=yes "$REMOTE" "set -e
cd $APP_DIR
tar xzf /tmp/gr-code.tgz
find . -name '._*' -delete
chown -R root:root $APP_DIR/app $APP_DIR/tests 2>/dev/null || true
systemctl restart gr-web
sleep 2
systemctl is-active gr-web
"

echo "==> 完成，访问 https://47.119.114.140/ （账号 admin）"
