# 电子木鱼 · 客户端编译服务（可选）

默认不启用。不开它服务端也能用 —— 后台照样能生成安装包，只是里面的 APK 是
**通用版**（首次启动手填服务器地址）。

开了它，后台就会**现场编译**一个把服务器地址写进包里的 APK，装完直接能用。

## 开与不开的区别

| | 不开编译服务（默认） | 开了编译服务 |
|---|---|---|
| 后台生成安装包 | 通用 APK（镜像自带）+ 地址说明 | 现场编译的 APK（地址已内置） |
| 用户装完 | 要在登录页填一次地址 | 直接登录，不用填 |
| 额外磁盘 | 0 | 约 2–3 GB（JDK + Android SDK + Gradle 依赖） |
| 首次生成 | 秒出 | 3–15 分钟（要下 Gradle 依赖） |
| 之后生成 | 秒出 | 1–3 分钟（有缓存） |
| 内存 | 基本不需要 | 编译时约 2 GB |

服务端会自动探测：`/health` 通就用编译，不通就退回通用 APK。两边都不用手动切。

## 启动

> **前提**：编译服务要编 `android/` 里的源码，所以必须在**完整仓库**里启动
> （`git clone` 下来的目录）。只下载 `docker/` 目录的部署包是编不了的 —— 那种情况
> 用默认的通用模式就行。

编译服务需要和主服务在同一个 Docker 网络里（默认就是），然后：

```bash
cd docker
docker compose -f docker-compose.yml -f docker-compose.build.yml up -d --build
```

第一次构建镜像要拉 JDK 和 Android SDK（约 2GB），耐心等。

起来后确认：

```bash
docker compose logs -f muyu-builder
# 应该看到：编译服务启动，端口 28500 / Android SDK: 就绪
curl http://127.0.0.1:28500/health
```

然后回后台「设置 → 客户端安装包」，提示会变成「编译服务在线」，点生成就是编译模式了。

## 关掉

```bash
docker compose -f docker-compose.yml -f docker-compose.build.yml stop muyu-builder
```

服务端探测失败（2 秒超时）会自动退回通用 APK，后台提示也跟着变回「通用模板」。
不用改任何配置。

## 签名

编译服务首次启动会自己生成一个 keystore（`/work/keystore.jks`，随卷保留），
之后所有编译出来的 APK 签名一致，可以覆盖安装。

想换成自己的签名：把 keystore 拷到卷里，用环境变量指定：

```yaml
environment:
  MUYU_BUILD_KEYSTORE: /work/my.jks
  MUYU_BUILD_ALIAS: mykey
  MUYU_BUILD_PASS: 你的密码
```

（当前版本用内置自签密钥，改签名需要改 `build_server.py` 里的 `_ensure_keystore`。）

## 资源和常见问题

- **镜像约 2GB**：JDK 17 + Android SDK platform 34 + build-tools 34
- **首次编译慢**：Gradle 要下依赖，国内网络建议给 Docker 配代理
- **内存不够**：`docker-compose.build.yml` 里限了 3GB，机器小的话编译会 OOM
- **端口 28500 只给内部用**，不要映射到公网
- **一次只编一个**：并发请求会排队，避免两边抢内存
