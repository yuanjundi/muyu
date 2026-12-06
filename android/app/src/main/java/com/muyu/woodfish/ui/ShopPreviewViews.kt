package com.muyu.woodfish.ui

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.Path
import android.graphics.Rect
import android.graphics.RectF
import android.util.AttributeSet
import android.view.View
import com.muyu.woodfish.core.ShopKit
import kotlin.math.min

/**
 * 2.1.0 商店商品预览控件。
 *
 * 三种形态：
 *  * [SkinThumbView]   —— 皮肤缩略图，画的是和房间里那只一模一样的木鱼（走 SkinArt）。
 *  * [EntryThumbView]  —— 入场动效预览，循环播放 1.4 秒的入场动画（也走 SkinArt）。
 *  * 喇叭图标 / 祝福语 / 字体样张由 ShopActivity 用现成控件拼（文字类不需要自绘）。
 *
 * 2.2.0 起这两类控件都不再每帧分配对象、也不再每帧解析颜色字符串：
 * 商店一页最多十几张卡片，之前光是底框的 RectF 就每帧新建二十几个。
 */
private object ThumbStyle {
    val C_BG = 0xFF1E170F.toInt()
    val C_EDGE = 0xFF5C4526.toInt()
    val C_PLAY = 0xFFE8BF6A.toInt()
    const val RADIUS = 10f
}

class SkinThumbView @JvmOverloads constructor(
    context: Context, attrs: AttributeSet? = null
) : View(context, attrs) {

    private val bgPaint = Paint(Paint.ANTI_ALIAS_FLAG)
    private val ringPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE }
    private val cardRect = RectF()

    private var skinId: String = "skin_default"
    private var motif: String = ""

    /** 调色板解析结果：只在 setSkin 时算一次，绘制时直接用。 */
    private var paletteInts: List<Int> = emptyList()

    fun setSkin(id: String, pal: List<String>, mot: String) {
        skinId = id
        motif = mot
        val src = if (pal.size >= 4) pal else ShopKit.palette(id)
        paletteInts = src.map {
            runCatching { Color.parseColor(it) }.getOrElse { 0xFF7E4A22.toInt() }
        }
        invalidate()
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        val w = width.toFloat()
        val h = height.toFloat()
        if (w <= 0 || h <= 0) return
        // 底：深色圆角方块 + 金边，像一张小卡
        cardRect.set(1f, 1f, w - 1f, h - 1f)
        bgPaint.color = ThumbStyle.C_BG
        canvas.drawRoundRect(cardRect, ThumbStyle.RADIUS, ThumbStyle.RADIUS, bgPaint)
        ringPaint.color = ThumbStyle.C_EDGE
        ringPaint.strokeWidth = 2f
        canvas.drawRoundRect(cardRect, ThumbStyle.RADIUS, ThumbStyle.RADIUS, ringPaint)

        val r = min(w, h) * 0.30f
        if (r <= 1f) return
        SkinArt.drawFish(canvas, w * 0.5f, h * 0.52f, r, paletteInts, motif,
            0f, resources.displayMetrics.density)
    }
}

/**
 * 入场动效预览：把 1.4 秒的入场动画在小框里循环播，
 * 用户在商店里看到的就是进房间后真正播的那一段。
 */
class EntryThumbView @JvmOverloads constructor(
    context: Context, attrs: AttributeSet? = null
) : View(context, attrs) {

    private val bgPaint = Paint(Paint.ANTI_ALIAS_FLAG)
    private val ringPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE }
    private val playPath = Path()
    private val cardRect = RectF()
    private val visibleRect = Rect()

    private var effect: String = ""
    private var started = 0L
    private var running = false

    fun setEffect(kind: String) {
        effect = kind
        started = System.currentTimeMillis()
        running = true
        invalidate()
    }

    override fun onDetachedFromWindow() {
        running = false
        super.onDetachedFromWindow()
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        val w = width.toFloat()
        val h = height.toFloat()
        if (w <= 0 || h <= 0) return
        cardRect.set(1f, 1f, w - 1f, h - 1f)
        bgPaint.color = ThumbStyle.C_BG
        canvas.drawRoundRect(cardRect, ThumbStyle.RADIUS, ThumbStyle.RADIUS, bgPaint)
        ringPaint.color = ThumbStyle.C_EDGE
        ringPaint.strokeWidth = 2f
        canvas.drawRoundRect(cardRect, ThumbStyle.RADIUS, ThumbStyle.RADIUS, ringPaint)

        val r = min(w, h) * 0.20f
        if (r <= 1f) return
        val cx = w * 0.5f
        val cy = h * 0.52f
        // 滚出屏幕的卡片不再排下一帧：12 张入场预览一起跑就是 720 次绘制/秒，
        // 用户根本看不见，白白让 GPU 和主线程陪着转。滑回来时父容器会重新绘制这棵子树，
        // 那时 onDraw 再次命中这里，动画自然接上。
        if (running && getLocalVisibleRect(visibleRect)) {
            val p = ((System.currentTimeMillis() - started) % 1400L) / 1400f
            val fade = (1f - p * p).coerceIn(0f, 1f)
            SkinArt.drawEntry(canvas, effect, p, cx, cy, r, fade)
            postInvalidateDelayed(16)
        }
        // 右下角小三角，表示「这是段动画」
        playPath.reset()
        playPath.moveTo(w - 16f, h - 22f)
        playPath.lineTo(w - 16f, h - 9f)
        playPath.lineTo(w - 7f, h - 15.5f)
        playPath.close()
        bgPaint.color = ThumbStyle.C_PLAY
        canvas.drawPath(playPath, bgPaint)
    }
}
