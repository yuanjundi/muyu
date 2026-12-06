package com.muyu.admin.ui

import android.view.Gravity
import android.view.ViewGroup
import android.widget.LinearLayout
import android.widget.TextView
import com.muyu.admin.BuildConfig
import com.muyu.admin.net.ApiException
import org.json.JSONArray
import org.json.JSONObject

/** 更多：会话令牌、审计日志、改账号密码、退出。 */
class MorePage(act: MainActivity) : BasePage(act) {

    private val eventNames = mapOf(
        "admin_login" to "后台登录",
        "admin_login_fail" to "登录失败",
        "admin_logout" to "退出登录",
        "admin_token_revoke" to "吊销令牌",
        "admin_tokens_revoke_all" to "吊销全部令牌",
        "admin_credentials" to "改账号密码",
        "create_user" to "创建账号",
        "user_delete" to "删除账号",
        "user_adjust" to "调整功德",
        "user_coins" to "调整金币",
        "user_internal" to "内部标记",
        "set_status" to "停用/启用",
        "issue_otp" to "发验证码",
        "reset_count_web" to "归零计数",
        "user_devices_purge" to "清理设备",
        "publish_update" to "发布版本",
        "publish_admin_update" to "发布管理端",
        "publish_rejected" to "发布被拒",
        "push_update" to "推送更新",
        "push_clear" to "撤回推送",
        "pk_room_close" to "解散 PK 房",
        "jam_room_close" to "解散合奏房",
        "apk_scanned" to "APK 安全检测",
        "special_mfa_view" to "查看 MFA 码",
        "special_mfa_fail" to "MFA 码错误"
    )

    override fun refresh() {
        clear()
        val p = act.prefs()

        // ---- 特殊测试号 · MFA（联调直接看码，不用去翻服务器）----
        body.addView(Ui.section(act, "特殊测试号 · MFA"))
        val spc = Ui.card(act)
        val tvSpecial = TextView(act).apply {
            setTextColor(Ui.TEXT)
            textSize = 13f
            text = "加载中…"
        }
        spc.addView(tvSpecial)
        spc.addView(Ui.vgap(act, 8f))
        spc.addView(Ui.button(act, "复制 MFA 码").also { b ->
            b.setOnClickListener {
                val code = (tvSpecial.tag as? String).orEmpty()
                if (code.isEmpty()) {
                    act.toast("还没有可用的 MFA 码")
                } else {
                    val cm = act.getSystemService(android.content.Context.CLIPBOARD_SERVICE)
                            as android.content.ClipboardManager
                    cm.setPrimaryClip(android.content.ClipData.newPlainText("mfa", code))
                    act.toast("已复制 MFA 码")
                }
            }
        })
        body.addView(spc)
        act.run({ act.api().get("/mapi/special") }) { r ->
            r.onSuccess { d ->
                val arr = d.optJSONArray("items") ?: JSONArray()
                if (arr.length() == 0) {
                    tvSpecial.text = "未配置特殊测试号"
                    tvSpecial.tag = ""
                } else {
                    val sb = StringBuilder()
                    for (i in 0 until arr.length()) {
                        val it = arr.optJSONObject(i) ?: continue
                        sb.append("手机号  ").append(it.optString("phone")).append('\n')
                        sb.append("MFA 码  ").append(it.optString("mfa")).append('\n')
                        val u = it.optString("username")
                        sb.append("绑定账号  ").append(if (u.isEmpty()) "未绑定" else u)
                        if (i < arr.length() - 1) sb.append("\n\n")
                    }
                    tvSpecial.text = sb.toString()
                    tvSpecial.tag = arr.optJSONObject(0)?.optString("mfa").orEmpty()
                }
            }.onFailure { e ->
                tvSpecial.text = "加载失败：" + (if (e is ApiException) e.message else "网络错误")
                tvSpecial.tag = ""
            }
        }

        // ---- 当前登录 ----
        body.addView(Ui.title(act, "当前登录"))
        val c = Ui.card(act)
        c.addView(Ui.kv(act, "账号", p.username, Ui.GOLD))
        c.addView(Ui.vgap(act, 6f))
        c.addView(Ui.kv(act, "服务器", p.server))
        c.addView(Ui.vgap(act, 6f))
        c.addView(Ui.kv(act, "令牌到期", Ui.fmtFull(p.tokenExpires),
            if (p.tokenAlive) Ui.TEXT else Ui.RED))
        c.addView(Ui.vgap(act, 6f))
        c.addView(Ui.kv(act, "自动登录", if (p.autoLogin) "已开启（保存密码）" else "关闭",
            if (p.autoLogin) Ui.GREEN else Ui.MUTED))
        c.addView(Ui.vgap(act, 6f))
        c.addView(Ui.kv(act, "设备", p.deviceName))
        c.addView(Ui.vgap(act, 12f))
        c.addView(Ui.actionBar(act,
            Ui.button(act, "改账号密码").also { b -> b.setOnClickListener { changePassword() } },
            Ui.button(act, "退出登录").also { b ->
                b.setTextColor(Ui.RED)
                b.setOnClickListener { logout() }
            }
        ))
        body.addView(c)

        // ---- App 版本 / 更新 ----
        body.addView(Ui.section(act, "App 版本"))
        val uc = Ui.card(act)
        uc.addView(Ui.kv(act, "当前版本",
            "v" + BuildConfig.VERSION_NAME + " · " + BuildConfig.VERSION_CODE, Ui.GOLD))
        uc.addView(Ui.vgap(act, 10f))
        uc.addView(Ui.button(act, "检查更新").also { b ->
            b.setOnClickListener { com.muyu.admin.net.Updater.manualCheck(act) }
        })
        uc.addView(Ui.vgap(act, 8f))
        uc.addView(android.widget.CheckBox(act).apply {
            text = "液态玻璃按钮"
            isChecked = act.prefs().glassUi
            setTextColor(Ui.TEXT)
            buttonTintList = android.content.res.ColorStateList.valueOf(Ui.GOLD)
            setOnCheckedChangeListener { _, on ->
                if (on == act.prefs().glassUi) return@setOnCheckedChangeListener
                act.prefs().glassUi = on
                Ui.glass = on
                act.recreate()            // 重新加载界面，按钮样式立即切换
            }
        })
        body.addView(uc)

        // ---- 令牌 ----
        body.addView(Ui.section(act, "登录设备（令牌 30 天）"))
        val tc = Ui.card(act)
        val tokBox = Ui.row(act, vertical = true)
        tc.addView(tokBox)
        tc.addView(Ui.tv(act, "读取中…", 12f, Ui.MUTED))
        body.addView(tc)
        act.run({ act.api().get("/mapi/tokens") }) { r ->
            tokBox.removeAllViews()
            (tc.getChildAt(tc.childCount - 1) as? TextView)?.visibility = android.view.View.GONE
            r.onSuccess { d ->
                val list = d.optJSONArray("tokens") ?: JSONArray()
                if (list.length() == 0) {
                    tokBox.addView(Ui.tv(act, "没有令牌记录", 12f, Ui.MUTED))
                    return@onSuccess
                }
                for (i in 0 until list.length()) {
                    val t = list.optJSONObject(i) ?: continue
                    if (i > 0) tokBox.addView(Ui.divider(act))
                    tokBox.addView(tokenRow(t))
                }
            }.onFailure { e ->
                tokBox.addView(Ui.tv(act, "读取失败：${(e as? ApiException)?.message ?: e.message}",
                    12f, Ui.RED))
            }
        }

        // ---- 审计 ----
        body.addView(Ui.section(act, "操作审计（最近 60 条）"))
        val ac = Ui.card(act)
        val aBox = Ui.row(act, vertical = true)
        ac.addView(aBox)
        ac.addView(Ui.tv(act, "读取中…", 12f, Ui.MUTED))
        body.addView(ac)
        act.run({ act.api().get("/mapi/audit", act.api().query("limit" to 60)) }) { r ->
            aBox.removeAllViews()
            (ac.getChildAt(ac.childCount - 1) as? TextView)?.visibility = android.view.View.GONE
            r.onSuccess { d ->
                val list = d.optJSONArray("audit") ?: JSONArray()
                for (i in 0 until list.length()) {
                    val a = list.optJSONObject(i) ?: continue
                    if (i > 0) aBox.addView(Ui.divider(act))
                    aBox.addView(auditRow(a))
                }
            }.onFailure { e ->
                aBox.addView(Ui.tv(act, "读取失败：${(e as? ApiException)?.message ?: e.message}",
                    12f, Ui.RED))
            }
        }

        body.addView(Ui.tv(act,
            "手机端所有请求都带 HMAC 签名（方法/路径/时间戳/随机数/body 摘要），" +
                    "同一随机数只能用一次；连续 5 次密码错会锁 15 分钟。", 11f, Ui.MUTED)
            .apply { setPadding(0, Ui.dp(act, 16f), 0, 0) })
    }

    private fun tokenRow(t: JSONObject): LinearLayout {
        val row = Ui.row(act)
        row.gravity = Gravity.CENTER_VERTICAL
        val col = Ui.row(act, vertical = true)
        val title = Ui.row(act)
        title.gravity = Gravity.CENTER_VERTICAL
        title.addView(Ui.tv(act, t.optString("device").ifBlank { "未知设备" }, 13f, Ui.TEXT),
            LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        if (t.optBoolean("current")) title.addView(Ui.badge(act, "本机", Ui.GREEN))
        if (t.optBoolean("revoked")) title.addView(Ui.badge(act, "已吊销", Ui.MUTED))
        else if (t.optBoolean("expired")) title.addView(Ui.badge(act, "已过期", Ui.RED))
        col.addView(title)
        col.addView(Ui.tv(act,
            "${t.optString("ip")} · 登录 ${Ui.fmtTime(t.optLong("createdAt"))} · " +
                    "到期 ${Ui.fmtFull(t.optLong("expiresAt"))}", 11f, Ui.MUTED))
        row.addView(col, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        if (!t.optBoolean("revoked") && !t.optBoolean("expired")) {
            val b = Ui.button(act, "注销")
            b.setTextColor(Ui.RED)
            b.setOnClickListener {
                act.run({
                    act.api().post("/mapi/tokens/revoke",
                        JSONObject().put("id", t.optString("id")))
                }) { r ->
                    r.onSuccess { post("已注销"); refresh() }
                        .onFailure { e -> post((e as? ApiException)?.message ?: "操作失败") }
                }
            }
            row.addView(b)
        }
        return row
    }

    private fun auditRow(a: JSONObject): LinearLayout {
        val row = Ui.row(act).apply { gravity = Gravity.CENTER_VERTICAL }
        val left = Ui.row(act, vertical = true)
        val top = Ui.row(act)
        top.addView(Ui.tv(act, eventNames[a.optString("event")] ?: a.optString("event"),
            12f, if (a.optString("event").contains("fail") || a.optString("event").contains("rejected"))
                Ui.RED else Ui.TEXT))
        val user = a.optString("username")
        if (user.isNotBlank()) {
            top.addView(Ui.hgap(act, 6f))
            top.addView(Ui.tv(act, user, 11f, Ui.GOLD_DIM))
        }
        left.addView(top)
        val detail = a.optString("detail")
        if (detail.isNotBlank()) {
            left.addView(Ui.tv(act, detail, 10f, Ui.MUTED))
        }
        row.addView(left, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        row.addView(Ui.tv(act, Ui.fmtTime(a.optLong("ts")), 10f, Ui.MUTED))
        return row
    }

    private fun changePassword() {
        val old = Ui.input(act, "原密码", password = true)
        val user = Ui.input(act, "账号（不改留空）")
        val new1 = Ui.input(act, "新密码（至少 8 位）", password = true)
        val new2 = Ui.input(act, "再输一次新密码", password = true)
        val box = LinearLayout(act).apply {
            orientation = LinearLayout.VERTICAL
            val p = Ui.dp(act, 18f)
            setPadding(p, Ui.dp(act, 8f), p, 0)
            listOf(old, user, new1, new2).forEachIndexed { i, v ->
                if (i > 0) addView(Ui.vgap(act, 10f))
                addView(v)
            }
            addView(Ui.tv(act, "改完所有设备都要重新登录（令牌立即失效）。", 11f, Ui.MUTED)
                .apply { setPadding(0, Ui.dp(act, 10f), 0, 0) })
        }
        android.app.AlertDialog.Builder(act, android.R.style.Theme_Material_Dialog_Alert)
            .setTitle("修改账号密码")
            .setView(box)
            .setNegativeButton("取消", null)
            .setPositiveButton("保存") { _, _ ->
                if (new1.text.toString() != new2.text.toString()) {
                    post("两次新密码不一致"); return@setPositiveButton
                }
                if (new1.text.length < 8) {
                    post("新密码至少 8 位"); return@setPositiveButton
                }
                act.run({
                    act.api().post("/mapi/password", JSONObject()
                        .put("old", old.text.toString())
                        .put("new", new1.text.toString())
                        .put("username", user.text.toString().trim()))
                }) { r ->
                    r.onSuccess {
                        post("已更新，请重新登录")
                        act.prefs().clearSession()
                        act.goLogin()
                    }.onFailure { e ->
                        post((e as? ApiException)?.message ?: "修改失败")
                    }
                }
            }
            .show()
    }

    private fun logout() {
        act.confirm("退出登录", "退出后需要重新输入账号密码（自动登录的密码会被清掉）。") {
            act.run({ act.api().post("/mapi/logout", JSONObject()) }) {
                act.prefs().clearSession()
                act.prefs().password = ""
                act.prefs().autoLogin = false
                act.goLogin()
            }
        }
    }
}
