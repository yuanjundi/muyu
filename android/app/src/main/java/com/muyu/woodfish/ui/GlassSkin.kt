package com.muyu.woodfish.ui

import android.content.Context
import android.graphics.Color
import android.view.View
import android.view.ViewGroup
import android.widget.EditText
import android.widget.TextView
import com.muyu.woodfish.core.Cfg

/**
 * 液态玻璃按钮皮肤。
 *
 * 不复写布局：Activity 显示出来后走一遍 View 树，把「有底纹的可点 TextView」换成玻璃底，
 * 并把文字调亮（玻璃是半透明的，原来主按钮那种近黑的字会糊成一团）。
 *
 * 为什么不按背景 Drawable 精确比对：`RippleDrawable` 每次从 XML 胀开都是新实例，
 * ConstantState 对不上（2.3.8 第一版就栽在这，主按钮纹丝不动）。
 * 改成按**文字颜色**判断层级 —— 原来金色主按钮的字是近黑的 `#16120E`，
 * 次级胶囊是浅米色 `#EAE0D1`，这个区分稳定，也不用改一整套布局。
 *
 * 关掉开关后不还原，而是让调用方 recreate()：布局重新加载就是原样式，最省事也最可靠。
 */
object GlassSkin {

    private var ctxRef: android.content.Context? = null

    private const val C_PRIMARY_TEXT = 0xFFFFF2D6.toInt()
    private const val C_CHIP_TEXT = 0xFFEDE4D4.toInt()

    fun apply(root: View, enabled: Boolean = Cfg.glassUi) {
        if (!enabled) return
        ensure(root.context)
        walk(root)
    }

    private fun ensure(ctx: Context) {
        ctxRef = ctx.applicationContext
    }

    private fun walk(v: View) {
        if (v is ViewGroup) {
            for (i in 0 until v.childCount) walk(v.getChildAt(i))
            return
        }
        if (v !is TextView || v is EditText) return
        if (!v.isClickable || v.background == null) return
        val tc = v.currentTextColor
        val dark = Color.red(tc) + Color.green(tc) + Color.blue(tc) < 240
        val ctx = ctxRef ?: return
        v.background = GlassDrawable.background(ctx, primary = dark)
        v.setTextColor(if (dark) C_PRIMARY_TEXT else C_CHIP_TEXT)
    }
}
