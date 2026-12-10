# Docker 部署

不用飞牛 FPK，也不用 systemd —— 一个容器跑完服务端。

## 起服务

```bash
cd docker
docker compose up -d --build
docker compose logs -f
```

## 拉不动镜像怎么办

`docker compose up --build` 要联网拿 `python:3.12-slim`。国内经常卡在这一步：
`registry-1.docker.io` 超时，换成飞牛自带的加速源又返回 **401**。

两条不依赖外网的路子：

**A. 离线镜像（推荐）** —— Release 里下了对应架构的 tar，导入后不再 build：

```bash
docker load -i muyu-server-2.5.6-amd64.tar.gz      # ARM 机器换 -arm64 那份
```

```yaml
services:
  muyu:
    image: muyu-server:2.5.6        # ARM 机器写 muyu-server:2.5.6-arm64
    # 把原来的 build: 段整段删掉
```

然后 `docker compose up -d`，全程不联网。镜像里已经有 Python 3.12、openssl 和全部代码。
⚠️ arm64 那份打进去的 tag 带 `-arm64` 后缀，别照抄 amd64 的写法。

**B. 换成能用的加速源** —— Docker → 镜像仓库 → 设置 → 加速源设置，加
`https://docker.m.daocloud.io` 并拖到最前。飞牛默认的 `docker.finmix.com` 目前会 401。

> Dockerfile 里**没有** `apt-get`。`python:3.12-slim` 自带 `/usr/bin/openssl`（3.5.7），
> 生成自签证书够用了。省掉这一步后：amd64 构建约 **4 秒**，arm64 交叉构建约 **3 分钟**。
> 如果你在 Dockerfile 里看到 apt-get，那是 2.5.5 及更早的版本，升级到 2.5.6 即可。

首次启动会自动做两件事（都落进 `./data`，重启不会覆盖）：

1. 生成 `data/config.json`
2. 用 openssl 生成自签证书（CN = `MUYU_DOMAIN`）

**后台账号不自动生成**。第一次打开 `http://<服务器IP>:28444/admin` 会进入初始化向导，
就像飞牛 NAS 装完之后的初始化界面一样：

```
第 1 步  欢迎，说明接下来要做什么
第 2 步  设置管理员账号和密码（密码至少 10 位）
第 3 步  选择是否加入全国匹配池
第 4 步  完成，自动登录后台
```

几个关键点：

- 初始化**只能在电脑浏览器里做一次**，做完再进去就是普通登录页了。
- **初始化之前，手机端管理 App 完全不可用**：没有账号密码，`/mapi/*` 一律返回
  `409 SETUP_REQUIRED`，也不存在"生成安装包"这回事（那个按钮在后台里，进不去就点不到）。
- 手机端不提供、也不接受任何初始化操作。
- 想跳过向导做无人值守部署，可以设 `MUYU_ADMIN_PASSWORD` 环境变量，容器启动时直接建号，
  但匹配池选项会是关闭状态（之后可在后台打开）。

## 端口

| 端口 | 用途 | 建议 |
|---|---|---|
| 28443 | HTTPS 业务口，客户端连它 | 需要对外 |
| 28444 | 网页后台 | **只绑本机**（compose 里已限制为 `127.0.0.1`） |
| 28445 | MCP 管理通道（Bearer token） | 需要对外才映射 |

## 配置

改 `data/config.json` 后 `docker compose restart` 生效。
后台的「设置」页也能改登录方式与短信 AK，改完立即生效、不用重启。

### 登录方式

`auth.mode` 只有两个值：

- `activation`：账号 + 激活码登录。**不能自助注册**，账号要在后台「用户」页建，
  建完把激活码发给用户。
- `sms`：手机号 + 短信验证码登录，可自助注册。需要先在后台填好阿里云短信 AK。

没写 `auth.mode` 时会自动判断：配了 AK 走 `sms`，没配走 `activation`。

### 阿里云短信

后台「设置」页填这几项，然后点「测试短信」确认能收到，再切到手机验证码模式：

| 字段 | 说明 |
|---|---|
| AccessKeyId / AccessKeySecret | RAM 用户的密钥，只需要短信发送权限 |
| SignName | 短信签名（控制台审核通过的名称） |
| TemplateCode | 验证码模板编号 |
| SdkAppId | 号码认证服务（PNVS）的应用 ID |

短信服务走阿里云 **号码认证服务（PNVS）**：验证码由平台生成与校验，服务端不存码。

## 数据与备份

```
data/
├── config.json     # 服务配置（含短信 AK，权限 600）
├── admin.json      # 后台账号密码（PBKDF2）
├── state/          # SQLite 库、密钥、反馈附件
├── tls/            # 自签证书
├── update/         # 客户端 APK（自动升级用）
└── logs/
```

备份直接打包 `data/` 即可：

```bash
tar czf muyu-backup-$(date +%F).tgz data/
```

## 客户端连接

App 里填服务器地址为 `https://<你的域名或IP>:28443`。

自签证书的情况下，客户端要么信任这张证书，要么在构包时把证书指纹钉进去
（`-Pmuyu.certPin=<SPKI sha256>`）。正式对外用强烈建议换成可信证书
（Let's Encrypt 等），把 `data/tls/server.crt` / `server.key` 替换掉再重启。

## 常用命令

```bash
docker compose logs -f --tail=100     # 看日志
docker compose restart                # 改完配置重启
docker compose exec muyu python3 /app/server/admin.py --config /data/config.json list
docker compose down                   # 停掉（数据保留）
```
