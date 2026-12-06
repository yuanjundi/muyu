# Docker 部署

不用飞牛 FPK，也不用 systemd —— 一个容器跑完服务端。

## 起服务

```bash
cd docker
docker compose up -d --build
docker compose logs -f
```

首次启动会自动做三件事（都落进 `./data`，重启不会覆盖）：

1. 生成 `data/config.json`
2. 用 openssl 生成自签证书（CN = `MUYU_DOMAIN`）
3. 随机生成后台密码并打印在日志里

看到类似这行就记下密码：

```
[muyu-init] 首次启动，已随机生成后台密码（请立刻保存）：
[muyu-init]   后台账号：admin
[muyu-init]   后台密码：xxxxxxxxxxxxxxxx
```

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
