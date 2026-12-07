package com.muyu.admin.ui

import android.app.Activity
import android.os.Bundle
import android.view.Gravity
import android.view.ViewGroup
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import com.muyu.admin.AdminApp
import com.muyu.admin.net.ApiException
import org.json.JSONObject

/** 单个账号：功德/金币、设备、会话、以及 Web 后台那一整排操作。 */
class UserDetailActivity : Activity() {

    private val app get() = application as AdminApp
    private lateinit var name: String
    private lateinit var tvTitle: TextView
    private lateinit var content: LinearLayout
    private var last: JSONObject? = null

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        name = intent.getStringExtra("name") ?: ""
        setContentView(build())
        load()
    }

    private fun build(): LinearLayout {
        val root = LinearLayout(this)
        root.orientation = LinearLayout.VERTICAL
        root.setBackgroundColor(Ui.BG)

        val bar = LinearLayout(this)
        bar.orientation = LinearLayout.HORIZONTAL
        bar.gravity = Gravity.CENTER_VERTICAL
        val h = Ui.dp(this, 14f)
        bar.setPadding(h, Ui.dp(this, 12f), h, Ui.dp(this, 8f))
        val back = Ui.tv(this, "← 返回", 13f, Ui.GOLD)
        back.setPadding(0, Ui.dp(this, 6f), Ui.dp(this, 12f), Ui.dp(this, 6f))
        back.setOnClickListener { finish() }
        bar.addView(back)
        tvTitle = Ui.tv(this, name, 17f, Ui.TEXT, bold = true)
        bar.addView(tvTitle, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        val refresh = Ui.tv(this, "刷新", 12f, Ui.MUTED)
        refresh.setPadding(Ui.dp(this, 10f), Ui.dp(this, 6f), 0, Ui.dp(this, 6f))
        refresh.setOnClickListener { load() }
        bar.addView(refresh)
        root.addView(bar)

        val scroll = android.widget.ScrollView(this)
        content = Ui.page(this)
        scroll.addView(content)
        root.addView(scroll, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f))
        return root
    }

    private fun <T> run(task: () -> T, done: (Result<T>) -> Unit) {
        Thread {
            val r = runCatching(task)
            runOnUiThread {
                if (isFinishing || isDestroyed) return@runOnUiThread
                val e = r.exceptionOrNull()
                if (e is ApiException && e.status == 401) {
                    toast("登录已过期，请重新登录")
                    finish()
                    return@runOnUiThread
                }
                done(r)
            }
        }.start()
    }

    private fun toast(m: String) = Ui.toast(this, m)

    private fun fail(e: Throwable): String =
        (e as? ApiException)?.message ?: (e.message ?: "操作失败")

    private fun load() {
        content.removeAllViews()
        content.addView(Ui.tv(this, "读取中…", 12f, Ui.MUTED))
        run({ app.api.get("/mapi/user/detail", app.api.query("name" to name)) }) { r ->
            content.removeAllViews()
            r.onSuccess { d ->
                last = d
                render(d)
                renderActions(d)
            }.onFailure { e ->
                content.addView(Ui.tv(this, "加载失败：${fail(e)}", 13f, Ui.RED))
            }
        }
    }

    private fun render(d: JSONObject) {
        val u = d.optJSONObject("user") ?: JSONObject()
        tvTitle.text = u.optString("username", name)

        val card = Ui.card(this)
        val top = Ui.row(this)
        top.gravity = Gravity.CENTER_VERTICAL
        top.addView(Ui.tv(this, u.optString("username"), 18f, Ui.GOLD, bold = true),
            LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        if (u.optString("status") == "disabled") top.addView(Ui.badge(this, "已停用", Ui.RED))
        else if (u.optBoolean("online")) top.addView(Ui.badge(this, "在线", Ui.GREEN))
        card.addView(top)
        card.addView(Ui.vgap(this, 8f))
        card.addView(Ui.kv(this, "编号", u.optString("userNo").ifBlank { "—" }, Ui.GOLD))
        card.addView(Ui.vgap(this, 6f))
        card.addView(Ui.kv(this, "功德", Ui.fmtNum(u.optLong("count")), Ui.GOLD))
        card.addView(Ui.vgap(this, 6f))
        card.addView(Ui.kv(this, "金币", u.optInt("coins").toString(), Ui.GOLD_DIM))
        card.addView(Ui.vgap(this, 6f))
        card.addView(Ui.kv(this, "备注", u.optString("note").ifBlank { "—" }))
        card.addView(Ui.vgap(this, 6f))
        card.addView(Ui.kv(this, "手机号", u.optString("phone").ifBlank { "—" }))
        card.addView(Ui.vgap(this, 6f))
        card.addView(Ui.kv(this, "创建", Ui.fmtFull(u.optLong("createdAt"))))
        card.addView(Ui.vgap(this, 6f))
        card.addView(Ui.kv(this, "最后活跃", Ui.fmtTime(u.optLong("lastSeen"))))
        content.addView(card)

        // ---- 设备 ----
        val devices = d.optJSONArray("devices")
        content.addView(Ui.section(this, "设备（7 天内）"))
        val dc = Ui.card(this)
        if (devices == null || devices.length() == 0) {
            dc.addView(Ui.tv(this, "没有近期设备", 12f, Ui.MUTED))
        } else {
            for (i in 0 until devices.length()) {
                val dev = devices.optJSONObject(i) ?: continue
                if (i > 0) dc.addView(Ui.divider(this))
                val row = Ui.row(this)
                row.gravity = Gravity.CENTER_VERTICAL
                row.addView(Ui.tv(this, "v" + dev.optString("version") + "（" +
                        dev.optInt("versionCode") + "）", 13f, Ui.TEXT),
                    LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
                if (dev.optBoolean("online")) row.addView(Ui.badge(this, "在线", Ui.GREEN))
                dc.addView(row)
                dc.addView(Ui.tv(this, "${dev.optString("ip")} · 最后 ${Ui.fmtTime(dev.optLong("lastSeen"))}",
                    11f, Ui.MUTED))
                dc.addView(Ui.tv(this, "设备号 " + dev.optString("deviceId").take(16) + "…",
                    10f, Ui.MUTED))
            }
        }
        content.addView(dc)

        // ---- 会话 ----
        val sessions = d.optJSONArray("sessions")
        content.addView(Ui.section(this, "会话"))
        val sc = Ui.card(this)
        if (sessions == null || sessions.length() == 0) {
            sc.addView(Ui.tv(this, "没有会话记录", 12f, Ui.MUTED))
        } else {
            for (i in 0 until sessions.length()) {
                val s = sessions.optJSONObject(i) ?: continue
                if (i > 0) sc.addView(Ui.divider(this))
                val row = Ui.row(this)
                row.gravity = Gravity.CENTER_VERTICAL
                row.addView(Ui.tv(this, if (s.optBoolean("revoked")) "已吊销" else "有效", 12f,
                    if (s.optBoolean("revoked")) Ui.MUTED else Ui.GREEN),
                    LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
                row.addView(Ui.tv(this, Ui.fmtTime(s.optLong("createdAt")), 11f, Ui.MUTED))
                sc.addView(row)
            }
        }
        content.addView(sc)
    }

    private fun renderActions(d: JSONObject) {
        val u = d.optJSONObject("user") ?: JSONObject()
        val internal = u.optBoolean("internal")
        val disabled = u.optString("status") == "disabled"

        content.addView(Ui.section(this, "操作"))

        val c = Ui.card(this)
        c.addView(Ui.actionBar(this,
            btn("功德 ±") { askDelta("调整功德", "功德", "/mapi/user/adjust", true) },
            btn("金币 ±") { askDelta("单独调整金币", "金币", "/mapi/user/coins", false) },
            btn("发验证码") { issueOtp() },
            btn(if (disabled) "启用账号" else "停用账号") { setStatus(!disabled) }
        ))
        c.addView(Ui.vgap(this, 8f))
        c.addView(Ui.actionBar(this,
            btn(if (internal) "取消内部标记" else "标记为内部") { setInternal(!internal) },
            btn("补绑手机号/密码") { bindPhonePwd(u) },
            btn("归零计数") { resetCount() },
            btn("清理离线设备") { purgeDevices() },
            btn("删除账号", danger = true) { deleteUser() }
        ))
        content.addView(c)

        val note = Ui.tv(this,
            "功德 ± 会按「100 功德 = 1 金币」同向等额带动金币；\n" +
                    "金币 ± 只动金币，不占功德额度。", 11f, Ui.MUTED)
        note.setPadding(0, Ui.dp(this, 8f), 0, 0)
        content.addView(note)
    }

    private fun btn(text: String, danger: Boolean = false, onClick: () -> Unit): TextView {
        val b = Ui.button(this, text)
        if (danger) {
            b.setTextColor(Ui.RED)
            b.background = Ui.round(this, Ui.CARD2, 10f, 1, 0xFF5A2A24.toInt())
        }
        b.setOnClickListener { onClick() }
        return b
    }

    private fun post(path: String, body: JSONObject, okMsg: String) {
        run({ app.api.post(path, body) }) { r ->
            r.onSuccess { okMsg.let { toast(it) }; load() }
                .onFailure { e -> toast(fail(e)) }
        }
    }

    private fun askDelta(title: String, unit: String, path: String, merit: Boolean) {
        val ed = Ui.input(this, "数量（正数加、负数减）")
        ed.inputType = android.text.InputType.TYPE_CLASS_NUMBER or
                android.text.InputType.TYPE_NUMBER_FLAG_SIGNED
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            val p = Ui.dp(this@UserDetailActivity, 18f)
            setPadding(p, Ui.dp(this@UserDetailActivity, 8f), p, 0)
            addView(ed)
            addView(Ui.vgap(this@UserDetailActivity, 10f))
            val presets = Ui.row(this@UserDetailActivity)
            for (v in listOf(100, 500, 1000, -100, -500)) {
                val c = Ui.chip(this@UserDetailActivity, if (v > 0) "+$v" else "$v")
                c.setOnClickListener { ed.setText(v.toString()) }
                presets.addView(c)
                presets.addView(Ui.hgap(this@UserDetailActivity, 6f))
            }
            addView(presets)
            addView(Ui.tv(this@UserDetailActivity,
                if (merit) "会同时按 100:1 带动金币" else "只动金币，功德不变", 11f, Ui.MUTED)
                .apply {
                    setPadding(0, Ui.dp(this@UserDetailActivity, 8f), 0, 0)
                })
        }
        android.app.AlertDialog.Builder(this, android.R.style.Theme_Material_Dialog_Alert)
            .setTitle(title)
            .setView(box)
            .setNegativeButton("取消", null)
            .setPositiveButton("确定") { _, _ ->
                val v = ed.text.toString().trim().toIntOrNull()
                if (v == null || v == 0) {
                    toast("请输入非零整数")
                    return@setPositiveButton
                }
                post(path, JSONObject().put("username", name).put("delta", v),
                    "$unit ${if (v > 0) "+" else ""}$v")
            }
            .show()
    }

    private fun issueOtp() {
        run({ app.api.post("/mapi/user/otp", JSONObject().put("username", name)) }) { r ->
            r.onSuccess { d ->
                val tv = Ui.tv(this,
                    "验证码：${d.optString("otp")}\n有效期至：${Ui.fmtFull(d.optLong("expiresAt"))}",
                    20f, Ui.GOLD, bold = true, mono = true)
                tv.setTextIsSelectable(true)
                val box = LinearLayout(this).apply {
                    setPadding(Ui.dp(this@UserDetailActivity, 22f),
                        Ui.dp(this@UserDetailActivity, 10f),
                        Ui.dp(this@UserDetailActivity, 22f), 0)
                    addView(tv)
                }
                android.app.AlertDialog.Builder(this, android.R.style.Theme_Material_Dialog_Alert)
                    .setTitle("一次性验证码")
                    .setView(box)
                    .setPositiveButton("知道了", null)
                    .show()
            }.onFailure { e -> toast(fail(e)) }
        }
    }

    private fun setStatus(enable: Boolean) {
        val status = if (enable) "active" else "disabled"
        if (!enable) {
            confirm("停用账号", "停用后该账号会被踢下线、无法再登录。确定停用 $name？") {
                post("/mapi/user/status",
                    JSONObject().put("username", name).put("status", status), "已停用")
            }
        } else {
            post("/mapi/user/status",
                JSONObject().put("username", name).put("status", status), "已启用")
        }
    }

    private fun setInternal(v: Boolean) {
        post("/mapi/user/internal", JSONObject().put("username", name).put("internal", v),
            if (v) "已标记为内部账号" else "已取消内部标记")
    }

    private fun resetCount() {
        confirm("归零计数", "把 $name 的功德清零（金币不受影响）？") {
            post("/mapi/user/reset", JSONObject().put("username", name), "已归零")
        }
    }

    private fun purgeDevices() {
        run({
            app.api.post("/mapi/user/devices/purge",
                JSONObject().put("username", name).put("days", 1))
        }) { r ->
            r.onSuccess { d ->
                toast("已清理 ${d.optInt("removed")} 条离线设备记录")
                load()
            }.onFailure { e -> toast(fail(e)) }
        }
    }

    /**
     * 给老账号补绑手机号 / 初始密码（与电脑后台「绑定手机号」同一条接口）。
     * 手机号必须全局唯一；密码规则由服务端校验（8-32 位、字母+数字、不能含手机号）。
     */
    private fun bindPhonePwd(u: JSONObject) {
        val name = u.optString("name", u.optString("username", ""))
        if (name.isEmpty()) { toast("缺少账号名"); return }
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(Ui.dp(this@UserDetailActivity, 16f), Ui.dp(this@UserDetailActivity, 8f),
                Ui.dp(this@UserDetailActivity, 16f), Ui.dp(this@UserDetailActivity, 4f))
        }
        val phoneIn = Ui.input(this, "手机号（11 位，留空则不改）")
        phoneIn.setText(u.optString("phone", ""))
        val pwdIn = Ui.input(this, "新密码（字母+数字，8-32 位，留空则不改）", password = true)
        box.addView(Ui.label(this, "账号 $name"))
        box.addView(Ui.vgap(this, 8f))
        box.addView(phoneIn)
        box.addView(Ui.vgap(this, 8f))
        box.addView(pwdIn)
        box.addView(Ui.vgap(this, 6f))
        box.addView(Ui.label(this, "手机号必须未被其他账号占用；两项至少填一项。"))

        android.app.AlertDialog.Builder(this)
            .setTitle("补绑手机号 / 密码")
            .setView(android.widget.ScrollView(this).apply { addView(box) })
            .setNegativeButton("取消", null)
            .setPositiveButton("保存") { _, _ ->
                val body = JSONObject().put("username", name)
                val ph = phoneIn.text.toString().trim()
                val pw = pwdIn.text.toString()
                if (ph.isNotEmpty()) body.put("phone", ph)
                if (pw.isNotEmpty()) body.put("password", pw)
                if (ph.isEmpty() && pw.isEmpty()) { toast("手机号和密码至少填一项"); return@setPositiveButton }
                post("/mapi/user/bind", body, "已保存")
            }
            .show()
    }

    private fun deleteUser() {
        val ed = Ui.input(this, "把账号名再输一遍")
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            val p = Ui.dp(this@UserDetailActivity, 18f)
            setPadding(p, Ui.dp(this@UserDetailActivity, 8f), p, 0)
            addView(Ui.tv(this@UserDetailActivity,
                "删除会连同会话、验证码、设备、房间一起清掉，不可恢复。", 12f, Ui.MUTED))
            addView(Ui.vgap(this@UserDetailActivity, 8f))
            addView(ed)
        }
        android.app.AlertDialog.Builder(this, android.R.style.Theme_Material_Dialog_Alert)
            .setTitle("删除账号")
            .setView(box)
            .setNegativeButton("取消", null)
            .setPositiveButton("删除") { _, _ ->
                val c = ed.text.toString().trim()
                if (c != name) {
                    toast("账号名不一致，已取消")
                    return@setPositiveButton
                }
                run({
                    app.api.post("/mapi/user/delete",
                        JSONObject().put("username", name).put("confirm", c))
                }) { r ->
                    r.onSuccess {
                        toast("已删除 $name")
                        finish()
                    }.onFailure { e -> toast(fail(e)) }
                }
            }
            .show()
    }

    private fun confirm(title: String, message: String, onOk: () -> Unit) {
        android.app.AlertDialog.Builder(this, android.R.style.Theme_Material_Dialog_Alert)
            .setTitle(title)
            .setMessage(message)
            .setNegativeButton("取消", null)
            .setPositiveButton("确定") { _, _ -> onOk() }
            .show()
    }
}
