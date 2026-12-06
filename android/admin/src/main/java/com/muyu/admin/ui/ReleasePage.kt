package com.muyu.admin.ui

import android.app.Activity
import android.content.Intent
import android.net.Uri
import android.provider.OpenableColumns
import android.view.Gravity
import android.view.ViewGroup
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView
import com.muyu.admin.net.ApiException
import org.json.JSONObject

/** 发布：看当前版本、传 APK、推送给客户端。 */
class ReleasePage(act: MainActivity) : BasePage(act) {

    private lateinit var tvFile: TextView
    private lateinit var edCode: EditText
    private lateinit var edName: EditText
    private lateinit var edNotes: EditText
    private lateinit var btnPick: TextView
    private lateinit var btnPublish: TextView
    private var picked: Uri? = null
    private var pickedName = ""

    private val pickReq = 0x51

    override fun refresh() {
        clear()
        act.run({ act.api().get("/mapi/summary") }) { r ->
            r.onSuccess { d -> render(d) }
                .onFailure { e ->
                    body.addView(Ui.tv(act, "加载失败：${(e as? ApiException)?.message ?: e.message}",
                        13f, Ui.RED))
                }
        }
    }

    private fun render(d: JSONObject) {
        clear()
        val release = d.optJSONObject("release")
        val push = d.optJSONObject("push")

        body.addView(Ui.title(act, "当前版本"))
        val c = Ui.card(act)
        if (release == null || release.optInt("versionCode") <= 0) {
            c.addView(Ui.tv(act, "还没有发布过安装包", 12f, Ui.MUTED))
        } else {
            c.addView(Ui.kv(act, "版本",
                "v${release.optString("versionName")}（${release.optInt("versionCode")}）", Ui.GOLD))
            c.addView(Ui.vgap(act, 6f))
            c.addView(Ui.kv(act, "大小",
                "%.2f MB".format(release.optLong("size") / 1024.0 / 1024.0)))
            c.addView(Ui.vgap(act, 6f))
            c.addView(Ui.kv(act, "发布", Ui.fmtFull(release.optLong("publishedAt"))))
            c.addView(Ui.vgap(act, 6f))
            c.addView(Ui.kv(act, "签名 CN", release.optString("signer").ifBlank { "—" },
                if (release.optString("signer").isNotBlank()) Ui.GREEN else Ui.RED))
            c.addView(Ui.vgap(act, 6f))
            c.addView(Ui.kv(act, "SH-256", release.optString("sha256").take(24) + "…"))
            c.addView(Ui.vgap(act, 6f))
            c.addView(Ui.kv(act, "安全结论",
                release.optString("securityVerdict") + "（风险分 " +
                        release.optInt("riskScore") + "）"))
        }
        body.addView(c)

        // ---- 推送 ----
        body.addView(Ui.section(act, "推送更新"))
        val pc = Ui.card(act)
        if (push != null && push.optInt("versionCode") > 0) {
            pc.addView(Ui.kv(act, "上次推送",
                "v${push.optString("versionName")} · 第 ${push.optInt("round")} 轮 · " +
                        Ui.fmtTime(push.optLong("at")), Ui.TEXT))
            pc.addView(Ui.vgap(act, 10f))
        }
        val edMsg = Ui.input(act, "提示文案（可空）")
        pc.addView(edMsg)
        pc.addView(Ui.vgap(act, 8f))
        val cbForce = CheckBox(act).apply {
            text = "强制更新（客户端不能点「以后再说」）"
            setTextColor(Ui.TEXT)
            textSize = 12f
            buttonTintList = android.content.res.ColorStateList.valueOf(Ui.RED)
            setPadding(0, 0, 0, 0)
        }
        pc.addView(cbForce)
        pc.addView(Ui.vgap(act, 10f))
        pc.addView(Ui.actionBar(act,
            Ui.button(act, "推送最新版本", primary = true).also { b ->
                b.setOnClickListener {
                    push(JSONObject().put("message", edMsg.text.toString().trim())
                        .put("force", cbForce.isChecked), "已推送")
                }
            },
            Ui.button(act, "再推一次").also { b ->
                b.setOnClickListener {
                    push(JSONObject().put("action", "reuse").put("reuse", true)
                        .put("message", edMsg.text.toString().trim())
                        .put("force", cbForce.isChecked), "已重新推送")
                }
            },
            Ui.button(act, "撤回推送").also { b ->
                b.setTextColor(Ui.RED)
                b.setOnClickListener {
                    push(JSONObject().put("action", "clear"), "已撤回推送")
                }
            }
        ))
        body.addView(pc)

        // ---- 发布 APK ----
        body.addView(Ui.section(act, "发布新安装包"))
        val uc = Ui.card(act)
        body.addView(Ui.tv(act,
            "手机上直接选 APK 文件上传；服务端会做签名核验与安全检测，" +
                    "不通过就不会替换线上文件。", 11f, Ui.MUTED).apply {
            setPadding(0, 0, 0, Ui.dp(act, 10f))
        })
        tvFile = Ui.tv(act, "未选择文件", 12f, Ui.MUTED)
        uc.addView(tvFile)
        uc.addView(Ui.vgap(act, 10f))
        btnPick = Ui.button(act, "选择 APK")
        btnPick.setOnClickListener { pickApk() }
        uc.addView(btnPick)
        uc.addView(Ui.vgap(act, 12f))
        uc.addView(Ui.label(act, "版本号（versionCode，必须大于当前）"))
        val suggest = (release?.optInt("versionCode") ?: 0) + 1
        edCode = Ui.input(act, "如 $suggest").apply { setText(suggest.toString()) }
        uc.addView(edCode)
        uc.addView(Ui.vgap(act, 10f))
        uc.addView(Ui.label(act, "版本名（如 2.4.0）"))
        edName = Ui.input(act, "如 2.4.0")
        uc.addView(edName)
        uc.addView(Ui.vgap(act, 10f))
        uc.addView(Ui.label(act, "更新说明（客户端弹窗里显示）"))
        edNotes = Ui.input(act, "这次改了什么")
        edNotes.maxLines = 4
        edNotes.isSingleLine = false
        edNotes.inputType = android.text.InputType.TYPE_CLASS_TEXT or
                android.text.InputType.TYPE_TEXT_FLAG_MULTI_LINE
        uc.addView(edNotes)
        uc.addView(Ui.vgap(act, 12f))
        btnPublish = Ui.button(act, "上传并发布", primary = true)
        btnPublish.setOnClickListener { publish() }
        uc.addView(btnPublish)
        body.addView(uc)

        // ---- 推送历史 ----
        val history = d.optJSONArray("pushHistory")
        if (history != null && history.length() > 0) {
            body.addView(Ui.section(act, "推送历史"))
            val hc = Ui.card(act)
            for (i in history.length() - 1 downTo 0) {
                val p = history.optJSONObject(i) ?: continue
                if (hc.childCount > 0) hc.addView(Ui.divider(act))
                val row = Ui.row(act)
                row.gravity = Gravity.CENTER_VERTICAL
                row.addView(Ui.tv(act, "v" + p.optString("versionName"), 12f, Ui.TEXT),
                    LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
                if (p.optBoolean("force")) row.addView(Ui.badge(act, "强制", Ui.RED))
                row.addView(Ui.hgap(act, 8f))
                row.addView(Ui.tv(act, Ui.fmtTime(p.optLong("at")), 11f, Ui.MUTED))
                hc.addView(row)
                val m = p.optString("message")
                if (m.isNotBlank()) {
                    hc.addView(Ui.tv(act, m, 11f, Ui.MUTED)
                        .apply { setPadding(0, Ui.dp(act, 3f), 0, 0) })
                }
            }
            body.addView(hc)
        }
    }

    private fun push(bodyJson: JSONObject, okMsg: String) {
        act.run({ act.api().post("/mapi/push", bodyJson) }) { r ->
            r.onSuccess { post(okMsg); refresh() }
                .onFailure { e -> post((e as? ApiException)?.message ?: "推送失败") }
        }
    }

    private fun pickApk() {
        val i = Intent(Intent.ACTION_OPEN_DOCUMENT)
        i.addCategory(Intent.CATEGORY_OPENABLE)
        i.type = "*/*"
        i.putExtra(Intent.EXTRA_MIME_TYPES, arrayOf(
            "application/vnd.android.package-archive", "application/octet-stream"))
        act.startActivityForResult(i, pickReq)
    }

    fun onPicked(uri: Uri?) {
        if (uri == null) return
        val name = runCatching {
            act.contentResolver.query(uri, null, null, null, null)?.use { c ->
                val idx = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
                if (idx >= 0 && c.moveToFirst()) c.getString(idx) else null
            }
        }.getOrNull() ?: "apk"
        val size = runCatching {
            act.contentResolver.query(uri, null, null, null, null)?.use { c ->
                val idx = c.getColumnIndex(OpenableColumns.SIZE)
                if (idx >= 0 && c.moveToFirst()) c.getLong(idx) else 0L
            }
        }.getOrNull() ?: 0L
        picked = uri
        pickedName = name
        tvFile.text = "$name（%.2f MB）".format(size / 1024.0 / 1024.0)
        tvFile.setTextColor(Ui.TEXT)
        btnPick.text = "重新选择"
    }

    private fun publish() {
        val uri = picked ?: run { post("先选一个 APK 文件"); return }
        val code = edCode.text.toString().trim().toIntOrNull()
        val name = edName.text.toString().trim()
        if (code == null || code <= 0) { post("版本号必须是正整数"); return }
        if (name.isBlank()) { post("请填版本名"); return }
        btnPublish.isEnabled = false
        btnPublish.text = "上传中…"
        act.run({
            val bytes = act.contentResolver.openInputStream(uri)?.use { it.readBytes() }
                ?: throw IllegalStateException("读不到文件")
            if (bytes.size > 32 * 1024 * 1024) throw IllegalStateException("文件超过 32MB")
            act.api().postRaw(
                "/mapi/publish",
                act.api().query("code" to code, "name" to name,
                    "notes" to edNotes.text.toString().trim()),
                bytes, "application/vnd.android.package-archive")
        }) { r ->
            btnPublish.isEnabled = true
            btnPublish.text = "上传并发布"
            r.onSuccess { d ->
                val rel = d.optJSONObject("release") ?: JSONObject()
                post("已发布 v${rel.optString("versionName")}（${rel.optInt("versionCode")}）")
                picked = null
                refresh()
            }.onFailure { e ->
                post((e as? ApiException)?.message ?: (e.message ?: "发布失败"))
            }
        }
    }
}
