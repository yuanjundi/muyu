# 安卓编译模块

**默认不需要它。** 服务端镜像里不带 Android 工具链（否则镜像从 100MB 涨到 2GB）。

不开编译能力时：后台照样能生成安装包，里面是**通用 APK**，装完在登录页手填服务器地址。

想要「装完直接能用」的版本，就在后台「设置 → 安卓编译模块」传一个模块 zip。

## 两种方式的对比

| | 不传模块（通用版） | 传了模块（编译版） |
|---|---|---|
| 服务器地址 | 登录页可填，**之后随时能改** | **编译进包，界面没有修改入口** |
| 适用场景 | 一个包给多台服务器用 | 只连这一台，装完直接用 |
| 生成耗时 | 秒出 | 首次 5–15 分钟，之后 1–3 分钟 |
| 额外磁盘 | 0 | 模块十几 MB + 工具链缓存约 600MB |
| 怎么开 | 什么都不用做 | 后台上传模块 zip |

## v2 模块长什么样

```
muyu-module/
  module.json     可选：{"name": "...", "version": "...", "entry": "build.py"}
  build.py        入口，服务端执行它：build.py <服务器地址> <输出APK>
  README.md
  android/        客户端源码
```

**不再要求自带 JDK / SDK / Gradle。** 入口脚本首次编译时自己下载，缓存到数据目录
的 `builder-cache/`，第二次起直接复用：

| 组件 | 默认来源 | 大小 |
|---|---|---|
| JDK 17 Temurin | api.adoptium.net | 180 MB |
| Android cmdline-tools + platform-34 + build-tools 34.0.0 | dl.google.com | 250 MB |
| Gradle 8.7 | services.gradle.org | 130 MB |

国内网络可以覆盖地址（服务端容器环境变量）：

```
MUYU_JDK_URL=https://mirrors.tuna.tsinghua.edu.cn/Adoptium/...
MUYU_GRADLE_URL=https://mirrors.cloud.tencent.com/gradle/gradle-8.7-bin.zip
MUYU_SDK_CMDLINE_URL=https://mirrors.cloud.tencent.com/AndroidSDK/commandlinetools-linux-11076708_latest.zip
MUYU_GRADLE_REPO=https://maven.aliyun.com/repository/public
```

## 服务端会先检测 zip，再解压

上传后先跑一遍 `builder_local.inspect_zip()`，**不写盘、不执行**，只报：

- 包大小 / 解压后大小 / 文件数
- 入口是哪个文件（`module.json` 指定 → `build.py` → `main.py` → `run.sh` → 唯一的 py）
- 有没有 `android/` 源码、gradlew、keystore
- **拦截项**：路径穿越（`../`）、绝对路径、符号链接、单文件超 512MB、
  压缩炸弹（压缩比 > 200 且解压 > 64MB）、找不到入口 → 直接拒绝安装
- **提醒项**：包体过大（说明还自带工具链）、旧式 run.sh 模块、没有 keystore

后台界面上有「检测 zip」按钮，只检测不安装，结果直接显示出来；
对外接口是 `POST /admin/api/builder/inspect`（需要登录 + `X-Muyu-Admin: 1`）。

## 签名

首次编译会在 `builder-cache/keystore.jks` 生成一把密钥并**一直复用**，
所以同一台服务器编出来的包可以覆盖安装。

换服务器、或者清掉 `builder-cache/`，签名就变了，装的时候要先卸载旧版本。

## 自己打一个模块

```bash
python3 builder/make_module.py --out muyu-builder-module-2.0.zip
```

只要 `android/` 源码 + 入口脚本，产物约 0.5 MB（113 个源文件），
不需要本机装 JDK/SDK。

## 兼容旧模块

zip 里只有 `run.sh`、没有 py 的旧模块仍然能装（按 shell 入口执行），
但它得自带完整工具链，包体 600–900MB。新部署不建议再用。
