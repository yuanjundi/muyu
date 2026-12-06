# MCP 管理通道接入指南

服务端内置一个 MCP（Model Context Protocol）端点，让 AI 助手可以直接管理木鱼服务：
建号、发激活码、看房间、发布版本、推更新。

任何支持 **HTTP MCP（Streamable HTTP）** 的客户端，填一个 URL + 一个 Bearer token 就能连上，
不用装插件、不用登网页、也碰不到用户私钥。

## 端点

| 场景 | 地址 | 说明 |
| --- | --- | --- |
| 本机 / 局域网（推荐） | `http://<服务器IP>:28445/mcp` | 明文 HTTP，只在局域网可达，无证书问题 |
| 公网 | `https://<你的域名>:28443/mcp` | 复用业务口的 TLS；自签证书时客户端要允许 |

两者是同一个端点、同一套工具、同一个 token，任选一个。

## 取 Bearer token

服务首次启动时生成并打印在日志里：

```bash
docker compose logs muyu | grep MCP
# 或者随时查看
docker compose exec muyu python3 /app/server/admin.py --config /data/config.json mcp-token
```

要换一个：加 `--rotate`，旧 token 立即失效。

## 客户端配置

```json
{
  "mcpServers": {
    "muyu": {
      "type": "http",
      "url": "http://<服务器IP>:28445/mcp",
      "headers": {
        "Authorization": "Bearer <上面拿到的 token>"
      }
    }
  }
}
```

公网访问把 `url` 换成你的 HTTPS 地址。自签证书需要在客户端侧信任证书，
或者换成可信证书（Let's Encrypt）。

## 可用工具

具体清单以 `tools/list` 返回为准，常见的有：

| 工具 | 用途 |
| --- | --- |
| `list_users` / `get_user` | 查看账号、计数、设备、最近活跃 |
| `create_user` | 建号并返回激活码（只显示一次） |
| `issue_otp` | 给已有账号发一次性登录验证码 |
| `set_user_status` / `delete_user` | 停用 / 删除账号 |
| `reset_count` / `adjust_count` | 归零 / 增减功德 |
| `list_rooms` | 查看 PK / 合奏房间 |
| `publish_apk` | 发布客户端版本 |
| `push_update` | 推送更新提醒 |
| `list_feedback` | 查看用户反馈 |

## 注意

- token 等同管理员权限，别写进公开仓库、别截图发出去
- MCP 端点不走业务口的请求签名，只靠 Bearer token；**不需要远程管理的话别把它映射到公网**
- 建号返回的激活码就是私钥，只显示一次，请立刻转交
