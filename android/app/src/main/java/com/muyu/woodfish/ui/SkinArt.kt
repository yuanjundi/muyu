package com.muyu.woodfish.ui

import android.graphics.Canvas
import android.graphics.Color
import android.graphics.Paint
import android.graphics.PorterDuff
import android.graphics.PorterDuffXfermode
import android.graphics.RadialGradient
import android.graphics.RectF
import android.graphics.Shader
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.min
import kotlin.math.sin

/**
 * 2.1.0 公共绘制：木鱼本体纹样 + 房间入场特效。
 *
 * 为什么要抽出来：
 * 商店里要给每件皮肤画缩略图、给每个入场动效画预览小动画。
 * 如果预览单独画一份，迟早和房间里的实际效果对不上（颜色、位置、节奏全不一样）。
 * 所以这里放唯一的一份实现，WoodfishView / RoomStageView / 商店缩略图三处共用。
 *
 * 坐标系约定：调用方已经 translate 到木鱼中心，本函数只画「相对中心」的偏移。
 */
object SkinArt {

    private val motifPaint = Paint(Paint.ANTI_ALIAS_FLAG)
    private val fill = Paint(Paint.ANTI_ALIAS_FLAG)
    private val line = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE }
    private val text = Paint(Paint.ANTI_ALIAS_FLAG).apply { textAlign = Paint.Align.CENTER }
    private val rect = RectF()

    // ---- 2.2.0 绘制热路径不再分配 ----

    /** 十六进制解析结果缓存：只有几十个固定色值，解析一次就够。 */
    private val colorCache = HashMap<String, Int>()

    /** 折线/叶片这些形状复用的 Path，不再每次调用 new 一个。 */
    private val pathA = android.graphics.Path()
    private val pathB = android.graphics.Path()
    private val pathC = android.graphics.Path()

    /** 木鱼本体的径向渐变：半径 + 配色不变时复用（房间木鱼席每帧每个座位都要用）。 */
    private val gradientCache = HashMap<Long, RadialGradient>()

    private fun c(hex: String): Int = colorCache.getOrPut(hex) { Color.parseColor(hex) }

    private fun bodyGradient(r: Float, c0: Int, c1: Int): RadialGradient {
        // 半径和两个端点色就能唯一确定一个渐变，用长整型当 key，避免每帧拼字符串
        val key = (r.toRawBits().toLong() shl 32) or
            ((c0.toLong() and 0xFFFFFFFFL) xor (c1.toLong() shl 16) and 0xFFFFFFFFL)
        gradientCache[key]?.let { return it }
        if (gradientCache.size > 24) gradientCache.clear()
        val g = RadialGradient(-0.35f * r, -0.5f * r, 1.7f * r, c0, c1, Shader.TileMode.CLAMP)
        gradientCache[key] = g
        return g
    }

    /**
     * 画木鱼本体的卡通纹样（熊猫耳、马鬃、青蛙眼……）。
     * [r] 是木鱼半径，坐标全部按半径比例给，缩略图和主界面通用。
     */
    fun drawMotif(canvas: Canvas, motif: String, r: Float, density: Float) {
        when (motif) {
            "panda" -> {
                motifPaint.color = c("#1C1C1C")
                canvas.drawCircle(-0.52f * r, -0.78f * r, 0.26f * r, motifPaint)
                canvas.drawCircle(0.52f * r, -0.78f * r, 0.26f * r, motifPaint)
                motifPaint.color = c("#7FBF6A")
                canvas.drawCircle(0.84f * r, -0.70f * r, 0.16f * r, motifPaint)
            }
            "horse" -> {
                motifPaint.color = c("#FFD183")
                for (k in -2..2) {
                    canvas.drawCircle(-0.58f * r - kotlin.math.abs(k) * 0.07f * r,
                        (-0.88f + k * 0.17f) * r, 0.14f * r, motifPaint)
                }
                line.color = c("#FFE1A0")
                line.strokeWidth = 2.4f * density
                canvas.drawLine(0.22f * r, 0.58f * r, 0.88f * r, 0.78f * r, line)
            }
            "frog" -> {
                motifPaint.color = c("#F6E56C")
                canvas.drawCircle(-0.44f * r, -0.72f * r, 0.24f * r, motifPaint)
                canvas.drawCircle(0.44f * r, -0.72f * r, 0.24f * r, motifPaint)
                motifPaint.color = c("#142B12")
                canvas.drawCircle(-0.44f * r, -0.72f * r, 0.10f * r, motifPaint)
                canvas.drawCircle(0.44f * r, -0.72f * r, 0.10f * r, motifPaint)
            }
            "star" -> {
                motifPaint.color = c("#FFF1A8")
                for (k in 0..5) {
                    val a = (k * (2.0 * PI / 6.0)).toFloat()
                    canvas.drawCircle(cos(a) * 0.62f * r, sin(a) * 0.46f * r,
                        0.075f * r, motifPaint)
                }
            }
            "dragon" -> {
                line.color = c("#F2D99B")
                line.strokeWidth = 2.6f * density
                canvas.drawLine(0.30f * r, 0.26f * r, 1.05f * r, 0.08f * r, line)
                canvas.drawLine(0.30f * r, 0.42f * r, 1.05f * r, 0.52f * r, line)
            }
            "gold" -> {
                motifPaint.color = c("#FFF6C8")
                canvas.drawRoundRect(-0.22f * r, -0.88f * r, 0.22f * r, -0.44f * r,
                    4f * density, 4f * density, motifPaint)
            }
            // ---- 2.1.0 新增纹样 ----
            "cat" -> {
                // 三角猫耳 + 金铃铛 + 胡须
                fill.color = c("#E29A4E")
                val p1 = pathA
                p1.reset()
                p1.moveTo(-0.78f * r, -0.72f * r)
                p1.lineTo(-0.66f * r, -1.12f * r)
                p1.lineTo(-0.32f * r, -0.82f * r)
                p1.close()
                val p2 = pathB
                p2.reset()
                p2.moveTo(0.78f * r, -0.72f * r)
                p2.lineTo(0.66f * r, -1.12f * r)
                p2.lineTo(0.32f * r, -0.82f * r)
                p2.close()
                canvas.drawPath(p1, fill)
                canvas.drawPath(p2, fill)
                motifPaint.color = c("#FFE07A")
                canvas.drawCircle(0f, -0.30f * r, 0.12f * r, motifPaint)
                line.color = c("#FFE9C0")
                line.strokeWidth = 1.2f * density
                for (k in -1..1) {
                    canvas.drawLine(-0.60f * r, (-0.18f + k * 0.07f) * r,
                        -0.92f * r, (-0.22f + k * 0.12f) * r, line)
                    canvas.drawLine(0.60f * r, (-0.18f + k * 0.07f) * r,
                        0.92f * r, (-0.22f + k * 0.12f) * r, line)
                }
            }
            "celadon" -> {
                // 冰裂纹：几条细折线
                line.color = c("#6FA898")
                line.strokeWidth = 1.5f * density
                canvas.drawLine(-0.55f * r, -0.55f * r, -0.25f * r, -0.10f * r, line)
                canvas.drawLine(-0.25f * r, -0.10f * r, -0.42f * r, 0.28f * r, line)
                canvas.drawLine(0.34f * r, -0.66f * r, 0.16f * r, -0.22f * r, line)
                canvas.drawLine(0.16f * r, -0.22f * r, 0.40f * r, 0.06f * r, line)
                canvas.drawLine(0.52f * r, 0.24f * r, 0.30f * r, 0.44f * r, line)
            }
            "cream" -> {
                // 奶油顶 + 草莓
                motifPaint.color = c("#FFF6E4")
                canvas.drawCircle(-0.30f * r, -0.82f * r, 0.20f * r, motifPaint)
                canvas.drawCircle(0.06f * r, -0.90f * r, 0.24f * r, motifPaint)
                canvas.drawCircle(0.40f * r, -0.80f * r, 0.18f * r, motifPaint)
                motifPaint.color = c("#FF8FA3")
                canvas.drawCircle(0.05f * r, -0.98f * r, 0.11f * r, motifPaint)
                motifPaint.color = c("#5DA84A")
                canvas.drawCircle(0.16f * r, -1.04f * r, 0.05f * r, motifPaint)
            }
            "bamboo" -> {
                // 竹节竖纹 + 一片叶
                line.color = c("#3E6B23")
                line.strokeWidth = 2.0f * density
                canvas.drawLine(-0.30f * r, -0.80f * r, -0.30f * r, 0.80f * r, line)
                canvas.drawLine(0.24f * r, -0.70f * r, 0.24f * r, 0.70f * r, line)
                motifPaint.color = c("#9ED36A")
                val leaf = pathA
                leaf.reset()
                leaf.moveTo(0.24f * r, -0.30f * r)
                leaf.quadTo(0.86f * r, -0.52f * r, 1.02f * r, -0.06f * r)
                leaf.quadTo(0.60f * r, 0.10f * r, 0.24f * r, -0.30f * r)
                leaf.close()
                canvas.drawPath(leaf, motifPaint)
            }
            "koi" -> {
                // 锦鲤：斑纹 + 尾鳍
                motifPaint.color = c("#FFF0D8")
                canvas.drawCircle(-0.42f * r, -0.42f * r, 0.16f * r, motifPaint)
                canvas.drawCircle(0.10f * r, -0.18f * r, 0.13f * r, motifPaint)
                motifPaint.color = c("#DE6A43")
                val tail = pathA
                tail.reset()
                tail.moveTo(0.92f * r, 0.10f * r)
                tail.quadTo(1.26f * r, -0.24f * r, 1.10f * r, -0.50f * r)
                tail.quadTo(1.00f * r, -0.20f * r, 0.86f * r, -0.06f * r)
                tail.close()
                canvas.drawPath(tail, motifPaint)
            }
            "cyber" -> {
                // 霓虹灯管 + 电路
                line.color = c("#48E8FF")
                line.strokeWidth = 2.2f * density
                canvas.drawLine(-0.62f * r, -0.34f * r, 0.18f * r, -0.34f * r, line)
                canvas.drawLine(0.18f * r, -0.34f * r, 0.46f * r, -0.06f * r, line)
                line.color = c("#B57BFF")
                canvas.drawLine(-0.40f * r, 0.16f * r, 0.30f * r, 0.16f * r, line)
                line.color = c("#48E8FF")
                canvas.drawLine(0.30f * r, 0.16f * r, 0.52f * r, 0.42f * r, line)
                motifPaint.color = c("#E8FBFF")
                canvas.drawCircle(-0.62f * r, -0.34f * r, 0.06f * r, motifPaint)
                canvas.drawCircle(-0.40f * r, 0.16f * r, 0.05f * r, motifPaint)
            }
            "aurora" -> {
                // 极光带 + 小雪点
                line.color = c("#C7A6FF")
                line.strokeWidth = 3.0f * density
                canvas.drawArc(-0.90f * r, -0.86f * r, 0.90f * r, 0.10f * r,
                    200f, 140f, false, line)
                line.color = c("#8CF0D0")
                canvas.drawArc(-0.72f * r, -0.72f * r, 0.72f * r, 0.22f * r,
                    205f, 130f, false, line)
                motifPaint.color = c("#FFFFFF")
                canvas.drawCircle(-0.24f * r, -0.52f * r, 0.05f * r, motifPaint)
                canvas.drawCircle(0.40f * r, -0.60f * r, 0.04f * r, motifPaint)
            }
            "gilded" -> {
                // 头光 + 金纹
                fill.color = c("#FFF3CE")
                fill.alpha = 70
                canvas.drawCircle(0f, -0.72f * r, 0.46f * r, fill)
                fill.alpha = 255
                line.color = c("#C79A45")
                line.strokeWidth = 2.0f * density
                canvas.drawArc(-0.52f * r, -0.30f * r, 0.52f * r, 0.62f * r,
                    200f, 140f, false, line)
                motifPaint.color = c("#FFE9A8")
                canvas.drawCircle(0f, -0.18f * r, 0.07f * r, motifPaint)
            }
        }
    }

    /**
     * 画一只小木鱼（房间木鱼席 / 商店皮肤缩略图共用）。
     * [colors] 是四段调色板，[motif] 是纹样名。
     */
    fun drawFish(canvas: Canvas, cx: Float, cy: Float, r: Float,
                 colors: List<Int>, motif: String, tap: Float = 0f,
                 density: Float = 2f) {
        if (r <= 1f) return
        // 直接取前两个色做渐变：以前这里在 colors 不足 4 个时 listOf(...) 新建一个表，
        // 每帧每个座位都分配一次，纯浪费。
        val c0 = colors.getOrElse(0) { 0xFFA86B36.toInt() }
        val c1 = colors.getOrElse(1) { 0xFF7E4A22.toInt() }
        val sx = 1f - 0.08f * tap
        val sy = 1f + 0.06f * tap
        canvas.save()
        canvas.translate(cx, cy)
        canvas.scale(sx, sy, 0f, r * 0.8f)

        // 渐变按「半径 + 配色」缓存，房间木鱼席每帧每个座位都要画，不能每帧新建 shader
        fill.shader = bodyGradient(r, c0, c1)
        rect.set(-r, -r * 0.92f, r, r * 0.92f)
        canvas.drawRoundRect(rect, r * 0.86f, r * 0.86f, fill)
        fill.shader = null

        // 木鱼开缝：一道深色弧
        line.color = c("#160C04")
        line.alpha = 190
        line.strokeWidth = maxOf(2f, r * 0.10f)
        canvas.drawArc(-0.74f * r, 0.00f * r, 0.72f * r, 0.58f * r,
            195f, 140f, false, line)
        line.alpha = 255

        drawMotif(canvas, motif, r, density)
        canvas.restore()
    }

    /**
     * 房间入场特效的唯一实现。
     *
     * [p] 是 0f..1f 的播放进度，所有特效都按同一个时间进度推导，不做状态机。
     * 房间木鱼席和商店里的入场预览共用这一份，所以「预览看到」=「进房间看到」。
     */
    fun drawEntry(canvas: Canvas, kind: String, p: Float, cx: Float, cy: Float,
                  r: Float, fade: Float = 1f) {
        if (p < 0f || p > 1f || r <= 1f) return
        when (kind) {
            "petal" -> {
                fill.color = c("#F3A6BE")
                fill.alpha = (200 * fade).toInt()
                for (i in 0 until 12) {
                    val a = i * 0.5236f
                    val x = cx + cos(a) * r * 1.15f
                    val y = cy - r * 1.6f + (p * r * 3.0f) + sin(a * 2f) * r * 0.22f
                    canvas.drawCircle(x, y, r * 0.10f, fill)
                }
                fill.alpha = 255
            }
            "seal" -> {
                val sc = 1.5f - 0.5f * min(1f, p * 3f)
                fill.color = c("#B5342A")
                fill.alpha = (230 * fade).toInt()
                val s = r * 0.95f * sc
                rect.set(cx - s, cy - s, cx + s, cy + s * 0.4f)
                canvas.drawRoundRect(rect, 6f, 6f, fill)
                text.textSize = s * 1.2f
                text.color = Color.WHITE
                canvas.drawText("福", cx, cy + s * 0.18f, text)
                fill.alpha = 255
            }
            "horse" -> {
                line.color = c("#FFE1A0")
                line.alpha = (230 * fade).toInt()
                line.strokeWidth = 3f
                for (i in 0..5) {
                    val y = cy - r * 0.8f + i * r * 0.3f
                    canvas.drawLine(cx - r * (1.8f - p), y, cx - r * (0.9f - p), y, line)
                }
                line.alpha = 255
                fill.color = c("#FFD183")
                canvas.drawCircle(cx + r * 1.2f - p * r, cy, r * 0.16f, fill)
            }
            "gold" -> {
                line.color = c("#FFE9A8")
                line.alpha = (210 * fade).toInt()
                line.strokeWidth = 3.4f
                for (i in 0 until 10) {
                    val a = i * (2f * PI.toFloat() / 10f)
                    val d0 = r * (0.5f + p * 1.5f)
                    canvas.drawLine(cx + cos(a) * d0, cy + sin(a) * d0,
                        cx + cos(a) * (d0 + r * 0.5f), cy + sin(a) * (d0 + r * 0.5f), line)
                }
                line.alpha = 255
            }
            "firework" -> {
                for (burst in 0..1) {
                    val col = if (burst == 0) "#FFD166" else "#F378A8"
                    fill.color = c(col)
                    fill.alpha = (230 * fade).toInt()
                    val phase = (p - burst * 0.16f).coerceAtLeast(0f)
                    for (i in 0 until 14) {
                        val a = i * (2f * PI.toFloat() / 14f) + burst * 0.22f
                        val d = phase * r * 2.0f
                        canvas.drawCircle(cx + cos(a) * d,
                            cy - r * 0.3f + sin(a) * d,
                            r * 0.09f * (1f - phase * 0.5f), fill)
                    }
                    fill.alpha = 255
                }
            }
            // ---- 2.1.0 新增动效 ----
            "lantern" -> {
                // 两盏红灯笼从房梁落下
                for (k in 0..1) {
                    val lx = cx + (if (k == 0) -0.62f else 0.62f) * r
                    val drop = p * p * 1.5f * r
                    val ly = cy - r * 1.1f + drop
                    line.color = c("#8B2A20")
                    line.alpha = (220 * fade).toInt()
                    line.strokeWidth = 2f
                    canvas.drawLine(lx, ly - r * 0.34f, lx, ly - r * 0.72f, line)
                    line.alpha = 255
                    fill.color = c("#D8392C")
                    fill.alpha = (235 * fade).toInt()
                    canvas.drawCircle(lx, ly, r * 0.24f, fill)
                    fill.color = c("#F2C94C")
                    canvas.drawRect(lx - r * 0.11f, ly - r * 0.28f,
                        lx + r * 0.11f, ly - r * 0.20f, fill)
                    canvas.drawRect(lx - r * 0.11f, ly + r * 0.20f,
                        lx + r * 0.11f, ly + r * 0.28f, fill)
                    fill.alpha = 255
                    line.color = c("#F2C94C")
                    line.alpha = (230 * fade).toInt()
                    for (t in -1..1) {
                        canvas.drawLine(lx + t * r * 0.09f, ly - r * 0.20f,
                            lx + t * r * 0.09f, ly + r * 0.20f, line)
                    }
                    line.alpha = 255
                }
            }
            "sakura" -> {
                // 樱花瓣：粉色五瓣小花飘落
                for (i in 0 until 10) {
                    val a = i * 0.6283f
                    val x = cx + cos(a) * r * (0.5f + p * 1.1f)
                    val y = cy - r * 1.5f + p * r * 3.2f + sin(a * 3f) * r * 0.28f
                    fill.color = c("#F7C6DA")
                    fill.alpha = (225 * fade).toInt()
                    for (petal in 0 until 5) {
                        val pa = petal * (2f * PI.toFloat() / 5f) + a
                        canvas.drawCircle(x + cos(pa) * r * 0.09f,
                            y + sin(pa) * r * 0.09f, r * 0.07f, fill)
                    }
                    fill.alpha = 255
                }
            }
            "ribbon" -> {
                // 彩带礼花：从中心炸开的彩条
                val cols = arrayOf("#FFD166", "#F378A8", "#5BC8AF", "#7BA6FF", "#C58FFF")
                for (i in 0 until 12) {
                    val a = i * (2f * PI.toFloat() / 12f)
                    val d = p * r * 2.2f
                    line.color = c(cols[i % cols.size])
                    line.alpha = (235 * fade).toInt()
                    line.strokeWidth = maxOf(2f, r * 0.09f * (1f - p * 0.5f))
                    val x1 = cx + cos(a) * d * 0.4f
                    val y1 = cy + sin(a) * d * 0.4f
                    val x2 = cx + cos(a + 0.25f) * d
                    val y2 = cy + sin(a + 0.25f) * d
                    canvas.drawLine(x1, y1, x2, y2, line)
                    line.alpha = 255
                }
            }
            "snow" -> {
                // 初雪：细小的白色雪点缓缓落下
                fill.color = c("#EAF4FF")
                fill.alpha = (215 * fade).toInt()
                for (i in 0 until 16) {
                    val a = i * 0.3927f
                    val x = cx + sin(a * 3.1f) * r * 0.95f
                    val y = cy - r * 1.6f + p * r * 3.3f + cos(a * 2.3f) * r * 0.14f
                    canvas.drawCircle(x, y, r * 0.055f, fill)
                }
                fill.alpha = 255
            }
            "rainbow" -> {
                // 彩虹拱门：从两侧升起
                val cols = arrayOf("#F378A8", "#F6A04D", "#F8DE6A", "#8FDB7E", "#6FB6F2", "#A98BE8")
                for (i in cols.indices) {
                    line.color = c(cols[i])
                    line.alpha = (225 * fade).toInt()
                    line.strokeWidth = maxOf(2f, r * 0.11f)
                    val inset = i * r * 0.10f
                    val rise = (1f - p) * r * 0.9f
                    rect.set(cx - r * 0.95f + inset, cy - r * 0.55f + rise,
                        cx + r * 0.95f - inset, cy + r * 0.95f)
                    canvas.drawArc(rect, 180f, 180f, false, line)
                    line.alpha = 255
                }
            }
            "dragoncloud" -> {
                // 祥龙腾云：云头 + 龙身剪影
                fill.color = c("#F3E7CE")
                fill.alpha = (200 * fade).toInt()
                for (i in 0 until 5) {
                    val a = i * 1.2566f
                    canvas.drawCircle(cx + cos(a) * r * 0.9f,
                        cy - r * 0.5f + sin(a) * r * 0.28f, r * 0.26f, fill)
                }
                fill.alpha = 255
                line.color = c("#E0A83C")
                line.alpha = (240 * fade).toInt()
                line.strokeWidth = maxOf(2.5f, r * 0.14f)
                val body = pathC
                body.reset()
                body.moveTo(cx - r * 1.1f, cy - r * 0.5f + p * r * 0.3f)
                body.quadTo(cx - r * 0.4f, cy - r * 1.1f,
                    cx + r * 0.4f, cy - r * 0.55f)
                body.quadTo(cx + r * 0.9f, cy - r * 0.2f,
                    cx + r * 1.2f, cy - r * 0.75f)
                canvas.drawPath(body, line)
                // 龙须
                line.strokeWidth = maxOf(1.5f, r * 0.05f)
                canvas.drawLine(cx + r * 1.2f, cy - r * 0.75f,
                    cx + r * 1.45f, cy - r * 0.35f, line)
                canvas.drawLine(cx + r * 1.2f, cy - r * 0.78f,
                    cx + r * 1.5f, cy - r * 1.0f, line)
                line.alpha = 255
            }
            else -> {
                // 朴素入场：也给一个短短的金圈，不然完全不知道有人进来了
                line.color = c("#C9A45C")
                line.alpha = (150 * fade).toInt()
                line.strokeWidth = 2f
                canvas.drawCircle(cx, cy, r * (1.1f + p * 0.5f), line)
                line.alpha = 255
            }
        }
    }

    // ------------------------------------------------------------------
    // ------------------------------------------------------------------
    // ------------------------------------------------------------------
    // 2.4.2 天幕（2.3.13 加料版）：入场时铺满全屏的动态背景。
    //
    // 分层跟王者那类天幕一个思路，但每层都往上堆了亮度：
    //   1 底色        深色调，压住画面
    //   2 星云        5 团彩色雾 + 一条斜向银河带
    //   3 光晕        ADD 混合的彩色 bloom，让画面「发光」而不是「变亮」
    //   4 主体        各天幕专属（星带/极光/花瓣/光柱/雪/火星）
    //   5 近景微粒    少量大而虚的亮点，制造景深
    //   6 实时光照    跟手机倾斜走的柔光 + 反向暗角
    // shader 按「类型+尺寸」缓存；粒子位置由种子算出，不分配列表。
    // ------------------------------------------------------------------

    private val scenePaint = Paint(Paint.ANTI_ALIAS_FLAG)
    private val sceneStroke = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE }
    private val sceneAdd = Paint(Paint.ANTI_ALIAS_FLAG).apply { xfermode = PorterDuffXfermode(PorterDuff.Mode.ADD) }
    private val sceneCache = HashMap<String, Array<Shader>>()

    private fun sceneShaders(w: Float, h: Float, kind: String): Array<Shader> {
        val key = kind + ":" + w.toInt() + "x" + h.toInt()
        sceneCache[key]?.let { return it }
        if (sceneCache.size > 8) sceneCache.clear()

        val (top, mid, bottom) = when (kind) {
            "stars" -> Triple(0xFF070A24.toInt(), 0xFF232A72.toInt(), 0xFF03040C.toInt())
            "aurora" -> Triple(0xFF021018.toInt(), 0xFF073C46.toInt(), 0xFF010406.toInt())
            "sakura" -> Triple(0xFF2A0B1A.toInt(), 0xFF5C1F3C.toInt(), 0xFF140610.toInt())
            "ocean" -> Triple(0xFF01141F.toInt(), 0xFF075066.toInt(), 0xFF01080D.toInt())
            "snow" -> Triple(0xFF0A1626.toInt(), 0xFF27455C.toInt(), 0xFF04070B.toInt())
            "fire" -> Triple(0xFF2C0902.toInt(), 0xFF6A2007.toInt(), 0xFF0F0301.toInt())
            else -> Triple(0xFF000000.toInt(), 0xFF000000.toInt(), 0xFF000000.toInt())
        }
        val base = android.graphics.LinearGradient(
            0f, 0f, 0f, h, intArrayOf(top, mid, bottom),
            floatArrayOf(0f, 0.55f, 1f), Shader.TileMode.CLAMP)

        // 五团彩色星云：色相拉开，画面才有「绚丽」的层次
        val tints = when (kind) {
            "stars" -> intArrayOf(0x553B1E9E, 0x442A6BD8, 0x44B03A8A, 0x3388E0FF, 0x33FFCB6B)
            "aurora" -> intArrayOf(0x4417F0B0, 0x3A6A3AE8, 0x3A00D8FF, 0x2E9BFF8A, 0x33FF7AD8)
            "sakura" -> intArrayOf(0x55D2457F, 0x447A1F5A, 0x44FF8FB8, 0x33FFD0E0, 0x336A2A55)
            "ocean" -> intArrayOf(0x4400A8C8, 0x3A0A5A9A, 0x4480E8FF, 0x3320C8B0, 0x33C8F0FF)
            "snow" -> intArrayOf(0x334A78B0, 0x3A8AC8F0, 0x33C8E8FF, 0x2E2A5A8A, 0x33FFFFFF)
            "fire" -> intArrayOf(0x66D84A0A, 0x557A1E05, 0x55FF9020, 0x44FFD060, 0x33FF4A00)
            else -> intArrayOf(0, 0, 0, 0, 0)
        }
        val blobs = Array(5) { i ->
            val cx = w * (0.10f + 0.21f * i)
            val cy = h * (0.18f + 0.16f * (i % 3))
            val r = maxOf(w, h) * (0.42f + 0.10f * (i % 3))
            android.graphics.RadialGradient(
                cx, cy, r,
                intArrayOf(tints[i], (tints[i] and 0x00FFFFFF), 0x00000000),
                floatArrayOf(0f, 0.5f, 1f), Shader.TileMode.CLAMP)
        }
        // 斜向银河带：一条亮雾，压在星云之上
        // 银河带：沿「垂直带身」方向做透明→亮→透明，
        // 旋转后两条长边是柔的，不会出现一条硬边三角
        val band = android.graphics.LinearGradient(
            0f, h * 0.30f, 0f, h * 0.74f,
            intArrayOf(0x00000000, 0x22FFFFFF, 0x3DFFFFFF, 0x22FFFFFF, 0x00000000),
            floatArrayOf(0f, 0.3f, 0.5f, 0.7f, 1f), Shader.TileMode.CLAMP)
        val vignette = android.graphics.RadialGradient(
            w * 0.5f, h * 0.46f, maxOf(w, h) * 0.80f,
            intArrayOf(0x00000000, 0x00000000, 0xB3000000.toInt()),
            floatArrayOf(0f, 0.60f, 1f), Shader.TileMode.CLAMP)
        val glow = android.graphics.RadialGradient(
            w * 0.5f, h * 1.04f, maxOf(w, h) * 0.66f,
            intArrayOf(
                if (kind == "fire") 0x88FF7A2A.toInt()
                else if (kind == "ocean") 0x6640E0F0.toInt()
                else if (kind == "aurora") 0x5530F0C0.toInt()
                else 0x33FFFFFF,
                0x00000000),
            floatArrayOf(0f, 1f), Shader.TileMode.CLAMP)
        val arr = arrayOf<Shader>(base, vignette, glow, band,
            blobs[0], blobs[1], blobs[2], blobs[3], blobs[4])
        sceneCache[key] = arr
        return arr
    }

    /** ADD 混合的柔光斑：天幕「发光」靠它，不是靠把颜色调亮。 */
    private fun bloom(canvas: Canvas, cx: Float, cy: Float, r: Float,
                      color: Int, alpha: Int) {
        if (alpha <= 0 || r <= 0f) return
        sceneAdd.shader = android.graphics.RadialGradient(
            cx, cy, r, intArrayOf(color, color and 0x00FFFFFF, 0x00000000),
            floatArrayOf(0f, 0.45f, 1f), Shader.TileMode.CLAMP)
        sceneAdd.alpha = alpha.coerceIn(0, 255)
        canvas.drawCircle(cx, cy, r, sceneAdd)
        sceneAdd.shader = null
    }

    fun drawScene(canvas: Canvas, w: Float, h: Float, kind: String,
                  timeMs: Long, alpha: Float,
                  lightX: Float = 0f, lightY: Float = 0f) {
        if (w <= 0f || h <= 0f || alpha <= 0.01f || kind.isEmpty() || kind == "none") return
        val a = (alpha.coerceIn(0f, 1f) * 255).toInt()
        val t = (timeMs % 30000L) / 30000f
        val u = min(w, h) / 380f
        val sh = sceneShaders(w, h, kind)
        val lx = lightX.coerceIn(-1f, 1f)
        val ly = lightY.coerceIn(-1f, 1f)

        // 1) 底色
        scenePaint.shader = sh[0]
        scenePaint.alpha = a
        canvas.drawRect(0f, 0f, w, h, scenePaint)

        // 2) 星云（远景，视差最小）
        canvas.save()
        canvas.translate(lx * w * 0.018f, ly * h * 0.014f)
        for (i in 4..8) {
            val drift = sin((t * 2f + i * 0.31f) * PI.toFloat()) * w * 0.045f
            val breathe = 0.55f + 0.45f * sin((t * 3f + i) * PI.toFloat())
            canvas.save()
            canvas.translate(drift, 0f)
            scenePaint.shader = sh[i]
            scenePaint.alpha = (a * breathe).toInt().coerceAtLeast(0)
            canvas.drawRect(-w * 0.1f, 0f, w * 1.1f, h, scenePaint)
            canvas.restore()
        }
        // 银河带：慢慢横移
        canvas.save()
        canvas.rotate(-24f, w / 2f, h / 2f)
        canvas.translate(sin(t * 2f * PI.toFloat()) * w * 0.06f, 0f)
        scenePaint.shader = sh[3]
        scenePaint.alpha = (a * 0.85f).toInt()
        // 横向拉到屏幕外，长边用渐变收掉，短边就看不见了
        canvas.drawRect(-w * 1.2f, h * 0.28f, w * 2.2f, h * 0.76f, scenePaint)
        canvas.restore()
        canvas.restore()

        // 3) 地平线体积光
        scenePaint.shader = sh[2]
        scenePaint.alpha = (a * 0.95f).toInt()
        canvas.drawRect(0f, h * 0.42f, w, h, scenePaint)
        scenePaint.shader = null

        // 4) 主体（近景，视差最大）
        canvas.save()
        canvas.translate(lx * w * 0.055f, ly * h * 0.045f)
        when (kind) {
            "stars" -> drawStarfield(canvas, w, h, t, a, u)
            "aurora" -> drawAurora(canvas, w, h, t, a, u)
            "sakura" -> drawPetals(canvas, w, h, t, a, u)
            "ocean" -> drawOcean(canvas, w, h, t, a, u)
            "snow" -> drawSnow(canvas, w, h, t, a, u)
            "fire" -> drawEmbers(canvas, w, h, t, a, u)
        }
        canvas.restore()

        // 5) 实时光照
        val strength = (kotlin.math.abs(lx) + kotlin.math.abs(ly)).coerceIn(0f, 1f)
        val hx = w * (0.5f + lx * 0.42f)
        val hy = h * (0.42f + ly * 0.36f)
        bloom(canvas, hx, hy, maxOf(w, h) * 0.7f,
            if (kind == "fire") 0xFFFFB060.toInt()
            else if (kind == "snow") 0xFFDCEBFF.toInt()
            else 0xFFFFFFFF.toInt(),
            (a * (0.12f + 0.45f * strength)).toInt())

        // 6) 暗角（反向偏移）
        canvas.save()
        canvas.translate(-lx * w * 0.02f, -ly * h * 0.016f)
        scenePaint.shader = sh[1]
        scenePaint.alpha = a
        canvas.drawRect(0f, 0f, w, h, scenePaint)
        canvas.restore()
        scenePaint.shader = null
        scenePaint.alpha = 255
    }

    private fun particle(canvas: Canvas, x: Float, y: Float, r: Float,
                         color: Int, alpha: Int, paint: Paint) {
        paint.color = color
        paint.alpha = alpha.coerceIn(0, 255)
        canvas.drawCircle(x, y, r, paint)
    }

    /** 星河：银河带 + 三档星点 + 星云内的亮尘 + 多颗流星 */
    private fun drawStarfield(canvas: Canvas, w: Float, h: Float, t: Float,
                              a: Int, u: Float) {
        // 银河带里的密集亮尘
        for (i in 0 until 110) {
            val seed = i * 1279 + 8887
            val q = ((seed % 991) / 991f + t * 0.08f) % 1f
            val x = -w * 0.1f + q * w * 1.2f
            val y = h * 0.10f + q * h * 0.80f + (((seed / 991) % 97) / 97f - 0.5f) * h * 0.18f
            val tw = 0.35f + 0.65f * sin((t * 50f + i) * PI.toFloat())
            particle(canvas, x, y, (0.5f + (i % 3) * 0.25f) * u,
                0xFFEAF2FF.toInt(), (a * 0.55f * tw).toInt(), scenePaint)
        }
        // 三档景深的大星
        for (i in 0 until 60) {
            val seed = i * 7919 + 104729
            val depth = seed % 3
            val sx = ((seed % 983) / 983f) * w
            val sy = (((seed / 983) % 977) / 977f) * h
            val y = (sy + t * h * 0.05f * (0.5f + depth * 0.4f)) % h
            val tw = 0.5f + 0.5f * sin((t * 44f + i) * PI.toFloat())
            val r = (0.55f + depth * 0.55f) * u
            particle(canvas, sx, y, r, 0xFFFFFFFF.toInt(),
                (a * (0.6f + 0.4f * tw)).toInt(), scenePaint)
            if (depth == 2) bloom(canvas, sx, y, r * 9f, 0xFF9BC8FF.toInt(), (a * 0.30f * tw).toInt())
        }
        // 流星：三颗错开时间，带拖尾
        for (i in 0..2) {
            val cycle = ((t * 4f + i * 0.33f) % 1f)
            if (cycle > 0.09f) continue
            val q = cycle / 0.09f
            val x0 = w * (0.10f + 0.22f * i) + w * 0.55f * q
            val y0 = h * (0.06f + 0.05f * i) + h * 0.22f * q
            sceneStroke.shader = android.graphics.LinearGradient(
                x0, y0, x0 - w * 0.22f, y0 - h * 0.11f,
                intArrayOf(0xFFFFFFFF.toInt(), 0x00FFFFFF),
                floatArrayOf(0f, 1f), Shader.TileMode.CLAMP)
            sceneStroke.strokeWidth = 1.6f * u
            sceneStroke.alpha = (a * (1f - q) * 0.95f).toInt()
            sceneStroke.strokeCap = Paint.Cap.ROUND
            canvas.drawLine(x0, y0, x0 - w * 0.22f, y0 - h * 0.11f, sceneStroke)
            sceneStroke.shader = null
            bloom(canvas, x0, y0, w * 0.05f, 0xFFFFFFFF.toInt(), (a * 0.5f * (1f - q)).toInt())
        }
    }

    /** 极光：六条光帘 + 帘顶辉光 + 底部倒影 */
    private fun drawAurora(canvas: Canvas, w: Float, h: Float, t: Float,
                           a: Int, u: Float) {
        for (band in 0..5) {
            val baseY = h * (0.10f + band * 0.083f)
            val path = android.graphics.Path()
            path.moveTo(0f, baseY)
            var x = 0f
            while (x <= w) {
                val y = baseY +
                    sin((x / w * 1.6f + t * 2.6f + band * 0.5f) * PI.toFloat()) * h * 0.06f +
                    sin((x / w * 4.7f + t * 1.9f) * PI.toFloat()) * h * 0.022f
                path.lineTo(x, y)
                x += w / 40f
            }
            val colors = when (band % 3) {
                0 -> intArrayOf(0x0015FFB0, 0xCC15FFB0.toInt(), 0x0000D0FF, 0x00000000)
                1 -> intArrayOf(0x00905CFF, 0xBB905CFF.toInt(), 0x0015FFB0, 0x00000000)
                else -> intArrayOf(0x0000E8D0, 0xCC00E8D0.toInt(), 0x006C5AFF, 0x00000000)
            }
            sceneStroke.shader = android.graphics.LinearGradient(
                0f, 0f, w, 0f, colors, null, Shader.TileMode.CLAMP)
            sceneStroke.strokeCap = Paint.Cap.ROUND
            for (pass in 0..3) {
                sceneStroke.strokeWidth = h * (0.13f - pass * 0.028f)
                sceneStroke.alpha = (a * (0.10f + pass * 0.11f)).toInt()
                canvas.drawPath(path, sceneStroke)
            }
            sceneStroke.shader = null
        }
        // 帘顶一颗颗流光
        for (i in 0 until 26) {
            val seed = i * 4133 + 977
            val x = ((seed % 971) / 971f) * w + sin((t * 3f + i) * PI.toFloat()) * w * 0.02f
            val y = h * (0.10f + (i % 5) * 0.09f)
            bloom(canvas, x, y, (10f + (i % 4) * 5f) * u, 0xFF7FFFD0.toInt(), (a * 0.35f).toInt())
        }
        // 极光在地平线上的倒影
        scenePaint.shader = android.graphics.LinearGradient(
            0f, h * 0.82f, 0f, h,
            intArrayOf(0x0000FFC0, 0x4400FFC0), null, Shader.TileMode.CLAMP)
        scenePaint.alpha = (a * 0.8f).toInt()
        canvas.drawRect(0f, h * 0.82f, w, h, scenePaint)
        scenePaint.shader = null
    }

    /** 落樱：三层花瓣 + 粉色辉光 + 光斑 */
    private fun drawPetals(canvas: Canvas, w: Float, h: Float, t: Float,
                           a: Int, u: Float) {
        bloom(canvas, w * 0.25f, h * 0.25f, w * 0.55f, 0xFFFF7FB0.toInt(), (a * 0.22f).toInt())
        bloom(canvas, w * 0.80f, h * 0.70f, w * 0.45f, 0xFFFFC0D8.toInt(), (a * 0.18f).toInt())
        for (i in 0 until 64) {
            val seed = i * 3571 + 9829
            val depth = seed % 3
            val sx = ((seed % 967) / 967f) * w
            val sy = (((seed / 967) % 953) / 953f) * h
            val q = (sy / h + t * (0.5f + depth * 0.28f)) % 1f
            val y = q * h
            val sway = sin((q * 3.6f + i * 0.7f) * PI.toFloat()) * w * (0.02f + depth * 0.025f)
            val x = sx + sway
            val r = (1.5f + depth * 1.4f) * u
            val color = when (i % 5) {
                0 -> 0xFFFFF0F5.toInt()
                1 -> 0xFFFFC2D8.toInt()
                2 -> 0xFFFF9FC4.toInt()
                3 -> 0xFFFFD9E6.toInt()
                else -> 0xFFFF7FAE.toInt()
            }
            scenePaint.color = color
            scenePaint.alpha = (a * (0.5f + depth * 0.2f)).toInt()
            canvas.save()
            canvas.rotate((q * 540f + i * 41f) % 360f, x, y)
            canvas.drawOval(x - r * 1.7f, y - r * 0.75f, x + r * 1.7f, y + r * 0.75f, scenePaint)
            canvas.restore()
        }
        for (i in 0 until 12) {
            val seed = i * 131 + 17
            val x = ((seed % 89) / 89f) * w
            val y = (((seed / 89) % 83) / 83f) * h
            bloom(canvas, x, y, (12f + (seed % 5) * 7f) * u, 0xFFFFC9DC.toInt(), (a * 0.4f).toInt())
        }
    }

    /** 深海：光柱 + 气泡 + 水面波光 */
    private fun drawOcean(canvas: Canvas, w: Float, h: Float, t: Float,
                          a: Int, u: Float) {
        for (i in 0..6) {
            val topX = w * (0.06f + i * 0.15f) + sin((t * 2f + i) * PI.toFloat()) * w * 0.025f
            val path = android.graphics.Path()
            path.moveTo(topX, -h * 0.05f)
            path.lineTo(topX + w * 0.09f, -h * 0.05f)
            path.lineTo(topX + w * 0.36f, h * 1.02f)
            path.lineTo(topX + w * 0.14f, h * 1.02f)
            path.close()
            scenePaint.shader = android.graphics.LinearGradient(
                0f, 0f, 0f, h,
                intArrayOf(0x6648E8F8, 0x2248E8F8, 0x00000000),
                floatArrayOf(0f, 0.5f, 1f), Shader.TileMode.CLAMP)
            scenePaint.alpha = (a * (0.40f + 0.12f * (i % 2))).toInt()
            canvas.drawPath(path, scenePaint)
            scenePaint.shader = null
        }
        // 水面波光
        for (i in 0 until 9) {
            val x = w * (0.08f + i * 0.10f) + sin((t * 6f + i * 0.8f) * PI.toFloat()) * w * 0.02f
            bloom(canvas, x, h * 0.06f, (16f + (i % 3) * 8f) * u, 0xFFBFF6FF.toInt(), (a * 0.30f).toInt())
        }
        for (i in 0 until 44) {
            val seed = i * 4783 + 7717
            val x = ((seed % 971) / 971f) * w + sin((t * 6f + i) * PI.toFloat()) * 7f * u
            val q = (((seed / 971) % 967) / 967f + t * (0.5f + (i % 3) * 0.22f)) % 1f
            val y = h - q * h
            val r = (0.9f + (i % 5) * 0.6f) * u
            sceneStroke.color = 0xFFCFF8FF.toInt()
            sceneStroke.strokeWidth = 0.95f * u
            sceneStroke.alpha = (a * 0.6f * (1f - q * 0.55f)).toInt()
            canvas.drawCircle(x, y, r, sceneStroke)
        }
    }

    /** 雪夜：月光 + 雾 + 三层雪 + 闪晶 */
    private fun drawSnow(canvas: Canvas, w: Float, h: Float, t: Float,
                         a: Int, u: Float) {
        bloom(canvas, w * 0.78f, h * 0.16f, maxOf(w, h) * 0.42f, 0xFFCFE6FF.toInt(), (a * 0.55f).toInt())
        bloom(canvas, w * 0.20f, h * 0.62f, w * 0.35f, 0xFF7FA8D8.toInt(), (a * 0.22f).toInt())
        for (i in 0 until 84) {
            val seed = i * 8191 + 6151
            val depth = seed % 3
            val sx = ((seed % 983) / 983f) * w
            val q = (((seed / 983) % 977) / 977f + t * (0.4f + depth * 0.28f)) % 1f
            val y = q * h
            val x = sx + sin((t * 2.4f + i * 0.4f) * PI.toFloat()) * w * 0.022f + q * w * 0.06f
            val r = (0.8f + depth * 1.0f) * u
            scenePaint.color = if (depth == 0) 0xFFDCEEFF.toInt() else 0xFFFFFFFF.toInt()
            scenePaint.alpha = (a * (0.35f + depth * 0.22f)).toInt()
            canvas.drawCircle(x, y, r, scenePaint)
            if (i % 17 == 0) bloom(canvas, x, y, r * 10f, 0xFFDCEFFF.toInt(), (a * 0.4f).toInt())
        }
    }

    /** 流火：底部热浪 + 火星 + 迸发 + 烟 */
    private fun drawEmbers(canvas: Canvas, w: Float, h: Float, t: Float,
                           a: Int, u: Float) {
        val pulse = 0.8f + 0.2f * sin(t * 26f * PI.toFloat())
        bloom(canvas, w * 0.5f, h * 1.0f, w * 0.9f, 0xFFFF5A10.toInt(), (a * 0.55f * pulse).toInt())
        bloom(canvas, w * 0.28f, h * 0.95f, w * 0.45f, 0xFFFFB040.toInt(), (a * 0.30f * pulse).toInt())
        // 烟：几团灰褐色的慢雾
        for (i in 0..3) {
            val x = w * (0.2f + i * 0.2f) + sin((t * 1.6f + i) * PI.toFloat()) * w * 0.05f
            val y = h * (0.45f - ((t * 0.6f + i * 0.2f) % 0.3f))
            bloom(canvas, x, y, w * 0.28f, 0xFF6A3A20.toInt(), (a * 0.18f).toInt())
        }
        for (i in 0 until 62) {
            val seed = i * 5987 + 4241
            val depth = seed % 3
            val sx = ((seed % 977) / 977f) * w
            val q = (((seed / 977) % 971) / 971f + t * (0.55f + depth * 0.35f)) % 1f
            val y = h - q * h
            val x = sx + sin((q * 3.6f + i * 0.6f) * PI.toFloat()) * w * 0.035f
            val r = (0.9f + depth * 1.1f) * u
            val hot = i % 5 == 0
            scenePaint.color = when {
                hot -> 0xFFFFF0B0.toInt()
                i % 3 == 0 -> 0xFFFFD060.toInt()
                else -> 0xFFFF8A3A.toInt()
            }
            scenePaint.alpha = (a * (0.95f - q * 0.65f) * (0.55f + depth * 0.2f)).toInt()
                .coerceAtLeast(0)
            canvas.drawCircle(x, y, r, scenePaint)
            if (hot && q < 0.5f) bloom(canvas, x, y, r * 12f, 0xFFFFB050.toInt(), (a * 0.35f).toInt())
        }
        // 偶尔的迸发火星
        val burst = (t * 6f) % 1f
        if (burst < 0.12f) {
            val q = burst / 0.12f
            val cx = w * 0.72f
            val cy = h * 0.86f
            for (k in 0 until 10) {
                val ang = (k / 10f) * 2f * PI.toFloat()
                val rr = q * w * 0.12f
                particle(canvas, cx + cos(ang) * rr, cy - sin(ang) * rr * 1.4f,
                    (1.6f - q) * u, 0xFFFFE08A.toInt(), (a * (1f - q)).toInt(), scenePaint)
            }
        }
    }
}
