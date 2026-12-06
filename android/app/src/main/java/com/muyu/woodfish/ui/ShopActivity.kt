package com.muyu.woodfish.ui

import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.media.SoundPool
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.Gravity
import android.view.View
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import com.muyu.woodfish.R
import com.muyu.woodfish.core.Cfg
import com.muyu.woodfish.core.Identity
import com.muyu.woodfish.core.IdentityKey
import com.muyu.woodfish.core.SessionStore
import com.muyu.woodfish.core.ShopKit
import com.muyu.woodfish.core.SoundBank
import com.muyu.woodfish.net.Api
import com.muyu.woodfish.net.ApiException
import org.json.JSONObject

/**
 * 2.0.0 功德商店：100 功德 = 1 金币，五类装扮，mama 等内部账号自动全解锁。
 * 2.1.0 每张卡片右上角带预览：皮肤画小木鱼、音色给喇叭可试听、
 * 祝福给一句话、字体给样张、入场给入场动画。
 */
class ShopActivity : AppCompatActivity() {

    private val ui = Handler(Looper.getMainLooper())
    private var state: ShopKit.State? = null
    private var cat = "skin"
    private lateinit var catRow: LinearLayout
    private lateinit var itemGrid: LinearLayout
    private lateinit var tvCoins: TextView
    private lateinit var tvHint: TextView
    private lateinit var tvCatDesc: TextView
    private var busy = false

    // 试听用的音效池：只在这个页面活着，退出就释放
    private var soundPool: SoundPool? = null
    private var soundIds: IntArray = IntArray(0)

    private val session by lazy { SessionStore.load() }
    private val key: IdentityKey? by lazy { SessionStore.activation()?.let { Identity.of(it) } }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_shop)
        catRow = findViewById(R.id.catRow)
        itemGrid = findViewById(R.id.itemGrid)
        tvCoins = findViewById(R.id.tvShopCoins)
        tvHint = findViewById(R.id.tvShopHint)
        tvCatDesc = findViewById(R.id.tvCatDesc)
        findViewById<TextView>(R.id.btnShopBack).setOnClickListener { finish() }
        intent?.getStringExtra("cat")?.let { if (ShopKit.cats.any { c -> c.first == it }) cat = it }
        initSound()
        reload()
    }

    override fun onDestroy() {
        runCatching { soundPool?.release() }
        soundPool = null
        super.onDestroy()
    }

    private fun initSound() {
        runCatching {
            val pool = SoundBank.buildPool()
            soundPool = pool
            soundIds = SoundBank.load(this, pool)
        }
    }

    /** 试听某个音色：用它自己的索引和变调参数播一次。 */
    private fun previewSound(item: ShopKit.Item) {
        val pool = soundPool ?: return
        val id = soundIds.getOrNull(item.soundIndex) ?: return
        runCatching {
            pool.play(id, 1f, 1f, 1, 0,
                item.soundRate.coerceIn(0.5f, 2.0f))
        }
    }

    private fun reload() {
        val s = session
        val k = key
        if (s == null || k == null) {
            toast("商店需要登录账号")
            finish()
            return
        }
        Thread {
            val result = runCatching { ShopKit.parse(Api.shopCatalog(s, k)) }
            ui.post {
                result.onSuccess { st ->
                    state = st
                    ShopKit.apply(st)
                    render()
                }.onFailure { e -> toast("商店加载失败：${e.message ?: "网络异常"}") }
            }
        }.start()
    }

    private fun render() {
        val st = state ?: return
        tvCoins.text = "◎ ${st.coins}"
        tvHint.text = if (st.internal) "内部研发账号 · 全部物品已解锁"
        else "100 功德 = 1 金币 · 距下一金币还差 ${100 - st.progress} 功德（累计 ${st.taps}）"
        tvHint.setTextColor(if (st.internal) Color.parseColor("#E8BF6A")
        else Color.parseColor("#9B8564"))

        catRow.removeAllViews()
        for ((id, label) in ShopKit.cats) {
            val tv = TextView(this)
            tv.text = label
            tv.gravity = Gravity.CENTER
            tv.textSize = 14f
            tv.setPadding(28, 16, 28, 16)
            val on = id == cat
            tv.setTextColor(if (on) Color.parseColor("#241608") else Color.parseColor("#DCC9A2"))
            tv.typeface = Typeface.DEFAULT_BOLD
            tv.background = GradientDrawable().apply {
                shape = GradientDrawable.RECTANGLE
                cornerRadii = floatArrayOf(22f, 22f, 22f, 22f, 22f, 22f, 22f, 22f)
                setColor(if (on) Color.parseColor("#E8BF6A") else Color.parseColor("#2E2419"))
            }
            tv.setOnClickListener { if (cat != id) { cat = id; render() } }
            catRow.addView(tv, LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT
            ).apply { leftMargin = 10; topMargin = 2; bottomMargin = 2 })
        }
        tvCatDesc.text = when (cat) {
            "skin" -> "木鱼皮肤 · 卡通形象与年份限定，会在房间内展示给所有人"
            "sound" -> "敲击音色 · 点右上角喇叭试听"
            "bless" -> "祝福主题 · 每敲一下飘出的句子，右上角是样张"
            "font" -> "字体样式 · 祝福文字的写法，右上角是效果样张"
            "entry" -> "房间入场动效 · 右上角循环播放进房间的动画"
            else -> "天幕 · 入场时铺满全屏的动态背景，房间里所有人都能看到"
        }

        itemGrid.removeAllViews()
        val items = st.items.filter { it.cat == cat }
        var row: LinearLayout? = null
        for ((i, item) in items.withIndex()) {
            if (i % 2 == 0) {
                row = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
            }
            val card = buildCard(item, st)
            row?.addView(card, LinearLayout.LayoutParams(0,
                LinearLayout.LayoutParams.WRAP_CONTENT, 1f).apply {
                if (i % 2 == 1) leftMargin = 8
                topMargin = 8
            })
            if (i % 2 == 1 || i == items.size - 1) {
                itemGrid.addView(row)
                row = null
            }
        }
    }

    /**
     * 一张商品卡：左边文字说明 + 兑换按钮，右上角放该类别的预览。
     * 用 FrameLayout 包一层，才能把预览钉在右上角而不挤掉正文。
     */
    private fun buildCard(item: ShopKit.Item, st: ShopKit.State): FrameLayout {
        val equipped = st.equipped[item.cat] == item.id
        val density = resources.displayMetrics.density
        fun dp(v: Int) = (v * density).toInt()

        val outer = FrameLayout(this)
        val card = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            background = GradientDrawable().apply {
                shape = GradientDrawable.RECTANGLE
                cornerRadii = floatArrayOf(18f, 18f, 18f, 18f, 18f, 18f, 18f, 18f)
                setColor(Color.parseColor(if (equipped) "#3A2D19" else "#251C12"))
                setStroke(2, Color.parseColor(if (equipped) "#D9AF62" else "#4B3A24"))
            }
        }
        // 正文右边留出预览的位置
        val previewSpace = when (cat) {
            "skin", "sound", "entry", "scene" -> dp(64)
            else -> dp(52)
        }
        card.setPadding(dp(14), dp(14), dp(14) + previewSpace, dp(14))

        val name = TextView(this).apply {
            // 越精致越贵：收藏级给三颗星，一眼看出档位
            text = item.name + when {
                item.price >= 48 -> "  ✦✦✦"
                item.price >= 36 -> "  ✦✦"
                item.price >= 22 -> "  ✦"
                else -> ""
            }
            textSize = 15f
            setTextColor(Color.parseColor(if (equipped) "#FFE3A6" else "#F3E9D6"))
            typeface = Typeface.DEFAULT_BOLD
            maxLines = 1
            ellipsize = android.text.TextUtils.TruncateAt.END
        }
        card.addView(name)
        val desc = TextView(this).apply {
            text = item.desc
            textSize = 11f
            setTextColor(Color.parseColor("#A89472"))
            setPadding(0, dp(4), 0, 0)
            minHeight = dp(46)
        }
        card.addView(desc)

        val buttonText = if (equipped) "已装备" else if (item.owned) "装备" else "◎ ${item.price} 兑换"
        val btn = TextView(this).apply {
            text = buttonText
            gravity = Gravity.CENTER
            textSize = 13f
            typeface = Typeface.DEFAULT_BOLD
            setPadding(4, dp(11), 4, dp(11))
            setTextColor(Color.parseColor(
                if (equipped) "#8E7C5F" else if (item.owned || st.coins >= item.price) "#241608"
                else "#7E6A4C"))
            background = GradientDrawable().apply {
                shape = GradientDrawable.RECTANGLE
                cornerRadii = floatArrayOf(14f, 14f, 14f, 14f, 14f, 14f, 14f, 14f)
                setColor(Color.parseColor(
                    if (equipped) "#5A4B35" else if (item.owned || st.coins >= item.price) "#E8BF6A"
                    else "#3A2E1E"))
            }
            setOnClickListener { if (!busy && !equipped) buyOrEquip(item) }
        }
        card.addView(btn, LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT
        ).apply { topMargin = dp(8) })

        outer.addView(card, FrameLayout.LayoutParams(
            FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.WRAP_CONTENT))

        // ---- 右上角预览 ----
        val preview = buildPreview(item)
        if (preview != null) {
            val params = FrameLayout.LayoutParams(dp(56), dp(56)).apply {
                gravity = Gravity.TOP or Gravity.END
                rightMargin = dp(2)
                topMargin = dp(2)
            }
            outer.addView(preview, params)
        }
        return outer
    }

    /** 按类别生成右上角的预览控件；返回 null 表示这一类没有预览。 */
    private fun buildPreview(item: ShopKit.Item): View? {
        return when (item.cat) {
            "skin" -> SkinThumbView(this).apply {
                setSkin(item.id, item.palette, item.motif)
            }
            "sound" -> ImageView(this).apply {
                setImageResource(R.drawable.ic_speaker)
                setPadding(dpv(14), dpv(14), dpv(14), dpv(14))
                background = GradientDrawable().apply {
                    shape = GradientDrawable.RECTANGLE
                    cornerRadii = floatArrayOf(16f, 16f, 16f, 16f, 16f, 16f, 16f, 16f)
                    setColor(Color.parseColor("#2E2419"))
                    setStroke(2, Color.parseColor("#5C4526"))
                }
                // 点喇叭就试听这个音色
                setOnClickListener { previewSound(item) }
                contentDescription = "试听 ${item.name}"
            }
            "bless" -> BlessPreviewView(this).apply { setBless(item) }
            "font" -> FontPreviewView(this).apply { setFont(item) }
            "entry" -> EntryThumbView(this).apply { setEffect(item.effect) }
            // 天幕：56dp 的小图看不出效果，点开铺满全屏预览
            "scene" -> FrameLayout(this).apply {
                addView(SceneThumbView(this@ShopActivity).apply { setScene(item.sceneKind) },
                    FrameLayout.LayoutParams(
                        FrameLayout.LayoutParams.MATCH_PARENT,
                        FrameLayout.LayoutParams.MATCH_PARENT))
                // 右下角放大角标，告诉用户这块能点
                addView(TextView(this@ShopActivity).apply {
                    text = "⤢"
                    setTextColor(0xFFFFF3D0.toInt())
                    textSize = 10f
                    gravity = Gravity.CENTER
                    background = GradientDrawable().apply {
                        shape = GradientDrawable.OVAL
                        setColor(0x77000000)
                    }
                }, FrameLayout.LayoutParams(dpv(16), dpv(16)).apply {
                    gravity = Gravity.BOTTOM or Gravity.END
                    rightMargin = dpv(2)
                    bottomMargin = dpv(2)
                })
                setOnClickListener { previewScene(item) }
                contentDescription = "预览天幕 ${item.name}"
            }
            else -> null
        }
    }

    private fun dpv(v: Int) = (v * resources.displayMetrics.density).toInt()

    /**
     * 天幕全屏预览：缩略图只有 56dp，动态效果基本看不出来。
     * 铺满整屏播放，点任意位置关闭；与房间里用的是同一个 SceneThumbView/SkinArt，效果一致。
     */
    private fun previewScene(item: ShopKit.Item) {
        val dlg = android.app.Dialog(this, android.R.style.Theme_Black_NoTitleBar_Fullscreen)
        val root = FrameLayout(this)
        root.setBackgroundColor(Color.BLACK)

        // useTilt = true：预览里也能靠倾斜手机看到实时光影，和真正入场时一致
        root.addView(SceneThumbView(this, useTilt = true).apply { setScene(item.sceneKind) },
            FrameLayout.LayoutParams(
                FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT))

        // 顶部渐变条：名称 + 关闭提示，避免用户不知道怎么退出
        val bar = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            background = GradientDrawable().apply {
                orientation = GradientDrawable.Orientation.TOP_BOTTOM
                colors = intArrayOf(0xB3000000.toInt(), 0x00000000)
            }
        }
        bar.addView(TextView(this).apply {
            text = "${item.name} · 天幕预览"
            setTextColor(0xFFFFF3D0.toInt())
            textSize = 15f
            setPadding(dpv(16), dpv(28), dpv(16), dpv(2))
        })
        bar.addView(TextView(this).apply {
            text = "点击屏幕任意位置关闭"
            setTextColor(0xAAFFF3D0.toInt())
            textSize = 12f
            setPadding(dpv(16), dpv(2), dpv(16), dpv(14))
        })
        root.addView(bar, FrameLayout.LayoutParams(
            FrameLayout.LayoutParams.MATCH_PARENT,
            FrameLayout.LayoutParams.WRAP_CONTENT).apply { gravity = Gravity.TOP })

        root.setOnClickListener { dlg.dismiss() }
        // 关掉预览就停传感器，别让它在后台一直耗电
        dlg.setOnDismissListener { runCatching { TiltLight.stop() } }
        dlg.setContentView(root)
        dlg.show()
    }

    /** 购买 + 装备：一次操作做完，成功后刷新整页。 */
    private fun buyOrEquip(item: ShopKit.Item) {
        val s = session ?: return
        val k = key ?: return
        busy = true
        Thread {
            val result = runCatching {
                val owned = state?.item(item.id)?.owned == true
                if (!owned) Api.shopBuy(s, k, item.id)
                // 购买接口已经回全量目录，装备要走一次独立调用保证服务端状态一致
                Api.shopEquip(s, k, item.cat, item.id)
            }
            ui.post {
                busy = false
                result.onSuccess { d ->
                    state = ShopKit.parse(d)
                    ShopKit.apply(state!!)
                    render()
                    toast("已装备「${item.name}」")
                }.onFailure { e ->
                    val msg = if (e is ApiException) e.message else "操作失败"
                    toast(msg)
                }
            }
        }.start()
    }

    private fun toast(text: String) {
        Toast.makeText(this, text, Toast.LENGTH_SHORT).show()
    }

    override fun onResume() {
        super.onResume()
        // 从主界面进来时拉一次最新金币/拥有状态（别的设备可能刚买过）
        if (state == null) reload()
    }

/**
 * 天幕缩略图 / 预览：直接用 SkinArt 画，和房间里的效果一致；小尺寸下也在动。
 *
 * [useTilt] = true 时接上陀螺仪（TiltLight），倾斜手机会带出实时光影 ——
 * 全屏预览就用这个，和真正入场时的观感一致；卡片角落的小缩略图不开（太小，且没必要长开传感器）。
 */
class SceneThumbView(ctx: android.content.Context, private val useTilt: Boolean = false)
    : android.view.View(ctx) {

    private var kind = "none"
    private val startAt = android.os.SystemClock.elapsedRealtime()

    fun setScene(k: String) {
        kind = k.ifEmpty { "none" }
        invalidate()
    }

    override fun onAttachedToWindow() {
        super.onAttachedToWindow()
        if (useTilt) runCatching { TiltLight.start(context) }
    }

    override fun onDetachedFromWindow() {
        if (useTilt) runCatching { TiltLight.stop() }
        super.onDetachedFromWindow()
    }

    override fun onDraw(canvas: android.graphics.Canvas) {
        super.onDraw(canvas)
        val t = android.os.SystemClock.elapsedRealtime() - startAt
        if (kind != "none") {
            val lx = if (useTilt) TiltLight.x else 0f
            val ly = if (useTilt) TiltLight.y else 0f
            SkinArt.drawScene(canvas, width.toFloat(), height.toFloat(), kind, t, 1f, lx, ly)
        } else {
            canvas.drawColor(0xFF120F0A.toInt())
        }
        postInvalidateOnAnimation()
    }
}
}
