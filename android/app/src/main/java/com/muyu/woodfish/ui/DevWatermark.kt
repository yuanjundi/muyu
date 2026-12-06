package com.muyu.woodfish.ui

import android.app.Activity
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.FrameLayout
import android.widget.TextView
import com.muyu.woodfish.core.Cfg

/**
 * 「内部研发专用账号」水印。
 *
 * 所有已登录页面（主界面 / 合奏 / PK）统一由这里在 decorView 上叠一层：
 * 屏幕最右上角、贴边、白色半透明宋体、不接收触摸。
 * 以前主界面是布局里单独一处（叠在「已同步」上方），两边样式和位置不一致，
 * 现在全部走同一套，改一次处处生效。
 */
object DevWatermark {

    private const val TAG = "dev-watermark"

    fun attach(activity: Activity) {
        // 本地模式没有账号，不能沿用上次登录留下的 internal 标记
        if (Cfg.localMode || !Cfg.lastUserInternal) return
        // 未登录页面（登录页 / 用户协议）不显示
        if (activity is LoginActivity || activity is ConsentActivity) return

        val root = activity.window?.decorView as? ViewGroup ?: return
        if (root.findViewWithTag<View>(TAG) != null) return

        val density = activity.resources.displayMetrics.density
        val statusBar = activity.resources.getIdentifier(
            "status_bar_height", "dimen", "android"
        ).let { id ->
            if (id > 0) activity.resources.getDimensionPixelSize(id) else (24 * density).toInt()
        }

        val tv = TextView(activity).apply {
            text = "内部研发专用账号"
            tag = TAG
            textSize = 9f
            // 白色半透明 + 宋体（SERIF 在中文环境落到系统宋体/衬线）
            setTextColor(0xFFFFFFFF.toInt())
            typeface = android.graphics.Typeface.SERIF
            alpha = 0.55f
            letterSpacing = 0.18f
            isClickable = false
            isFocusable = false
            // 贴边：右内边距只留 2dp，看起来就是钉在屏幕角上
            setPadding((6 * density).toInt(), (2 * density).toInt(),
                (2 * density).toInt(), (2 * density).toInt())
        }
        val lp = FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT,
            ViewGroup.LayoutParams.WRAP_CONTENT
        ).apply {
            gravity = Gravity.TOP or Gravity.END
            topMargin = statusBar + (2 * density).toInt()
            rightMargin = 0
        }
        root.addView(tv, lp)
    }
}
