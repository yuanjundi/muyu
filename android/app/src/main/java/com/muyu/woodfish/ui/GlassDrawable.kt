package com.muyu.woodfish.ui

import android.content.res.ColorStateList
import android.graphics.Canvas
import android.graphics.Color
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
 * 液态玻璃按钮底纹（基础版光影）。
 *
 * 三层就够了，够用且不拖帧：
 *   1. **体积**：上浅下深的竖向渐变，看起来像一块有厚度的玻璃；
 *   2. **高光**：左上角一团柔和的白色径向光（固定光源，不做传感器/动画）；
 *   3. **内阴影 + 亮边**：底部压一道暗边、四周一圈 1dp 亮线，边缘才有「玻璃切口」的锋利感。
 *
 * 阴影只画在自身范围里（View 背景超出边界会被父容器裁掉），所以用内侧阴影而不是外投影。
 * 外面再套一层 RippleDrawable，按下仍有水波反馈。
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
        intArrayOf(0x38FFFFFF, 0x1FFFFFFF, 0x14FFFFFF)
    }
    private val edgeColor = if (primary) 0xA6FFEBC0.toInt() else 0x5CFFFFFF
    private val lightColor = if (primary) 0x66FFFFFF else 0x4DFFFFFF

    override fun onBoundsChange(bounds: Rect) {
        rect.set(bounds)
        val w = rect.width().toFloat()
        val h = max(rect.height().toFloat(), 1f)
        bodyShader = LinearGradient(0f, rect.top, 0f, rect.bottom,
            bodyColors, null, Shader.TileMode.CLAMP)
        // 左上角柔光
        lightShader = RadialGradient(
            rect.left + w * 0.24f, rect.top + h * 0.02f, max(w, h) * 0.72f,
            intArrayOf(lightColor, 0x14FFFFFF, 0x00FFFFFF),
            floatArrayOf(0f, 0.45f, 1f), Shader.TileMode.CLAMP)
        // 底部内侧阴影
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

        // 玻璃本体
        fill.shader = bodyShader
        canvas.drawRoundRect(rect, radiusPx, radiusPx, fill)

        // 左上柔光
        glow.shader = lightShader
        canvas.drawRect(rect, glow)

        // 底部内阴影，撑出厚度
        glow.shader = shadeShader
        canvas.drawRect(rect, glow)
        glow.shader = null

        // 顶部一条亮线（像光从上面切进来）
        fill.shader = null
        fill.color = if (primary) 0x59FFFFFF else 0x3DFFFFFF
        canvas.drawRoundRect(
            rect.left + radiusPx * 0.45f, rect.top + 1.2f,
            rect.right - radiusPx * 0.45f, rect.top + 2.4f,
            radiusPx, radiusPx, fill)

        canvas.restore()

        // 亮边（描在裁剪之外画，线条才不会被切一半）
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
        /** 带按压缩放反馈的玻璃背景。 */
        fun background(ctx: android.content.Context, primary: Boolean): Drawable {
            val r = (if (primary) 26f else 28f) * ctx.resources.displayMetrics.density
            val glass = GlassDrawable(r, primary)
            val ripple = ColorStateList.valueOf(
                if (primary) 0x40FFFFFF else 0x33E3B661)
            return RippleDrawable(ripple, glass, null)
        }
    }
}
