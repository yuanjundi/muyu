#!/usr/bin/env python3
"""一次性补丁：给 admin_ui.html 加网关路径兼容 + 再推一次 + 推送回执。"""
import io
import os

p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "admin_ui.html")
s = io.open(p, encoding="utf-8").read()
orig = s

# 1) API 基址（兼容 /admin、飞牛网关 /app/<name>/、明文反代根）
s = s.replace(
    "let toastTimer = null;",
    """// 页面可能出现在三个位置：
//   https://host:28443/admin          -> API = /admin/api
//   https://host:5667/app/muyu-admin/ -> API = /app/muyu-admin/api（飞牛网关再剥前缀）
//   明文反代根 /                       -> API = /api
const PAGE_BASE = location.pathname.replace(/\\/+$/, "");
const API = PAGE_BASE + "/api";

let toastTimer = null;""",
    1,
)

s = s.replace(
    """async function api(path, opts){
  opts = opts || {};""",
    """async function api(path, opts){
  opts = opts || {};
  if (path.indexOf("/admin/api/") === 0) path = API + path.slice("/admin/api".length);""",
    1,
)

# 2) 发布上传
s = s.replace(
    '  xhr.open("POST", "/admin/api/publish?code=" + code + "&name=" + encodeURIComponent(name) +\n'
    '                   "&notes=" + encodeURIComponent(notes), true);',
    '  xhr.open("POST", API + "/publish?code=" + code + "&name=" + encodeURIComponent(name) +\n'
    '                   "&notes=" + encodeURIComponent(notes), true);',
    1,
)

# 3) 下载链接用公网地址
s = s.replace(
    """async function loadRelease(){
  const d = await api("/admin/api/summary");
  const r = d.release;""",
    """async function loadRelease(){
  const d = await api("/admin/api/summary");
  const r = d.release;
  const pub = d.publicUrl || location.origin;""",
    1,
)
s = s.replace(
    "'<a href=\"/api/v1/app/download\" style=\"font-size:12px\">下载当前安装包 ↓</a></div>' +",
    "'<a href=\"' + esc(pub) + '/api/v1/app/download\" style=\"font-size:12px\">下载当前安装包 ↓</a></div>' +",
    1,
)

# 4) 推送按钮区
s = s.replace(
    """        <div class="row" style="margin-top:16px">
          <button class="btn" id="btnPush">推送更新</button>
          <button class="btn ghost" id="btnPushClear">撤回推送</button>
        </div>""",
    """        <div class="row" style="margin-top:16px">
          <button class="btn" id="btnPush">推送更新</button>
          <button class="btn ghost" id="btnPushAgain">再推一次</button>
          <button class="btn ghost" id="btnPushClear">撤回推送</button>
        </div>
        <div id="pushHistory" style="margin-top:16px"></div>""",
    1,
)

# 5) 推送状态：轮次 / 回执 / 待升级 / 已升级 + 历史列表
old_state = """  $("#pushState").innerHTML = d.push
    ? '进行中：推送到 <b class="gold">v' + esc(d.push.versionName || d.push.versionCode) + '</b>' +
      (d.push.force ? ' · <span style="color:var(--red)">强制</span>' : '') +
      '<br>始于 ' + esc(fmtTime(d.push.at)) + (d.push.message ? '<br>文案：' + esc(d.push.message) : '')
    : '当前没有进行中的推送';"""
new_state = """  $("#pushState").innerHTML = d.push
    ? '进行中：推送到 <b class="gold">v' + esc(d.push.versionName || d.push.versionCode) + '</b>' +
      (d.push.force ? ' · <span style="color:var(--red)">强制</span>' : '') +
      (d.push.round ? ' · 第 ' + d.push.round + ' 轮' : '') +
      '<br>始于 ' + esc(fmtTime(d.push.at)) +
      '<br>已收到通知 <b>' + (d.push.acked || 0) + '</b> 台 · 待升级 <b>' + (d.push.pending || 0) +
      '</b> 台 · 已升级 <b>' + (d.push.upgraded || 0) + '</b> 台（共上报 ' + (d.push.total || 0) + ' 台）' +
      (d.push.message ? '<br>文案：' + esc(d.push.message) : '')
    : '当前没有进行中的推送';

  const hist = d.pushHistory || [];
  $("#pushHistory").innerHTML = hist.length
    ? '<div class="muted" style="font-size:12px;margin-bottom:6px">推送记录（最近 15 次）</div>' +
      hist.slice().reverse().map(x =>
        '<div class="row between" style="border-top:1px solid #201a14;padding:7px 0;font-size:12px">' +
        '<span>' + esc(fmtTime(x.at)) + ' · v' + esc(x.versionName || x.versionCode) +
        (x.round ? ' · 第' + x.round + '轮' : '') +
        (x.force ? ' · <span style="color:var(--red)">强制</span>' : '') + '</span>' +
        '<span class="muted" style="max-width:55%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">' +
        esc(x.message || '—') + '</span></div>').join("")
    : '';"""
assert old_state in s
s = s.replace(old_state, new_state, 1)

# 6) 「再推一次」按钮
s = s.replace(
    '$("#btnPushClear").addEventListener("click", async () => {',
    """$("#btnPushAgain").addEventListener("click", async () => {
  try {
    const d = await api("/admin/api/push", { method: "POST", json: { reuse: true } });
    toast("已重新推送 v" + (d.push.versionName || d.push.versionCode) + "（第 " + d.push.round + " 轮）");
    loadRelease().catch(()=>{});
  } catch(e) { toast(e.message, true); }
});

$("#btnPushClear").addEventListener("click", async () => {""",
    1,
)

# 7) 设备详情加推送回执列
s = s.replace(
    """    '<tr><td class="mono">' + esc(x.deviceId.slice(0, 12)) + '…</td><td>' + esc(x.version || "—") + '</td>' +
    '<td>' + (x.online ? '<span class="gold">在线</span>' : fmtAgo(x.lastSeen)) + '</td>' +
    '<td class="muted mono hide-sm">' + esc(x.ip) + '</td></tr>').join("")
    : '<tr><td colspan="4" class="muted">还没有上报过设备</td></tr>';""",
    """    '<tr><td class="mono">' + esc(x.deviceId.slice(0, 12)) + '…</td><td>' + esc(x.version || "—") + '</td>' +
    '<td>' + (x.online ? '<span class="gold">在线</span>' : fmtAgo(x.lastSeen)) + '</td>' +
    '<td class="hide-sm">' + (x.pushAck ? esc(fmtTime(x.pushAck)) : '<span class="muted">—</span>') + '</td>' +
    '<td class="muted mono hide-sm">' + esc(x.ip) + '</td></tr>').join("")
    : '<tr><td colspan="5" class="muted">还没有上报过设备</td></tr>';""",
    1,
)
s = s.replace(
    "<table><thead><tr><th>设备</th><th>版本</th><th>最近</th><th class=\"hide-sm\">IP</th></tr></thead><tbody>' + devRows",
    "<table><thead><tr><th>设备</th><th>版本</th><th>最近</th><th class=\"hide-sm\">推送回执</th><th class=\"hide-sm\">IP</th></tr></thead><tbody>' + devRows",
    1,
)

assert s != orig
io.open(p, "w", encoding="utf-8", newline="\n").write(s)
print("patched", len(s))
