package com.muyu.woodfish.ui

import android.content.Intent
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.os.Bundle
import android.text.InputType
import android.view.Gravity
import android.view.ViewGroup
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import com.google.android.material.dialog.MaterialAlertDialogBuilder
import com.muyu.woodfish.BuildConfig
import com.muyu.woodfish.R
import com.muyu.woodfish.core.Cfg
import com.muyu.woodfish.core.Identity
import com.muyu.woodfish.core.Session
import com.muyu.woodfish.core.SessionStore
import com.muyu.woodfish.net.Api
import com.muyu.woodfish.net.ApiException
import org.json.JSONObject

/**
 * 登录（2.4.7 Beta 改版）
 *
 *  - 默认密码登录：账号或手机号 + 密码
 *      · 输入用户名 → 再过一道「手机号后四位」（不发短信）
 *      · 输入手机号 → 再过一道短信验证码
 *  - 验证码登录：手机号 + 短信验证码（入口在密码框左下角）
 *  - 激活码 / 后台一次性验证码入口已移除；老账号由管理员在后台补手机号和密码
 */
class LoginActivity : AppCompatActivity() {

    private lateinit var etLogin: EditText
    private lateinit var etPwd: EditText
    private lateinit var etActivation: EditText
    private lateinit var etOtp: EditText
    private lateinit var tvError: TextView
    private lateinit var btnLogin: TextView
    private var busy = false

    private val activationMode get() = Cfg.authMode == "activation"

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(buildUi())
        if (Cfg.lastUser.isNotBlank()) etLogin.setText(Cfg.lastUser)
        refreshMode()
    }

    /**
     * 拉一次服务端的登录方式。变了就重建界面 —— 这样后台把「激活码登录」切成
     * 「手机验证码登录」（或反过来）之后，用户下次打开登录页就自动跟着变，
     * 不需要我们发新版客户端。
     */
    private fun refreshMode() {
        Thread {
            val r = runCatching { Api.authMode() }
            runOnUiThread {
                r.onSuccess { d ->
                    val m = d.optString("mode").ifEmpty { "sms" }
                    val changed = m != Cfg.authMode
                    Cfg.authMode = m
                    if (changed) recreate()
                }
            }
        }.start()
    }

    private fun dp(v: Float) = (v * resources.displayMetrics.density).toInt()

    private fun round(color: Int, radius: Float): GradientDrawable =
        GradientDrawable().apply {
            shape = GradientDrawable.RECTANGLE
            cornerRadius = dp(radius).toFloat()
            setColor(color)
        }

    private fun buildUi(): LinearLayout {
        val root = LinearLayout(this)
        root.orientation = LinearLayout.VERTICAL
        root.setBackgroundColor(Color.parseColor("#0E0B08"))
        root.setPadding(dp(26f), dp(64f), dp(26f), dp(24f))

        root.addView(TextView(this).apply {
            text = "电子木鱼"
            setTextColor(Color.parseColor("#E3B661"))
            textSize = 28f
        })
        root.addView(TextView(this).apply {
            text = if (activationMode) "用账号和激活码登录" else "用账号 / 手机号 / 编号登录"
            setTextColor(Color.parseColor("#8C7A5C"))
            textSize = 12f
            setPadding(0, dp(6f), 0, dp(26f))
        })

        // 编译版把地址固化了，不给改；通用版没配过地址就让人先填，否则登录必然连不上
        if (!BuildConfig.LOCK_SERVER && Cfg.serverUrl.isBlank()) {
            root.addView(label("服务器地址"))
            val etServer = edit("https://your-domain:28443", InputType.TYPE_TEXT_VARIATION_URI)
            root.addView(etServer, lp())
            root.addView(TextView(this).apply {
                text = "保存服务器"
                setTextColor(Color.parseColor("#C9A96A"))
                textSize = 13f
                setPadding(0, dp(10f), 0, 0)
                setOnClickListener {
                    val u = etServer.text.toString().trim().trimEnd('/')
                    if (!u.startsWith("https://")) { err("地址要带 https:// 开头"); return@setOnClickListener }
                    Cfg.serverUrl = u
                    toast2("已保存，请继续登录")
                    recreate()
                }
            })
        }

        root.addView(label(if (activationMode) "账号" else "账号 / 手机号 / 编号"))
        etLogin = edit(if (activationMode) "账号名" else "手机号 / 账号名 / 编号", InputType.TYPE_CLASS_TEXT)
        root.addView(etLogin, lp())

        if (activationMode) {
            // 激活码登录：账号 + 激活码 + 管理员给的 6 位一次性验证码
            root.addView(label("激活码"))
            etActivation = edit("粘贴管理员发给你的激活码", InputType.TYPE_CLASS_TEXT or
                    InputType.TYPE_TEXT_FLAG_MULTI_LINE).apply { minLines = 3 }
            root.addView(etActivation, lp())

            root.addView(label("一次性验证码"))
            etOtp = edit("6 位数字，找管理员要", InputType.TYPE_CLASS_NUMBER).apply {
                filters = arrayOf(android.text.InputFilter.LengthFilter(6))
            }
            root.addView(etOtp, lp())
        } else {
            root.addView(label("密码"))
            etPwd = edit("密码", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD)
            root.addView(etPwd, lp())
        }

        tvError = TextView(this).apply {
            setTextColor(Color.parseColor("#E06A5A"))
            textSize = 12f
            setPadding(0, dp(10f), 0, 0)
        }
        root.addView(tvError)

        btnLogin = TextView(this).apply {
            text = "登 录"
            setTextColor(Color.parseColor("#1A1208"))
            textSize = 16f
            gravity = Gravity.CENTER
            setPadding(0, dp(14f), 0, dp(14f))
            background = round(Color.parseColor("#E3B661"), 26f)
            setOnClickListener {
                if (activationMode) startActivationLogin() else startPwdLogin()
            }
        }
        root.addView(btnLogin, lp(top = 18f))

        // 验证码登录 / 自助注册只在「手机验证码」模式下存在：
        // 激活码模式没有短信通道，注册也必须在后台完成。
        if (!activationMode) {
            root.addView(TextView(this).apply {
                text = "验证码登录"
                setTextColor(Color.parseColor("#C9A96A"))
                textSize = 13f
                setPadding(0, dp(14f), 0, 0)
                setOnClickListener { showSmsLogin() }
            })
        }

        if (!activationMode && BuildConfig.SHOW_REGISTER) {
            root.addView(TextView(this).apply {
                text = "注册新账号（手机号）"
                setTextColor(Color.parseColor("#C9A96A"))
                textSize = 13f
                setPadding(0, dp(12f), 0, 0)
                setOnClickListener {
                    startActivity(Intent(this@LoginActivity, RegisterActivity::class.java))
                }
            })
        }

        root.addView(TextView(this).apply {
            text = "不登录 · 只在本机敲"
            setTextColor(Color.parseColor("#7A6A52"))
            textSize = 12f
            setPadding(0, dp(26f), 0, 0)
            setOnClickListener { goLocal() }
        })

        root.addView(TextView(this).apply {
            text = "登录或使用即表示同意《用户协议》"
            setTextColor(Color.parseColor("#4F4536"))
            textSize = 10f
            setPadding(0, dp(20f), 0, 0)
        })
        return root
    }

    private fun label(t: String) = TextView(this).apply {
        text = t
        setTextColor(Color.parseColor("#8C7A5C"))
        textSize = 12f
        setPadding(0, dp(14f), 0, dp(6f))
    }

    private fun edit(hint: String, type: Int) = EditText(this).apply {
        this.hint = hint
        setHintTextColor(Color.parseColor("#5C4F3C"))
        setTextColor(Color.parseColor("#F3E9D6"))
        textSize = 16f
        inputType = type
        setBackgroundColor(Color.parseColor("#171008"))
        setPadding(dp(12f), dp(12f), dp(12f), dp(12f))
    }

    private fun lp(top: Float = 4f) = LinearLayout.LayoutParams(
        ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
        .apply { topMargin = dp(top) }

    // ---------------- 密码登录 ----------------

    private fun startPwdLogin() {
        if (busy) return
        val login = etLogin.text.toString().trim()
        val pwd = etPwd.text.toString()
        if (login.isEmpty() || pwd.isEmpty()) { err("请填写账号和密码"); return }
        busy = true
        btnLogin.text = "登录中…"
        Thread {
            val res = runCatching { Api.pwdLogin(login, pwd) }
            runOnUiThread {
                busy = false
                btnLogin.text = "登 录"
                res.onSuccess { d ->
                    val ticket = d.optString("ticket")
                    when (d.optString("stage")) {
                        "phone4" -> openStep2(ticket, "phone4", d.optString("phoneMasked"), "")
                        "sms" -> openStep2(ticket, "sms", d.optString("phoneMasked"), login)
                        // 特殊测试号：不发短信，改 MFA 码二次确认
                        "mfa" -> openStep2(ticket, "mfa", d.optString("phoneMasked"), login)
                        else -> err("服务端返回了未知的登录步骤")
                    }
                }.onFailure { e ->
                    err(if (e is ApiException) e.message else "登录失败，检查网络")
                }
            }
        }.start()
    }

    private fun openStep2(ticket: String, mode: String, masked: String, phone: String) {
        startActivity(Intent(this, Step2Activity::class.java)
            .putExtra("ticket", ticket)
            .putExtra("mode", mode)
            .putExtra("masked", masked)
            .putExtra("phone", phone.ifEmpty { masked }))
    }

    /** 服务端在 stage=sms 时会把手机号放进 ticket；这里从第一步的输入里取，简单可靠。 */
    private var maskedPhone = ""

    private fun step2(ticket: String, last4: String = "", code: String = "") {
        if (busy) return
        busy = true
        Thread {
            val res = runCatching { Api.pwdStep2(ticket, last4, code) }
            runOnUiThread {
                busy = false
                res.onSuccess { d -> finishLogin(d) }
                    .onFailure { e -> err(if (e is ApiException) e.message else "验证失败") }
            }
        }.start()
    }

    // ---------------- 激活码登录 ----------------

    /**
     * 激活码登录（服务端 auth.mode=activation 时使用）。
     * 三个东西缺一不可：账号、激活码（含私钥）、管理员发的一次性验证码。
     * 私钥只在本机解析与签名，服务端拿不到。
     */
    private fun startActivationLogin() {
        if (busy) return
        val login = etLogin.text.toString().trim()
        val act = etActivation.text.toString().trim()
        val otp = etOtp.text.toString().trim()
        if (login.isEmpty()) { err("请填写账号"); return }
        if (act.isEmpty()) { err("请粘贴激活码"); return }
        if (otp.length != 6) { err("一次性验证码是 6 位数字"); return }
        val key = Identity.of(act)
        if (key == null) { err("激活码识别不了，请确认整段粘贴完整"); return }
        // 先把这张激活码存进本机：服务端激活码登录不会再下发新的，
        // 登录收尾（AuthUi.complete）会沿用它。
        SessionStore.saveActivation(act)
        busy = true
        btnLogin.text = "登录中…"
        Thread {
            val res = runCatching { Api.login(login, otp, key, Api.deviceIdCached()) }
            runOnUiThread {
                busy = false
                btnLogin.text = "登 录"
                res.onSuccess { d -> finishLogin(d) }
                    .onFailure { e -> err(if (e is ApiException) e.message else "登录失败") }
            }
        }.start()
    }

    // ---------------- 验证码登录 ----------------

    private fun showSmsLogin() {
        startActivity(Intent(this, SmsLoginActivity::class.java))
    }

    // ---------------- 收尾 ----------------

    private fun finishLogin(d: JSONObject) {
        val err = AuthUi.complete(this, d)
        if (err != null) err(err)
    }

    private fun goLocal() {
        // 老版本残留 / 令牌失效等路径可能没走 SessionStore.clear，
        // 这里再清一次，保证本地模式绝不带上一个账号的欢迎框和水印。
        Cfg.clearLoginProfile()
        Cfg.localMode = true
        startActivity(Intent(this, MainActivity::class.java))
        finish()
    }

    private fun err(msg: String) {
        tvError.setTextColor(Color.parseColor("#E06A5A"))
        tvError.text = msg
    }

    private fun toast2(msg: String) =
        android.widget.Toast.makeText(this, msg, android.widget.Toast.LENGTH_SHORT).show()
}
