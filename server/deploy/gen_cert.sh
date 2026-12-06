#!/usr/bin/env bash
# 生成自签 TLS 证书（CN/SAN 由 CN、SAN 环境变量决定，默认 localhost）
# 只在首次部署时跑一次；换证书后必须重新打包 APK（指纹变了）。
set -euo pipefail

APP_DIR=${APP_DIR:-/data}
CN=${CN:-localhost}
SAN=${SAN:-"DNS:localhost,IP:127.0.0.1"}
DAYS=${DAYS:-3650}

mkdir -p "$APP_DIR/tls"
if [[ -f "$APP_DIR/tls/server.key" && "${FORCE:-0}" != "1" ]]; then
  echo "证书已存在，跳过（FORCE=1 可覆盖）"
else
  openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes \
    -keyout "$APP_DIR/tls/server.key" -out "$APP_DIR/tls/server.crt" -days "$DAYS" \
    -subj "/CN=$CN/O=Muyu Home/C=CN" \
    -addext "subjectAltName=$SAN" \
    -addext "basicConstraints=critical,CA:FALSE" \
    -addext "keyUsage=critical,digitalSignature,keyEncipherment" \
    -addext "extendedKeyUsage=serverAuth"
  chmod 600 "$APP_DIR/tls/server.key"
  chmod 644 "$APP_DIR/tls/server.crt"
fi

echo
echo "证书 SHA-256 指纹（要和 APK 里 muyu.certPin 一致）："
openssl x509 -in "$APP_DIR/tls/server.crt" -noout -fingerprint -sha256
echo
openssl x509 -in "$APP_DIR/tls/server.crt" -noout -subject -dates -ext subjectAltName
