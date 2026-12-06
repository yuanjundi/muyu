#!/bin/sh
# 木鱼服务端容器入口：初始化 /data（配置、证书、后台密码）后启动服务。
set -e

DATA="${MUYU_DATA:-/data}"
export MUYU_DATA

python3 /app/docker/prepare.py

# 配置里的相对路径（state/ tls/ logs/ update/）都以 /data 为基，所以切过去再启
cd "$DATA"
exec python3 /app/server/muyu_server.py --config "$DATA/config.json"
