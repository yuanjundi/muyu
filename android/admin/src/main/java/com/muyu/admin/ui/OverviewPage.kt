package com.muyu.admin.ui

import android.content.Context
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.RectF
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.LinearLayout
import com.muyu.admin.net.ApiException
import org.json.JSONObject

/** 概览：账号、在线、敲击、14 天曲线、版本分布、最近推送。 */
class OverviewPage(act: MainActivity) : BasePage(act) {

    override fun refresh() {
        clear()
        body.addView(Ui.tv(act, "正在读取…", 12f, Ui.MUTED))
        act.run({ act.api().get("/mapi/summary") }) { r ->
            clear()
            r.onSuccess { d -> render(d) }
                .onFailure { e ->
                    body.addView(Ui.tv(act, "加载失败：${msg(e)}", 13f, Ui.RED))
                }
        }
    }

    private fun msg(e: Throwable): String =
        (e as? ApiException)?.message ?: (e.message ?: "未知错误")

    private fun render(d: JSONObject) {
        val users = d.optJSONObject("users") ?: JSONObject()
        val taps = d.optJSONObject("taps") ?: JSONObject()

        // ---- 四宫格 ----
        val grid = LinearLayout(act).apply { orientation = LinearLayout.VERTICAL }
        grid.addView(statRow(
            stat("账号总数", users.optInt("total").toString(),
                "停用 ${users.optInt("total") - users.optInt("active")}"),
            stat("在线（5 分钟）", users.optInt("online5").toString(),
                "30 分钟 ${users.optInt("online30")} 人")
        ))
        grid.addView(Ui.vgap(act, 10f))
        grid.addView(statRow(
            stat("今日敲击", Ui.fmtNum(taps.optLong("today")), "本周 ${Ui.fmtNum(taps.optLong("week"))}"),
            stat("累计敲击", Ui.fmtNum(taps.optLong("total")),
                "在线设备 ${users.optInt("onlineDevices")}")
        ))
        body.addView(grid)

        // ---- 14 天曲线 ----
        body.addView(Ui.section(act, "近 14 天敲击"))
        val series = taps.optJSONArray("series")
        val values = ArrayList<Int>()
        if (series != null) for (i in 0 until series.length()) {
            // 服务端下发的是 [{date, taps}]；老版本可能直接给数字，两种都认，
            // 之前这里按数字读，`optInt` 对对象一律返回 0 —— 图表就整片空白。
            val o = series.optJSONObject(i)
            values.add(if (o != null) o.optInt("taps", 0) else series.optInt(i, 0))
        }
        val chart = BarChartView(act)
        chart.values = values
        body.addView(chart, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, Ui.dp(act, 108f)))

        // ---- 服务器 ----
        body.addView(Ui.section(act, "服务器"))
        val card = Ui.card(act)
        card.addView(Ui.kv(act, "版本", d.optString("version", "—"), Ui.GOLD))
        card.addView(Ui.vgap(act, 6f))
        card.addView(Ui.kv(act, "已运行", uptime(d.optLong("uptime"))))
        card.addView(Ui.vgap(act, 6f))
        card.addView(Ui.kv(act, "服务器时间", Ui.fmtFull(d.optLong("serverTime"))))
        card.addView(Ui.vgap(act, 6f))
        card.addView(Ui.kv(act, "公网地址", d.optString("publicUrl", "—")))
        body.addView(card)

        // ---- 版本分布 ----
        val versions = d.optJSONArray("versions")
        body.addView(Ui.section(act, "客户端版本分布"))
        val vcard = Ui.card(act)
        if (versions == null || versions.length() == 0) {
            vcard.addView(Ui.tv(act, "还没有客户端上报版本", 12f, Ui.MUTED))
        } else {
            for (i in 0 until versions.length()) {
                val v = versions.optJSONObject(i) ?: continue
                if (i > 0) vcard.addView(Ui.divider(act))
                vcard.addView(Ui.kv(act,
                    "v" + v.optString("app_version") + " · " + v.optInt("version_code"),
                    "${v.optInt("c")} 台", Ui.TEXT))
            }
        }
        body.addView(vcard)

        // ---- 活跃榜 ----
        val top = d.optJSONArray("top")
        body.addView(Ui.section(act, "今日最活跃"))
        val tcard = Ui.card(act)
        if (top == null || top.length() == 0) {
            tcard.addView(Ui.tv(act, "今天还没人敲", 12f, Ui.MUTED))
        } else {
            for (i in 0 until top.length()) {
                val u = top.optJSONObject(i) ?: continue
                if (i > 0) tcard.addView(Ui.divider(act))
                val row = Ui.row(act)
                row.gravity = Gravity.CENTER_VERTICAL
                row.addView(Ui.tv(act, u.optString("username"), 13f,
                    if (u.optBoolean("online")) Ui.TEXT else Ui.MUTED),
                    LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
                if (u.optBoolean("online")) row.addView(Ui.badge(act, "在线", Ui.GREEN))
                row.addView(Ui.hgap(act, 8f))
                row.addView(Ui.tv(act, "今日 ${Ui.fmtNum(u.optLong("today"))}", 12f, Ui.GOLD))
                tcard.addView(row)
            }
        }
        body.addView(tcard)

        // ---- 最近推送 ----
        val push = d.optJSONObject("push")
        body.addView(Ui.section(act, "最近一次推送"))
        val pcard = Ui.card(act)
        if (push == null || push.optInt("versionCode") <= 0) {
            pcard.addView(Ui.tv(act, "还没推送过版本", 12f, Ui.MUTED))
        } else {
            pcard.addView(Ui.kv(act, "版本",
                "v${push.optString("versionName")}（${push.optInt("versionCode")}）", Ui.GOLD))
            pcard.addView(Ui.vgap(act, 6f))
            pcard.addView(Ui.kv(act, "时间", Ui.fmtFull(push.optLong("at"))))
            pcard.addView(Ui.vgap(act, 6f))
            pcard.addView(Ui.kv(act, "强度",
                if (push.optBoolean("force")) "强制更新" else "可跳过",
                if (push.optBoolean("force")) Ui.RED else Ui.TEXT))
            pcard.addView(Ui.vgap(act, 6f))
            pcard.addView(Ui.kv(act, "已收到回执 / 已升级",
                "${push.optInt("acked", 0)} / ${push.optInt("upgraded", 0)} 台"))
            val m = push.optString("message")
            if (m.isNotBlank()) {
                pcard.addView(Ui.vgap(act, 8f))
                pcard.addView(Ui.tv(act, m, 12f, Ui.MUTED))
            }
        }
        body.addView(pcard)
    }

    private fun stat(title: String, value: String, sub: String): LinearLayout {
        val c = Ui.card(act, 12f)
        c.addView(Ui.tv(act, title, 11f, Ui.MUTED))
        c.addView(Ui.tv(act, value, 24f, Ui.GOLD, bold = true)
            .apply { setPadding(0, Ui.dp(act, 4f), 0, Ui.dp(act, 2f)) })
        c.addView(Ui.tv(act, sub, 10f, Ui.MUTED))
        return c
    }

    private fun statRow(a: View, b: View): LinearLayout {
        val r = Ui.row(act)
        r.addView(a, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        r.addView(Ui.hgap(act, 10f))
        r.addView(b, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        return r
    }

    private fun uptime(sec: Long): String {
        val d = sec / 86400
        val h = (sec % 86400) / 3600
        val m = (sec % 3600) / 60
        return when {
            d > 0 -> "$d 天 $h 小时"
            h > 0 -> "$h 小时 $m 分"
            else -> "$m 分钟"
        }
    }
}

/** 14 天柱状图，纯 Canvas 画，不引图表库。 */
class BarChartView(ctx: Context) : View(ctx) {

    var values: List<Int> = emptyList()
        set(v) {
            field = v
            invalidate()
        }

    private val bar = Paint(Paint.ANTI_ALIAS_FLAG)
    private val txt = Paint(Paint.ANTI_ALIAS_FLAG).apply { textAlign = Paint.Align.CENTER }
    private val rect = RectF()
    private val d = resources.displayMetrics.density

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        val n = values.size
        if (n == 0) return
        val padB = 16f * d
        val max = (values.maxOrNull() ?: 0).coerceAtLeast(1)
        val step = width.toFloat() / n
        val w = step * 0.56f

        // 基线：一根很淡的横线，柱子全是 0 时画面不会空得像加载失败
        bar.color = 0x33C9A45C
        canvas.drawRect(0f, height - padB, width.toFloat(), height - padB + 1f, bar)

        if ((values.maxOrNull() ?: 0) <= 0) {
            txt.color = Ui.MUTED
            txt.textSize = 10f * d
            canvas.drawText("近 14 天还没有敲击记录", width / 2f, height * 0.45f, txt)
            txt.textSize = 9f * d
            canvas.drawText("今天", step * (n - 0.5f), height - 3f * d, txt)
            return
        }

        for (i in 0 until n) {
            val v = values[i]
            val h = (height - padB - 6f * d) * (v.toFloat() / max)
            val cx = step * (i + 0.5f)
            rect.set(cx - w / 2, height - padB - h, cx + w / 2, height - padB)
            bar.color = if (i == n - 1) Ui.GOLD else 0xFF6B5732.toInt()
            canvas.drawRoundRect(rect, 3f * d, 3f * d, bar)
            if (i == 0 || i == n - 1 || i == n / 2) {
                txt.color = Ui.MUTED
                txt.textSize = 9f * d
                canvas.drawText(if (i == n - 1) "今天" else "${n - i - 1}天前",
                    cx, height - 3f * d, txt)
            }
        }
    }
}
