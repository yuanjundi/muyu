package com.muyu.admin.ui

import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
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
    private lateinit var tvHint: TextView
    private lateinit var poolUpload: CheckBox
    private lateinit var poolAccept: CheckBox
    private lateinit var tvPoolHint: TextView
    private lateinit var cliHint: android.widget.TextView
    private var serverBase = ""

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

        // ---- 全网匹配池 ----
        body.addView(Ui.section(act, "全网匹配池"))
        val pc = Ui.card(act)
        pc.addView(Ui.label(act, "上传用户名、历史功德、最近 5 分钟敲击和 IP 归属省份；不上传 GPS/Wi-Fi/蓝牙"))
        poolUpload = CheckBox(act).apply { text = "允许客户端上传至匹配池" }
        poolAccept = CheckBox(act).apply { text = "接收其它部署上传的数据" }
        pc.addView(poolUpload)
        pc.addView(poolAccept)
        tvPoolHint = Ui.label(act, "加载中…")
        pc.addView(tvPoolHint)
        pc.addView(Ui.button(act, "保存匹配池设置", primary = true).also { b ->
            b.setOnClickListener { savePool() }
        })
        body.addView(pc)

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

        // ---- 客户端安装包（与电脑后台同一接口，这里能直接下载）----
        body.addView(Ui.section(act, "客户端安装包"))
        val cc = Ui.card(act)
        cc.addView(Ui.label(act, "开源版不提供成品 APK，由每套部署自己生成"))
        cc.addView(Ui.vgap(act, 6f))
        cliHint = Ui.label(act, "检查模板…")
        cc.addView(cliHint)
        cc.addView(Ui.vgap(act, 8f))
        cc.addView(Ui.button(act, "下载通用安装包").also { b ->
            b.setOnClickListener { downloadClient("universal") }
        })
        cc.addView(Ui.vgap(act, 6f))
        cc.addView(Ui.button(act, "编译并下载（需装模块）").also { b ->
            b.setOnClickListener { downloadClient("compile", "app") }
        })
        cc.addView(Ui.vgap(act, 6f))
        cc.addView(Ui.button(act, "编译管理端（地址内置）").also { b ->
            b.setOnClickListener { downloadClient("compile", "admin") }
        })
        cc.addView(Ui.vgap(act, 6f))
        cc.addView(Ui.label(act, "通用包：装完在登录页填地址。编译版：地址已内置，装完直接登录（要先在后台装编译模块，首次几分钟）"))
        cc.addView(Ui.vgap(act, 6f))
        cc.addView(Ui.label(act, "下载后可直接分享给别人；也可用文件管理器在 Android/data 下取"))
        body.addView(cc)

        loadSettings()
        loadClientInfo()
    }

    /** 通用包 / 编译版都走同一个接口，靠 mode + target 区分。 */
    private fun downloadClient(mode: String, target: String = "app") {
        val base = serverBase
        if (base.isEmpty()) {
            post("还没拿到服务器地址，先下拉刷新")
            return
        }
        val what = if (target == "admin") "管理端" else "客户端"
        post(if (mode == "universal") "正在下载通用" + what + "…"
             else "正在编译" + what + "，可能要几分钟…")
        Thread {
            try {
                val q = "?base=" + java.net.URLEncoder.encode(base, "UTF-8") +
                        "&mode=" + mode + "&target=" + target
                val bytes = act.api().getBytes("/mapi/client/download" + q)
                val dir = java.io.File(
                        act.getExternalFilesDir(android.os.Environment.DIRECTORY_DOWNLOADS), "")
                dir.mkdirs()
                val f = java.io.File(dir, "muyu-" + target + "-" + mode + ".zip")
                f.writeBytes(bytes)
                act.runOnUiThread {
                    post("已保存 " + f.name + "（" + (bytes.size / 1048576) + " MB）")
                    shareFile(f)
                }
            } catch (e: Exception) {
                val msg = if (e is ApiException) e.message else (e.message ?: e.javaClass.simpleName)
                act.runOnUiThread { post("失败：" + msg) }
            }
        }.start()
    }

    private fun shareFile(f: java.io.File) {
        try {
            val uri = androidx.core.content.FileProvider.getUriForFile(
                    act, act.packageName + ".fileprovider", f)
            val i = android.content.Intent(android.content.Intent.ACTION_SEND)
            i.type = "application/zip"
            i.putExtra(android.content.Intent.EXTRA_STREAM, uri)
            i.addFlags(android.content.Intent.FLAG_GRANT_READ_URI_PERMISSION)
            act.startActivity(android.content.Intent.createChooser(i, "发送安装包"))
        } catch (e: Exception) {
            post("已保存，可从文件管理器取：\n" + f.absolutePath)
        }
    }

    private fun loadClientInfo() {
        act.run({ act.api().get("/mapi/client/info") }) { r ->
            r.onSuccess { d ->
                val base = d.optString("baseUrl")
                val ready = d.optBoolean("ready")
                serverBase = base
                val mod = d.optJSONObject("module")
                val installed = mod?.optBoolean("installed") ?: false
                cliHint.text = buildString {
                    append(if (ready) "模板就绪（" + (d.optLong("size") / 1048576) + " MB）"
                           else "服务端缺少 APK 模板")
                    append(if (installed) " · 编译模块已装" else " · 未装编译模块（只能下通用包）")
                    if (base.isNotEmpty()) append("\n服务器：" + base)
                }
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
                poolUpload.isChecked = d.optBoolean("uploadEnabled")
                poolAccept.isChecked = d.optBoolean("acceptEnabled")
                tvPoolHint.text = "池内 ${d.optInt("members")} 人 · 合计 ${d.optInt("totalMerit")} 功德"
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

    private fun savePool() {
        val pool = JSONObject()
            .put("uploadEnabled", poolUpload.isChecked)
            .put("acceptEnabled", poolAccept.isChecked)
        act.run({ act.api().post("/mapi/settings", JSONObject().put("pool", pool)) }) { r ->
            r.onSuccess { post("匹配池设置已保存"); loadSettings() }
                .onFailure { e -> post(if (e is ApiException) e.message else "保存失败") }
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
