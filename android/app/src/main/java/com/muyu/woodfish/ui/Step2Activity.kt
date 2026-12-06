package com.muyu.woodfish.ui

import android.os.Bundle
import android.text.InputType
import android.view.ViewGroup
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import com.muyu.woodfish.core.SmsCountdown
import com.muyu.woodfish.net.Api
import com.muyu.woodfish.net.ApiException

/**
 * 密码登录第二步（独立页面，不再用弹窗）
 *
 * mode=phone4：验手机号后四位（不发短信）
 * mode=sms   ：发短信验证码并校验
 * mode=mfa   ：特殊测试号（config.json `special_login`）的 MFA 二次确认，不发短信
 */
class Step2Activity : AppCompatActivity() {

    private lateinit var etInput: EditText
    private lateinit var btnOk: TextView
    private lateinit var tvTip: TextView
    private lateinit var btnSend: TextView
    private var ticket = ""
    private var mode = "phone4"
    private var phone = ""
    private var busy = false
    private var cd: SmsCountdown.Handle? = null

    override fun onDestroy() {
        cd?.cancel()
        super.onDestroy()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        ticket = intent.getStringExtra("ticket").orEmpty()
        mode = intent.getStringExtra("mode").orEmpty().ifEmpty { "phone4" }
        phone = intent.getStringExtra("phone").orEmpty()
        val masked = intent.getStringExtra("masked").orEmpty()

        val root = AuthUi.root(this)
        val title = when (mode) {
            "sms" -> "短信验证"
            "mfa" -> "二次确认"
            else -> "再确认一下"
        }
        val subtitle = when (mode) {
            "sms" -> "验证码已发到 $masked"
            "mfa" -> "测试账号需输入 MFA 码确认身份"
            else -> "账号绑定的手机号是 $masked"
        }
        root.addView(AuthUi.title(this, title, subtitle), AuthUi.lp(this, 0f))

        val label = when (mode) {
            "sms" -> "短信验证码"
            "mfa" -> "MFA 码"
            else -> "手机号后四位"
        }
        val hint = when (mode) {
            "sms" -> "6 位验证码"
            "mfa" -> "6 位 MFA 码"
            else -> "后四位数字"
        }
        root.addView(AuthUi.label(this, label))
        etInput = AuthUi.edit(this, hint, InputType.TYPE_CLASS_NUMBER).apply {
            filters = arrayOf(android.text.InputFilter.LengthFilter(
                if (mode == "phone4") 4 else 6))
        }
        root.addView(etInput, AuthUi.lp(this))

        if (mode == "sms") {
            btnSend = AuthUi.link(this, "获取验证码").apply {
                setOnClickListener { sendCode() }
            }
            root.addView(btnSend)
            cd = SmsCountdown.bind(btnSend, { phone })
        }

        tvTip = AuthUi.tip(this)
        root.addView(tvTip)

        btnOk = AuthUi.primary(this, "确 定").apply { setOnClickListener { submit() } }
        root.addView(btnOk, AuthUi.lp(this, 22f))

        root.addView(AuthUi.link(this, "返回登录").apply {
            setOnClickListener { finish() }
        })
        setContentView(root)
        etInput.requestFocus()
    }

    private fun sendCode() {
        if (busy) return
        if (SmsCountdown.remaining(this, phone) > 0) return
        busy = true
        btnSend.text = "发送中…"
        Thread {
            val r = runCatching { Api.smsSend(phone) }
            runOnUiThread {
                busy = false
                r.onSuccess {
                    SmsCountdown.mark(this, phone)
                    cd?.refresh()
                }.onFailure { e ->
                    cd?.refresh()
                    tip(if (e is ApiException) e.message else "发送失败")
                }
            }
        }.start()
    }

    private fun submit() {
        if (busy) return
        val v = etInput.text.toString().trim()
        if (mode == "phone4" && v.length != 4) { tip("请填手机号后四位"); return }
        if (mode != "phone4" && v.length != 6) {
            tip(if (mode == "mfa") "MFA 码是 6 位数字" else "验证码是 6 位数字")
            return
        }
        busy = true
        btnOk.text = "验证中…"
        Thread {
            // phone4 走 last4，sms/mfa 都走 code
            val r = runCatching { Api.pwdStep2(ticket, if (mode == "phone4") v else "",
                if (mode == "phone4") "" else v) }
            runOnUiThread {
                busy = false
                btnOk.text = "确 定"
                r.onSuccess { d ->
                    val err = AuthUi.complete(this, d)
                    if (err != null) tip(err)
                }.onFailure { e -> tip(if (e is ApiException) e.message else "验证失败") }
            }
        }.start()
    }

    private fun tip(msg: String) {
        tvTip.setTextColor(AuthUi.RED)
        tvTip.text = msg
    }
}
