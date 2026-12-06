package com.muyu.admin.ui

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.view.Gravity
import android.view.ViewGroup
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import com.muyu.admin.net.ApiException
import org.json.JSONArray
import org.json.JSONObject

/**
 * 用户意见反馈：列表 + 详情（文字、截图、视频说明）、标记已处理。
 *
 * 附件是后台专属资源（要令牌 + 签名），所以图片由 Api.getBytes 取字节后解码显示，
 * 不能直接给 ImageView 一个 URL。视频不在手机端内联播放，给出大小与提示，
 * 需要看片请到网页后台（那边支持 Range 播放）。
 */
class FeedbackPage(act: MainActivity) : BasePage(act) {

    private val statusText = mapOf("new" to "待处理", "read" to "已读", "done" to "已处理")
    private val statusColor = mapOf("new" to Ui.RED, "read" to Ui.GOLD, "done" to Ui.GREEN)

    private fun fmtTime(ts: Long): String {
        if (ts <= 0) return "—"
        val d = java.util.Date(ts * 1000)
        val f = java.text.SimpleDateFormat("MM-dd HH:mm", java.util.Locale.CHINA)
        return f.format(d)
    }

    private fun fmtSize(n: Long): String = when {
        n < 1024 -> "$n B"
        n < 1024 * 1024 -> String.format(java.util.Locale.CHINA, "%.1f KB", n / 1024.0)
        else -> String.format(java.util.Locale.CHINA, "%.1f MB", n / 1024.0 / 1024.0)
    }

    override fun refresh() {
        clear()
        body.addView(Ui.title(act, "用户反馈"))
        val head = Ui.card(act)
        head.addView(Ui.label(act, "用户提交的问题描述与截图。附件由服务端校验文件头后保存，只读展示。"))
        head.addView(Ui.vgap(act, 8f))
        head.addView(Ui.button(act, "刷新列表", primary = true).also { b ->
            b.setOnClickListener { refresh() }
        })
        body.addView(head)

        val hint = Ui.section(act, "加载中…")
        body.addView(hint)
        act.run({ act.api().get("/mapi/feedback/list", act.api().query("limit" to 100)) }) { r ->
            r.onSuccess { d ->
                val items = d.optJSONArray("items") ?: JSONArray()
                hint.text = "共 ${items.length()} 条"
                if (items.length() == 0) {
                    body.addView(Ui.card(act).apply {
                        addView(Ui.label(act, "还没有用户反馈"))
                    })
                    return@onSuccess
                }
                for (i in 0 until items.length()) {
                    val it = items.optJSONObject(i) ?: continue
                    body.addView(rowCard(it))
                }
            }.onFailure { e ->
                hint.text = "加载失败"
                body.addView(Ui.card(act).apply {
                    addView(Ui.label(act, if (e is ApiException) e.message else "网络错误"))
                })
            }
        }
    }

    private fun rowCard(it: JSONObject): LinearLayout {
        val id = it.optInt("id")
        val st = it.optString("status", "new")
        val imgs = it.optJSONArray("images") ?: JSONArray()
        val vids = it.optJSONArray("videos") ?: JSONArray()
        val c = Ui.card(act)
        val top = LinearLayout(act).apply { orientation = LinearLayout.HORIZONTAL }
        top.addView(Ui.tv(act, "#$id", 13f, Ui.GOLD, mono = true))
        top.addView(Ui.hgap(act, 8f))
        top.addView(Ui.tv(act, it.optString("username", "—"), 13f, Ui.TEXT), LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        top.addView(Ui.badge(act, statusText[st] ?: st, statusColor[st] ?: Ui.MUTED))
        c.addView(top)
        c.addView(Ui.vgap(act, 6f))
        c.addView(Ui.label(act, fmtTime(it.optLong("createdAt")) +
                " · 图 ${imgs.length()}" + if (vids.length() > 0) " · 视频 ${vids.length()}" else ""))
        c.addView(Ui.vgap(act, 6f))
        c.addView(Ui.tv(act, it.optString("preview"), 14f, Ui.TEXT).apply {
            maxLines = 2
        })
        c.addView(Ui.vgap(act, 10f))
        c.addView(Ui.button(act, "查看详情").also { b ->
            b.setOnClickListener { openDetail(id) }
        })
        return c
    }

    private fun openDetail(id: Int) {
        act.run({ act.api().get("/mapi/feedback/detail", act.api().query("id" to id)) }) { r ->
            r.onSuccess { d ->
                val item = d.optJSONObject("item") ?: return@onSuccess
                showDetail(item)
            }.onFailure { e ->
                post(if (e is ApiException) e.message else "打开失败")
            }
        }
    }

    private fun showDetail(item: JSONObject) {
        val id = item.optInt("id")
        val st = item.optString("status", "new")
        val root = LinearLayout(act).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(Ui.dp(act, 14f), Ui.dp(act, 10f), Ui.dp(act, 14f), Ui.dp(act, 14f))
        }
        root.addView(Ui.label(act, fmtTime(item.optLong("createdAt")) +
                " · IP " + item.optString("ip", "—") +
                " · 客户端 " + item.optString("appVer", "—").ifEmpty { "—" }))
        root.addView(Ui.vgap(act, 8f))

        // 正文：纯文本展示（服务端已按纯文本存，这里也不会解释 HTML）
        root.addView(Ui.tv(act, item.optString("text"), 15f, Ui.TEXT).apply {
            setLineSpacing(Ui.dp(act, 4f).toFloat(), 1f)
        })

        val imgs = item.optJSONArray("images") ?: JSONArray()
        if (imgs.length() > 0) {
            root.addView(Ui.vgap(act, 12f))
            root.addView(Ui.section(act, "截图"))
            for (i in 0 until imgs.length()) {
                val f = imgs.optJSONObject(i) ?: continue
                val name = f.optString("f")
                val iv = ImageView(act).apply {
                    adjustViewBounds = true
                    scaleType = ImageView.ScaleType.FIT_CENTER
                    setBackgroundColor(0xFF120F0C.toInt())
                    contentDescription = name
                }
                root.addView(iv, LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.MATCH_PARENT, Ui.dp(act, 200f)))
                root.addView(Ui.label(act, "$name · ${fmtSize(f.optLong("n"))}"))
                act.run({
                    act.api().getBytes("/mapi/feedback/file" +
                            act.api().query("id" to id, "f" to name))
                }) { r2 ->
                    r2.onSuccess { bytes ->
                        val bmp: Bitmap? = BitmapFactory.decodeByteArray(bytes, 0, bytes.size)
                        if (bmp != null) iv.setImageBitmap(bmp)
                    }.onFailure {
                        iv.contentDescription = "图片加载失败"
                    }
                }
            }
        }

        val vids = item.optJSONArray("videos") ?: JSONArray()
        if (vids.length() > 0) {
            root.addView(Ui.vgap(act, 12f))
            root.addView(Ui.section(act, "视频"))
            for (i in 0 until vids.length()) {
                val f = vids.optJSONObject(i) ?: continue
                root.addView(Ui.label(act, "已上传 MP4 · ${fmtSize(f.optLong("n"))}。播放/下载请到网页后台。"))
            }
        }

        val actions = LinearLayout(act).apply {
            orientation = LinearLayout.HORIZONTAL
            gravity = Gravity.END
        }
        if (st != "done") {
            actions.addView(Ui.button(act, "标记已处理", primary = true).also { b ->
                b.setOnClickListener {
                    act.run({
                        act.api().post("/mapi/feedback/status",
                            JSONObject().put("id", id).put("status", "done"))
                    }) { r ->
                        r.onSuccess {
                            post("已标记处理")
                            dialog?.dismiss()
                            refresh()
                        }.onFailure { e ->
                            post(if (e is ApiException) e.message else "操作失败")
                        }
                    }
                }
            })
            actions.addView(Ui.hgap(act, 10f))
        }
        actions.addView(Ui.button(act, "关闭").also { b ->
            b.setOnClickListener { dialog?.dismiss() }
        })
        root.addView(Ui.vgap(act, 14f))
        root.addView(actions)

        dialog = android.app.AlertDialog.Builder(act)
            .setTitle("反馈 #$id · ${item.optString("username", "")}")
            .setView(android.widget.ScrollView(act).apply { addView(root) })
            .create()
        dialog?.show()
    }

    private var dialog: android.app.AlertDialog? = null
}
