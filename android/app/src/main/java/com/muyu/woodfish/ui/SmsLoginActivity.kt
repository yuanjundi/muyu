package com.muyu.woodfish.ui

import android.os.Bundle
import android.text.InputType
import android.widget.EditText
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import com.muyu.woodfish.core.SmsCountdown
import com.muyu.woodfish.net.Api
import com.muyu.woodfish.net.ApiException

/** 验证码登录（独立页面）。 */
class SmsLoginActivity : AppCompatActivity() {

    private lateinit var etPhone: EditText
    private lateinit var etCode: EditText
    private lateinit var btnSend: TextView
    private lateinit var btnLogin: TextView
    private lateinit var tvTip: TextView
    private var busy = false
    private lateinit var cd: SmsCountdown.Handle

    override fun onDestroy() {
        cd.cancel()
        super.onDestroy()
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val root = AuthUi.root(this)
        root.addView(AuthUi.title(this, "验证码登录", "输入手机号，收一条短信就能进"), AuthUi.lp(this, 0f))

        root.addView(AuthUi.label(this, "手机号"))
        etPhone = AuthUi.edit(this, "11 位手机号", InputType.TYPE_CLASS_PHONE).apply {
            filters = arrayOf(android.text.InputFilter.LengthFilter(11))
        }
        root.addView(etPhone, AuthUi.lp(this))

        root.addView(AuthUi.label(this, "验证码"))
        etCode = AuthUi.edit(this, "6 位验证码", InputType.TYPE_CLASS_NUMBER).apply {
            filters = arrayOf(android.text.InputFilter.LengthFilter(6))
        }
        root.addView(etCode, AuthUi.lp(this))

        btnSend = AuthUi.link(this, "获取验证码").apply { setOnClickListener { send() } }
        root.addView(btnSend)

        tvTip = AuthUi.tip(this)
        root.addView(tvTip)

        btnLogin = AuthUi.primary(this, "登 录").apply { setOnClickListener { submit() } }
        root.addView(btnLogin, AuthUi.lp(this, 22f))

        root.addView(AuthUi.link(this, "返回密码登录").apply { setOnClickListener { finish() } })
        setContentView(root)
        cd = SmsCountdown.bind(btnSend, { etPhone.text.toString().trim() })
    }

    private fun send() {
        if (busy) return
        val p = etPhone.text.toString().trim()
        if (SmsCountdown.remaining(this, p) > 0) return
        if (p.length != 11) { tip("请填 11 位手机号"); return }
        busy = true
        btnSend.text = "发送中…"
        Thread {
            val r = runCatching { Api.smsSend(p) }
            runOnUiThread {
                busy = false
                r.onSuccess {
                    SmsCountdown.mark(this, p)
                    cd.refresh()
                }.onFailure { e ->
                    cd.refresh()
                    tip(if (e is ApiException) e.message else "发送失败")
                }
            }
        }.start()
    }

    private fun submit() {
        if (busy) return
        val p = etPhone.text.toString().trim()
        val c = etCode.text.toString().trim()
        if (p.length != 11) { tip("请填 11 位手机号"); return }
        if (c.length != 6) { tip("验证码是 6 位数字"); return }
        busy = true
        btnLogin.text = "登录中…"
        Thread {
            val r = runCatching { Api.smsLogin(p, c) }
            runOnUiThread {
                busy = false
                btnLogin.text = "登 录"
                r.onSuccess { d ->
                    val err = AuthUi.complete(this, d)
                    if (err != null) tip(err)
                }.onFailure { e -> tip(if (e is ApiException) e.message else "登录失败") }
            }
        }.start()
    }

    private fun tip(msg: String) {
        tvTip.setTextColor(AuthUi.RED)
        tvTip.text = msg
    }
}
