package com.muyu.admin.ui

import android.content.Intent
import android.view.Gravity
import android.view.ViewGroup
import android.widget.LinearLayout
import android.widget.TextView
import com.muyu.admin.net.ApiException
import org.json.JSONArray
import org.json.JSONObject

/** 用户列表：搜索、看功德金币、进详情做各种操作。 */
class UsersPage(act: MainActivity) : BasePage(act) {

    private var all: JSONArray = JSONArray()
    private var query = ""
    private lateinit var listBox: LinearLayout
    private lateinit var tvCount: TextView

    override fun refresh() {
        clear()
        val bar = Ui.row(act)
        bar.gravity = Gravity.CENTER_VERTICAL
        val search = Ui.input(act, "搜索账号 / 手机号 / 编号").apply {
            setSingleLine(true)
            addTextChangedListener(object : android.text.TextWatcher {
                override fun afterTextChanged(s: android.text.Editable?) {
                    query = s?.toString()?.trim().orEmpty()
                    renderList()
                }
                override fun beforeTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
                override fun onTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
            })
        }
        bar.addView(search, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        bar.addView(Ui.hgap(act, 8f))
        val btnNew = Ui.button(act, "新建账号")
        btnNew.setOnClickListener { createUser() }
        bar.addView(btnNew)
        body.addView(bar)

        tvCount = Ui.tv(act, "读取中…", 11f, Ui.MUTED)
        tvCount.setPadding(0, Ui.dp(act, 10f), 0, Ui.dp(act, 6f))
        body.addView(tvCount)

        listBox = Ui.row(act, vertical = true)
        body.addView(listBox)

        act.run({ act.api().get("/mapi/users") }) { r ->
            r.onSuccess { d ->
                all = d.optJSONArray("users") ?: JSONArray()
                tvCount.text = "共 ${all.length()} 个账号"
                renderList()
            }.onFailure { e ->
                tvCount.text = "加载失败：${(e as? ApiException)?.message ?: e.message}"
                tvCount.setTextColor(Ui.RED)
            }
        }
    }

    private fun renderList() {
        if (!::listBox.isInitialized) return
        listBox.removeAllViews()
        val rows = ArrayList<JSONObject>()
        for (i in 0 until all.length()) {
            val u = all.optJSONObject(i) ?: continue
            if (query.isNotEmpty() &&
                !u.optString("username").contains(query, ignoreCase = true) &&
                !u.optString("phone").contains(query) &&
                !u.optString("userNo").contains(query)) continue
            rows.add(u)
        }
        rows.sortByDescending { it.optInt("today") }
        if (rows.isEmpty()) {
            listBox.addView(Ui.tv(act, "没有匹配的账号", 12f, Ui.MUTED))
            return
        }
        for (u in rows) {
            listBox.addView(userRow(u))
        }
    }

    private fun userRow(u: JSONObject): LinearLayout {
        val card = Ui.card(act, 12f)
        val top = Ui.row(act)
        top.gravity = Gravity.CENTER_VERTICAL

        val nameBox = Ui.row(act)
        nameBox.gravity = Gravity.CENTER_VERTICAL
        nameBox.addView(Ui.tv(act, u.optString("username"), 15f, Ui.TEXT, bold = true))
        val no = u.optString("userNo")
        if (no.isNotBlank()) {
            nameBox.addView(Ui.hgap(act, 6f))
            nameBox.addView(Ui.badge(act, no, Ui.GOLD_DIM))
        }
        if (u.optBoolean("internal")) {
            nameBox.addView(Ui.hgap(act, 6f))
            nameBox.addView(Ui.badge(act, "内部", Ui.GOLD))
        }
        if (u.optString("status") == "disabled") {
            nameBox.addView(Ui.hgap(act, 6f))
            nameBox.addView(Ui.badge(act, "已停用", Ui.RED))
        }
        if (u.optBoolean("online")) {
            nameBox.addView(Ui.hgap(act, 6f))
            nameBox.addView(Ui.badge(act, "在线", Ui.GREEN))
        }
        top.addView(nameBox, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        top.addView(Ui.tv(act, "v" + u.optString("version").ifBlank { "—" }, 11f, Ui.MUTED))
        card.addView(top)

        val info = Ui.row(act)
        info.gravity = Gravity.CENTER_VERTICAL
        info.setPadding(0, Ui.dp(act, 6f), 0, 0)
        info.addView(Ui.tv(act, "功德 ${Ui.fmtNum(u.optLong("count"))}", 12f, Ui.GOLD),
            LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        info.addView(Ui.tv(act, "金币 ${u.optInt("coins")}", 12f, Ui.GOLD_DIM))
        info.addView(Ui.hgap(act, 12f))
        info.addView(Ui.tv(act, "今日 ${Ui.fmtNum(u.optLong("today"))}", 12f, Ui.MUTED))
        card.addView(info)

        val foot = Ui.tv(act,
            "最后活跃 ${Ui.fmtTime(u.optLong("lastSeen"))} · 设备 ${u.optInt("devices")} 台", 11f, Ui.MUTED)
        foot.setPadding(0, Ui.dp(act, 5f), 0, 0)
        card.addView(foot)

        card.isClickable = true
        card.setOnClickListener { openDetail(u.optString("username")) }
        card.setPadding(Ui.dp(act, 12f), Ui.dp(act, 10f), Ui.dp(act, 12f), Ui.dp(act, 10f))
        return card.apply {
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT)
                .also { it.bottomMargin = Ui.dp(act, 8f) }
        }
    }

    private fun openDetail(name: String) {
        val i = Intent(act, UserDetailActivity::class.java)
        i.putExtra("name", name)
        act.startActivity(i)
    }

    private fun createUser() {
        val name = Ui.input(act, "账号（2-32 位字母数字）")
        val note = Ui.input(act, "备注（可选）")
        val phone = Ui.input(act, "手机号（可选）")
        val box = LinearLayout(act).apply {
            orientation = LinearLayout.VERTICAL
            val p = Ui.dp(act, 18f)
            setPadding(p, Ui.dp(act, 8f), p, 0)
            addView(name)
            addView(Ui.vgap(act, 10f))
            addView(note)
            addView(Ui.vgap(act, 10f))
            addView(phone)
        }
        android.app.AlertDialog.Builder(act, android.R.style.Theme_Material_Dialog_Alert)
            .setTitle("新建账号")
            .setView(box)
            .setNegativeButton("取消", null)
            .setPositiveButton("创建") { _, _ ->
                val n = name.text.toString().trim()
                if (n.isBlank()) return@setPositiveButton
                act.run({
                    act.api().post("/mapi/user/create", JSONObject()
                        .put("username", n)
                        .put("note", note.text.toString().trim())
                        .put("phone", phone.text.toString().trim()))
                }) { r ->
                    r.onSuccess { d ->
                        post("已创建 $n")
                        showActivation(n, d)
                        refresh()
                    }.onFailure { e ->
                        post((e as? ApiException)?.message ?: "创建失败")
                    }
                }
            }
            .show()
    }

    /** 激活码 + 一次性验证码：手机端直接展示，长按可复制。 */
    private fun showActivation(name: String, d: JSONObject) {
        val text = """
            账号：$name
            验证码：${d.optString("otp")}
            验证码有效期至：${Ui.fmtFull(d.optLong("otpExpiresAt"))}

            激活码（复制到 App 里粘贴即可）：
            ${d.optString("activation")}

            指纹：${d.optString("fingerprint")}
        """.trimIndent()
        val tv = Ui.tv(act, text, 12f, Ui.TEXT, mono = true)
        tv.setTextIsSelectable(true)
        val box = LinearLayout(act).apply {
            orientation = LinearLayout.VERTICAL
            val p = Ui.dp(act, 16f)
            setPadding(p, Ui.dp(act, 8f), p, 0)
            addView(tv)
        }
        android.app.AlertDialog.Builder(act, android.R.style.Theme_Material_Dialog_Alert)
            .setTitle("账号已就绪")
            .setView(android.widget.ScrollView(act).apply { addView(box) })
            .setPositiveButton("知道了", null)
            .show()
    }
}
