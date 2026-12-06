package com.muyu.admin.ui

import android.content.Context
import android.content.res.ColorStateList
import android.graphics.Canvas
import android.graphics.ColorFilter
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.Path
import android.graphics.PixelFormat
import android.graphics.RadialGradient
import android.graphics.Rect
import android.graphics.RectF
import android.graphics.Shader
import android.graphics.drawable.Drawable
import android.graphics.drawable.RippleDrawable
import kotlin.math.max

/**
 * 液态玻璃按钮底纹（基础光影，和客户端同一套观感）。
 *
 * 三层：上浅下深的竖向渐变 → 左上角一团柔光 → 底部内阴影；外面描一圈 1dp 亮边。
 * 不做传感器/动画：手机后台按钮多、页面切换频繁，静态光影已经够「玻璃」，
 * 省下来的 GPU 留给列表滚动。外面套 RippleDrawable，按下仍有水波。
 */
class GlassDrawable(
    private val radiusPx: Float,
    private val primary: Boolean
) : Drawable() {

    private val fill = Paint(Paint.ANTI_ALIAS_FLAG)
    private val glow = Paint(Paint.ANTI_ALIAS_FLAG)
    private val edge = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE }
    private val rect = RectF()
    private val clip = Path()

    private var bodyShader: Shader? = null
    private var lightShader: Shader? = null
    private var shadeShader: Shader? = null

    private val bodyColors = if (primary) {
        intArrayOf(0x73F7DCA4.toInt(), 0x3DD8A64F, 0x26F0C979)
    } else {
        intArrayOf(0x33FFFFFF, 0x1FFFFFFF, 0x12FFFFFF)
    }
    private val edgeColor = if (primary) 0xA6FFEBC0.toInt() else 0x5CFFFFFF
    private val lightColor = if (primary) 0x66FFFFFF else 0x4DFFFFFF

    override fun onBoundsChange(bounds: Rect) {
        rect.set(bounds)
        val w = rect.width().toFloat()
        val h = max(rect.height().toFloat(), 1f)
        bodyShader = LinearGradient(0f, rect.top, 0f, rect.bottom,
            bodyColors, null, Shader.TileMode.CLAMP)
        lightShader = RadialGradient(
            rect.left + w * 0.24f, rect.top + h * 0.02f, max(w, h) * 0.72f,
            intArrayOf(lightColor, 0x14FFFFFF, 0x00FFFFFF),
            floatArrayOf(0f, 0.45f, 1f), Shader.TileMode.CLAMP)
        shadeShader = LinearGradient(0f, rect.bottom - h * 0.55f, 0f, rect.bottom,
            intArrayOf(0x00000000, if (primary) 0x3D000000 else 0x33000000),
            null, Shader.TileMode.CLAMP)
        clip.reset()
        clip.addRoundRect(rect, radiusPx, radiusPx, Path.Direction.CW)
    }

    override fun draw(canvas: Canvas) {
        if (rect.isEmpty) return
        canvas.save()
        canvas.clipPath(clip)

        fill.shader = bodyShader
        canvas.drawRoundRect(rect, radiusPx, radiusPx, fill)

        glow.shader = lightShader
        canvas.drawRect(rect, glow)

        glow.shader = shadeShader
        canvas.drawRect(rect, glow)
        glow.shader = null

        fill.shader = null
        fill.color = if (primary) 0x59FFFFFF else 0x3DFFFFFF
        canvas.drawRoundRect(
            rect.left + radiusPx * 0.45f, rect.top + 1.2f,
            rect.right - radiusPx * 0.45f, rect.top + 2.4f,
            radiusPx, radiusPx, fill)

        canvas.restore()

        edge.color = edgeColor
        edge.strokeWidth = max(1f, radiusPx * 0.045f)
        canvas.drawRoundRect(rect, radiusPx, radiusPx, edge)
    }

    override fun setAlpha(alpha: Int) {
        fill.alpha = alpha
        glow.alpha = alpha
        edge.alpha = alpha
        invalidateSelf()
    }

    override fun setColorFilter(colorFilter: ColorFilter?) {
        fill.colorFilter = colorFilter
        glow.colorFilter = colorFilter
        edge.colorFilter = colorFilter
        invalidateSelf()
    }

    @Deprecated("Deprecated in Java")
    override fun getOpacity(): Int = PixelFormat.TRANSLUCENT

    companion object {
        fun background(ctx: Context, primary: Boolean, radiusDp: Float = 12f): Drawable {
            val r = radiusDp * ctx.resources.displayMetrics.density
            val glass = GlassDrawable(r, primary)
            val ripple = ColorStateList.valueOf(
                if (primary) 0x40FFFFFF else 0x33E3B661)
            return RippleDrawable(ripple, glass, null)
        }
    }
}
