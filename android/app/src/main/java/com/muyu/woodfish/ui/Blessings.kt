package com.muyu.woodfish.ui

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.Shader
import android.graphics.Typeface
import android.util.AttributeSet
import android.util.TypedValue
import android.view.Gravity
import androidx.appcompat.widget.AppCompatTextView
import com.muyu.woodfish.R

/**
 * 支持渐变填充 / 描边 / 外发光的文字控件，用来渲染不同「字体样式」的祝福语。
 */
class BlessingView @JvmOverloads constructor(
    context: Context,
    attrs: AttributeSet? = null
) : AppCompatTextView(context, attrs) {

    var gradientColors: IntArray? = null
    var strokeColor: Int = Color.TRANSPARENT
    var strokeWidthPx: Float = 0f

    private var gradient: LinearGradient? = null

    override fun onSizeChanged(w: Int, h: Int, oldw: Int, oldh: Int) {
        super.onSizeChanged(w, h, oldw, oldh)
        gradientColors?.let {
            gradient = LinearGradient(
                0f, 0f, 0f, h.toFloat(), it, null, Shader.TileMode.CLAMP
            )
        }
    }

    override fun onDraw(canvas: Canvas) {
        val p = paint
        if (strokeWidthPx > 0f) {
            p.style = Paint.Style.STROKE
            p.strokeWidth = strokeWidthPx
            p.shader = null
            p.color = strokeColor
            p.isFakeBoldText = true
            super.onDraw(canvas)
            p.style = Paint.Style.FILL
            p.isFakeBoldText = false
        }
        if (gradient != null) {
            p.shader = gradient
        } else {
            p.shader = null
        }
        super.onDraw(canvas)
        p.shader = null
    }
}

data class BlessStyle(
    val key: String,
    val sizeSp: Float,
    val family: String,
    val bold: Boolean,
    val color: Int,
    val gradientColors: IntArray? = null,
    val letterSpacing: Float = 0.1f,
    val strokeWidthDp: Float = 0f,
    val strokeColor: Int = Color.TRANSPARENT,
    val shadowRadiusDp: Float = 0f,
    val shadowColor: Int = Color.TRANSPARENT,
    val backgroundRes: Int? = null,
    val paddingDp: Int = 0
)

object Styles {
    val all = listOf(
        BlessStyle(
            key = "鎏金", sizeSp = 30f, family = "serif", bold = true,
            color = Color.parseColor("#FFE1A6"),
            gradientColors = intArrayOf(
                Color.parseColor("#FFF3CF"), Color.parseColor("#EFC173"),
                Color.parseColor("#C08A3E"), Color.parseColor("#F0CE8A")
            ),
            letterSpacing = 0.14f, shadowRadiusDp = 16f, shadowColor = Color.parseColor("#66E3B661")
        ),
        BlessStyle(
            key = "朱砂", sizeSp = 27f, family = "serif", bold = false,
            color = Color.parseColor("#F2604A"),
            letterSpacing = 0.18f, strokeWidthDp = 0.5f, strokeColor = Color.parseColor("#33FFD9C9"),
            shadowRadiusDp = 10f, shadowColor = Color.parseColor("#40C0392B")
        ),
        BlessStyle(
            key = "水墨", sizeSp = 26f, family = "serif", bold = false,
            color = Color.parseColor("#EFE9DC"),
            letterSpacing = 0.28f, shadowRadiusDp = 8f, shadowColor = Color.parseColor("#66000000")
        ),
        BlessStyle(
            key = "霓虹", sizeSp = 23f, family = "monospace", bold = true,
            color = Color.parseColor("#8BE9FF"),
            letterSpacing = 0.10f, shadowRadiusDp = 20f, shadowColor = Color.parseColor("#B35BD8FF")
        ),
        BlessStyle(
            key = "篆刻", sizeSp = 21f, family = "serif", bold = true,
            color = Color.parseColor("#FFF1DF"),
            letterSpacing = 0.12f, backgroundRes = R.drawable.bg_seal,
            paddingDp = 11, shadowRadiusDp = 6f, shadowColor = Color.parseColor("#66000000")
        ),
        BlessStyle(
            key = "素白", sizeSp = 31f, family = "sans-serif-light", bold = false,
            color = Color.parseColor("#F7F4EE"),
            letterSpacing = 0.30f, shadowRadiusDp = 12f, shadowColor = Color.parseColor("#55000000")
        ),
        // 2.1.0 新增样式
        BlessStyle(
            key = "圆体", sizeSp = 29f, family = "sans-serif", bold = true,
            color = Color.parseColor("#FFE1A6"),
            gradientColors = intArrayOf(
                Color.parseColor("#FFF6DA"), Color.parseColor("#F0C87A"),
                Color.parseColor("#D19B45"), Color.parseColor("#FFEFC0")
            ),
            letterSpacing = 0.06f, shadowRadiusDp = 14f, shadowColor = Color.parseColor("#59E3B661")
        ),
        BlessStyle(
            key = "钢笔", sizeSp = 26f, family = "serif", bold = false,
            color = Color.parseColor("#EFE6D2"),
            letterSpacing = 0.04f, shadowRadiusDp = 9f, shadowColor = Color.parseColor("#55000000")
        )
    )

    fun apply(view: BlessingView, style: BlessStyle, sizeSp: Float = style.sizeSp) {
        val ctx = view.context
        view.typeface = Typeface.create(style.family, if (style.bold) Typeface.BOLD else Typeface.NORMAL)
        view.setTextSize(TypedValue.COMPLEX_UNIT_SP, sizeSp)
        view.setLetterSpacing(style.letterSpacing)
        view.setTextColor(style.color)
        view.gravity = Gravity.CENTER
        view.includeFontPadding = false
        view.gradientColors = style.gradientColors
        view.strokeColor = style.strokeColor
        view.strokeWidthPx = style.strokeWidthDp * ctx.resources.displayMetrics.density
        val density = ctx.resources.displayMetrics.density
        if (style.shadowRadiusDp > 0f) {
            view.setShadowLayer(style.shadowRadiusDp * density, 0f, 0f, style.shadowColor)
        } else {
            view.setShadowLayer(0f, 0f, 0f, Color.TRANSPARENT)
        }
        val pad = (style.paddingDp * density).toInt()
        if (style.backgroundRes != null) {
            view.setBackgroundResource(style.backgroundRes)
            view.setPadding(pad + (6 * density).toInt(), pad, pad + (6 * density).toInt(), pad)
        } else {
            view.background = null
            view.setPadding(0, 0, 0, 0)
        }
    }
}

object Blessings {
    data class Set(val label: String, val items: List<String>)

    val sets = listOf(
        Set(
            "平安", listOf(
                "平安喜乐", "岁岁平安", "无病无灾", "一切安好", "顺遂无忧",
                "长乐未央", "福寿安康", "万事胜意", "心安即是归处", "喜乐常在"
            )
        ),
        Set(
            "财源", listOf(
                "财源广进", "日进斗金", "八方来财", "金玉满堂", "招财进宝",
                "财运亨通", "步步高升", "富贵有余", "生意兴隆", "盆满钵满"
            )
        ),
        Set(
            "学业", listOf(
                "金榜题名", "学业有成", "逢考必过", "一举高中", "才思泉涌",
                "下笔有神", "前程似锦", "未来可期", "心无旁骛", "所向披靡"
            )
        ),
        Set(
            "禅心", listOf(
                "一念清净", "万法皆空", "心静自然凉", "放下即自在", "随缘不变",
                "本来无一物", "行到水穷处", "坐看云起时", "无事小神仙", "空即是色"
            )
        ),
        Set(
            "日常", listOf(
                "好运连连", "元气满满", "今天也顺利", "事事如意", "被世界温柔以待",
                "早点下班", "睡到自然醒", "想吃就吃", "开心最重要", "明天更好"
            )
        ),
        // 2.1.0 新增主题
        Set(
            "马年", com.muyu.woodfish.core.ShopKit.horsePhrases
        ),
        Set(
            "爱情", listOf(
                "两情相悦", "执子之手", "白首偕老", "情投意合", "心心相印",
                "一见倾心", "细水长流", "予你余生", "日久生情", "欢喜是你"
            )
        ),
        Set(
            "家庭", listOf(
                "阖家安康", "家宅平安", "和气生财", "灯火可亲", "团圆常在",
                "父慈子孝", "母爱绵长", "兄友弟恭", "一家和美", "家好业兴"
            )
        ),
        Set(
            "健康", listOf(
                "身体康健", "无病无灾", "睡眠香甜", "胃口大开", "气血充足",
                "远离病痛", "精神奕奕", "筋骨强健", "少些熬夜", "多些锻炼"
            )
        ),
        Set(
            "出行", listOf(
                "一路顺风", "旅途平安", "顺心抵达", "行李平安", "一路风景好",
                "早出晚归安", "归途无恙", "贵人同行", "行程顺遂", "平安回家"
            )
        ),
        Set(
            "友情", listOf(
                "友谊长存", "老友常聚", "新友满座", "知心几何", "肝胆相照",
                "一见如故", "谈笑风生", "举杯同庆", "情同手足", "后会有期"
            )
        ),
        Set(
            "梦想", listOf(
                "梦想成真", "念念不忘", "必有回响", "未来可期", "星途璀璨",
                "愿望开花", "一步登天", "万事顺遂", "不负韶华", "所愿皆所得"
            )
        ),
        Set(
            "喵星", listOf(
                "喵星护体", "猫主子保佑", "今日有猫", "毛发油亮", "干饭积极",
                "拆家有理", "铲屎官快乐", "喵呜喵呜", "九命加身", "萌力全开"
            )
        ),
        // 兜底项：想真正混着来的人自己选它，别让「随机」变成默认行为
        Set("全部", emptyList())
    )

    /** 每个主题最近用过的几条，避免短时间内重复同一句。 */
    private val recent = ArrayDeque<String>()
    private var currentSet = -1

    private fun itemsOf(setIndex: Int): List<String> {
        val idx = setIndex.coerceIn(0, sets.size - 1)
        return if (sets[idx].items.isEmpty()) sets.dropLast(1).flatMap { it.items }
        else sets[idx].items
    }

    /**
     * 取下一句祝福。
     *
     * 只在**选中的主题内**随机；连续 4 次不重复同一句。
     * [avoid] 是上一句，切换主题时不会串味。
     */
    fun next(setIndex: Int, avoid: String? = null): String {
        val idx = setIndex.coerceIn(0, sets.size - 1)
        if (idx != currentSet) {
            currentSet = idx
            recent.clear()
        }
        val items = itemsOf(idx)
        if (items.size <= 1) return items.firstOrNull() ?: "平安喜乐"
        val fresh = items.filter { it != avoid && it !in recent }
        val pool = fresh.ifEmpty { items.filter { it != avoid }.ifEmpty { items } }
        val pick = pool.random()
        recent.addLast(pick)
        while (recent.size > 4) recent.removeFirst()
        return pick
    }

    @Deprecated("改用 next()", ReplaceWith("next(setIndex, avoid)"))
    fun random(setIndex: Int, avoid: String?): String = next(setIndex, avoid)
}
