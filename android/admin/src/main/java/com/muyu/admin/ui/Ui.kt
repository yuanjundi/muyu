package com.muyu.admin.ui

import android.content.Context
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.HorizontalScrollView
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast

/**
 * 界面全部本地化：没有 WebView、没有网页资源，所有控件都是原生 View 现搭。
 *
 * 这里收着配色、字号和几个常用组件的构造函数 —— 页面代码只描述「放什么」，
 * 不重复写 padding / 圆角 / 颜色，改一处全套跟着变。
 */
object Ui {

    /** 液态玻璃按钮开关（各 Activity 启动时按偏好设置）。 */
    var glass = true


    const val BG = 0xFF14100B.toInt()
    const val CARD = 0xFF1F1913.toInt()
    const val CARD2 = 0xFF2A2218.toInt()
    const val LINE = 0xFF3A2F22.toInt()
    const val GOLD = 0xFFE3B661.toInt()
    const val GOLD_DIM = 0xFFC9A45C.toInt()
    const val TEXT = 0xFFEAE0D1.toInt()
    const val MUTED = 0xFF93826C.toInt()
    const val RED = 0xFFE85D5D.toInt()
    const val GREEN = 0xFF5BC8AF.toInt()
    const val BLUE = 0xFF5B8DEF.toInt()

    fun dp(ctx: Context, v: Float): Int = (v * ctx.resources.displayMetrics.density + 0.5f).toInt()
    fun dp(ctx: Context, v: Int): Int = dp(ctx, v.toFloat())

    fun round(ctx: Context, color: Int, radiusDp: Float, stroke: Int = 0,
              strokeColor: Int = 0): GradientDrawable {
        val d = GradientDrawable()
        d.setColor(color)
        d.cornerRadius = dp(ctx, radiusDp).toFloat()
        if (stroke > 0) d.setStroke(dp(ctx, stroke.toFloat()), strokeColor)
        return d
    }

    fun tv(ctx: Context, text: CharSequence, size: Float, color: Int = TEXT,
           bold: Boolean = false, mono: Boolean = false): TextView {
        val t = TextView(ctx)
        t.text = text
        t.setTextColor(color)
        t.textSize = size
        if (bold) t.setTypeface(Typeface.DEFAULT_BOLD)
        if (mono) t.typeface = Typeface.MONOSPACE
        t.setLineSpacing(0f, 1.15f)
        return t
    }

    fun card(ctx: Context, pad: Float = 14f): LinearLayout {
        val l = LinearLayout(ctx)
        l.orientation = LinearLayout.VERTICAL
        val p = dp(ctx, pad)
        l.setPadding(p, p, p, p)
        l.background = round(ctx, CARD, 14f, 1, LINE)
        return l
    }

    fun row(ctx: Context, vertical: Boolean = false): LinearLayout {
        val l = LinearLayout(ctx)
        l.orientation = if (vertical) LinearLayout.VERTICAL else LinearLayout.HORIZONTAL
        return l
    }

    fun hgap(ctx: Context, dp: Float): View = View(ctx).apply {
        layoutParams = LinearLayout.LayoutParams(dp(ctx, dp), 1)
    }

    fun hgap(ctx: Context, dp: Int): View = hgap(ctx, dp.toFloat())

    fun vgap(ctx: Context, dp: Float): View = View(ctx).apply {
        layoutParams = LinearLayout.LayoutParams(1, dp(ctx, dp))
    }

    fun vgap(ctx: Context, dp: Int): View = vgap(ctx, dp.toFloat())

    /** 页面骨架：可滚动 + 统一左右留白。 */
    fun page(ctx: Context): LinearLayout {
        val l = LinearLayout(ctx)
        l.orientation = LinearLayout.VERTICAL
        val h = dp(ctx, 16)
        l.setPadding(h, dp(ctx, 12), h, dp(ctx, 28))
        return l
    }

    fun scroll(ctx: Context, content: View): ScrollView {
        val s = ScrollView(ctx)
        s.isFillViewport = true
        s.addView(content, ViewGroup.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT))
        return s
    }

    fun title(ctx: Context, text: CharSequence): TextView = tv(ctx, text, 19f, GOLD, bold = true)
        .apply { setPadding(0, dp(ctx, 2), 0, dp(ctx, 10)) }

    fun section(ctx: Context, text: CharSequence): TextView = tv(ctx, text, 12f, GOLD_DIM, mono = true)
        .apply { setPadding(dp(ctx, 2), dp(ctx, 18), 0, dp(ctx, 8)) }

    fun label(ctx: Context, text: CharSequence): TextView = tv(ctx, text, 12f, MUTED)

    fun value(ctx: Context, text: CharSequence, color: Int = TEXT): TextView =
        tv(ctx, text, 13f, color)

    /** 一行「标签 …… 值」，两端对齐。 */
    fun kv(ctx: Context, label: String, value: String, valueColor: Int = TEXT): LinearLayout {
        val l = row(ctx)
        l.gravity = Gravity.CENTER_VERTICAL
        val a = tv(ctx, label, 12f, MUTED)
        val b = tv(ctx, value, 13f, valueColor)
        b.gravity = Gravity.END
        l.addView(a, LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1f))
        l.addView(b, LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT))
        return l
    }

    fun button(ctx: Context, text: CharSequence, primary: Boolean = false): TextView {
        val ink = if (primary) 0xFF16120E.toInt() else TEXT
        val t = tv(ctx, text, 13f,
            if (glass) (if (primary) 0xFFFFF2D6.toInt() else 0xFFEDE4D4.toInt()) else ink,
            bold = primary)
        t.gravity = Gravity.CENTER
        val h = dp(ctx, 14)
        val v = dp(ctx, 9)
        t.setPadding(h, v, h, v)
        t.background = when {
            glass -> GlassDrawable.background(ctx, primary, 12f)
            primary -> round(ctx, GOLD, 10f)
            else -> round(ctx, CARD2, 10f, 1, LINE)
        }
        t.isClickable = true
        return t
    }

    fun chip(ctx: Context, text: CharSequence, active: Boolean = false): TextView {
        val ink = if (active) 0xFF16120E.toInt() else TEXT
        val t = tv(ctx, text, 12f,
            if (glass) (if (active) 0xFFFFF2D6.toInt() else 0xFFEDE4D4.toInt()) else ink,
            bold = active)
        t.gravity = Gravity.CENTER
        t.setPadding(dp(ctx, 12), dp(ctx, 6), dp(ctx, 12), dp(ctx, 6))
        t.background = when {
            glass -> GlassDrawable.background(ctx, active, 20f)
            active -> round(ctx, GOLD, 20f)
            else -> round(ctx, CARD2, 20f, 1, LINE)
        }
        t.isClickable = true
        return t
    }

    fun input(ctx: Context, hint: CharSequence, password: Boolean = false): EditText {
        val e = EditText(ctx)
        e.hint = hint
        e.setTextColor(TEXT)
        e.setHintTextColor(MUTED)
        e.textSize = 14f
        e.background = round(ctx, CARD2, 10f, 1, LINE)
        val p = dp(ctx, 12)
        e.setPadding(p, dp(ctx, 10), p, dp(ctx, 10))
        e.isSingleLine = true
        if (password) e.inputType = InputType.TYPE_CLASS_TEXT or
                InputType.TYPE_TEXT_VARIATION_PASSWORD
        return e
    }

    /** 横向可滚动的按钮条：操作多的时候不换行、不挤成两行。 */
    fun actionBar(ctx: Context, vararg views: View): HorizontalScrollView {
        val h = HorizontalScrollView(ctx)
        h.isHorizontalScrollBarEnabled = false
        val l = row(ctx)
        views.forEachIndexed { i, v ->
            if (i > 0) l.addView(hgap(ctx, 8f))
            l.addView(v)
        }
        h.addView(l)
        return h
    }

    fun badge(ctx: Context, text: CharSequence, color: Int): TextView {
        val t = tv(ctx, text, 10f, color, bold = true)
        t.setPadding(dp(ctx, 7), dp(ctx, 3), dp(ctx, 7), dp(ctx, 3))
        t.background = round(ctx, Color.argb(28, Color.red(color), Color.green(color),
            Color.blue(color)), 20f, 1, Color.argb(90, Color.red(color),
            Color.green(color), Color.blue(color)))
        return t
    }

    fun divider(ctx: Context): View = View(ctx).apply {
        layoutParams = LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 1)
            .also { it.topMargin = dp(ctx, 10); it.bottomMargin = dp(ctx, 10) }
        setBackgroundColor(LINE)
    }

    fun toast(ctx: Context, msg: CharSequence) {
        Toast.makeText(ctx, msg, Toast.LENGTH_SHORT).show()
    }

    fun fmtTime(ts: Long): String {
        if (ts <= 0) return "—"
        val now = System.currentTimeMillis() / 1000
        val d = now - ts
        return when {
            d < 60 -> "刚刚"
            d < 3600 -> "${d / 60} 分钟前"
            d < 86400 -> "${d / 3600} 小时前"
            d < 86400 * 30 -> "${d / 86400} 天前"
            else -> java.text.SimpleDateFormat("yyyy-MM-dd", java.util.Locale.CHINA)
                .format(java.util.Date(ts * 1000))
        }
    }

    fun fmtFull(ts: Long): String =
        if (ts <= 0) "—" else java.text.SimpleDateFormat("MM-dd HH:mm", java.util.Locale.CHINA)
            .format(java.util.Date(ts * 1000))

    fun fmtNum(v: Long): String = when {
        v >= 100_000_000 -> "%.2f 亿".format(v / 100_000_000.0)
        v >= 10_000 -> "%.2f 万".format(v / 10_000.0)
        else -> v.toString()
    }

    fun lp(match: Boolean = true, height: Int = ViewGroup.LayoutParams.WRAP_CONTENT):
            LinearLayout.LayoutParams =
        LinearLayout.LayoutParams(
            if (match) ViewGroup.LayoutParams.MATCH_PARENT else ViewGroup.LayoutParams.WRAP_CONTENT,
            height)

    fun weight(w: Float): LinearLayout.LayoutParams =
        LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, w)

    fun frameMatch(): FrameLayout.LayoutParams =
        FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT,
            ViewGroup.LayoutParams.MATCH_PARENT)
}
