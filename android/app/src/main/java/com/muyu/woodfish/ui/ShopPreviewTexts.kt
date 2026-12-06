package com.muyu.woodfish.ui

import android.content.Context
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.util.AttributeSet
import android.util.TypedValue
import android.view.Gravity
import android.widget.TextView
import com.muyu.woodfish.core.ShopKit

/**
 * 2.1.0 祝福缩略图：右上角显示这个主题的一句样张，
 * 用的就是游戏里真正渲染祝福的那套样式（Styles）。
 */
class BlessPreviewView @JvmOverloads constructor(
    context: Context, attrs: AttributeSet? = null
) : TextView(context, attrs) {

    init {
        gravity = Gravity.CENTER
        maxLines = 2
        ellipsize = android.text.TextUtils.TruncateAt.END
        setTextSize(TypedValue.COMPLEX_UNIT_SP, 11f)
        background = GradientDrawable().apply {
            shape = GradientDrawable.RECTANGLE
            cornerRadii = floatArrayOf(12f, 12f, 12f, 12f, 12f, 12f, 12f, 12f)
            setColor(Color.parseColor("#2E2419"))
            setStroke(2, Color.parseColor("#5C4526"))
        }
    }

    fun setBless(item: ShopKit.Item) {
        val phrase = ShopKit.blessSample(item)
        val style = Styles.all[item.styleIndex.coerceIn(0, Styles.all.size - 1)]
        typeface = Typeface.create(style.family, if (style.bold) Typeface.BOLD else Typeface.NORMAL)
        setTextColor(style.color)
        text = phrase
        contentDescription = "祝福样张：$phrase"
    }
}

/**
 * 2.1.0 字体缩略图：右上角显示这套餐具写出来的字，
 * 用的就是游戏里真正渲染祝福的那套样式（Styles）。
 */
class FontPreviewView @JvmOverloads constructor(
    context: Context, attrs: AttributeSet? = null
) : TextView(context, attrs) {

    init {
        gravity = Gravity.CENTER
        maxLines = 1
        setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f)
        background = GradientDrawable().apply {
            shape = GradientDrawable.RECTANGLE
            cornerRadii = floatArrayOf(12f, 12f, 12f, 12f, 12f, 12f, 12f, 12f)
            setColor(Color.parseColor("#2E2419"))
            setStroke(2, Color.parseColor("#5C4526"))
        }
    }

    fun setFont(item: ShopKit.Item) {
        val style = Styles.all[item.styleIndex.coerceIn(0, Styles.all.size - 1)]
        typeface = Typeface.create(style.family, if (style.bold) Typeface.BOLD else Typeface.NORMAL)
        setTextColor(style.color)
        text = "福"
        contentDescription = "字体样张：${item.name}"
    }
}
