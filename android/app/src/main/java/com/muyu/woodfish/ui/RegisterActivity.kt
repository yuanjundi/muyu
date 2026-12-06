package com.muyu.woodfish.ui

import android.content.Intent
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.os.Bundle
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import com.muyu.woodfish.core.Cfg
import com.muyu.woodfish.core.Identity
import com.muyu.woodfish.core.Session
import com.muyu.woodfish.core.SessionStore
import com.muyu.woodfish.core.SmsCountdown
import com.muyu.woodfish.net.Api
import com.muyu.woodfish.net.ApiException
import org.json.JSONObject

/**
 * 注册（Beta）
 *
 * 第一步：手机号 → 收验证码 → 校验通过（服务端给一张 10 分钟票据）
 * 第二步：设密码（字母+数字，8-32 位）→ 建号，账号名默认就是手机号
 *
 * 建号成功服务端直接返回会话 + 新激活信息，这里存下就当登录了。
 */
class RegisterActivity : AppCompatActivity() {

    private lateinit var step1: LinearLayout
    private lateinit var step2: LinearLayout
    private lateinit var etPhone: EditText
    private lateinit var etCode: EditText
    private lateinit var etPwd: EditText
    private lateinit var etPwd2: EditText
    private lateinit var tvTip: TextView
    private lateinit var btnSend: TextView
    private lateinit var btnNext: TextView
    private lateinit var btnDone: TextView
    private var ticket = ""
    private var busy = false
    private lateinit var cd: SmsCountdown.Handle

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(buildUi())
        cd = SmsCountdown.bind(btnSend, { etPhone.text.toString().trim() })
    }

    override fun onDestroy() {
        cd.cancel()
        super.onDestroy()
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
        root.setPadding(dp(26f), dp(56f), dp(26f), dp(24f))

        root.addView(TextView(this).apply {
            text = "注册新账号"
            setTextColor(Color.parseColor("#E3B661"))
            textSize = 26f
        })
        root.addView(TextView(this).apply {
            text = "一个手机号只能注册一个账号，账号名默认用手机号"
            setTextColor(Color.parseColor("#8C7A5C"))
            textSize = 12f
            setPadding(0, dp(6f), 0, dp(22f))
        })

        // ---- 第一步 ----
        step1 = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        step1.addView(label("手机号"))
        etPhone = edit("11 位手机号", InputType.TYPE_CLASS_PHONE)
        step1.addView(etPhone, lp())

        step1.addView(label("短信验证码"))
        val codeRow = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        etCode = edit("6 位验证码", InputType.TYPE_CLASS_NUMBER)
        codeRow.addView(etCode, LinearLayout.LayoutParams(0,
            ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        btnSend = TextView(this).apply {
            text = "获取验证码"
            setTextColor(Color.parseColor("#E3B661"))
            textSize = 13f
            gravity = Gravity.CENTER
            setPadding(dp(14f), dp(12f), dp(14f), dp(12f))
            background = round(Color.parseColor("#1F1710"), 12f).apply {
                setStroke(dp(1f), Color.parseColor("#4D8C6B35"))
            }
            setOnClickListener { sendCode() }
        }
        codeRow.addView(btnSend, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT)
            .apply { leftMargin = dp(8f) })
        step1.addView(codeRow, lp())

        btnNext = TextView(this).apply {
            text = "下一步：设置密码"
            setTextColor(Color.parseColor("#1A1208"))
            textSize = 15f
            gravity = Gravity.CENTER
            setPadding(0, dp(14f), 0, dp(14f))
            background = round(Color.parseColor("#E3B661"), 26f)
            setOnClickListener { checkCode() }
        }
        step1.addView(btnNext, lp(top = 22f))
        root.addView(step1)

        // ---- 第二步 ----
        step2 = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            visibility = View.GONE
        }
        step2.addView(TextView(this).apply {
            text = "设置密码"
            setTextColor(Color.parseColor("#E3B661"))
            textSize = 20f
            setPadding(0, dp(4f), 0, dp(6f))
        })
        step2.addView(TextView(this).apply {
            text = "8-32 位，必须同时包含字母和数字"
            setTextColor(Color.parseColor("#8C7A5C"))
            textSize = 12f
            setPadding(0, 0, 0, dp(14f))
        })
        etPwd = edit("密码", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD)
        step2.addView(etPwd, lp())
        etPwd2 = edit("再输一次", InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD)
        step2.addView(etPwd2, lp(top = 12f))
        btnDone = TextView(this).apply {
            text = "完成注册"
            setTextColor(Color.parseColor("#1A1208"))
            textSize = 15f
            gravity = Gravity.CENTER
            setPadding(0, dp(14f), 0, dp(14f))
            background = round(Color.parseColor("#E3B661"), 26f)
            setOnClickListener { doRegister() }
        }
        step2.addView(btnDone, lp(top = 22f))
        root.addView(step2)

        tvTip = TextView(this).apply {
            setTextColor(Color.parseColor("#A89472"))
            textSize = 12f
            setPadding(0, dp(14f), 0, 0)
        }
        root.addView(tvTip)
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

    private fun sendCode() {
        if (busy || SmsCountdown.remaining(this, etPhone.text.toString().trim()) > 0) return
        val phone = etPhone.text.toString().trim()
        if (phone.length != 11) { tip("请填 11 位手机号"); return }
        busy = true
        btnSend.text = "发送中…"
        Thread {
            val res = runCatching { Api.registerSms(phone) }
            runOnUiThread {
                busy = false
                res.onSuccess {
                    SmsCountdown.mark(this, phone)
                    cd.refresh()
                    tip("验证码已发送，5 分钟内有效")
                }.onFailure { e ->
                    cd.refresh()
                    tip(if (e is ApiException) e.message else "发送失败，检查网络")
                }
            }
        }.start()
    }

    private fun checkCode() {
        if (busy) return
        val phone = etPhone.text.toString().trim()
        val code = etCode.text.toString().trim()
        if (phone.length != 11) { tip("请填 11 位手机号"); return }
        if (code.length != 6) { tip("验证码是 6 位数字"); return }
        busy = true
        btnNext.text = "校验中…"
        Thread {
            val res = runCatching { Api.registerCheck(phone, code) }
            runOnUiThread {
                busy = false
                btnNext.text = "下一步：设置密码"
                res.onSuccess { d ->
                    ticket = d.optString("ticket")
                    step1.visibility = View.GONE
                    step2.visibility = View.VISIBLE
                    tip("手机号验证通过，给 ${d.optString("phoneMasked")} 的账号设个密码")
                }.onFailure { e ->
                    tip(if (e is ApiException) e.message else "校验失败")
                }
            }
        }.start()
    }

    private fun doRegister() {
        if (busy) return
        val pwd = etPwd.text.toString()
        val pwd2 = etPwd2.text.toString()
        if (pwd != pwd2) { tip("两次输入的密码不一样"); return }
        if (pwd.length < 8 || !pwd.any { it.isLetter() } || !pwd.any { it.isDigit() }) {
            tip("密码需 8-32 位，且同时包含字母和数字")
            return
        }
        busy = true
        btnDone.text = "注册中…"
        val phone = etPhone.text.toString().trim()
        Thread {
            val res = runCatching { Api.registerComplete(ticket, pwd, phone) }
            runOnUiThread {
                busy = false
                btnDone.text = "完成注册"
                res.onSuccess { d -> finishRegister(d) }
                    .onFailure { e -> tip(if (e is ApiException) e.message else "注册失败") }
            }
        }.start()
    }

    private fun finishRegister(d: JSONObject) {
        val token = d.optString("token")
        val activation = d.optString("activation")
        if (token.isEmpty() || activation.isEmpty()) { tip("服务端返回不完整"); return }
        if (Identity.of(activation) == null) { tip("激活信息解析失败"); return }
        val user = d.optJSONObject("user")
        val name = user?.optString("name") ?: ""
        SessionStore.saveActivation(activation)
        SessionStore.save(Session(name, token, d.optLong("expiresAt", 0)))
        Cfg.lastUser = name
        Cfg.localMode = false
        Cfg.lastRenewAt = System.currentTimeMillis() / 1000
        Cfg.lastUserInternal = d.optBoolean("internal", false)
        com.muyu.woodfish.data.Repo.applyServer(
            name, user?.optLong("count", 0) ?: 0, user?.optLong("rev", 0) ?: 0)
        startActivity(Intent(this, MainActivity::class.java))
        finish()
    }

    private fun tip(msg: String) {
        tvTip.setTextColor(Color.parseColor("#A89472"))
        tvTip.text = msg
    }
}
