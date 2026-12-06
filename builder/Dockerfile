# 电子木鱼 · 客户端编译服务（可选）
#
# 这个镜像只在你想「现场编译出带服务器地址的 APK」时才需要，体积约 2GB
# （JDK + Android SDK + Gradle 依赖）。不开它的时候，服务端会用通用 APK
# 模板打包，功能一样，只是客户端首次启动要手填服务器地址。
#
#   docker compose -f docker/docker-compose.build.yml up -d --build
#
# 构建上下文是仓库根目录（要 COPY android/ 源码）。
FROM eclipse-temurin:17-jdk-jammy

ENV TZ=Asia/Shanghai \
    ANDROID_SDK_ROOT=/opt/android-sdk \
    ANDROID_HOME=/opt/android-sdk \
    GRADLE_USER_HOME=/root/.gradle \
    PYTHONUNBUFFERED=1

ARG SDK_PLATFORM=android-34
ARG BUILD_TOOLS=34.0.0
ARG CMDLINE_TOOLS=11076708

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
       unzip wget ca-certificates python3 tzdata \
    && rm -rf /var/lib/apt/lists/*

# Android 命令行工具
RUN mkdir -p ${ANDROID_SDK_ROOT}/cmdline-tools \
    && wget -q -O /tmp/cmdtools.zip \
       "https://dl.google.com/android/repository/commandlinetools-linux-${CMDLINE_TOOLS}_latest.zip" \
    && unzip -q /tmp/cmdtools.zip -d ${ANDROID_SDK_ROOT}/cmdline-tools \
    && mv ${ANDROID_SDK_ROOT}/cmdline-tools/cmdline-tools ${ANDROID_SDK_ROOT}/cmdline-tools/latest \
    && rm /tmp/cmdtools.zip \
    && yes | ${ANDROID_SDK_ROOT}/cmdline-tools/latest/bin/sdkmanager --licenses > /dev/null \
    && ${ANDROID_SDK_ROOT}/cmdline-tools/latest/bin/sdkmanager \
       "platform-tools" "platforms;${SDK_PLATFORM}" "build-tools;${BUILD_TOOLS}" > /dev/null \
    && rm -rf ${ANDROID_SDK_ROOT}/.temp

WORKDIR /app

# 客户端源码（上下文 = 仓库根）
COPY android/ /app/android/
COPY builder/build_server.py /app/build_server.py

# Gradle 缓存放卷里，第二次编译就不用重新下依赖了
RUN mkdir -p /root/.gradle /work

ENV MUYU_ANDROID_DIR=/app/android \
    MUYU_BUILD_WORK=/work \
    MUYU_BUILDER_PORT=28500

EXPOSE 28500

HEALTHCHECK --interval=30s --timeout=6s --start-period=20s --retries=3 \
  CMD python3 -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:28500/health',timeout=4)"

ENTRYPOINT ["python3", "/app/build_server.py"]
