# 电子木鱼 · 服务端
#
# 只用 Python 标准库（HTTPS、SQLite、HMAC 签名都在 stdlib 里），所以镜像很小，
# 额外装的只有 openssl（首次启动生成自签证书）和 tzdata（日志时间用本地时区）。
FROM python:3.12-slim

ENV TZ=Asia/Shanghai \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    MUYU_DATA=/data

RUN apt-get update \
    && apt-get install -y --no-install-recommends openssl ca-certificates tzdata \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -r -u 10001 -s /usr/sbin/nologin muyu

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
