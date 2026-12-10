# 电子木鱼 · 服务端
#
# 只用 Python 标准库（HTTPS、SQLite、HMAC 签名都在 stdlib 里），所以镜像很小。
# 注意：python:3.12-slim 已经自带 openssl（首次启动生成自签证书要用），
# 不要再 apt-get install 一遍 —— 那一步要走 Debian 源，国内经常卡死，
# 而且会把构建时间从几秒拖到十几分钟。arm64 交叉构建更离不开这条。
FROM python:3.12-slim

ENV TZ=Asia/Shanghai \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    MUYU_DATA=/data

RUN useradd -r -u 10001 -s /usr/sbin/nologin muyu

WORKDIR /app
COPY server/ /app/server/
COPY docker/ /app/docker/
RUN chmod +x /app/docker/entrypoint.sh

# 数据卷：config.json / admin.json / state（库与密钥）/ tls（证书）/ update（APK）/ logs
VOLUME ["/data"]
RUN mkdir -p /data && chown -R muyu:muyu /data /app

# 28443 = HTTPS 业务口；28444 = 后台（建议只在内网映射）；28445 = MCP 管理通道
EXPOSE 28443 28444 28445

HEALTHCHECK --interval=30s --timeout=6s --start-period=25s --retries=3 \
  CMD python3 -c "import ssl,urllib.request;ctx=ssl._create_unverified_context();urllib.request.urlopen('https://127.0.0.1:28443/api/v1/health',context=ctx,timeout=4)"

USER muyu
ENTRYPOINT ["/app/docker/entrypoint.sh"]
