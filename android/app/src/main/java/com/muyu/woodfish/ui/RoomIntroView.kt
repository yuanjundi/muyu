package com.muyu.woodfish.ui

import android.content.Context
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.RectF
import android.graphics.Typeface
import android.os.SystemClock
import android.util.AttributeSet
import android.view.View
import com.muyu.woodfish.core.ShopKit
import kotlin.math.min

/**
 * 房间开场动画（全屏覆盖层），PK 与合奏共用。
 *
 * 时间轴 = **每人 2.2 秒的入场段 + 3 秒大数字倒计时**（倒计时不算在入场段里）：
 *   0.0s   亮场，露出对战主界面，所有席位是**空的**（0.6 秒后压暗）
 *   之后按座位顺序（房主 → 后来者，合奏即声部 1..7）逐人演：
 *     入场特效全屏放大 0.7s → 个人信息卡 1.0s → 背景变亮、木鱼带底盘滑进席位 0.5s
 *   两人时入场段正好 5 秒，与 PK 原来的节奏完全一致；
 *   人多了按人数线性延长（服务端 [jam.intro_lead_ms] 用同一套公式算窗口），
 *   超过 11 秒就整体压缩，不会为了七个人让全队干等半分钟。
 *   最后 3 秒中央大号卡通数字 3-2-1，最后 0.5 秒背景变亮但木鱼仍不可点。
 *
 * 客户端拿服务端下发的剩余窗口时长（`countdown` / `startedAt - now`）当总时长，
 * 中间全部按比例，所以网络慢一点也能整段演完，不会演到一半被开局切断。
 */
class RoomIntroView @JvmOverloads constructor(
    context: Context, attrs: AttributeSet? = null
) : View(context, attrs) {

    /** 一个席位的几何：底盘框 + 木鱼中心与半径（都换算到本视图坐标系）。 */
    data class Seat(val frame: RectF, val cx: Float, val cy: Float, val r: Float)

    data class Player(
        val name: String,
        val skinId: String,
        val effect: String,
        val merit: Long,
        val rank: String,
        val isMe: Boolean,
        val sceneKind: String = "none"
    )

    private companion object {
        const val DIM_MAX = 0.92f
        const val DIM_FLY = 0.20f
        const val MAX_COUNTDOWN_MS = 3000f
        /** 普通入场段 2.2 秒；装备天幕的人拉长到 5 秒，与服务端一致。 */
        const val BASE_MS = 2200f
        const val SCENE_MS = 5000f
        const val BRIGHT_TAIL_MS = 500f

        /** 每人 2.2 秒内：入场 32% / 信息卡 45% / 滑入 23%（PK 老参数 0.7+1.0+0.5）。 */
        const val ENTRY_FRAC = 0.32f
        const val SLIDE_FRAC = 0.77f
    }

    private var players: List<Player> = emptyList()
    private var seatsG: List<Seat> = emptyList()
    private var startAt = 0L
    private var totalMs = 8000L
    private var running = false
    private var done: (() -> Unit)? = null

    // ---- 时间轴（毫秒，play() 时按人数与总时长算出来）----
    private var emptyMs = 600f
    /** 每个人自己的入场时长：有天幕的 8 秒，没有的 2.2 秒。 */
    private val segMs = FloatArray(8)
    private var countdownMs = 3000f

    private val dim = Paint()
    private val text = Paint(Paint.ANTI_ALIAS_FLAG).apply { textAlign = Paint.Align.CENTER }
    private val stroke = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        textAlign = Paint.Align.CENTER
    }
    private val fill = Paint(Paint.ANTI_ALIAS_FLAG)
    private val card = RectF()
    private val density = resources.displayMetrics.density

    /**
     * 入场特效底下的全屏光晕。
     *
     * 特效本身是细线/小粒子，压在 92% 的暗场上几乎看不见，看着就像「被什么挡住了」。
     * 加一层从中心散开的暖色径向光，整块屏幕先亮起来，粒子和光圈才有对比度。
     * 半径/圆心固定，只在尺寸变化时建一次 Shader，逐帧只改 alpha。
     */
    private var glow: Paint? = null
    private var glowKey = 0

    fun play(list: List<Player>, seats: List<Seat>, durationMs: Long,
             onDone: () -> Unit) {
        if (list.isEmpty() || seats.isEmpty()) {
            onDone()
            return
        }
        players = list
        seatsG = seats
        totalMs = durationMs.coerceIn(3000L, 26000L)
        buildSchedule()
        done = onDone
        startAt = SystemClock.elapsedRealtime()
        running = true
        invalidate()
    }

    fun cancel() {
        running = false
        done = null
        invalidate()
    }

    /** 还差多少毫秒演完；没在播就是 0。 */
    fun remainingMs(): Long =
        if (!running) 0L else (totalMs - (SystemClock.elapsedRealtime() - startAt)).coerceAtLeast(0L)

    /**
     * 时间轴：空席位 0.6 秒 + 每个人各自的入场段 + 3 秒倒计时。
     *
     * 入场段不再「平均分」：**装备了天幕的人给 5 秒**（背景要看得清），
     * 其他人还是 2.2 秒。服务端 `jam.intro_lead_ms(n, scenes)` 用同一套公式算开局窗口，
     * 所以演完刚好开敲；万一碰到版本不一致（窗口比预期短/长），这里按比例缩一下自洽。
     */
    private fun buildSchedule() {
        val n = players.size.coerceAtLeast(1)
        val total = totalMs.toFloat()
        countdownMs = min(MAX_COUNTDOWN_MS, total * 0.45f)
        emptyMs = min(600f, total * 0.10f)
        var want = 0f
        for (i in 0 until n) {
            segMs[i] = if (players[i].sceneKind != "none") SCENE_MS else BASE_MS
            want += segMs[i]
        }
        val avail = (total - countdownMs - emptyMs).coerceAtLeast(1f)
        val k = avail / want
        for (i in 0 until n) segMs[i] = (segMs[i] * k).coerceAtLeast(240f)
    }

    private fun entryStart(i: Int): Float {
        var s = emptyMs
        for (j in 0 until i) s += segMs[j]
        return s
    }

    private fun seg(i: Int) = segMs[i]
    private fun infoStart(i: Int) = entryStart(i) + seg(i) * ENTRY_FRAC
    private fun slideStart(i: Int) = entryStart(i) + seg(i) * SLIDE_FRAC
    private fun slideEnd(i: Int) = entryStart(i) + seg(i)

    override fun onAttachedToWindow() {
        super.onAttachedToWindow()
        // 只有开场动画期间才开传感器，平时不耗电
        runCatching { TiltLight.start(context) }
    }

    override fun onDetachedFromWindow() {
        running = false
        done = null
        runCatching { TiltLight.stop() }
        super.onDetachedFromWindow()
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        if (!running || width <= 0 || height <= 0) return
        val now = SystemClock.elapsedRealtime()
        val t = ((now - startAt).toFloat()).coerceIn(0f, totalMs.toFloat())

        // 天幕：正在入场的那个人，把他装备的背景铺满全屏，淡入淡出；
        // 没装备就是默认的半透明黑（下面照常画）
        val sceneAlpha = sceneAlphaFor(t)
        if (sceneAlpha > 0f) {
            SkinArt.drawScene(canvas, width.toFloat(), height.toFloat(),
                currentScene(), now, sceneAlpha, TiltLight.x, TiltLight.y)
        }

        val dark = dimFor(t) * (1f - 0.55f * sceneAlpha.coerceIn(0f, 1f))
        if (dark > 0f) {
            dim.color = Color.argb((dark * 255).toInt(), 6, 5, 4)
            canvas.drawRect(0f, 0f, width.toFloat(), height.toFloat(), dim)
        }

        val cx = width * 0.5f
        val cy = height * 0.47f
        // 「全屏展示」：半径按屏幕短边 0.36 倍，粒子/光圈铺满整屏中心区。
        val entryR = min(width, height) * 0.36f

        // 入场特效（全屏放大版，和商店预览同一套绘制）
        for (i in players.indices) {
            if (t < entryStart(i) || t >= infoStart(i)) continue
            val q = ((t - entryStart(i)) / (infoStart(i) - entryStart(i))).coerceIn(0f, 1f)
            drawGlow(canvas, cx, cy, entryR, q)
            SkinArt.drawEntry(canvas, players[i].effect, q, cx, cy, entryR,
                (1f - q * q).coerceIn(0f, 1f))
        }

        // 木鱼滑进席位（先画全部的席位底盘与木鱼，再画信息卡，
        // 否则后来者的卡片会被前面已经落座的木鱼压住）
        for (i in players.indices) {
            if (t < slideStart(i) || i >= seatsG.size) continue
            drawSeatFrame(canvas, seatsG[i], players[i].isMe)
            val q = ((t - slideStart(i)) / (slideEnd(i) - slideStart(i))).coerceIn(0f, 1f)
            drawSlide(canvas, players[i], seatsG[i], q, cx, cy)
        }

        // 信息卡
        for (i in players.indices) {
            if (t < infoStart(i) || t >= slideStart(i)) continue
            drawInfo(canvas, players[i], (t - infoStart(i)) / (slideStart(i) - infoStart(i)))
        }

        // 大号卡通倒计时
        val countStart = totalMs - countdownMs
        if (t >= countStart) {
            val q = ((t - countStart) / countdownMs).coerceIn(0f, 1f)
            val step = (q * 3f).coerceIn(0f, 2.999f)
            val n = 3 - step.toInt()
            drawBigNumber(canvas, n, step - step.toInt())
        }

        if (now - startAt >= totalMs) {
            running = false
            val cb = done
            done = null
            invalidate()
            cb?.invoke()
            return
        }
        postInvalidateOnAnimation()
    }

    /** 当前正在入场的那个人的天幕类型（取正在入场且没结束时最后一位）。 */
    private fun currentScene(): String {
        val t = ((android.os.SystemClock.elapsedRealtime() - startAt).toFloat())
        var kind = "none"
        for (i in players.indices) {
            if (t >= entryStart(i) && t < slideEnd(i)) kind = players[i].sceneKind
        }
        return kind
    }

    /** 天幕透明度：入场段前 15% 淡入、后 15% 淡出，中间保持。 */
    private fun sceneAlphaFor(t: Float): Float {
        var a = 0f
        for (i in players.indices) {
            val s0 = entryStart(i)
            val s1 = slideEnd(i)
            if (t < s0 || t >= s1) continue
            val span = (s1 - s0).coerceAtLeast(1f)
            val q = (t - s0) / span
            a = maxOf(a, when {
                q < 0.15f -> q / 0.15f
                q > 0.85f -> (1f - q) / 0.15f
                else -> 1f
            }.coerceIn(0f, 1f))
        }
        return if (players.isEmpty()) 0f else a
    }

    /** 全屏暖色光晕：0 → 亮 → 收，跟着入场特效一起呼吸。 */
    private fun drawGlow(canvas: Canvas, cx: Float, cy: Float, r: Float, q: Float) {
        val key = (r.toInt().coerceAtLeast(1)) * 31 + width * 7 + height * 131
        if (glow == null || glowKey != key) {
            val p = Paint(Paint.ANTI_ALIAS_FLAG)
            p.shader = android.graphics.RadialGradient(
                cx, cy, r * 1.85f,
                intArrayOf(0x66FFDD9E.toInt(), 0x33FFC978, 0x00000000),
                floatArrayOf(0f, 0.42f, 1f),
                android.graphics.Shader.TileMode.CLAMP
            )
            glow = p
            glowKey = key
        }
        // 前 15% 快速亮起，之后缓慢收掉
        val a = when {
            q < 0.15f -> q / 0.15f
            else -> (1f - (q - 0.15f) / 0.85f).coerceIn(0f, 1f)
        }
        val g = glow ?: return
        g.alpha = (170 * a).toInt().coerceIn(0, 255)
        canvas.drawRect(0f, 0f, width.toFloat(), height.toFloat(), g)
    }

    /**
     * 背景暗度：入场/信息卡阶段全暗，某人滑入席位时短暂变亮，
     * 倒计时全暗，最后 0.5 秒变亮但木鱼仍不可点。
     */
    private fun dimFor(t: Float): Float {
        val total = totalMs.toFloat()
        val brightStart = total - BRIGHT_TAIL_MS
        if (t >= brightStart) {
            return lerp(DIM_MAX, 0f, (t - brightStart) / BRIGHT_TAIL_MS)
        }
        if (t < emptyMs) return lerp(0.55f, DIM_MAX, t / emptyMs.coerceAtLeast(1f))
        for (i in players.indices) {
            val s = slideStart(i)
            val e = slideEnd(i)
            if (t >= s && t < e) return DIM_FLY
            if (t >= e && t < e + 180f) return lerp(DIM_FLY, DIM_MAX, (t - e) / 180f)
        }
        return DIM_MAX
    }

    /** 进场特效之后的名字卡：淡入 + 上浮。 */
    private fun drawInfo(canvas: Canvas, pl: Player, q: Float) {
        val a = when {
            q < 0.2f -> q / 0.2f
            q > 0.85f -> (1f - q) / 0.15f
            else -> 1f
        }.coerceIn(0f, 1f)
        val alpha = (a * 255).toInt()
        val cx = width * 0.5f

        // 卡片位置不能拍死：木鱼席在不同机型上的高度差别很大（PK 两人在 19% 处，
        // 合奏七人宫格能占到 30%~60%）。拍死在 40% 高度就会和席位撞上。
        // 规则：在席位上方 / 下方挑一块更大的空白居中放；放不下就整体缩放。
        val cardW0 = min(width * 0.72f, 330f * density)
        val cardH0 = 104f * density
        val gap = 14f * density
        var cy = height * 0.44f
        var scale = 1f
        if (seatsG.isNotEmpty()) {
            val top = seatsG.minOf { it.frame.top }
            val bottom = seatsG.maxOf { it.frame.bottom }
            val above = (top - gap).coerceAtLeast(0f)
            val below = (height - bottom - gap).coerceAtLeast(0f)
            val band = maxOf(above, below)
            scale = (band / cardH0).coerceIn(0.55f, 1f)
            cy = if (above >= below) above * 0.5f
            else bottom + gap + below * 0.5f
        }
        val w = cardW0 * scale
        val h = cardH0 * scale
        cy += (1f - q) * 10f * density          // 上浮入场
        card.set(cx - w * 0.5f, cy - h * 0.5f, cx + w * 0.5f, cy + h * 0.5f)
        fill.color = Color.argb((alpha * 0.62f).toInt(), 26, 20, 14)
        canvas.drawRoundRect(card, 14f * density * scale, 14f * density * scale, fill)
        stroke.color = Color.argb((alpha * 0.75f).toInt(), 201, 164, 92)
        stroke.strokeWidth = 1.4f * density
        canvas.drawRoundRect(card, 14f * density * scale, 14f * density * scale, stroke)

        val inner = w - 18f * density * scale   // 正文可用宽度（留内边距）
        val name = pl.name + if (pl.isMe) "（我）" else ""

        text.typeface = Typeface.SERIF
        text.textSize = fitSize(name, 25f * density * scale, inner)
        text.color = Color.argb(alpha, 242, 206, 134)
        canvas.drawText(name, cx, cy - 26f * density * scale, text)

        text.typeface = Typeface.DEFAULT
        text.textSize = 12f * density * scale
        text.color = Color.argb((alpha * 0.9f).toInt(), 200, 186, 160)
        canvas.drawText(fitText("皮肤 · " + ShopKit.name(pl.skinId), inner),
            cx, cy + 2f * density * scale, text)
        canvas.drawText(fitText("累计功德 " + fmt(pl.merit), inner),
            cx, cy + 20f * density * scale, text)

        // 段位占位：等段位系统上线只改这一行
        text.textSize = 11f * density * scale
        text.color = Color.argb((alpha * 0.85f).toInt(), 227, 182, 97)
        canvas.drawText(fitText("段位 · " + pl.rank, inner),
            cx, cy + 38f * density * scale, text)
    }

    /** 字号按「放得下」收缩，返回可用的字号：名字太长时不会溢出卡片。 */
    private fun fitSize(s: String, size: Float, maxW: Float): Float {
        if (s.isEmpty() || maxW <= 0f) return size
        text.textSize = size
        val w = text.measureText(s)
        if (w <= maxW || w <= 0f) return size
        return size * maxW / w
    }

    /** 正文按当前字号量一遍，超宽就截断加省略号（卡片窄的时候用）。 */
    private fun fitText(s: String, maxW: Float): String {
        if (maxW <= 0f) return s
        if (text.measureText(s) <= maxW) return s
        var end = s.length
        while (end > 1 && text.measureText(s.substring(0, end) + "…") > maxW) end--
        return s.substring(0, end) + "…"
    }

    /** 席位底盘：跟 RoomStageView 里那一圈圆角框保持一致，木鱼落进去才像「坐进座位」。 */
    private fun drawSeatFrame(canvas: Canvas, s: Seat, isMe: Boolean) {
        fill.color = if (isMe) 0xFF332817.toInt() else 0xFF251E15.toInt()
        canvas.drawRoundRect(s.frame, 14f * density, 14f * density, fill)
        stroke.color = if (isMe) 0xFFC9A45C.toInt() else 0xFF4A3B27.toInt()
        stroke.strokeWidth = 1.5f * density
        canvas.drawRoundRect(s.frame, 14f * density, 14f * density, stroke)
    }

    /** 从画面中央放大滑到自己席位：缩放 1.9 → 1，位置插值。 */
    private fun drawSlide(canvas: Canvas, pl: Player, seat: Seat, q: Float,
                          fromX: Float, fromY: Float) {
        val e = easeOut(q)
        val cx = fromX + (seat.cx - fromX) * e
        val cy = fromY + (seat.cy - fromY) * e
        val rr = seat.r * (1.9f - 0.9f * e)
        val colors = ShopKit.palette(pl.skinId).mapNotNull {
            runCatching { Color.parseColor(it) }.getOrNull()
        }
        SkinArt.drawFish(canvas, cx, cy, rr, colors, ShopKit.motif(pl.skinId),
            0f, density)
    }

    /** 大号卡通数字：金色 + 深色描边，每个数字内部由大弹到正常。 */
    private fun drawBigNumber(canvas: Canvas, n: Int, local: Float) {
        val cx = width * 0.5f
        val cy = height * 0.50f
        val size = min(width, height) * 0.26f * (1.35f - 0.35f * easeOut(local.coerceIn(0f, 1f)))

        text.typeface = Typeface.DEFAULT_BOLD
        text.textSize = size
        stroke.typeface = Typeface.DEFAULT_BOLD
        stroke.textSize = size
        stroke.strokeWidth = size * 0.09f
        stroke.color = Color.argb(220, 20, 14, 8)
        canvas.drawText(n.toString(), cx, cy + size * 0.34f, stroke)
        text.color = Color.argb(255, 243, 203, 120)
        canvas.drawText(n.toString(), cx, cy + size * 0.34f, text)
    }

    private fun lerp(a: Float, b: Float, t: Float) = a + (b - a) * t.coerceIn(0f, 1f)

    private fun easeOut(t: Float): Float = 1f - (1f - t) * (1f - t)

    private fun fmt(v: Long): String = when {
        v >= 100_000_000 -> "%.2f 亿".format(v / 100_000_000.0)
        v >= 10_000 -> "%.2f 万".format(v / 10_000.0)
        else -> v.toString()
    }
}
