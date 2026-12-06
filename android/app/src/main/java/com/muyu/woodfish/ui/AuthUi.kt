package com.muyu.woodfish.ui

import android.app.Activity
import android.content.Intent
import android.graphics.Color
import android.graphics.drawable.GradientDrawable
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import android.view.ViewGroup
import com.muyu.woodfish.core.Cfg
import com.muyu.woodfish.core.Identity
import com.muyu.woodfish.core.Session
import com.muyu.woodfish.core.SessionStore
import org.json.JSONObject

/** 登录相关的公共样式与收尾，避免三个页面各写一套。 */
object AuthUi {

    val BG = Color.parseColor("#0E0B08")
    val GOLD = Color.parseColor("#E3B661")
    val TEXT = Color.parseColor("#F3E9D6")
    val MUTED = Color.parseColor("#8C7A5C")
    val HINT = Color.parseColor("#5C4F3C")
    val RED = Color.parseColor("#E06A5A")
    val GREEN = Color.parseColor("#7FBF6A")

    fun dp(a: Activity, v: Float) = (v * a.resources.displayMetrics.density).toInt()

    fun round(a: Activity, color: Int, radius: Float): GradientDrawable =
        GradientDrawable().apply {
            shape = GradientDrawable.RECTANGLE
            cornerRadius = dp(a, radius).toFloat()
            setColor(color)
        }

    fun root(a: Activity): LinearLayout = LinearLayout(a).apply {
        orientation = LinearLayout.VERTICAL
        setBackgroundColor(BG)
        setPadding(dp(a, 26f), dp(a, 56f), dp(a, 26f), dp(a, 24f))
    }

    fun title(a: Activity, text: String, sub: String? = null): LinearLayout {
        val box = LinearLayout(a).apply { orientation = LinearLayout.VERTICAL }
        box.addView(TextView(a).apply {
            this.text = text
            setTextColor(GOLD)
            textSize = 24f
        })
        if (sub != null) box.addView(TextView(a).apply {
            this.text = sub
            setTextColor(MUTED)
            textSize = 12f
            setPadding(0, dp(a, 6f), 0, 0)
        })
        return box
    }

    fun label(a: Activity, text: String): TextView = TextView(a).apply {
        this.text = text
        setTextColor(MUTED)
        textSize = 12f
        setPadding(0, dp(a, 16f), 0, dp(a, 6f))
    }

    fun edit(a: Activity, hint: String, type: Int): EditText = EditText(a).apply {
        this.hint = hint
        setHintTextColor(HINT)
        setTextColor(TEXT)
        textSize = 17f
        inputType = type
        setBackgroundColor(Color.parseColor("#171008"))
        setPadding(dp(a, 12f), dp(a, 12f), dp(a, 12f), dp(a, 12f))
    }

    fun primary(a: Activity, text: String): TextView = TextView(a).apply {
        this.text = text
        setTextColor(Color.parseColor("#1A1208"))
        textSize = 16f
        gravity = android.view.Gravity.CENTER
        setPadding(0, dp(a, 14f), 0, dp(a, 14f))
        background = round(a, GOLD, 26f)
    }

    fun link(a: Activity, text: String): TextView = TextView(a).apply {
        this.text = text
        setTextColor(Color.parseColor("#C9A96A"))
        textSize = 13f
        setPadding(0, dp(a, 14f), 0, 0)
    }

    fun tip(a: Activity): TextView = TextView(a).apply {
        setTextColor(MUTED)
        textSize = 12f
        setPadding(0, dp(a, 12f), 0, 0)
    }

    fun lp(a: Activity, top: Float = 4f) = LinearLayout.LayoutParams(
        ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
        .apply { topMargin = dp(a, top) }

    /** 保存会话 + 新激活信息，进主界面。三个登录页面共用。 */
    fun complete(act: Activity, d: JSONObject): String? {
        val token = d.optString("token")
        if (token.isEmpty()) return "服务端返回不完整"
        // 密码登录由服务端下发新的一对密钥（activation）；激活码登录用的就是用户手里
        // 那张激活码的私钥，服务端不会再发 —— 这种情况沿用本机已保存的那份。
        val activation = d.optString("activation").ifEmpty { SessionStore.activation().orEmpty() }
        if (activation.isEmpty()) return "缺少激活信息，请重新登录"
        if (Identity.of(activation) == null) return "激活信息解析失败"
        val user = d.optJSONObject("user")
        val name = user?.optString("name") ?: ""
        SessionStore.saveActivation(activation)
        SessionStore.save(Session(name, token, d.optLong("expiresAt", 0)))
        Cfg.lastUser = name
        Cfg.localMode = false
        Cfg.lastRenewAt = System.currentTimeMillis() / 1000
        Cfg.lastLoginIp = d.optString("clientIp")
        Cfg.lastLoginHome = d.optBoolean("homeNet", false)
        Cfg.lastUserInternal = d.optBoolean("internal", false)
        Cfg.pendingWelcome = Cfg.lastUserInternal
        com.muyu.woodfish.data.Repo.applyServer(
            name, user?.optLong("count", 0) ?: 0, user?.optLong("rev", 0) ?: 0)
        act.startActivity(Intent(act, MainActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_SINGLE_TOP))
        act.finish()
        return null
    }
}
