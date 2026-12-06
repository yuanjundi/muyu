package com.muyu.woodfish.ui

import android.content.Context
import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.RadialGradient
import android.graphics.RectF
import android.graphics.Shader
import android.os.SystemClock
import android.util.AttributeSet
import android.view.View
import com.muyu.woodfish.core.ShopKit
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.min
import kotlin.math.sin

/**
 * 2.0.0 房间内的「众人木鱼席」：PK 两个人 / 合奏最多七个人。
 *
 * 每个座位画一只小木鱼，颜色来自对方当前装备的皮肤；有人敲击时它真的会缩一下、冒一圈涟漪。
 * 入场动效（花瓣 / 福印 / 马踏飞燕 / 金光 / 烟火）也画在这里，服务端房间事件流驱动。
 * 纯 Canvas 自绘，不依赖木鱼主视图，小屏上也不会被挤成 0 高。
 */
class RoomStageView @JvmOverloads constructor(
    context: Context, attrs: AttributeSet? = null
) : View(context, attrs) {

    data class Seat(val uid: Long, val name: String, val skinId: String,
                    val slot: Int = 0, val isMe: Boolean = false,
                    val effect: String = "")

    /** 一个席位的几何（视图坐标系）：底盘框 + 木鱼圆心与半径。 */
    data class Geom(val frame: RectF, val cx: Float, val cy: Float, val r: Float)

    /**
     * 宫格列数：0/1 = 单行平均分（PK 两个人就是这么排的）；
     * 3 = 三列宫格。配合 [gridCells] 使用。
     */
    var gridColumns = 0
        set(v) {
            if (field == v) return
            field = v
            fishCache.clear()
            fishCacheRadius = 0f
            invalidate()
        }

    /**
     * 固定格子数：>0 时格子数量/大小恒定（合奏统一六宫格），
     * 人少时只占前几格，空出来的格子画一圈很淡的边框。
     * 这样两个人进房和六个人进房，木鱼的位置与大小完全一致。
     */
    var gridCells = 0
        set(v) {
            if (field == v) return
            field = v
            fishCache.clear()
            fishCacheRadius = 0f
            invalidate()
        }

    private var seats: List<Seat> = emptyList()
    private val known = HashSet<Long>()
    private val tapAt = HashMap<Long, Long>()
    private val entryAt = HashMap<Long, Long>()
    private val entryKind = HashMap<Long, String>()
    private var initial = true

    /**
     * 只画席位底盘与名字，不画木鱼（也不播入场特效 / 敲击涟漪）。
     *
     * 大厅、匹配、等待、准备、开场动画这几段，用户明确要求「席位上不能有木鱼」——
     * 木鱼只能等入场动效演完、真正落座之后再出现。以前这些阶段木鱼一直画着，
     * 隔着半透明遮罩能看到一只「幽灵木鱼」压在动画上，看着就像被遮挡。
     */
    var fishHidden = false
        set(v) {
            if (field == v) return
            field = v
            if (v) {
                entryAt.clear()
                tapAt.clear()
            }
            invalidate()
        }

    private val body = Paint(Paint.ANTI_ALIAS_FLAG)
    private val line = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE }
    private val text = Paint(Paint.ANTI_ALIAS_FLAG).apply { textAlign = Paint.Align.CENTER }
    private val fill = Paint(Paint.ANTI_ALIAS_FLAG)
    private val ring = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE }
    private val rect = RectF()

    // ---- 2.2.0：每个座位的木鱼烘焙成一张纹理 ----
    // 以前每帧每个座位都重新算渐变、画圆弧、画纹样，七人合奏时一帧要画五十多笔。
    // 现在按「皮肤 + 半径」缓存一张小位图，敲击时只是把这张图压一下 —— 全部交给 GPU 合成。
    private val fishPaint = Paint(Paint.FILTER_BITMAP_FLAG or Paint.ANTI_ALIAS_FLAG)
    private val fishRect = RectF()
    private val fishCache = HashMap<String, Bitmap>()
    private var fishCacheRadius = 0f

    private companion object {
        val C_SEAT_BG_ME = 0xFF332817.toInt()
        val C_SEAT_BG_OTHER = 0xFF251E15.toInt()
        val C_SEAT_EDGE_ME = 0xFFC9A45C.toInt()
        val C_SEAT_EDGE_OTHER = 0xFF4A3B27.toInt()
        val C_NAME_ME = 0xFFFFDFA0.toInt()
        val C_NAME_OTHER = 0xFFD8C8A8.toInt()
        val C_PART = 0xFF9B8564.toInt()
        val C_TAP_RING = 0xFFE8BF6A.toInt()

        /** 纹理留边：纹样会探出鱼身（猫耳到 1.12r、龙须到 1.05r），1.30r 保证不被裁。 */
        const val FISH_EXTENT = 1.30f
    }

    /**
     * 成员变化时调用；新出现的成员自动播放其装备的入场动效。
     *
     * 首次 submit 时**自己的座位也要播**：以前写的是「首次进房一律不播」，本意是不想一进来
     * 满屏动画，但房主创建房间后的第一次 submit 就是自己一个人，而服务端那条 enter 事件
     * 往往在这之前就到了（事件流先于座位建立），于是自己的入场永远看不到 ——
     * 用户反馈的「没看见入场特效」正是这个。现在首帧给自己的座位补一次，其余人继续由进入事件驱动。
     */
    fun submit(list: List<Seat>) {
        val newcomers = list.filter { !known.contains(it.uid) }
        seats = list
        newcomers.forEach { s ->
            if (!initial || s.isMe) entry(s.uid, s.effect)
            known.add(s.uid)
        }
        if (list.isEmpty()) known.clear() else initial = false
        invalidate()
    }

    /**
     * 按座位顺序依次播入场动效：第一个座位（长辈 / 房主）先来，后面每隔 [stepMs] 一个。
     * PK 是「双方都准备 → 开局那一刻」，合奏是「进房 / 成员到齐时」。
     */
    fun playEntriesInOrder(startDelayMs: Long = 260L, stepMs: Long = 680L) {
        if (seats.isEmpty()) return
        seats.forEachIndexed { i, s ->
            postDelayed({
                if (isAttachedToWindow) entry(s.uid, s.effect)
            }, startDelayMs + i * stepMs)
        }
    }

    /** 指定成员的入场特效；effect 为空也留一个金色光圈，让「有人来了」有反馈。 */
    fun entry(uid: Long, effect: String?) {
        if (fishHidden) return          // 席位空着的时候不播（PK 开场动画自己全屏播）
        entryAt[uid] = SystemClock.elapsedRealtime()
        entryKind[uid] = effect ?: ""
        invalidate()
    }

    /** 收到房间内某人的敲击事件：对应座位动一下。 */
    fun tap(uid: Long) {
        tapAt[uid] = SystemClock.elapsedRealtime()
        invalidate()
    }

    fun clear() {
        seats = emptyList()
        known.clear()
        tapAt.clear()
        entryAt.clear()
        initial = true
        invalidate()
    }

    private val density = resources.displayMetrics.density

    /**
     * 算出每个座位的几何。单行（PK）与宫格（合奏）共用同一套公式，
     * 开场动画也读这里的结果，保证「动画里落在哪」和「动画结束后画在哪」完全重合。
     */
    fun seatGeoms(): List<Geom> {
        val n = seats.size
        if (n == 0 || width <= 0 || height <= 0) return emptyList()
        val out = ArrayList<Geom>(n)
        if (gridColumns <= 1) {
            val cw = width / n.toFloat()
            val r = min(cw * 0.36f, height * 0.30f)
            if (r <= 1f) return emptyList()
            for (i in 0 until n) {
                val cx = width * (i + 0.5f) / n
                val cy = height * 0.5f
                out.add(Geom(RectF(cx - cw * 0.45f, 4f, cx + cw * 0.45f, height - 4f),
                    cx, cy, r))
            }
            return out
        }
        val first = gridCell(0) ?: return emptyList()
        if (first.r <= 1f) return emptyList()
        for (i in 0 until n) out.add(gridCell(i) ?: return emptyList())
        return out
    }

    /** 第 i 个宫格的几何（固定格数时，i 可以超出实际人数，用来画空位）。 */
    private fun gridCell(i: Int): Geom? {
        if (gridColumns <= 1 || width <= 0 || height <= 0) return null
        val cells = if (gridCells > 0) gridCells.coerceAtLeast(seats.size) else seats.size
        if (cells <= 0) return null
        val rows = (cells + gridColumns - 1) / gridColumns
        val cellW = width / gridColumns.toFloat()
        val cellH = height / rows.toFloat()
        val nameRoom = 24f * density          // 名字 / 声部两行占掉的高度
        val r = min(cellW * 0.34f, (cellH - nameRoom) * 0.40f)
        val top = cellH * (i / gridColumns)
        val cx = cellW * ((i % gridColumns) + 0.5f)
        val cy = top + (cellH - nameRoom) * 0.5f
        return Geom(
            RectF(cx - cellW * 0.45f, top + 4f, cx + cellW * 0.45f, top + cellH - 4f),
            cx, cy, r)
    }

    override fun onDraw(canvas: Canvas) {
        super.onDraw(canvas)
        if (seats.isEmpty() || width <= 0 || height <= 0) return
        val geoms = seatGeoms()
        if (geoms.size != seats.size) return
        val now = SystemClock.elapsedRealtime()

        // 固定宫格：人少时把剩下几个空位画一圈很淡的框，格子和位置保持稳定
        if (gridColumns > 1 && gridCells > seats.size) {
            for (c in seats.size until gridCells) {
                val g = gridCell(c) ?: continue
                line.color = 0x5A4A3B27          // 空位：只是淡淡一圈，别抢木鱼的视线
                line.strokeWidth = 1f
                canvas.drawRoundRect(g.frame, 14f, 14f, line)
            }
        }

        var moving = false
        for (i in seats.indices) {
            val s = seats[i]
            val g = geoms[i]
            val cx = g.cx
            val cy = g.cy
            val r = g.r
            val cellW = g.frame.width() / 0.9f
            val tt = tapAt[s.uid]?.let { (now - it) / 340f } ?: 2f
            val tapPulse = if (tt in 0f..1f) sin((tt * PI).toFloat()) else 0f
            if (tapPulse > 0f && !fishHidden) moving = true

            // 座位底盘
            fill.color = if (s.isMe) C_SEAT_BG_ME else C_SEAT_BG_OTHER
            canvas.drawRoundRect(g.frame, 14f, 14f, fill)
            line.color = if (s.isMe) C_SEAT_EDGE_ME else C_SEAT_EDGE_OTHER
            line.strokeWidth = 1.5f
            canvas.drawRoundRect(g.frame, 14f, 14f, line)

            // fishHidden：大厅 / 匹配 / 等待 / 准备 / 开场动画阶段席位是空的，
            // 只有底盘和名字，木鱼要等入场动效演完才落座。
            if (!fishHidden) {
                drawEntry(canvas, s.uid, cx, cy, r, now, cellW)
                drawFish(canvas, s, cx, cy, r, tapPulse)
            }

            // 名字 + 声部/自己标记（宫格里空间小，字号跟着格子宽度收）
            text.textSize = (cellW / 6.2f).coerceIn(9f * density, 12f * density)
            text.color = if (s.isMe) C_NAME_ME else C_NAME_OTHER
            canvas.drawText(s.name.ifEmpty { "木鱼" }, cx, g.frame.bottom - 14f * density, text)
            text.textSize = (cellW / 8.0f).coerceIn(8f * density, 10f * density)
            text.color = C_PART
            val label = when {
                s.slot < 0 -> if (s.isMe) "我" else "对手"
                s.isMe -> "我 · 声部${s.slot + 1}"
                else -> "声部${s.slot + 1}"
            }
            canvas.drawText(label, cx, g.frame.bottom - 3f * density, text)

            // 敲击涟漪
            if (tapPulse > 0f && !fishHidden) {
                ring.color = C_TAP_RING
                ring.alpha = (180 * (1f - tt)).toInt().coerceIn(0, 255)
                ring.strokeWidth = 2.6f
                canvas.drawCircle(cx, cy, r * (0.7f + 0.7f * tt), ring)
                ring.alpha = 255
            }        }
        if (moving) postInvalidateDelayed(16)
    }

    private fun drawFish(canvas: Canvas, s: Seat, cx: Float, cy: Float,
                         r: Float, tap: Float) {
        // 2.2.0：整只木鱼（本体 + 皮肤纹样）按皮烘焙成纹理，敲击时只压一下纹理。
        val bmp = fishTexture(s.skinId, r) ?: return
        canvas.save()
        canvas.translate(cx, cy)
        canvas.scale(1f - 0.08f * tap, 1f + 0.06f * tap, 0f, r * 0.8f)
        canvas.drawBitmap(bmp, null, fishRect, fishPaint)
        canvas.restore()
    }

    /** 每个皮肤一张纹理；半径变了就整批作废重建（真正重建只在布局变化时发生）。 */
    private fun fishTexture(skinId: String, r: Float): Bitmap? {
        if (r <= 1f) return null
        if (r != fishCacheRadius) {
            fishCache.clear()
            fishCacheRadius = r
            val side = (r * FISH_EXTENT * 2f).toInt().coerceAtLeast(16)
            val halfPx = side / 2f
            fishRect.set(-halfPx, -halfPx, halfPx, halfPx)
        }
        fishCache[skinId]?.let { return it }

        val side = fishRect.width().toInt().coerceAtLeast(16)
        val bmp = Bitmap.createBitmap(side, side, Bitmap.Config.ARGB_8888)
        val c = Canvas(bmp)
        c.translate(side / 2f, side / 2f)
        // 皮肤配色解析只在「这个皮肤第一次进房间」时做一次
        val colors = ShopKit.palette(skinId).mapNotNull {
            runCatching { Color.parseColor(it) }.getOrNull()
        }
        SkinArt.drawFish(c, 0f, 0f, r, colors, ShopKit.motif(skinId), 0f,
            resources.displayMetrics.density)
        fishCache[skinId] = bmp
        return bmp
    }

    /** 入场动效：1.4 秒内播完，所有特效都按同一个时间进度推导，不做状态机。 */
    private fun drawEntry(canvas: Canvas, uid: Long, cx: Float, cy: Float,
                          r: Float, now: Long, cw: Float) {
        val born = entryAt[uid] ?: return
        val p = (now - born) / 1400f
        if (p < 0f || p > 1f) {
            if (p > 1f) entryAt.remove(uid)
            return
        }
        val fade = (1f - p * p).coerceIn(0f, 1f)
        // 2.1.0：特效实现挪到 SkinArt，商店里的入场预览和这里完全一致。
        SkinArt.drawEntry(canvas, entryKind[uid] ?: "", p, cx, cy, r, fade)
        if (p < 1f) postInvalidateDelayed(16)
    }
}
