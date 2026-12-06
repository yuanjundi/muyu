#!/usr/bin/env bash
# 在 NAS 上一键部署 / 升级。用法：sudo bash deploy/install.sh
set -euo pipefail

APP_DIR=/opt/muyu
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

if [[ $EUID -ne 0 ]]; then
  echo "请用 sudo 运行"; exit 1
fi

if ! id muyu >/dev/null 2>&1; then
  useradd --system --home "$APP_DIR" --shell /usr/sbin/nologin muyu
  echo "已创建系统用户 muyu"
fi

mkdir -p "$APP_DIR"/{server,tls,state,logs,keys,update}
install -m 0644 "$SRC_DIR"/*.py "$APP_DIR/server/"
install -m 0644 "$SRC_DIR"/admin_ui.html "$APP_DIR/server/"
install -m 0600 "$SRC_DIR/config.json" "$APP_DIR/config.json"

if [[ ! -f "$APP_DIR/tls/server.crt" ]]; then
  echo "缺少证书：请先运行 deploy/gen_cert.sh"
  exit 1
fi
chmod 600 "$APP_DIR/tls/server.key"
chmod 644 "$APP_DIR/tls/server.crt"

install -m 0644 "$SRC_DIR/deploy/muyu.service" /etc/systemd/system/muyu.service
chown -R muyu:muyu "$APP_DIR"
chmod 700 "$APP_DIR/keys"

systemctl daemon-reload
systemctl enable muyu.service
systemctl restart muyu.service
sleep 1
systemctl --no-pager --full status muyu.service | head -20 || true
echo
echo "健康检查："
curl -sk https://127.0.0.1:28443/api/v1/health || true
echo
