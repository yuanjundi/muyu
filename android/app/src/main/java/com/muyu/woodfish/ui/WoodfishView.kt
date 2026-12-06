package com.muyu.woodfish.ui

import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas
import android.view.Choreographer
import android.graphics.Color
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.Path
import android.graphics.RadialGradient
import android.graphics.RectF
import android.graphics.Shader
import android.graphics.Typeface
import android.os.SystemClock
import android.util.AttributeSet
import android.view.MotionEvent
import android.view.View
import kotlin.math.PI
import kotlin.math.atan2
import kotlin.math.cos
import kotlin.math.exp
import kotlin.math.hypot
import kotlin.math.min
import kotlin.math.sin
import kotlin.random.Random

/**
 * 木鱼本体：纯 Canvas 绘制（无位图资源）。
 * 敲击时木鱼挤压回弹 + 木槌挥下 + 金色涟漪 + 火星 + 连击进度环。
 * 所有动画都从同一个时间基准推导，页面退出后不会留下挂起的动画。
 */
class WoodfishView @JvmOverloads constructor(
    context: Context,
    attrs: AttributeSet? = null
) : View(context, attrs) {

    var onStrike: (() -> Unit)? = null

    private val density = resources.displayMetrics.density
    private val bodyPaint = Paint(Paint.ANTI_ALIAS_FLAG)
    private val detailPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE }
    private val slitPaint = Paint(Paint.ANTI_ALIAS_FLAG)
    private val glowPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE }
    private val sparkPaint = Paint(Paint.ANTI_ALIAS_FLAG)
    private val malletPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        strokeCap = Paint.Cap.ROUND
        style = Paint.Style.FILL
    }

    private val bodyPath = Path()
    private val slitPath = Path()
    private val tailPath = Path()
    private val headRect = RectF()
    private val shadowRect = RectF()
    private val arcRect = RectF()

    // ---------------- 静态鱼身烘焙成 GPU 纹理（2.2.0） ----------------
    // 鱼身本体（体渐变 / 漆面高光 / 木纹 / 鱼鳞 / 尾纹 / 嘴缝 / 轮廓光 / 皮肤纹样）一共
    // 三十多笔绘制，每帧还要新建十几个 RectF 和一个 Path —— 这些内容其实一个像素都不会变，
    // 变的只有整体缩放。以前每帧重画一遍，主线程就是这么被吃满的（实测 GPU 只用 1ms，
    // 说明卡顿跟显卡无关，全耗在 CPU 侧的准备上）。
    // 现在只在「尺寸 / 皮肤变化」时把它渲染进一张位图，每帧只做一次带缩放的纹理贴图，
    // 剩下的合成交给 GPU。
    private var bodyCache: Bitmap? = null
    private val bodyCachePaint = Paint(Paint.FILTER_BITMAP_FLAG or Paint.ANTI_ALIAS_FLAG)
    private val bodyDstRect = RectF()

    /** 一帧的绘制耗时（毫秒，主线程侧），给自检面板做前后对比用。 */
    private var drawCostEmaMs = 0f
    val drawCostMs: Float get() = drawCostEmaMs
    /** 是否命中硬件加速（正常都是 true，false 说明这台机器的绘制回退到软件了）。 */
    val hardwareAccelerated: Boolean get() = isHardwareAccelerated

    private companion object {
        /** 纹理留边：猫耳到 -1.12r、龙须到 1.05r，留到 1.25r 保证纹样不被裁掉。 */
        const val CACHE_EXTENT = 1.25f

        // 每帧都会用到的颜色，全部写成 int 字面量。
        // Color.parseColor 每次都解析十六进制字符串（还顺带分配 String），
        // 60fps 下每秒解析几百次，纯属白烧 CPU。
        val C_WOOD_GRAIN = 0xFF2A1608.toInt()
        val C_SCALE = 0xFFF6E4C2.toInt()
        val C_SLIT_WARM = 0xFFCE9F62.toInt()
        val C_RIM = 0xFFF0C98A.toInt()
        val C_GOLD = 0xFFE3B661.toInt()
        val C_MALLET_HANDLE_DARK = 0xFF5E3A1D.toInt()
        val C_MALLET_HANDLE_LIGHT = 0xFFA87340.toInt()
        val C_MALLET_HEAD_DARK = 0xFF74441F.toInt()
        val C_MALLET_HEAD_LIGHT = 0xFF9A6234.toInt()
        val C_MALLET_HEAD_SHADE = 0xFF2E1908.toInt()
        val C_RIPPLE_TOUCH = 0xFFF7E0AE.toInt()
        val C_RIPPLE_TOUCH_CORE = 0xFFFFF3D6.toInt()
        val C_RIPPLE_STRIKE = 0xFFF2CE86.toInt()
        val C_SPARK_WARM = 0xFFF2CE86.toInt()
        val C_SPARK_DEEP = 0xFFC98A3C.toInt()
        val C_BLESS_OUTLINE = 0xFF120B05.toInt()
        val C_SEAL = 0xFFB5342A.toInt()
        val C_DEFAULT_BODY = 0xFF7E4A22.toInt()

        /** 祝福最多同时存在多少条。每条一张小位图，32 条约 3MB，正常手速根本到不了。 */
        const val MAX_BLESSINGS = 32
    }

    private var cx = 0f
    private var cy = 0f
    private var radius = 0f
    private var bodyGradient: RadialGradient? = null
    private var slitGradient: LinearGradient? = null
    private var sheenGradient: RadialGradient? = null
    private var shadowGradient: RadialGradient? = null

    /** 2.0.0 商店皮肤：调色板与卡通纹样，切换后重建渐变即可，不重建 View。 */
    private var skinColors: List<Int> = listOf(
        Color.parseColor("#A86B36"), Color.parseColor("#7E4A22"),
        Color.parseColor("#532C13"), Color.parseColor("#261305"))
    private var skinMotif: String = ""
    private val motifPaint = Paint(Paint.ANTI_ALIAS_FLAG)

    fun setSkin(colors: List<String>, motif: String) {
        if (colors.size >= 4) {
            skinColors = colors.take(4).map {
                runCatching { Color.parseColor(it) }.getOrElse { c -> Color.parseColor("#7E4A22") }
            }
        }
        skinMotif = motif
        if (radius > 0.5f) buildGeometry()
        invalidate()
    }

    private var tapAtNanos = 0L
    /** 最近一次按下的落点（View 坐标）：敲击涟漪就画在这里，手指在哪亮在哪 */
    private var pressX = 0f
    private var pressY = 0f
    private var combo = 0
    private var comboAtNanos = 0L

    /**
     * 祝福文字。
     *
     * 以前是用 TextView + ViewPA 属性动画叠在 FrameLayout 里，快速连击时
     * 「移除旧条 → 新条从 alpha 0 渐显」会被下一次敲击直接打断，屏幕上什么都留不下。
     * 现在改成 Canvas 直接画，只要 strike() 执行就一定会被画出来，跟布局、post 时序无关。
     */
    private class BlessingText(
        val text: String,
        val startNanos: Long,
        val color: Int,
        val gradient: IntArray?,
        val sizeSp: Float,
        val serif: Boolean,
        val bold: Boolean,
        val strokeWidth: Float,
        val strokeColor: Int,
        val glowRadius: Float,
        val glowColor: Int,
        val seal: Boolean,
        val drift: Float,
        val comboLevel: Int
    ) {
        /**
         * 这一句的纹理：描边 + 渐变 + 柔光 + 印章只栅格化一次。
         * 以前每帧都要按新的字号重新排版、重新算阴影，快速连击时十几条同屏，
         * 一秒钟要把同一句话渲染上千遍 —— 这才是主线程真正的开销。
         */
        var bmp: Bitmap? = null
        var bmpLeft = 0f
        var bmpTop = 0f
    }

    /** 祝福的出生计数器，用来左右交替错位。 */
    private var blessCount = 0

    // ---------------- 自适应画质 ----------------
    // 不同机器/不同系统版本的绘制开销差得很远（这台是 120Hz 的，老的千元机可能只有 60Hz 还被
    // 各种后台拖累）。这里用「相邻两帧的间隔」当作性能探针，掉了就减特效，恢复了再加回来。
    private var lastFrameNanos = 0L
    private var frameEmaMs = 16.7f
    private var quality = 2                 // 2 高 / 1 中 / 0 低

    /** 当前估算帧率，给自检面板看的。 */
    val fpsEstimate: Int get() = (1000f / frameEmaMs).toInt().coerceIn(1, 120)
    val qualityName: String get() = when (quality) { 2 -> "高"; 1 -> "中"; else -> "低" }

    // ---------------- 固定 60fps ----------------
    // 之前跟随系统 vsync：120Hz 的机器会跑满 120fps，低画质时又降到 50fps，
    // 帧率忽高忽低。现在统一锁 60fps：用 Choreographer 对齐 vsync 避免抖动，
    // 但两次绘制间至少隔 16.67ms，高刷屏上隔一个 vsync 再画。
    private val choreographer = Choreographer.getInstance()
    private var lastDrawNanos = 0L
    private var frameScheduled = false
    private val frameCallback = object : Choreographer.FrameCallback {
        override fun doFrame(frameTimeNanos: Long) {
            frameScheduled = false
            val since = frameTimeNanos - lastDrawNanos
            // 留 1ms 容差：16.67ms 的目标，在高刷屏上隔 2 帧（120Hz 下 16.7ms）正好
            if (since >= 15_600_000L) {
                lastDrawNanos = frameTimeNanos
                invalidate()
            } else {
                scheduleFrame()   // 不到 60fps 的间隔，等下一个 vsync 再说
            }
        }
    }

    private fun scheduleFrame() {
        if (frameScheduled) return
        frameScheduled = true
        choreographer.postFrameCallback(frameCallback)
    }

    private fun sampleFrame(now: Long) {
        val prev = lastFrameNanos
        lastFrameNanos = now
        if (prev == 0L) return
        val dt = (now - prev) / 1_000_000f
        // 只统计「连续绘制」的间隔：空闲期、后台回来那一帧都太离谱，不能当性能样本
        if (dt < 4f || dt > 120f) return
        frameEmaMs = frameEmaMs * 0.88f + dt * 0.12f
        if (frameEmaMs > 26f && quality > 0) quality--
        else if (frameEmaMs < 17f && quality < 2) quality++
    }

    private class Ripple(val birth: Long, val x: Float, val y: Float,
                         /** true = 手指落点涟漪（小、快）；false = 敲击本体涟漪（大、慢） */
                         val touch: Boolean = false)
    private class Spark(
        val birth: Long, var x: Float, var y: Float,
        val vx: Float, val vy: Float, val size: Float, val color: Int
    )

    private val ripples = ArrayList<Ripple>()
    private val sparks = ArrayList<Spark>()
    private val blessings = ArrayList<BlessingText>()
    private val random = Random(System.nanoTime())

    private val textPaint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        textAlign = Paint.Align.CENTER
    }
    private val sealPaint = Paint(Paint.ANTI_ALIAS_FLAG)
    private val sealRect = RectF()
    /** 贴祝福纹理用：开双线性过滤，缩放时边缘不会出锯齿。 */
    private val blessBlitPaint = Paint(Paint.FILTER_BITMAP_FLAG)

    // Typeface.create 每次都要去系统字体表里查一遍；以前是每帧每条祝福都调一次。
    private val tfSerifNormal = Typeface.create("serif", Typeface.NORMAL)
    private val tfSerifBold = Typeface.create("serif", Typeface.BOLD)
    private val tfSansNormal = Typeface.create("sans-serif", Typeface.NORMAL)
    private val tfSansBold = Typeface.create("sans-serif", Typeface.BOLD)

    init {
        isClickable = true
        isFocusable = true
    }

    override fun onSizeChanged(w: Int, h: Int, oldw: Int, oldh: Int) {
        super.onSizeChanged(w, h, oldw, oldh)
        cx = w * 0.5f
        cy = h * 0.5f + min(w, h) * 0.035f
        radius = min(w, h) * 0.285f
        if (radius > 0.5f) buildGeometry() else { bodyGradient = null; slitGradient = null
            shadowGradient = null; sheenGradient = null; bodyCache = null }
    }

    private fun buildGeometry() {
        val r = radius
        // 极窄的布局（比如合奏页在小屏上被上下两块内容挤扁）会把高度压到 0，
        // RadialGradient 的半径必须 > 0，否则直接抛 IllegalArgumentException 崩在绘制线程上。
        if (r <= 0.5f) return
        bodyPath.reset()
        bodyPath.moveTo(-1.00f * r, -0.05f * r)
        bodyPath.cubicTo(-1.00f * r, -0.62f * r, -0.60f * r, -0.95f * r, 0.00f * r, -0.95f * r)
        bodyPath.cubicTo(0.56f * r, -0.95f * r, 0.98f * r, -0.64f * r, 1.00f * r, -0.06f * r)
        bodyPath.cubicTo(1.02f * r, 0.50f * r, 0.64f * r, 0.88f * r, 0.00f * r, 0.90f * r)
        bodyPath.cubicTo(-0.60f * r, 0.92f * r, -1.00f * r, 0.52f * r, -1.00f * r, -0.05f * r)
        bodyPath.close()

        slitPath.reset()
        slitPath.moveTo(-0.82f * r, 0.10f * r)
        slitPath.cubicTo(-0.56f * r, 0.36f * r, 0.22f * r, 0.32f * r, 0.78f * r, 0.04f * r)
        slitPath.cubicTo(0.80f * r, -0.01f * r, 0.80f * r, -0.03f * r, 0.78f * r, -0.05f * r)
        slitPath.cubicTo(0.22f * r, 0.15f * r, -0.54f * r, 0.13f * r, -0.82f * r, -0.06f * r)
        slitPath.close()

        bodyGradient = RadialGradient(
            -0.36f * r, -0.50f * r, 1.75f * r,
            intArrayOf(
                skinColors.getOrNull(0) ?: Color.parseColor("#A86B36"),
                skinColors.getOrNull(1) ?: Color.parseColor("#7E4A22"),
                skinColors.getOrNull(2) ?: Color.parseColor("#532C13"),
                skinColors.getOrNull(3) ?: Color.parseColor("#261305")
            ),
            floatArrayOf(0f, 0.30f, 0.66f, 1f),
            Shader.TileMode.CLAMP
        )
        slitGradient = LinearGradient(
            0f, 0.34f * r, 0f, -0.06f * r,
            Color.parseColor("#060301"), Color.parseColor("#2E1A0B"),
            Shader.TileMode.CLAMP
        )
        shadowGradient = RadialGradient(
            0f, 1.0f * r, 1.2f * r,
            intArrayOf(Color.argb(255, 0, 0, 0), Color.TRANSPARENT),
            null, Shader.TileMode.CLAMP
        )
        sheenGradient = RadialGradient(
            -0.44f * r, -0.56f * r, 0.66f * r,
            intArrayOf(Color.argb(64, 255, 238, 205), Color.argb(0, 255, 238, 205)),
            null, Shader.TileMode.CLAMP
        )
        // 渐变都建好了，顺手把静态鱼身烘焙成纹理（只在尺寸/皮肤变化时执行一次）
        rebuildBodyCache()
    }

    /**
     * 把「不动的鱼身」渲染进一张位图，之后每帧只贴这张图。
     *
     * 位图按 1:1 物理像素渲染（边长 ≈ 2.5r），贴回屏幕时不做重采样，清晰度和直接画一样。
     * 用软件 Canvas 渲染这一次是划算的：30 多笔绘制只付一次代价，换每帧省下来的主线程时间。
     */
    private fun rebuildBodyCache() {
        val r = radius
        if (r <= 0.5f) {
            bodyCache = null
            return
        }
        val half = r * CACHE_EXTENT
        val side = (half * 2f).toInt().coerceAtLeast(64)
        val bmp = Bitmap.createBitmap(side, side, Bitmap.Config.ARGB_8888)
        val c = Canvas(bmp)
        c.translate(side / 2f, side / 2f)
        drawFishBody(c)
        bodyCache = bmp
        val halfPx = side / 2f
        bodyDstRect.set(-halfPx, -halfPx, halfPx, halfPx)
    }

    override fun onTouchEvent(event: MotionEvent): Boolean {
        // 不可点击时连按压高亮都不要有：开场倒计时最后那 0.5 秒屏幕已经变亮，
        // 但这时还没到开局，必须让用户明确「点不动」，而不是点了有动画却不计数。
        if (!isEnabled || !isClickable) return false
        when (event.actionMasked) {
            MotionEvent.ACTION_DOWN -> {
                isPressed = true
                pressX = event.x
                pressY = event.y
                return true
            }
            MotionEvent.ACTION_UP -> {
                val wasPressed = isPressed
                isPressed = false
                if (wasPressed && withinFish(event.x, event.y)) {
                    pressX = event.x
                    pressY = event.y
                    performClick()
                }
                return true
            }
            MotionEvent.ACTION_CANCEL -> {
                isPressed = false
                return true
            }
        }
        return super.onTouchEvent(event)
    }

    override fun performClick(): Boolean {
        super.performClick()
        // 先让木鱼动起来（纯绘制，不依赖任何外部状态），再通知业务层计数。
        // 顺序很重要：即使 onStrike 里出了岔子，屏幕上也已经「敲到了」。
        strike(pressX, pressY)
        onStrike?.invoke()
        return true
    }

    private fun withinFish(x: Float, y: Float): Boolean {
        val dx = (x - cx) / (radius * 1.12f)
        val dy = (y - cy) / (radius * 1.02f)
        return hypot(dx, dy) <= 1.2f
    }

    /** @param px/ py 手指落点（View 坐标）；自动敲击没有落点，传 NaN 用默认位置 */
    fun strike(px: Float = Float.NaN, py: Float = Float.NaN) {
        val now = SystemClock.elapsedRealtimeNanos()
        tapAtNanos = now
        val hasPoint = !px.isNaN() && !py.isNaN()
        addRipple(now, if (hasPoint) px else cx + radius * 0.30f,
            if (hasPoint) py else cy - radius * 0.10f, touch = false)
        // 落点再补一圈小的：手指在哪里落下，哪里就先亮一下
        if (hasPoint) addRipple(now, px, py, touch = true)
        addSparks(now, if (combo >= 10) 18 else 11, px, py, hasPoint)
        invalidate()
    }

    fun setCombo(value: Int) {
        combo = value
        comboAtNanos = SystemClock.elapsedRealtimeNanos()
        invalidate()
    }

    fun burst(strength: Int = 2) {
        val now = SystemClock.elapsedRealtimeNanos()
        addRipple(now, cx + radius * 0.30f, cy - radius * 0.10f, touch = false)
        addSparks(now, 12 * strength, Float.NaN, Float.NaN, false)
        invalidate()
    }

    /**
     * 从木鱼里弹一句祝福，向上飘走。
     * @param comboLevel > 0 时表示这是连击提示（字号更小、跟当前连击数挂钩）
     */
    fun popBlessing(text: String, style: BlessStyle, comboLevel: Int = 0) {
        if (text.isEmpty() || radius <= 0f) return
        val now = SystemClock.elapsedRealtimeNanos()

        // 每敲一下就来一句，不做合并、不做数量上限。
        // 每条都独立走完自己 2.1 秒的一生（升起 → 停留 → 淡出），
        // 所以消失顺序天然就是出生的先后顺序，不会「飘到一半被顶掉」。
        blessings.add(
            BlessingText(
                text = text,
                startNanos = now,
                color = style.color,
                gradient = style.gradientColors,
                sizeSp = if (comboLevel > 0) 19f else style.sizeSp,
                serif = style.family == "serif",
                bold = style.bold,
                strokeWidth = style.strokeWidthDp * density,
                strokeColor = style.strokeColor,
                glowRadius = style.shadowRadiusDp * density,
                glowColor = style.shadowColor,
                seal = style.backgroundRes != null,
                drift = if (blessCount++ % 2 == 0) 0.26f else -0.26f,
                comboLevel = comboLevel
            )
        )
        // 不设数量上限：能同时存在多少条，只取决于它们各自的生命周期。
        // 2.1 秒的人生 + 人类手速，实际上最多十几条同时在飘，不会失控。
        // 这里只留一个远高于实际的安全阀，防止异常的连点把内存吃满。
        while (blessings.size > MAX_BLESSINGS) blessings.removeAt(0).bmp = null
        invalidate()
    }

    private fun addRipple(now: Long, x: Float, y: Float, touch: Boolean) {
        // 触点涟漪排在最前面：连的时候一次触摸只有一个，不参与 8 个上限的挤压
        if (touch) {
            ripples.add(Ripple(now, x, y, touch = true))
            if (ripples.count { it.touch } > 6) {
                ripples.firstOrNull { it.touch }?.let { ripples.remove(it) }
            }
        } else {
            ripples.add(Ripple(now, x, y))
        }
        while (ripples.size > 12) ripples.removeAt(0)
    }

    private fun addSparks(now: Long, count: Int, px: Float, py: Float, atPoint: Boolean) {
        // 火星是「大量小圆 + 逐个更新」的大头，低画质直接不画，中画质减半
        val n = when (quality) { 2 -> count; 1 -> (count * 2) / 3; else -> 0 }
        repeat(n) {
            // 手指敲击：火星从落点炸开；自动敲击：仍从木鱼缝上随机喷
            val t = random.nextFloat()
            val ox = if (atPoint) px + (random.nextFloat() - 0.5f) * radius * 0.30f
                     else cx + radius * (-0.36f + 0.86f * t)
            val oy = if (atPoint) py + (random.nextFloat() - 0.5f) * radius * 0.22f
                     else cy + radius * (0.02f + 0.06f * sin(t * PI.toFloat()))
            val angle = (-PI / 2 + (random.nextFloat() - 0.5f) * 2.6f).toFloat()
            val speed = (150f + random.nextFloat() * 330f) * density
            sparks.add(
                Spark(
                    now, ox, oy,
                    cos(angle) * speed, sin(angle) * speed,
                    (1.4f + random.nextFloat() * 2.2f) * density,
                    if (random.nextFloat() > 0.35f) C_SPARK_WARM else C_SPARK_DEEP
                )
            )
        }
        if (sparks.size > 120) sparks.subList(0, sparks.size - 120).clear()
    }

    override fun onDraw(canvas: Canvas) {
        if (radius <= 0f) return
        val now = SystemClock.elapsedRealtimeNanos()
        sampleFrame(now)
        val progress = if (tapAtNanos == 0L) 1f
        else ((now - tapAtNanos) / 340_000_000.0).toFloat().coerceIn(0f, 1f)
        val impulse = if (progress >= 1f) 0f
        else sin((progress * 1.55f).toFloat() * PI.toFloat()).coerceAtLeast(0f)

        drawShadow(canvas, impulse)
        drawComboAura(canvas, now)
        drawComboArc(canvas, now)

        canvas.save()
        canvas.translate(cx, cy)
        canvas.scale(1f - 0.050f * impulse, 1f + 0.042f * impulse, 0f, radius * 0.9f)

        // 静态鱼身 = 一次带缩放的纹理贴图（GPU 合成），不再每帧重画 30 多笔。
        val cache = bodyCache
        if (cache != null) {
            canvas.drawBitmap(cache, null, bodyDstRect, bodyCachePaint)
        } else {
            // 极端情况（缓存还没建好，比如首帧就被绘制）退回直接画，保证一定有东西看
            drawFishBody(canvas)
        }
        canvas.restore()

        drawMallet(canvas, impulse)
        drawRipples(canvas, now)
        drawSparks(canvas, now)
        drawBlessings(canvas, now)

        // 只统计真正绘制所花的时间（不含 submit），这就是我们能优化的那部分 CPU 开销
        val costMs = (SystemClock.elapsedRealtimeNanos() - now) / 1_000_000f
        if (costMs in 0f..120f) drawCostEmaMs = drawCostEmaMs * 0.85f + costMs * 0.15f

        // 只在真的有东西在动的时候请求下一帧。
        // 以前写成 combo >= 3 就一直重绘（连击光环早消失了还在 60fps 空转），白烧电。
        val auraIdle = (now - comboAtNanos) / 1_000_000_000f
        val animating = progress < 1f || ripples.isNotEmpty() || sparks.isNotEmpty() ||
            blessings.isNotEmpty() || (combo >= 3 && auraIdle < 1.8f)
        if (animating) {
            // 固定 60fps：不再随系统刷新率跑，也不随画质降帧
            scheduleFrame()
        } else {
            lastFrameNanos = 0L      // 动画结束，下一轮重新取样
        }
    }

    /**
     * 画「不动的鱼身」：体渐变、漆面高光、木纹、鱼鳞、尾纹、嘴缝、轮廓光、皮肤纹样。
     * 调用方已经 translate 到鱼中心；2.2.0 起只在烘焙纹理时（尺寸/皮肤变化）走一遍。
     */
    private fun drawFishBody(canvas: Canvas) {
        bodyPaint.shader = bodyGradient
        canvas.drawPath(bodyPath, bodyPaint)

        // 漆面高光（裁在鱼身内部，避免在背景上留一圈光晕）
        canvas.save()
        canvas.clipPath(bodyPath)
        bodyPaint.shader = sheenGradient
        canvas.drawCircle(-0.44f * radius, -0.56f * radius, 0.62f * radius, bodyPaint)
        bodyPaint.shader = null
        canvas.restore()

        // 木纹
        detailPaint.strokeWidth = 1.0f * density
        detailPaint.color = C_WOOD_GRAIN
        detailPaint.alpha = 42
        for (i in 0..2) {
            val offset = (i - 1) * 0.19f * radius
            arcRect.set(-0.86f * radius, -0.60f * radius + offset,
                0.86f * radius, 0.64f * radius + offset)
            canvas.drawArc(arcRect, 200f, 140f, false, detailPaint)
        }

        // 鱼鳞刻纹：只在右上侧刻两排（原来铺满腹部，跟开缝叠在一起像张笑脸）
        detailPaint.strokeWidth = 1.1f * density
        detailPaint.color = C_SCALE
        detailPaint.alpha = 26
        for (row in 0..1) {
            val yy = -0.52f + row * 0.17f
            for (col in 0..2) {
                val xx = 0.26f + col * 0.20f - (row % 2) * 0.10f
                arcRect.set((xx - 0.09f) * radius, (yy - 0.09f) * radius,
                    (xx + 0.09f) * radius, (yy + 0.09f) * radius)
                canvas.drawArc(arcRect, 195f, 150f, false, detailPaint)
            }
        }

        // 尾巴刻纹
        detailPaint.strokeWidth = 1.6f * density
        detailPaint.color = C_WOOD_GRAIN
        detailPaint.alpha = 80
        for (i in 0..3) {
            val sp = (i - 1.5f) * 0.11f
            tailPath.reset()
            tailPath.moveTo(0.70f * radius, 0.06f * radius)
            tailPath.quadTo(0.88f * radius, (0.06f + sp) * radius,
                0.99f * radius, (0.02f + sp * 1.6f) * radius)
            canvas.drawPath(tailPath, detailPaint)
        }

        // 嘴缝
        slitPaint.shader = slitGradient
        canvas.drawPath(slitPath, slitPaint)
        slitPaint.shader = null

        // 缝口内侧的一道暖光（很淡）：提示这是一道有厚度的凹槽，而不是画上去的黑条
        detailPaint.strokeWidth = 1.4f * density
        detailPaint.color = C_SLIT_WARM
        detailPaint.alpha = 46
        arcRect.set(-0.70f * radius, 0.02f * radius, 0.66f * radius, 0.46f * radius)
        canvas.drawArc(arcRect, 20f, 120f, false, detailPaint)

        // 顶部轮廓光
        detailPaint.strokeWidth = 2.2f * density
        detailPaint.color = C_RIM
        detailPaint.alpha = 100
        arcRect.set(-0.92f * radius, -0.86f * radius, 0.92f * radius, 0.90f * radius)
        canvas.drawArc(arcRect, 206f, 128f, false, detailPaint)

        drawMotif(canvas)
    }

    /** 商店皮肤的卡通纹样：全部是几笔 Canvas，不会给连击时的 60fps 绘制添大负担。 */
    private fun drawMotif(canvas: Canvas) {
        // 2.1.0：纹样绘制挪到 SkinArt，商店缩略图和这里用同一份实现，不会对不上。
        SkinArt.drawMotif(canvas, skinMotif, radius, density)
    }

    /** 连击 ≥3 时木鱼周围浮现脉动的金色光环，连击越高越明显。 */
    private fun drawComboAura(canvas: Canvas, now: Long) {
        if (combo < 3) return
        val idle = (now - comboAtNanos) / 1_000_000_000f
        val fade = 1f - (idle / 1.8f).coerceIn(0f, 1f)
        if (fade <= 0f) return
        val strength = min(combo, 30) / 30f
        val pulse = 1f + 0.028f * sin((now / 1_000_000_000.0 * 6.0).toFloat())
        glowPaint.style = Paint.Style.STROKE
        glowPaint.strokeWidth = (2.2f + 3.4f * strength) * density
        glowPaint.color = C_GOLD
        glowPaint.alpha = (125 * fade * (0.45f + 0.55f * strength)).toInt()
        canvas.drawCircle(cx, cy, radius * 1.17f * pulse, glowPaint)
        if (quality >= 2) {       // 外圈是纯装饰，性能不够就先砍它
            glowPaint.strokeWidth = 1.3f * density
            glowPaint.alpha = (58 * fade * strength).toInt()
            canvas.drawCircle(cx, cy, radius * 1.34f, glowPaint)
        }
        glowPaint.alpha = 255
        glowPaint.style = Paint.Style.STROKE
    }

    // 祝福在上面飘多久（秒）
    private val blessLife = 2.1f

    private fun drawBlessings(canvas: Canvas, now: Long) {
        if (blessings.isEmpty() || radius <= 0f) return
        var i = 0
        while (i < blessings.size) {
            val b = blessings[i]
            val life = (now - b.startNanos) / 1_000_000_000f
            if (life > blessLife) {
                b.bmp = null      // 丢引用交给 GC，不 recycle：硬件渲染的上一帧可能还引用着它
                blessings.removeAt(i)
                continue
            }
            val p = (life / blessLife).coerceIn(0f, 1f)

            // 淡入 → 停留 → 淡出
            val alpha = when {
                p < 0.11f -> p / 0.11f
                p > 0.60f -> ((1f - p) / 0.40f).coerceIn(0f, 1f)
                else -> 1f
            }
            // 弹出时轻微过冲，像被敲出来
            val pop = if (p < 0.20f) 0.58f + 0.50f * (p / 0.20f) else 1.08f - 0.08f * ((p - 0.20f) / 0.80f)

            // 一条连续曲线：开头猛冲、后面缓缓飘走，中间没有分段、没有跳变。
            // rise(t) = 1.75r·(1 − e^(−7t)) + 0.70r·t
            //   t=0.05s → 0.5r     t=0.25s → 1.6r   t=2.1s → 2.45r
            // 连击时隔 0.25 秒的两句天然差 1.3r，既叠得上也认得清，谁都不会瞬移。
            val rise = radius * (1.75f * (1f - exp(-7f * p)) + 0.70f * p)
            val x = cx + radius * b.drift
            val y = cy - radius * 0.30f - rise

            // 2.2.0：这句祝福只在第一次出场时栅格化一次，之后每帧只贴图 + 调透明度。
            if (b.bmp == null) rasterBlessing(b)
            val bmp = b.bmp
            if (bmp == null) { i++; continue }

            blessBlitPaint.alpha = (alpha * 255f).toInt().coerceIn(0, 255)
            canvas.save()
            canvas.translate(x, y)
            canvas.scale(pop, pop)
            canvas.drawBitmap(bmp, b.bmpLeft, b.bmpTop, blessBlitPaint)
            canvas.restore()
            i++
        }
    }

    /**
     * 把一句祝福渲染成一张小位图（深色描边 + 主题描边 + 渐变填充 + 柔光 + 印章底）。
     *
     * 文字阴影（setShadowLayer）在硬件加速画布上会触发额外的一层离屏渲染，
     * 每条每帧都要重做一次；改成纹理之后，这句祝福一辈子只付一次这个代价。
     */
    private fun rasterBlessing(b: BlessingText) {
        val comboBoost = if (b.comboLevel > 0) 1f + min(b.comboLevel, 20) * 0.014f else 1f
        val size = b.sizeSp * density * comboBoost
        val p = textPaint
        p.reset()
        p.isAntiAlias = true
        p.textAlign = Paint.Align.CENTER
        p.typeface = when {
            b.serif && b.bold -> tfSerifBold
            b.serif -> tfSerifNormal
            b.bold -> tfSansBold
            else -> tfSansNormal
        }
        p.textSize = size
        runCatching { p.letterSpacing = 0.06f }

        val textW = p.measureText(b.text)
        val pad = b.glowRadius + 8f * density + maxOf(b.strokeWidth, 2.6f * density)
        val fm = p.fontMetrics
        val ascent = -fm.ascent
        val descent = fm.descent
        val w = (textW + pad * 2f).toInt().coerceIn(8, 2048)
        val h = (ascent + descent + pad * 2f).toInt().coerceIn(8, 1024)

        val bmp = Bitmap.createBitmap(w, h, Bitmap.Config.ARGB_8888)
        val c = Canvas(bmp)
        // 把 (0,0) 对齐到「文字基线的水平中点」，这样贴图时按基线定位即可
        c.translate(w / 2f, pad + ascent)

        if (b.seal) {
            val sh = p.textSize + 13 * density
            val sw = min(textW + 20 * density, radius * 2.6f)
            sealPaint.color = C_SEAL
            sealPaint.alpha = 232
            sealRect.set(-sw / 2, -sh * 0.74f, sw / 2, sh * 0.28f)
            c.drawRoundRect(sealRect, 4 * density, 4 * density, sealPaint)
        }

        // 深色描边打底：金色渐变直接压在深棕木纹上会「糊」，
        // 先垫一圈近黑的细描边，字的轮廓立刻立起来。
        p.style = Paint.Style.STROKE
        p.strokeWidth = 2.6f * density
        p.shader = null
        p.color = C_BLESS_OUTLINE
        p.alpha = 140
        c.drawText(b.text, 0f, 0f, p)
        p.style = Paint.Style.FILL

        // 柔光不再受画质档位限制：只栅格化一次，留着它是纯赚的
        if (b.glowRadius > 0f) p.setShadowLayer(b.glowRadius, 0f, 0f, b.glowColor)
        if (b.strokeWidth > 0f) {
            p.style = Paint.Style.STROKE
            p.strokeWidth = b.strokeWidth
            p.color = b.strokeColor
            p.alpha = 235
            c.drawText(b.text, 0f, 0f, p)
            p.style = Paint.Style.FILL
        }

        val grad = b.gradient
        if (grad != null && grad.size >= 2) {
            p.shader = LinearGradient(0f, -p.textSize, 0f, 0f, grad, null, Shader.TileMode.CLAMP)
            p.color = Color.WHITE
        } else {
            p.shader = null
            p.color = b.color
        }
        p.alpha = 255
        c.drawText(b.text, 0f, 0f, p)

        p.shader = null
        p.clearShadowLayer()

        b.bmp = bmp
        b.bmpLeft = -w / 2f
        b.bmpTop = -(pad + ascent)
    }

    private fun drawShadow(canvas: Canvas, impulse: Float) {
        glowPaint.style = Paint.Style.FILL
        glowPaint.shader = shadowGradient
        glowPaint.alpha = (110 + 35 * impulse).toInt()
        canvas.save()
        canvas.translate(cx, cy)
        shadowRect.set(-radius, radius * 0.70f, radius, radius * 1.28f)
        canvas.drawOval(shadowRect, glowPaint)
        canvas.restore()
        glowPaint.alpha = 255
        glowPaint.shader = null
        glowPaint.style = Paint.Style.STROKE
    }

    private fun drawComboArc(canvas: Canvas, now: Long) {
        if (combo < 2) return
        val idle = (now - comboAtNanos) / 1_000_000_000f
        val alpha = (150 * (1f - (idle / 1.6f).coerceIn(0f, 1f))).toInt()
        if (alpha <= 0) return
        glowPaint.strokeWidth = 2.2f * density
        glowPaint.color = C_GOLD
        glowPaint.alpha = alpha
        arcRect.set(cx - radius * 1.22f, cy - radius * 1.16f,
            cx + radius * 1.22f, cy + radius * 1.2f)
        canvas.drawArc(
            arcRect,
            -90f, 360f * (combo.coerceAtMost(20) / 20f), false, glowPaint
        )
    }

    private fun drawMallet(canvas: Canvas, impulse: Float) {
        val r = radius
        val pivotX = cx + 1.34f * r
        val pivotY = cy - 1.42f * r
        val headX = cx + 0.62f * r
        val headY = cy - 0.86f * r
        val dx = headX - pivotX
        val dy = headY - pivotY
        val angle = Math.toDegrees(atan2(dy, dx).toDouble()).toFloat()
        val swing = -16f + 26f * impulse

        canvas.save()
        canvas.translate(pivotX, pivotY)
        canvas.rotate(swing)

        malletPaint.style = Paint.Style.STROKE
        malletPaint.color = C_MALLET_HANDLE_DARK
        malletPaint.strokeWidth = 0.095f * r
        canvas.drawLine(0f, 0f, dx, dy, malletPaint)
        malletPaint.color = C_MALLET_HANDLE_LIGHT
        malletPaint.strokeWidth = 0.030f * r
        canvas.drawLine(0f, 0f, dx, dy, malletPaint)

        malletPaint.style = Paint.Style.FILL
        canvas.translate(dx, dy)
        canvas.rotate(angle + 90f)
        headRect.set(-0.31f * r, -0.145f * r, 0.31f * r, 0.145f * r)
        malletPaint.color = C_MALLET_HEAD_DARK
        canvas.drawRoundRect(headRect, 0.22f * r, 0.22f * r, malletPaint)
        headRect.set(-0.31f * r, -0.145f * r, 0.31f * r, 0.055f * r)
        malletPaint.color = C_MALLET_HEAD_LIGHT
        canvas.drawRoundRect(headRect, 0.20f * r, 0.20f * r, malletPaint)
        headRect.set(-0.31f * r, 0.03f * r, 0.31f * r, 0.145f * r)
        malletPaint.color = C_MALLET_HEAD_SHADE
        canvas.drawRoundRect(headRect, 0.10f * r, 0.10f * r, malletPaint)

        canvas.restore()
    }

    private fun drawRipples(canvas: Canvas, now: Long) {
        val iterator = ripples.iterator()
        while (iterator.hasNext()) {
            val ripple = iterator.next()
            val age = (now - ripple.birth) / 1_000_000_000f
            val life = if (ripple.touch) 0.34f else 0.85f
            if (age > life) {
                iterator.remove()
                continue
            }
            val p = (age / life).coerceIn(0f, 1f)
            val ease = 1f - (1f - p) * (1f - p)   // 先快后慢：扩散得干脆，收尾不拖
            if (ripple.touch) {
                // 落点涟漪：小圈从指尖扩到 ~37dp，配一个中心高光点，
                // 400ms 内淡出。尺寸按 dp 算，跟木鱼大小和屏幕密度都解耦。
                glowPaint.strokeWidth = (2.0f * (1f - p) + 0.8f) * density
                glowPaint.color = C_RIPPLE_TOUCH
                glowPaint.alpha = ((1f - p) * 190).toInt().coerceIn(0, 255)
                canvas.drawCircle(ripple.x, ripple.y, (5f + 22f * ease) * density, glowPaint)
                sparkPaint.color = C_RIPPLE_TOUCH_CORE
                sparkPaint.alpha = ((1f - p) * (1f - p) * 180).toInt().coerceIn(0, 255)
                canvas.drawCircle(ripple.x, ripple.y, (3.0f * (1f - p * 0.7f)) * density, sparkPaint)
            } else {
                glowPaint.strokeWidth = (2.4f * (1f - p) + 0.6f) * density
                glowPaint.color = C_RIPPLE_STRIKE
                glowPaint.alpha = ((1f - p) * 120).toInt()
                canvas.drawCircle(ripple.x, ripple.y, radius * (0.25f + ease * 1.15f), glowPaint)
            }
        }
    }

    private fun drawSparks(canvas: Canvas, now: Long) {
        val iterator = sparks.iterator()
        while (iterator.hasNext()) {
            val spark = iterator.next()
            val age = (now - spark.birth) / 1_000_000_000f
            if (age > 0.9f) {
                iterator.remove()
                continue
            }
            val x = spark.x + spark.vx * age
            val y = spark.y + spark.vy * age + 0.5f * 1500f * density * age * age
            sparkPaint.color = spark.color
            sparkPaint.alpha = ((1f - age / 0.9f) * 220).toInt().coerceIn(0, 255)
            canvas.drawCircle(x, y, spark.size * (1f - age * 0.4f).coerceAtLeast(0.3f), sparkPaint)
        }
    }
}
