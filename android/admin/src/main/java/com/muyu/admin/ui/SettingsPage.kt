package com.muyu.admin.ui

import android.widget.EditText
import android.widget.LinearLayout
import com.muyu.admin.net.ApiException
import org.json.JSONObject

/**
 * 部署设置：登录方式 + 阿里云短信 AK。
 *
 * 和电脑后台「设置」页是同一套接口，两边改的是同一份 config.json。
 * 这里只负责把值传上去，能不能切到短信模式由服务端判断（AK 不齐会 400）。
 */
class SettingsPage(act: MainActivity) : BasePage(act) {

    private var mode = "sms"
    private lateinit var akIn: EditText
    private lateinit var secretIn: EditText
    private lateinit var signIn: EditText
    private lateinit var tplIn: EditText
    private lateinit var appIn: EditText
    private lateinit var phoneIn: EditText
    private lateinit var tvHint: android.widget.TextView
    private lateinit var cliHint: android.widget.TextView

    override fun refresh() {
        clear()
        body.addView(Ui.title(act, "部署设置"))
        body.addView(Ui.label(act, "改完立即生效，客户端下次打开登录页就会跟着切换"))

        // ---- 登录方式 ----
        body.addView(Ui.section(act, "登录方式"))
        val mc = Ui.card(act)
        val row = LinearLayout(act).apply { orientation = LinearLayout.HORIZONTAL }
        val bAct = Ui.button(act, "激活码登录")
        val bSms = Ui.button(act, "手机验证码登录")
        row.addView(bAct, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
        row.addView(Ui.hgap(act, 10f))
        row.addView(bSms, LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f))
        mc.addView(row)
        mc.addView(Ui.vgap(act, 8f))
        tvHint = Ui.label(act, "加载中…")
        mc.addView(tvHint)
        bAct.setOnClickListener { switchMode("activation") }
        bSms.setOnClickListener { switchMode("sms") }
        body.addView(mc)

        // ---- 短信 AK ----
        body.addView(Ui.section(act, "阿里云短信（PNVS）"))
        val sc = Ui.card(act)
        sc.addView(Ui.label(act, "AccessKeyId"))
        akIn = Ui.input(act, "LTAI...")
        sc.addView(akIn)
        sc.addView(Ui.vgap(act, 8f))
        sc.addView(Ui.label(act, "AccessKeySecret（留空表示不修改）"))
        secretIn = Ui.input(act, "只写不读", password = true)
        sc.addView(secretIn)
        sc.addView(Ui.vgap(act, 8f))
        sc.addView(Ui.label(act, "短信签名"))
        signIn = Ui.input(act, "控制台审核通过的签名")
        sc.addView(signIn)
        sc.addView(Ui.vgap(act, 8f))
        sc.addView(Ui.label(act, "模板编号 / SdkAppId"))
        tplIn = Ui.input(act, "模板编号，例如 100001")
        sc.addView(tplIn)
        sc.addView(Ui.vgap(act, 6f))
        appIn = Ui.input(act, "号码认证服务应用 ID")
        sc.addView(appIn)
        sc.addView(Ui.vgap(act, 10f))
        sc.addView(Ui.button(act, "保存设置", primary = true).also { b ->
            b.setOnClickListener { saveSettings() }
        })
        body.addView(sc)

        // ---- 测试短信 ----
        body.addView(Ui.section(act, "测试短信"))
        val tc = Ui.card(act)
        phoneIn = Ui.input(act, "接收测试短信的手机号")
        tc.addView(phoneIn)
        tc.addView(Ui.vgap(act, 8f))
        tc.addView(Ui.button(act, "发送测试短信").also { b ->
            b.setOnClickListener { sendTest() }
        })
        body.addView(tc)

        // ---- 客户端安装包（与电脑后台同一接口，这里做状态展示 + 复制地址）----
        body.addView(Ui.section(act, "客户端安装包"))
        val cc = Ui.card(act)
        cc.addView(Ui.label(act, "开源版不提供成品 APK，由每套部署自己生成"))
        cc.addView(Ui.vgap(act, 6f))
        cliHint = Ui.label(act, "检查模板…")
        cc.addView(cliHint)
        cc.addView(Ui.vgap(act, 8f))
        cc.addView(Ui.button(act, "复制服务器地址").also { b ->
            b.setOnClickListener {
                val v = (cliHint.tag as? String).orEmpty()
                if (v.isEmpty()) { post("还没有拿到服务器地址"); return@setOnClickListener }
                val cm = act.getSystemService(android.content.Context.CLIPBOARD_SERVICE)
                        as android.content.ClipboardManager
                cm.setPrimaryClip(android.content.ClipData.newPlainText("server", v))
                post("已复制：" + v)
            }
        })
        cc.addView(Ui.vgap(act, 6f))
        cc.addView(Ui.label(act, "打包含 APK 的完整安装包，请在电脑后台「设置」页操作"))
        body.addView(cc)

        loadSettings()
        loadClientInfo()
    }

    private fun loadClientInfo() {
        act.run({ act.api().get("/mapi/client/info") }) { r ->
            r.onSuccess { d ->
                val base = d.optString("baseUrl")
                val ready = d.optBoolean("ready")
                cliHint.tag = base
                cliHint.text = (if (ready) "模板就绪（" + (d.optLong("size") / 1048576) + " MB）" else "服务端缺少 APK 模板")
                if (base.isNotEmpty()) cliHint.text = cliHint.text.toString() + "\n服务器：" + base
            }.onFailure { e ->
                cliHint.text = "加载失败：" + (if (e is ApiException) e.message else "网络错误")
            }
        }
    }

    private fun loadSettings() {
        act.run({ act.api().get("/mapi/settings") }) { r ->
            r.onSuccess { d ->
                mode = d.optString("mode", "sms")
                val s = d.optJSONObject("sms") ?: JSONObject()
                akIn.setText(s.optString("access_key_id"))
                signIn.setText(s.optString("sign_name"))
                tplIn.setText(s.optString("template_code"))
                appIn.setText(s.optString("sdk_app_id"))
                secretIn.setText("")
                secretIn.hint = if (s.optBoolean("access_key_secret_set")) "已设置，留空不改" else "未设置"
                paint(d.optBoolean("smsReady"))
            }.onFailure { e ->
                tvHint.text = "加载失败：" + (if (e is ApiException) e.message else "网络错误")
            }
        }
    }

    private fun paint(smsReady: Boolean) {
        tvHint.text = (if (mode == "sms") "当前：手机验证码登录" else "当前：激活码登录") +
                (if (smsReady) " · 短信 AK 已就绪" else " · 短信 AK 未就绪")
    }

    private fun switchMode(target: String) {
        act.run({ act.api().post("/mapi/settings", JSONObject().put("mode", target)) }) { r ->
            r.onSuccess { d ->
                mode = d.optString("mode", target)
                post(if (mode == "sms") "已切换为手机验证码登录" else "已切换为激活码登录")
                loadSettings()
            }.onFailure { e ->
                post(if (e is ApiException) e.message else "切换失败")
            }
        }
    }

    private fun saveSettings() {
        val sms = JSONObject()
        sms.put("access_key_id", akIn.text.toString().trim())
        sms.put("sign_name", signIn.text.toString().trim())
        sms.put("template_code", tplIn.text.toString().trim())
        sms.put("sdk_app_id", appIn.text.toString().trim())
        val secret = secretIn.text.toString().trim()
        if (secret.isNotEmpty()) sms.put("access_key_secret", secret)
        val bodyObj = JSONObject().put("mode", mode).put("sms", sms)
        act.run({ act.api().post("/mapi/settings", bodyObj) }) { r ->
            r.onSuccess { d ->
                secretIn.setText("")
                post("设置已保存")
                paint(d.optBoolean("smsReady"))
                loadSettings()
            }.onFailure { e ->
                post(if (e is ApiException) e.message else "保存失败")
            }
        }
    }

    private fun sendTest() {
        val phone = phoneIn.text.toString().trim()
        if (phone.isEmpty()) { post("先填测试手机号"); return }
        act.run({
            act.api().post("/mapi/settings/test-sms", JSONObject().put("phone", phone))
        }) { r ->
            r.onSuccess { post("短信已发出，请查收") }
                .onFailure { e -> post(if (e is ApiException) e.message else "发送失败") }
        }
    }
}
