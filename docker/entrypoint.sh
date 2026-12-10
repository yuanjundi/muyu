#!/bin/sh
# 木鱼服务端容器入口：初始化 /data（配置、证书、后台密码）后启动服务。
set -e

DATA="${MUYU_DATA:-/data}"
export MUYU_DATA

python3 /app/docker/prepare.py

# 自动更新落地的 APK：$DATA/apk 里的那份覆盖镜像自带的通用包
if [ -d "$DATA/apk" ]; then
    for f in "$DATA"/apk/*.apk; do
        [ -f "$f" ] || continue
        cp -f "$f" /app/server/apk/ 2>/dev/null || true
    done
fi

# 配置里的相对路径（state/ tls/ logs/ update/）都以 /data 为基，所以切过去再启
cd "$DATA"

# 从 GitHub 拉下来的新版本代码放在 $DATA/server-live，优先跑它（重建容器也不丢）
if [ -f "$DATA/server-live/server/muyu_server.py" ]; then
    echo "[muyu] 使用已更新的服务端代码：$DATA/server-live"
    cd "$DATA/server-live"
    exec python3 ./server/muyu_server.py --config "$DATA/config.json"
fi

exec python3 /app/server/muyu_server.py --config "$DATA/config.json"
