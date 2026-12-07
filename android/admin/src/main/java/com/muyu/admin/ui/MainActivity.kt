package com.muyu.admin.ui

import android.app.Activity
import android.content.Intent
import android.os.Bundle
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import com.muyu.admin.AdminApp
import com.muyu.admin.net.ApiException

/**
 * 主界面：底部五个页签，全部是原生 View，没有 WebView。
 *
 * 概览 / 用户 / 对局 / 发布 / 更多 —— 和电脑后台的栏位一一对应。
 */
class MainActivity : Activity() {

    private val app get() = application as AdminApp
    private lateinit var content: FrameLayout
    private lateinit var tvTitle: TextView
    private lateinit var tabBar: LinearLayout
    private lateinit var tvUser: TextView
    private var current = -1
    private val pages = arrayOfNulls<BasePage>(7)
    // 定制版没有“设置/客户端编译”，页签少一个；通用版保持原样。
    private val titles = if (com.muyu.admin.BuildConfig.CUSTOM)
        arrayOf("概览", "用户", "对局", "发布", "反馈", "更多")
    else
        arrayOf("概览", "用户", "对局", "发布", "反馈", "设置", "更多")

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        Ui.glass = app.prefs.glassUi
        if (!app.prefs.tokenAlive) {
            goLogin()
            return
        }
        setContentView(build())
        select(0)
        // 启动时静默检查更新（10 分钟内不重复；有新版本才弹窗）
        com.muyu.admin.net.Updater.autoCheck(this)
    }

    override fun onResume() {
        super.onResume()
        if (!app.prefs.tokenAlive) {
            goLogin()
            return
        }
        if (current >= 0) pages[current]?.load()
    }

    private fun build(): LinearLayout {
        val root = LinearLayout(this)
        root.orientation = LinearLayout.VERTICAL
        root.setBackgroundColor(Ui.BG)

        // ---- 顶部 ----
        val top = LinearLayout(this)
        top.orientation = LinearLayout.HORIZONTAL
        top.gravity = Gravity.CENTER_VERTICAL
        val h = Ui.dp(this, 16f)
        top.setPadding(h, Ui.dp(this, 14f), h, Ui.dp(this, 8f))
        tvTitle = Ui.tv(this, "概览", 20f, Ui.GOLD, bold = true)
        top.addView(tvTitle, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        tvUser = Ui.tv(this, app.prefs.username, 11f, Ui.MUTED)
        top.addView(tvUser)
        root.addView(top)

        content = FrameLayout(this)
        root.addView(content, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, 0, 1f))

        // ---- 底部页签 ----
        tabBar = LinearLayout(this)
        tabBar.orientation = LinearLayout.HORIZONTAL
        tabBar.setBackgroundColor(0xFF1B1610.toInt())
        tabBar.setPadding(Ui.dp(this, 6f), Ui.dp(this, 8f), Ui.dp(this, 6f), Ui.dp(this, 10f))
        for (i in titles.indices) {
            val t = Ui.tv(this, titles[i], 12f, Ui.MUTED)
            t.gravity = Gravity.CENTER
            t.setPadding(0, Ui.dp(this, 8f), 0, Ui.dp(this, 8f))
            t.setOnClickListener { select(i) }
            tabBar.addView(t, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        }
        root.addView(tabBar, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
        return root
    }

    private fun select(index: Int) {
        if (index == current) {
            pages[index]?.load()
            return
        }
        current = index
        tvTitle.text = titles[index]
        for (i in 0 until tabBar.childCount) {
            val t = tabBar.getChildAt(i) as TextView
            val on = i == index
            t.setTextColor(if (on) Ui.GOLD else Ui.MUTED)
            t.alpha = if (on) 1f else 0.85f
        }
        val page = pages[index] ?: when (index) {
            0 -> OverviewPage(this)
            1 -> UsersPage(this)
            2 -> GamesPage(this)
            3 -> ReleasePage(this)
            4 -> FeedbackPage(this)
            5 -> if (com.muyu.admin.BuildConfig.CUSTOM) MorePage(this) else SettingsPage(this)
            else -> MorePage(this)
        }
        pages[index] = page
        content.removeAllViews()
        content.addView(page.view(), FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT))
        page.load()
    }

    // ---- 页面共用的小工具 ----

    fun api() = app.api
    fun prefs() = app.prefs

    /** 后台请求一律在子线程发，回调回主线程；401 统一踢回登录页。 */
    fun <T> run(task: () -> T, done: (Result<T>) -> Unit) {
        Thread {
            val r = runCatching(task)
            runOnUiThread {
                if (isFinishing || isDestroyed) return@runOnUiThread
                val e = r.exceptionOrNull()
                if (e is ApiException && e.status == 401) {
                    toast("登录已过期，请重新登录")
                    goLogin()
                    return@runOnUiThread
                }
                done(r)
            }
        }.start()
    }

    fun toast(msg: String) = Ui.toast(this, msg)

    fun goLogin() {
        startActivity(Intent(this, LoginActivity::class.java)
            .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP or Intent.FLAG_ACTIVITY_NEW_TASK))
        finish()
    }

    fun pageScroll(content: View): ScrollView = Ui.scroll(this, content).apply {
        setBackgroundColor(Ui.BG)
    }

    fun confirm(title: String, message: String, positive: String = "确定", onOk: () -> Unit) {
        android.app.AlertDialog.Builder(this, android.R.style.Theme_Material_Dialog_Alert)
            .setTitle(title)
            .setMessage(message)
            .setNegativeButton("取消", null)
            .setPositiveButton(positive) { _, _ -> onOk() }
            .show()
    }

    fun prompt(title: String, hint: String, onOk: (String) -> Unit) {
        val ed = Ui.input(this, hint)
        val box = LinearLayout(this)
        box.orientation = LinearLayout.VERTICAL
        val p = Ui.dp(this, 18f)
        box.setPadding(p, Ui.dp(this, 8f), p, 0)
        box.addView(ed)
        android.app.AlertDialog.Builder(this, android.R.style.Theme_Material_Dialog_Alert)
            .setTitle(title)
            .setView(box)
            .setNegativeButton("取消", null)
            .setPositiveButton("确定") { _, _ -> onOk(ed.text.toString().trim()) }
            .show()
    }

    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (resultCode != RESULT_OK) return
        (pages.getOrNull(3) as? ReleasePage)?.onPicked(data?.data)
    }
}

/** 页面的公共骨架：负责「拉数据 → 重画」这一套。 */
abstract class BasePage(protected val act: MainActivity) {

    protected val body = Ui.page(act)
    private val scroll by lazy { act.pageScroll(body) }

    fun view(): View = scroll

    /** 每次切到该页/回到前台都会调用。 */
    fun load() {
        refresh()
    }

    protected abstract fun refresh()

    protected fun clear() {
        body.removeAllViews()
    }

    protected fun post(msg: String) = act.toast(msg)
}
