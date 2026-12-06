package com.muyu.woodfish.ui

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.RectF
import android.util.AttributeSet
import android.view.View
import kotlin.math.abs

/**
 * 红蓝对抗进度条：两条从中间各自向外（或对撞式）的色带。
 *
 * 布局（横向）：整条分左右两半，蓝军（我方）从中间向左推，红军（对方）从中间向右推；
 * 谁的敲击多，中间的分界点就往对面那边移 —— 视觉上一眼看出战况。
 * 顶部两个大数字是双方总数；分界点是个发光的小圆，随差值移动并带过冲动画。
 */
class VersusBarView @JvmOverloads constructor(
    context: Context, attrs: AttributeSet? = null
) : View(context, attrs) {

    private var blue = 0
    private var red = 0
    private var shownRatio = 0.5f          // 动画中的分界点位置（0..1）
    private var targetRatio = 0.5f
    private var lastFrame = 0L
    private var animating = false

    private val bgPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = 0xFF1A1512.toInt() }
    private val bluePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = 0xFF5B8DEF.toInt()
    }
    private val redPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = 0xFFE85D5D.toInt() }
    private val knobPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { color = Color.WHITE }
    private val knobGlow = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        color = 0x66FFFFFF
    }
    private val strokePaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeWidth = 3f
        color = 0xFF3A2F24.toInt()
    }

    private val rect = RectF()

    /** 更新双方计数；内部自动做平滑动画。 */
    fun setCounts(myHits: Int, oppHits: Int) {
        blue = myHits
        red = oppHits
        val total = myHits + oppHits
        targetRatio = if (total == 0) 0.5f
        else (myHits.toFloat() / total).coerceIn(0.05f, 0.95f)
        startAnim()
    }

    private fun startAnim() {
        if (animating) return
        animating = true
        lastFrame = 0L
        postInvalidateOnAnimation()
    }

    override fun onDraw(canvas: Canvas) {
        val w = width.toFloat()
        val h = height.toFloat()
        val mid = h / 2f
        val r = h / 2f

        // 底
        rect.set(0f, 0f, w, h)
        canvas.drawRoundRect(rect, r, r, bgPaint)
        canvas.drawRoundRect(rect, r, r, strokePaint)

        // 蓝军从左往右推到分界点；红军从右往左推到分界点
        val split = shownRatio * w
        rect.set(0f, 0f, split, h)
        canvas.save()
        canvas.clipRect(rect)
        canvas.drawRoundRect(rect, r, r, bluePaint)
        canvas.restore()
        rect.set(split, 0f, w, h)
        canvas.save()
        canvas.clipRect(rect)
        canvas.drawRoundRect(rect, r, r, redPaint)
        canvas.restore()

        // 分界点：白色发光圆
        canvas.drawCircle(split, mid, r * 0.62f, knobGlow)
        canvas.drawCircle(split, mid, r * 0.42f, knobPaint)

        // 动画：分界点向目标位置缓动
        val now = System.nanoTime()
        if (lastFrame != 0L) {
            val dt = ((now - lastFrame) / 1_000_000f).coerceIn(1f, 50f)
            shownRatio += (targetRatio - shownRatio) * (dt / 90f).coerceAtMost(0.5f)
        }
        lastFrame = now
        if (abs(targetRatio - shownRatio) > 0.002f) {
            postInvalidateOnAnimation()
        } else {
            shownRatio = targetRatio
            animating = false
        }
    }
}
