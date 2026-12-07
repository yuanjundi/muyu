package com.muyu.admin.ui

import android.view.Gravity
import android.view.ViewGroup
import android.widget.LinearLayout
import android.widget.TextView
import com.muyu.admin.net.ApiException
import org.json.JSONArray
import org.json.JSONObject

/** 对局：PK 房间（含双方节奏统计、强制解散）与合奏房间。 */
class GamesPage(act: MainActivity) : BasePage(act) {

    private var tab = 0                     // 0 = PK，1 = 合奏，2 = 匹配池
    private lateinit var tabBar: LinearLayout
    private lateinit var box: LinearLayout
    private var pkStatus = "all"

    override fun refresh() {
        clear()
        tabBar = Ui.row(act)
        val b1 = Ui.chip(act, "PK 对战", tab == 0)
        val b2 = Ui.chip(act, "合奏房间", tab == 1)
        val b3 = Ui.chip(act, "匹配池", tab == 2)
        b1.setOnClickListener { tab = 0; refresh() }
        b2.setOnClickListener { tab = 1; refresh() }
        b3.setOnClickListener { tab = 2; refresh() }
        tabBar.addView(b1)
        tabBar.addView(Ui.hgap(act, 8f))
        tabBar.addView(b2)
        tabBar.addView(Ui.hgap(act, 8f))
        tabBar.addView(b3)
        body.addView(tabBar)

        box = Ui.row(act, vertical = true)
        box.setPadding(0, Ui.dp(act, 10f), 0, 0)
        body.addView(box)
        when (tab) {
            0 -> loadPk()
            1 -> loadJam()
            else -> loadPool()
        }
    }

    // ---------------- PK ----------------

    private fun loadPk() {
        box.removeAllViews()
        val filters = Ui.row(act)
        val labels = listOf("all" to "全部", "waiting" to "等待", "active" to "进行中",
            "finished" to "已结束", "cancelled" to "已解散")
        for ((k, v) in labels) {
            val c = Ui.chip(act, v, pkStatus == k)
            c.setOnClickListener { pkStatus = k; loadPk() }
            filters.addView(c)
            filters.addView(Ui.hgap(act, 6f))
        }
        box.addView(android.widget.HorizontalScrollView(act).apply {
            isHorizontalScrollBarEnabled = false
            addView(filters)
        })
        val holder = Ui.row(act, vertical = true)
        holder.setPadding(0, Ui.dp(act, 10f), 0, 0)
        box.addView(holder)
        val loading = Ui.tv(act, "读取中…", 12f, Ui.MUTED)
        holder.addView(loading)

        act.run({
            act.api().get("/mapi/pk/rooms", act.api().query("status" to pkStatus, "limit" to 100))
        }) { r ->
            loading.visibility = android.view.View.GONE
            r.onSuccess { d ->
                val stats = d.optJSONObject("stats") ?: JSONObject()
                holder.addView(Ui.kv(act, "房间统计",
                    "等待 ${stats.optInt("waiting")} · 进行 ${stats.optInt("active")} · " +
                            "结束 ${stats.optInt("finished")} · 解散 ${stats.optInt("cancelled")}"),
                    )
                holder.addView(Ui.vgap(act, 8f))
                val rooms = d.optJSONArray("rooms") ?: JSONArray()
                if (rooms.length() == 0) {
                    holder.addView(Ui.tv(act, "没有房间", 12f, Ui.MUTED))
                    return@onSuccess
                }
                for (i in 0 until rooms.length()) {
                    val room = rooms.optJSONObject(i) ?: continue
                    holder.addView(pkCard(room))
                }
            }.onFailure { e ->
                holder.addView(Ui.tv(act, "加载失败：${(e as? ApiException)?.message ?: e.message}",
                    12f, Ui.RED))
            }
        }
    }

    private fun pkCard(room: JSONObject): LinearLayout {
        val c = Ui.card(act, 12f)
        val top = Ui.row(act)
        top.gravity = Gravity.CENTER_VERTICAL
        top.addView(Ui.tv(act, room.optString("code"), 15f, Ui.GOLD, bold = true))
        top.addView(Ui.hgap(act, 8f))
        val st = room.optString("status")
        val color = when (st) {
            "active" -> Ui.GREEN
            "waiting", "ready" -> Ui.GOLD_DIM
            "cancelled" -> Ui.RED
            else -> Ui.MUTED
        }
        top.addView(Ui.badge(act, statusName(st), color))
        top.addView(LinearLayout.LayoutParams(0, 1, 1f).let { Ui.hgap(act, 0f) })
        if (st == "active") {
            top.addView(Ui.tv(act, "剩 ${room.optInt("secondsLeft")}s", 11f, Ui.GREEN))
        }
        c.addView(top)

        var i = 0
        val row = Ui.row(act)
        row.setPadding(0, Ui.dp(act, 6f), 0, 0)
        row.gravity = Gravity.CENTER_VERTICAL
        for (name in listOf(room.optString("host").ifBlank { "—" },
            room.optString("guest").ifBlank { "—" })) {
            if (i == 1) {
                row.addView(Ui.tv(act, "vs", 11f, Ui.MUTED).apply {
                    setPadding(Ui.dp(act, 8f), 0, Ui.dp(act, 8f), 0)
                })
            }
            row.addView(Ui.tv(act, name, 13f, Ui.TEXT),
                LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
            i++
        }
        c.addView(row)

        val hits = Ui.row(act)
        hits.setPadding(0, Ui.dp(act, 4f), 0, 0)
        hits.addView(Ui.tv(act, "${room.optInt("hostHits")} 击", 12f, Ui.GOLD),
            LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        hits.addView(Ui.tv(act, "${room.optInt("guestHits")} 击", 12f, Ui.GOLD, bold = false))
        c.addView(hits)

        c.addView(Ui.tv(act,
            "建于 ${Ui.fmtTime(room.optLong("createdAt"))} · 附近信号 " +
                    "${if (room.optBoolean("hasGps")) "GPS " else ""}${room.optInt("wifiHashes")} Wi-Fi",
            11f, Ui.MUTED).apply { setPadding(0, Ui.dp(act, 4f), 0, 0) })

        val actions = Ui.row(act)
        actions.setPadding(0, Ui.dp(act, 8f), 0, 0)
        val detail = Ui.button(act, "对局详情")
        detail.setOnClickListener { showPkDetail(room.optInt("id")) }
        actions.addView(detail)
        if (st == "waiting" || st == "ready" || st == "active") {
            actions.addView(Ui.hgap(act, 8f))
            val close = Ui.button(act, "强制解散")
            close.setTextColor(Ui.RED)
            close.setOnClickListener {
                act.confirm("强制解散", "解散房间 ${room.optString("code")}？") {
                    act.run({
                        act.api().post("/mapi/pk/room/close",
                            JSONObject().put("roomId", room.optInt("id")))
                    }) { r ->
                        r.onSuccess { post("已解散"); loadPk() }
                            .onFailure { e -> post((e as? ApiException)?.message ?: "操作失败") }
                    }
                }
            }
            actions.addView(close)
        }
        c.addView(actions)

        return c.apply {
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
                .also { it.bottomMargin = Ui.dp(act, 8f) }
        }
    }

    private fun showPkDetail(id: Int) {
        act.run({ act.api().get("/mapi/pk/room", act.api().query("id" to id)) }) { r ->
            r.onSuccess { d -> renderPkDetail(d.optJSONObject("room") ?: JSONObject()) }
                .onFailure { e -> post((e as? ApiException)?.message ?: "读取失败") }
        }
    }

    private fun renderPkDetail(room: JSONObject) {
        val box = Ui.page(act)
        box.addView(Ui.tv(act, "房间 ${room.optString("code")}", 18f, Ui.GOLD, bold = true))
        box.addView(Ui.tv(act, "状态 " + statusName(room.optString("status")), 12f, Ui.MUTED))
        box.addView(Ui.section(act, "双方节奏（服务端实测）"))

        val head = Ui.row(act)
        head.addView(Ui.tv(act, "指标", 11f, Ui.MUTED),
            LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1.2f))
        head.addView(Ui.tv(act, room.optString("host"), 11f, Ui.GOLD),
            LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        head.addView(Ui.tv(act, room.optString("guest").ifBlank { "—" }, 11f, Ui.GOLD),
            LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        box.addView(head)

        val h = room.optJSONObject("hostStats") ?: JSONObject()
        val g = room.optJSONObject("guestStats") ?: JSONObject()
        val rows = listOf(
            "击数" to ("count" to ""),
            "全程均速" to ("paceInterval" to " ms"),
            "每秒" to ("hitsPerSec" to " 击/秒"),
            "节奏间隔" to ("avgInterval" to " ms"),
            "最快单击" to ("minInterval" to " ms"),
            "波动" to ("stdInterval" to " ms"),
            "判定" to ("suspicious" to "")
        )
        for ((label, spec) in rows) {
            val (key, unit) = spec
            val line = Ui.row(act)
            line.setPadding(0, Ui.dp(act, 5f), 0, Ui.dp(act, 5f))
            line.addView(Ui.tv(act, label, 12f, Ui.MUTED),
                LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1.2f))
            line.addView(Ui.tv(act, cell(h, key, unit), 12f, valueColor(h, key)),
                LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
            line.addView(Ui.tv(act, cell(g, key, unit), 12f, valueColor(g, key)),
                LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
            box.addView(line)
        }
        box.addView(Ui.tv(act,
            "「全程均速」= 整局时长 ÷ 击数，和界面上「X 击/秒」同口径；\n" +
                    "「节奏间隔」是相邻两击之差，连点器判定用它（快且匀）。", 11f, Ui.MUTED)
            .apply { setPadding(0, Ui.dp(act, 10f), 0, 0) })

        val sv = Ui.scroll(act, box)
        sv.setBackgroundColor(Ui.BG)
        android.app.AlertDialog.Builder(act, android.R.style.Theme_Material_Dialog_Alert)
            .setView(sv)
            .setPositiveButton("关闭", null)
            .show()
    }

    private fun cell(o: JSONObject, key: String, unit: String): String = when (key) {
        "count" -> o.optInt("count").toString()
        "suspicious" -> if (o.optBoolean("suspicious")) "疑似连点器" else "正常"
        "hitsPerSec" -> o.optDouble("hitsPerSec", 0.0).toString() + unit
        "stdInterval" -> "±" + o.optDouble("stdInterval", 0.0).toString() + unit.trim()
        else -> if (o.optInt("count") == 0) "—" else o.optInt(key).toString() + unit
    }

    private fun valueColor(o: JSONObject, key: String): Int = when {
        key == "suspicious" && o.optBoolean("suspicious") -> Ui.RED
        key == "suspicious" -> Ui.GREEN
        else -> Ui.TEXT
    }

    private fun statusName(st: String): String = when (st) {
        "waiting" -> "等待"
        "ready" -> "准备中"
        "active" -> "进行中"
        "finished" -> "已结束"
        "cancelled" -> "已解散"
        else -> st
    }

    // ---------------- 合奏 ----------------

    // ---------------- 匹配池（总服务端汇总） ----------------

    private fun loadPool() {
        box.removeAllViews()
        val stat = Ui.card(act)
        val tvStat = Ui.tv(act, "加载中…", 13f, Ui.TEXT)
        stat.addView(tvStat)
        stat.addView(Ui.tv(act, "只含来源、用户名、历史功德、最近 5 分钟敲击数", 11f, Ui.MUTED)
            .apply { setPadding(0, Ui.dp(act, 6f), 0, 0) })
        box.addView(stat)

        act.run({ act.api().get("/mapi/pool?limit=500") }) { r ->
            r.onSuccess { d ->
                val n = d.optInt("memberCount")
                val total = d.optLong("totalMerit")
                val live = d.optLong("totalLiveTaps")
                tvStat.text = "池内 $n 人 · 功德 $total · 最近 5 分钟 $live 次"
                val arr = d.optJSONArray("members") ?: JSONArray()
                if (arr.length() == 0) {
                    box.addView(Ui.tv(act, "还没有开源端上报数据。", 12f, Ui.MUTED)
                        .apply { setPadding(0, Ui.dp(act, 12f), 0, 0) })
                    return@onSuccess
                }
                box.addView(Ui.section(act, "明细"))
                for (i in 0 until arr.length()) {
                    val m = arr.optJSONObject(i) ?: continue
                    val c = Ui.card(act)
                    c.addView(Ui.tv(act, m.optString("username"), 14f, Ui.GOLD, bold = true))
                    c.addView(Ui.tv(act,
                        "来源 ${m.optString("source")} · 属地 ${m.optString("province").ifBlank { "—" }} · " +
                                "功德 ${m.optLong("merit")} · 最近 5 分钟 ${m.optLong("liveTaps")}",
                        11f, Ui.MUTED))
                    box.addView(c)
                }
            }.onFailure { e -> tvStat.text = (e as? ApiException)?.message ?: "读取失败" }
        }
    }

    private fun loadJam() {
        box.removeAllViews()
        val holder = Ui.row(act, vertical = true)
        box.addView(holder)
        val loading = Ui.tv(act, "读取中…", 12f, Ui.MUTED)
        holder.addView(loading)
        act.run({ act.api().get("/mapi/jam/rooms") }) { r ->
            loading.visibility = android.view.View.GONE
            r.onSuccess { d ->
                val stats = d.optJSONObject("stats") ?: JSONObject()
                holder.addView(Ui.kv(act, "房间统计",
                    "共 ${stats.optInt("total")} 个 · 演奏中 ${stats.optInt("playing")} · " +
                            "成员 ${stats.optInt("members")} 人"))
                holder.addView(Ui.vgap(act, 8f))
                val rooms = d.optJSONArray("rooms") ?: JSONArray()
                if (rooms.length() == 0) {
                    holder.addView(Ui.tv(act, "没有合奏房间", 12f, Ui.MUTED))
                    return@onSuccess
                }
                for (i in 0 until rooms.length()) {
                    val room = rooms.optJSONObject(i) ?: continue
                    holder.addView(jamCard(room))
                }
            }.onFailure { e ->
                holder.addView(Ui.tv(act, "加载失败：${(e as? ApiException)?.message ?: e.message}",
                    12f, Ui.RED))
            }
        }
    }

    private fun jamCard(room: JSONObject): LinearLayout {
        val c = Ui.card(act, 12f)
        val top = Ui.row(act)
        top.gravity = Gravity.CENTER_VERTICAL
        top.addView(Ui.tv(act, room.optString("code"), 15f, Ui.GOLD, bold = true))
        top.addView(Ui.hgap(act, 8f))
        top.addView(Ui.badge(act,
            if (room.optString("state") == "playing") "演奏中" else "待机",
            if (room.optString("state") == "playing") Ui.GREEN else Ui.MUTED))
        top.addView(LinearLayout.LayoutParams(0, 1, 1f).let { Ui.hgap(act, 0f) })
        top.addView(Ui.tv(act, "${room.optInt("memberCount")} / 7 人", 11f, Ui.MUTED))
        c.addView(top)

        c.addView(Ui.tv(act, "房主 " + room.optString("host"), 12f, Ui.TEXT)
            .apply { setPadding(0, Ui.dp(act, 6f), 0, 0) })
        val members = room.optJSONArray("members")
        if (members != null && members.length() > 0) {
            val sb = StringBuilder()
            for (i in 0 until members.length()) {
                val m = members.optJSONObject(i) ?: continue
                if (sb.isNotEmpty()) sb.append(" · ")
                sb.append(m.optString("username")).append("(").append(m.optInt("slot") + 1)
                    .append(")")
            }
            c.addView(Ui.tv(act, sb.toString(), 11f, Ui.MUTED)
                .apply { setPadding(0, Ui.dp(act, 4f), 0, 0) })
        }
        if (room.optString("source").isNotBlank()) {
            c.addView(Ui.tv(act,
                "曲目 " + room.optString("source") +
                        (if (room.optBoolean("isAudio")) "（云端音频）" else ""), 11f, Ui.GOLD_DIM)
                .apply { setPadding(0, Ui.dp(act, 4f), 0, 0) })
        }

        val close = Ui.button(act, "强制解散")
        close.setTextColor(Ui.RED)
        close.setOnClickListener {
            act.confirm("解散合奏", "解散房间 ${room.optString("code")}？") {
                act.run({
                    act.api().post("/mapi/jam/room/close",
                        JSONObject().put("roomId", room.optInt("id")))
                }) { r ->
                    r.onSuccess { post("已解散"); loadJam() }
                        .onFailure { e -> post((e as? ApiException)?.message ?: "操作失败") }
                }
            }
        }
        val bar = Ui.row(act)
        bar.setPadding(0, Ui.dp(act, 8f), 0, 0)
        bar.addView(close)
        c.addView(bar)

        return c.apply {
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
                .also { it.bottomMargin = Ui.dp(act, 8f) }
        }
    }
}
