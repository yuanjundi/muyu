package com.muyu.admin.ui

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import android.text.InputType
import android.view.Gravity
import android.view.ViewGroup
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import com.muyu.admin.AdminApp
import com.muyu.admin.BuildConfig
import com.muyu.admin.net.Api
import com.muyu.admin.net.ApiException
import org.json.JSONObject

/**
 * 登录页。
 *
 * 令牌 30 天：还有效就直接进主页，连登录页都不闪一下。
 * 过期了就自动把账号密码填回输入框（勾了「自动登录」才会保存），并自动提交一次；
 * 万一密码改过，输入框里已经填好，改一下就能重试。
 */
class LoginActivity : Activity() {

    private val app get() = application as AdminApp
    private lateinit var edServer: EditText
    private lateinit var edUser: EditText
    private lateinit var edPass: EditText
    private lateinit var cbAuto: CheckBox
    private lateinit var tvError: TextView
    private lateinit var btnLogin: TextView
    private var autoTried = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        Ui.glass = app.prefs.glassUi
        val p = app.prefs
        if (p.tokenAlive) {
            goMain()
            return
        }
        setContentView(buildUi())
    }

    private fun buildUi(): LinearLayout {
        val p = app.prefs
        val root = LinearLayout(this)
        root.orientation = LinearLayout.VERTICAL
        root.setBackgroundColor(Ui.BG)
        root.setPadding(Ui.dp(this, 26f), Ui.dp(this, 60f), Ui.dp(this, 26f), Ui.dp(this, 26f))

        root.addView(Ui.tv(this, "木鱼管理", 27f, Ui.GOLD, bold = true))
        root.addView(Ui.tv(this, "手机端后台 · 只走 API", 12f, Ui.MUTED)
            .apply { setPadding(0, Ui.dp(this@LoginActivity, 6f), 0, Ui.dp(this@LoginActivity, 26f)) })

        // 编译版把服务器地址固化进包了，不给输入框；通用版才让用户填
        if (!BuildConfig.LOCK_SERVER) {
            root.addView(Ui.label(this, "服务器地址"))
            edServer = Ui.input(this, "https://your-domain:28443").apply {
                setText(p.server)
                inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
            }
            root.addView(edServer, Ui.lp().also { it.bottomMargin = Ui.dp(this, 12f) })
        } else {
            root.addView(Ui.tv(this, p.server, 12f, Ui.MUTED)
                .apply { setPadding(0, 0, 0, Ui.dp(this@LoginActivity, 12f)) })
        }

        root.addView(Ui.label(this, "账号"))
        edUser = Ui.input(this, "后台账号").apply { setText(p.username) }
        root.addView(edUser, Ui.lp().also { it.bottomMargin = Ui.dp(this, 12f) })

        root.addView(Ui.label(this, "密码"))
        edPass = Ui.input(this, "后台密码", password = true).apply {
            setText(p.password)
        }
        root.addView(edPass, Ui.lp().also { it.bottomMargin = Ui.dp(this, 10f) })

        val row = Ui.row(this)
        row.gravity = Gravity.CENTER_VERTICAL
        cbAuto = CheckBox(this).apply {
            text = "自动登录"
            setTextColor(Ui.TEXT)
            textSize = 13f
            isChecked = p.autoLogin
            buttonTintList = android.content.res.ColorStateList.valueOf(Ui.GOLD)
            setPadding(0, 0, 0, 0)
        }
        row.addView(cbAuto, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        row.addView(Ui.tv(this, "登录状态保持 30 天", 11f, Ui.MUTED))
        root.addView(row)

        tvError = Ui.tv(this, "", 12f, Ui.RED).apply {
            setPadding(0, Ui.dp(this@LoginActivity, 10f), 0, 0)
        }
        root.addView(tvError)

        btnLogin = Ui.button(this, "登 录", primary = true)
        btnLogin.setOnClickListener { submit() }
        root.addView(btnLogin, Ui.lp().also { it.topMargin = Ui.dp(this, 18f) })

        root.addView(Ui.tv(this,
            "令牌有效期 30 天。到期后自动用保存的账号密码重新登录；\n" +
                    "关掉「自动登录」则不会在本机保存密码。", 11f, Ui.MUTED)
            .apply { setPadding(0, Ui.dp(this@LoginActivity, 18f), 0, 0) })

        // 登录页顺手检查一次管理端更新：旧版本连不上新接口时，至少还能在这升上去
        com.muyu.admin.net.Updater.autoCheck(this)

        // 自动登录：token 过期后把账号密码填回并直接提交一次
        if (!autoTried && p.autoLogin && p.username.isNotBlank() && p.password.isNotBlank()) {
            autoTried = true
            tvError.text = "登录已过期，正在用保存的账号自动登录…"
            tvError.setTextColor(Ui.MUTED)
            root.postDelayed({ submit(auto = true) }, 260)
        }
        return root
    }

    private fun submit(auto: Boolean = false) {
        val server = if (BuildConfig.LOCK_SERVER) app.prefs.server
                     else edServer.text.toString().trim()
        val user = edUser.text.toString().trim()
        val pass = edPass.text.toString()
        if (server.isBlank() || user.isBlank() || pass.isBlank()) {
            err("服务器、账号、密码都要填")
            return
        }
        app.prefs.server = server
        btnLogin.isEnabled = false
        btnLogin.alpha = 0.6f
        if (!auto) err("登录中…", Ui.MUTED)

        Thread {
            val result = runCatching { app.api.login(user, pass, app.prefs.deviceName) }
            runOnUiThread {
                btnLogin.isEnabled = true
                btnLogin.alpha = 1f
                result.onSuccess { d: JSONObject ->
                    val token = d.optString("token")
                    val expires = d.optLong("expiresAt")
                    app.prefs.saveSession(token, expires, d.optString("user", user))
                    if (cbAuto.isChecked) {
                        app.prefs.username = user
                        app.prefs.password = pass        // Keystore 加密后落盘
                        app.prefs.autoLogin = true
                    } else {
                        app.prefs.username = user
                        app.prefs.password = ""          // 不保存密码
                        app.prefs.autoLogin = false
                    }
                    goMain()
                }.onFailure { e ->
                    val msg = (e as? ApiException)?.message ?: (e.message ?: "登录失败")
                    err(msg)
                }
            }
        }.start()
    }

    private fun err(msg: String, color: Int = Ui.RED) {
        tvError.text = msg
        tvError.setTextColor(color)
    }

    private fun goMain() {
        startActivity(Intent(this, MainActivity::class.java))
        finish()
    }
}
