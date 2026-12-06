package com.muyu.woodfish.ui

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.RectF
import android.graphics.Shader
import android.util.AttributeSet
import android.view.View

/**
 * 背景：深墨底 + 一圈淡淡的「圆相」+ 几道同心圆。
 * 纯静态绘制，不参与动画，开销可以忽略。
 */
class ZenBackgroundView @JvmOverloads constructor(
    context: Context,
    attrs: AttributeSet? = null
) : View(context, attrs) {

    private val bgPaint = Paint(Paint.ANTI_ALIAS_FLAG)
    private val ringPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        color = Color.parseColor("#E3B661")
    }
    private val ensoPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        color = Color.parseColor("#E3B661")
        strokeCap = Paint.Cap.ROUND
    }
    private var shader: Shader? = null

    override fun onSizeChanged(w: Int, h: Int, oldw: Int, oldh: Int) {
        shader = LinearGradient(
            0f, 0f, 0f, h.toFloat(),
            intArrayOf(
                Color.parseColor("#211710"),
                Color.parseColor("#140E09"),
                Color.parseColor("#080605")
            ),
            floatArrayOf(0f, 0.55f, 1f),
            Shader.TileMode.CLAMP
        )
        bgPaint.shader = shader
    }

    override fun onDraw(canvas: Canvas) {
        canvas.drawRect(0f, 0f, width.toFloat(), height.toFloat(), bgPaint)

        val cx = width * 0.5f
        val cy = height * 0.46f
        val base = minOf(width, height) * 0.5f
        val stroke = 1f * resources.displayMetrics.density

        ringPaint.strokeWidth = stroke
        ringPaint.alpha = 26
        canvas.drawCircle(cx, cy, base * 0.92f, ringPaint)
        ringPaint.alpha = 20
        canvas.drawCircle(cx, cy, base * 0.74f, ringPaint)
        ringPaint.alpha = 14
        canvas.drawCircle(cx, cy, base * 1.08f, ringPaint)

        ensoPaint.strokeWidth = 2.2f * resources.displayMetrics.density
        ensoPaint.alpha = 30
        val rect = RectF(cx - base * 0.62f, cy - base * 0.62f, cx + base * 0.62f, cy + base * 0.62f)
        canvas.drawArc(rect, 118f, 296f, false, ensoPaint)
    }
}
