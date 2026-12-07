package com.muyu.woodfish.ui

import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.Gravity
import android.view.View
import android.widget.CheckBox
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import com.muyu.woodfish.core.Cfg
import com.muyu.woodfish.core.Identity
import com.muyu.woodfish.core.IdentityKey
import com.muyu.woodfish.core.Session
import com.muyu.woodfish.core.SessionStore
import com.muyu.woodfish.core.ShopKit
import com.muyu.woodfish.core.SmsCountdown
import com.muyu.woodfish.net.Api
import com.muyu.woodfish.net.ApiException

/** 3.0.7 全屏「个人信息」：身份、当前穿戴、六类图鉴；改名/改密码收在右下角。 */
class ProfileActivity : AppCompatActivity() {

    private val ui = Handler(Looper.getMainLooper())
    private var state: ShopKit.State? = null
    private lateinit var catalogBox: LinearLayout
    private lateinit var tvPoolStat: TextView

    private val session: Session? get() = SessionStore.load()
    private val key: IdentityKey?
        get() = SessionStore.activation()?.let { Identity.of(it) }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(build())
        loadCatalog()
    }

    private fun dp(v: Float) = (v * resources.displayMetrics.density).toInt()

    private fun card(): LinearLayout = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        setPadding(dp(18f), dp(16f), dp(18f), dp(16f))
        background = GradientDrawable().apply {
            setColor(Color.parseColor("#241C12"))
            cornerRadius = dp(14f).toFloat()
            setStroke(dp(1f), Color.parseColor("#4B3A24"))
        }
        layoutParams = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT
        ).also { it.bottomMargin = dp(14f) }
    }

    private fun text(s: String, size: Float, color: String, bold: Boolean = false) =
        TextView(this).apply {
            text = s
            setTextSize(android.util.TypedValue.COMPLEX_UNIT_SP, size)
            setTextColor(Color.parseColor(color))
            if (bold) typeface = Typeface.DEFAULT_BOLD
        }

    private fun row(label: String, value: String): LinearLayout = LinearLayout(this).apply {
        orientation = LinearLayout.HORIZONTAL
        gravity = Gravity.CENTER_VERTICAL
        addView(text(label, 13f, "#9B8564").apply {
            layoutParams = LinearLayout.LayoutParams(dp(76f), LinearLayout.LayoutParams.WRAP_CONTENT)
        })
        addView(text(value, 15f, "#F3E9D6", true))
    }

    private fun build(): View {
        val root = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            setBackgroundColor(Color.parseColor("#130E08"))
            setPadding(dp(22f), dp(44f), dp(22f), dp(28f))
        }
        root.addView(text("‹  返回", 14f, "#C9A96A").apply {
            setPadding(0, 0, 0, dp(18f))
            setOnClickListener { finish() }
        })
        root.addView(text("个人信息", 22f, "#E8BF6A", true).apply {
            setPadding(0, 0, 0, dp(18f))
        })

        val identity = card()
        val s = session
        identity.addView(row("用户名", s?.username ?: "—"))
        identity.addView(row("编　号", Cfg.userNo.ifBlank { "—" }).apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT
            ).also { it.topMargin = dp(10f) }
        })
        identity.addView(row("手机号", Cfg.phoneMasked.ifBlank { "—" }).apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT
            ).also { it.topMargin = dp(10f) }
        })
        root.addView(identity)

        val poolCard = card()
        val poolSwitch = CheckBox(this).apply {
            text = "参与全网匹配池（可随时撤销）"
            setTextColor(Color.parseColor("#EDE0C8"))
            textSize = 14f
            isChecked = Cfg.poolOptIn
        }
        poolCard.addView(poolSwitch)
        poolCard.addView(text("只上传：用户名 · 历史功德 · 最近 5 分钟敲击次数。不上传 GPS / Wi-Fi / 蓝牙 / 手机号。",
            11f, "#9B8564").apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT
            ).also { it.topMargin = dp(6f) }
        })
        tvPoolStat = text("池内状态加载中…", 11f, "#C9A96A").apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT
            ).also { it.topMargin = dp(6f) }
        }
        poolCard.addView(tvPoolStat)
        poolSwitch.setOnCheckedChangeListener { _, on ->
            if (on && !Cfg.poolOptIn) {
                Cfg.poolOptIn = true
                toast("已同意，正在加入匹配池…")
                syncPool()
            } else if (!on && Cfg.poolOptIn) {
                Cfg.poolOptIn = false
                toast("已退出匹配池并删除池内记录")
                Thread { runCatching {
                    val s = session; val k = key
                    if (s != null && k != null) Api.poolLeave(s, k)
                } }.start()
            }
        }
        root.addView(poolCard)
        loadPoolStat()

        val wear = card()
        wear.addView(text("当前穿戴", 12f, "#C9A96A", true))
        wear.addView(row("皮肤", ShopKit.name(Cfg.shopSkin).ifBlank { "经典檀木" }).apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT
            ).also { it.topMargin = dp(12f) }
        })
        wear.addView(row("天幕", ShopKit.name(Cfg.shopScene).ifBlank { "夜色" }).apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT
            ).also { it.topMargin = dp(10f) }
        })
        root.addView(wear)

        val gallery = card()
        gallery.addView(text("图鉴收集", 12f, "#C9A96A", true))
        catalogBox = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        gallery.addView(catalogBox.apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT
            ).also { it.topMargin = dp(10f) }
        })
        root.addView(gallery)

        root.addView(text("账号设置 · 改名 / 改密码", 11f, "#6B5B47").apply {
            gravity = Gravity.END
            setPadding(0, dp(6f), dp(4f), 0)
            setOnClickListener { showAccountMenu() }
        })
        return ScrollView(this).apply { addView(root) }
    }

    private fun loadCatalog() {
        val s = session
        val k = key
        if (s == null || k == null) { renderCatalog(null); return }
        Thread {
            val r = runCatching { ShopKit.parse(Api.shopCatalog(s, k)) }
            ui.post { renderCatalog(r.getOrNull()) }
        }.start()
    }

    private fun loadPoolStat() {
        val s = session
        val k = key
        if (s == null || k == null) { tvPoolStat.text = "未登录，不参与匹配池"; return }
        Thread {
            val r = runCatching { Api.poolStats(s, k) }
            ui.post {
                val d = r.getOrNull()
                if (d == null) { tvPoolStat.text = "池内状态暂不可用"; return@post }
                val open = d.optBoolean("uploadEnabled")
                tvPoolStat.text = if (!open) "管理员未开启上传，当前仅本地匹配"
                else "池内 ${d.optInt("members")} 人 · 最近 5 分钟共 ${d.optInt("totalLiveTaps")} 次敲击"
                if (Cfg.poolOptIn && open) syncPool()
            }
        }.start()
    }

    /** 上传只走 28443 的签名接口；功德值由服务端自己算，客户端不报数。 */
    private fun syncPool() {
        val s = session ?: return
        val k = key ?: return
        Thread { runCatching { Api.poolContribute(s, k) } }.start()
    }

    private fun renderCatalog(st: ShopKit.State?) {
        catalogBox.removeAllViews()
        for ((id, label) in ShopKit.cats) {
            val all = st?.items?.filter { it.cat == id } ?: emptyList()
            val got = all.count { it.owned }
            val full = all.isNotEmpty() && got == all.size
            val value = when {
                st == null -> "读取中…"
                full -> "✓ 已集齐"
                else -> "$got / ${all.size}"
            }
            val line = LinearLayout(this).apply {
                orientation = LinearLayout.HORIZONTAL
                gravity = Gravity.CENTER_VERTICAL
                setPadding(dp(2f), dp(9f), dp(2f), dp(9f))
                addView(text(label, 14f, "#EDE0C8").apply { layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f) })
                addView(text(value, 13f, if (full) "#8FD48A" else "#C9A96A"))
                setOnClickListener {
                    if (st == null) { toast("图鉴还没加载好"); return@setOnClickListener }
                    startActivity(android.content.Intent(this@ProfileActivity, ShopActivity::class.java)
                        .putExtra("cat", id))
                }
            }
            catalogBox.addView(line)
        }
    }

    private fun toast(msg: String) = Toast.makeText(this, msg, Toast.LENGTH_SHORT).show()

    private fun showAccountMenu() {
        Sheet.pick(this, "账号设置", listOf("修改用户名", "修改密码"), -1) { i ->
            when (i) {
                0 -> changeName()
                1 -> changePwd()
            }
        }
    }

    private fun changeName() {
        val s = session ?: return
        val k = key ?: return
        val et = android.widget.EditText(this).apply {
            setText(s.username)
            setSelection(s.username.length)
        }
        androidx.appcompat.app.AlertDialog.Builder(this)
            .setTitle("修改用户名")
            .setMessage("2-32 位字母/数字/下划线/点/横线")
            .setView(et)
            .setNegativeButton("取消", null)
            .setPositiveButton("保存") { _, _ ->
                val name = et.text.toString().trim()
                if (name.isEmpty()) return@setPositiveButton
                Thread {
                    val r = runCatching { Api.setUsername(s, k, name) }
                    ui.post {
                        r.onSuccess {
                            SessionStore.save(Session(name, s.token, s.expiresAt))
                            Cfg.lastUser = name
                            toast("用户名已改成 $name")
                            recreate()
                        }.onFailure { e -> toast(if (e is ApiException) e.message else "改名失败") }
                    }
                }.start()
            }.show()
    }

    private fun changePwd() {
        val s = session ?: return
        val k = key ?: return
        val box = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            val pad = dp(18f)
            setPadding(pad, pad / 2, pad, 0)
        }
        val code = android.widget.EditText(this).apply {
            hint = "短信验证码"
            inputType = android.text.InputType.TYPE_CLASS_NUMBER
        }
        val pwd = android.widget.EditText(this).apply {
            hint = "新密码（字母+数字，8-32 位）"
            inputType = android.text.InputType.TYPE_CLASS_TEXT or
                android.text.InputType.TYPE_TEXT_VARIATION_PASSWORD
        }
        val sendKey = "pwd_change"
        var cd: SmsCountdown.Handle? = null
        val send = TextView(this).apply {
            text = "获取验证码（发到绑定手机号）"
            setTextColor(Color.parseColor("#C9A96A"))
            setPadding(0, dp(10f), 0, 0)
            setOnClickListener {
                if (SmsCountdown.remaining(this@ProfileActivity, sendKey) > 0) return@setOnClickListener
                text = "发送中…"
                Thread {
                    val r = runCatching { Api.pwdSend(s, k) }
                    ui.post {
                        r.onSuccess {
                            SmsCountdown.mark(this@ProfileActivity, sendKey)
                            cd?.refresh()
                        }.onFailure { e ->
                            cd?.refresh()
                            toast(if (e is ApiException) e.message else "发送失败")
                        }
                    }
                }.start()
            }
        }
        box.addView(code); box.addView(pwd); box.addView(send)
        cd = SmsCountdown.bind(send, { sendKey }, "获取验证码（发到绑定手机号）")
        androidx.appcompat.app.AlertDialog.Builder(this)
            .setOnDismissListener { cd?.cancel() }
            .setTitle("修改密码")
            .setView(box)
            .setNegativeButton("取消", null)
            .setPositiveButton("保存") { _, _ ->
                val c = code.text.toString().trim()
                val p = pwd.text.toString()
                if (c.length != 6) { toast("验证码是 6 位"); return@setPositiveButton }
                Thread {
                    val r = runCatching { Api.pwdChange(s, k, c, p) }
                    ui.post {
                        r.onSuccess { toast("密码已修改，下次用新密码登录") }
                            .onFailure { e -> toast(if (e is ApiException) e.message else "修改失败") }
                    }
                }.start()
            }.show()
    }
}
