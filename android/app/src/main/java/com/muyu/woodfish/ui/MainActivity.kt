package com.muyu.woodfish.ui

import android.app.Dialog
import android.content.Intent
import android.graphics.Color
import android.graphics.drawable.ColorDrawable
import android.media.AudioAttributes
import android.media.SoundPool
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.os.VibrationEffect
import android.os.Vibrator
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.Window
import android.widget.FrameLayout
import android.widget.TextView
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import com.google.android.material.dialog.MaterialAlertDialogBuilder
import com.muyu.woodfish.R
import com.muyu.woodfish.core.Cfg
import com.muyu.woodfish.core.LocalUser
import com.muyu.woodfish.core.SessionStore
import com.muyu.woodfish.core.ShopKit
import com.muyu.woodfish.core.SoundBank
import com.muyu.woodfish.data.Repo
import com.muyu.woodfish.net.Api
import com.muyu.woodfish.net.Sync
import com.muyu.woodfish.net.Updater
import java.util.Locale
import kotlin.math.min
import kotlin.random.Random

class MainActivity : AppCompatActivity() {

    private lateinit var woodfish: WoodfishView
    private var lastShopSync = 0L
    private lateinit var tvCount: TextView
    private lateinit var tvUser: TextView
    private lateinit var tvSync: TextView
    private lateinit var tvCombo: TextView
    private lateinit var tvMeta: TextView
    private lateinit var tvWear: TextView
    private lateinit var blessingLayer: FrameLayout
    private lateinit var chipSound: TextView
    private lateinit var chipBless: TextView
    private lateinit var chipStyle: TextView
    private lateinit var chipReset: TextView
    private lateinit var chipAuto: TextView
    private lateinit var tvCoinBadge: TextView

    /** 徽标上显示的金币余额（服务端为准，本地敲出来的先加上去，不等同步）。 */
    private var coinBalance = 0
    /**
     * 金币锚点：一对「已知功德总数 → 已知金币」的坐标。
     *
     * 金币不再靠「进界面后从 0 数到 100」的累加器（那样每次 onResume 清零，
     * 节拍就和功德总数的百位错开了，表现就是「敲满 100 徽标不动」）。
     * 改成直接看功德总数的百位跨越了多少：显示值 = 锚点金币 + (当前功德/100 - 锚点功德/100)。
     * 这样不管中途切后台、进商店、同步插队，只要功德数跨过百位，金币当场 +1。
     */
    private var coinBaseTaps = 0L
    private var coinBaseCoins = 0

    private lateinit var soundPool: SoundPool
    private var soundIds: IntArray = IntArray(0)

    private val ui = Handler(Looper.getMainLooper())
    private var combo = 0
    private var lastTapAt = 0L
    private var lastPhrase: String? = null
    private var user: String = ""
    private var localMode = false
    private var lastPullAt = 0L
    private var needLoginShown = false
    private var autoOn = false

    // 自动敲击：每 1000ms 一下，走的是和手动点击完全相同的路径（performClick），
    // 所以动画、音效、震动、祝福、连击、同步全都一致。
    private val autoTick = object : Runnable {
        override fun run() {
            if (!autoOn || isFinishing || isDestroyed) return
            woodfish.performClick()
            ui.postDelayed(this, AUTO_INTERVAL_MS)
        }
    }

    private val comboReset = Runnable {
        combo = 0
        woodfish.setCombo(0)
        tvCombo.animate().alpha(0f).setDuration(220).start()
    }

    /**
     * 前台心跳：每分钟报一次在线，后台的「在线人数」就是数这个。
     * 切后台一律停 —— 手机锁屏了还说自己在线，那个数字就没意义了。
     */
    private val heartbeatTick = object : Runnable {
        override fun run() {
            if (localMode || isFinishing || isDestroyed) return
            Sync.heartbeat()
            ui.postDelayed(this, HEARTBEAT_MS)
        }
    }

    /** 匹配池：用户同意后每 5 分钟上传一次实时敲击次数（服务端自己算功德）。 */
    private val poolTick = object : Runnable {
        override fun run() {
            if (localMode || isFinishing || isDestroyed) return
            if (Cfg.poolOptIn) {
                Thread {
                    val s = SessionStore.load()
                    val k = SessionStore.activation()?.let { com.muyu.woodfish.core.Identity.of(it) }
                    if (s != null && k != null) runCatching { Api.poolContribute(s, k) }
                }.start()
            }
            ui.postDelayed(this, 300_000L)
        }
    }

    /** 推送轮询：5 分钟一次，管理员点完「推送」不至于等太久。 */
    private val pushTick = object : Runnable {
        override fun run() {
            if (localMode || isFinishing || isDestroyed) return
            pollPush()
            ui.postDelayed(this, Updater.PUSH_POLL_MS)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val session = SessionStore.load()
        // 没登录过、但主动选了「只在本机敲」——那就完全不碰服务器
        localMode = session == null && Cfg.localMode
        if (!localMode) {
            if (session == null || SessionStore.activation() == null) {
                goLogin()
                return
            }
            // 令牌过期不等于没救：只要还在服务端宽限期内（默认 30 天），
            // 就先进主界面，让 Sync 用私钥把会话续上，别一言不合把人踢回登录页。
            if (session.expired() && SessionStore.remainingSeconds() < -LOGIN_GRACE_SECONDS) {
                goLogin()
                return
            }
        }
        user = if (localMode) LocalUser.NAME else session!!.username
        setContentView(R.layout.activity_main)

        woodfish = findViewById(R.id.woodfish)
        tvCount = findViewById(R.id.tvCount)
        tvUser = findViewById(R.id.tvUser)
        tvSync = findViewById(R.id.tvSync)
        tvCombo = findViewById(R.id.tvCombo)
        tvMeta = findViewById(R.id.tvMeta)
        tvWear = findViewById(R.id.tvWear)
        blessingLayer = findViewById(R.id.blessingLayer)
        chipSound = findViewById(R.id.chipSound)
        chipBless = findViewById(R.id.chipBless)
        chipStyle = findViewById(R.id.chipStyle)
        chipReset = findViewById(R.id.chipReset)
        chipAuto = findViewById(R.id.chipAuto)
        tvCoinBadge = findViewById(R.id.tvCoinBadge)

        tvUser.text = "$user · 电子木鱼"
        // 内部研发专用账号水印（「已同步」上方那行小字）
        // 内部研发账号水印统一由 DevWatermark 叠在屏幕最右上角（白色半透明宋体、贴边），
        // 布局里那处留作占位但不再显示，免得同一个页面出现两层水印。
        findViewById<TextView>(R.id.tvDevWatermark).visibility = View.GONE
        initSound()
        bindChips()
        refreshChips()
        renderCount(Repo.count(user), animate = false)

        woodfish.onStrike = { onStrike() }
        // 内部研发账号每次打开应用都弹一次欢迎框；本地没有标记（比如刚升级、还没重新登录）
        // 就先向服务端要一次账号档案，拿到 internal 再补上水印和欢迎框。
        ui.postDelayed({
            if (isFinishing || isDestroyed) return@postDelayed
            // 本地模式不是任何人的账号，绝不弹内部欢迎框，也不去拉云端档案
            if (localMode) return@postDelayed
            if (Cfg.lastUserInternal) showWelcomeDialog() else refreshProfile()
        }, 700)
        // 商店：金币余额与当前装备以服务端为准；失败时用本地缓存继续玩，不阻塞敲击
        if (!localMode) loadShop()
        rebaseCoins()
        renderCoinBadge(animate = false)
        tvCoinBadge.setOnClickListener { openShop("skin") }
        findViewById<View>(R.id.btnShop).setOnClickListener { openShop("skin") }
        tvSync.setOnClickListener {
            if (tvSync.tag == "need_login") goLogin()
        }
        // 右下角齿轮 = 设置面板：自检 / 检查更新都从这里进。
        // 长按账号名 / 长按数字的老入口保留，老用户不用重新学。
        findViewById<View>(R.id.btnSettings).setOnClickListener { showSettingsMenu() }
        tvUser.setOnLongClickListener {
            checkUpdateNow()
            true
        }
        tvCount.setOnLongClickListener {
            showDiagnostics()
            true
        }

        if (localMode) {
            tvUser.text = "本机 · 电子木鱼"
            tvSync.text = "仅本地 · 不上传"
            tvSync.setTextColor(0xFF7A6A55.toInt())
        } else {
            Sync.listener = { status -> onSyncStatus(status) }
            Sync.start(this)
            // 登录态：把「不登录 · 只在本机敲」攒下的功德并进账号
            maybeMergeLocal()
        }
        lastPullAt = System.currentTimeMillis()

        // 启动后悄悄看一眼有没有新版本，有就弹一个可取消的提示。
        // 3 小时内只问一次，别每次切回前台都去敲服务器。
        ui.postDelayed({ autoCheckUpdate() }, 2500L)
    }

    /**
     * 合并「不登录只在本机敲」的功德。
     *
     * 本地模式把计数和待传队列都挂在 `LocalUser.NAME` 名下，登录后界面读的是账号名，
     * 两份数据互不相干 —— 不合并的话，本地敲的永远传不上去。合并后 local 清零就不再问。
     */
    private fun maybeMergeLocal() {
        if (localMode || user.isEmpty()) return
        val left = Repo.count(com.muyu.woodfish.core.LocalUser.NAME)
        if (left <= 0) return
        MaterialAlertDialogBuilder(this)
            .setTitle("合并本机功德")
            .setMessage(
                "本机还留着 ${"%,d".format(left)} 次功德（是不登录时敲的，还没上传）。\n\n" +
                        "要合并到账号「$user」并同步到云端吗？合并后本机这份会清零。"
            )
            .setNegativeButton("暂不") { _, _ -> }
            .setPositiveButton("合并") { _, _ ->
                val moved = Repo.mergeLocalInto(user)
                if (moved > 0) {
                    renderCount(Repo.count(user), animate = false)
                    refreshCoins(Repo.count(user), animate = false)
                    toast("已合并 ${"%,d".format(moved)} 次功德到账号「$user」")
                    Sync.flushNow()
                } else {
                    toast("没有可合并的功德")
                }
            }
            .setCancelable(true)
            .show()
    }

    override fun onResume() {
        super.onResume()
        if (user.isNotEmpty()) {
            renderCount(Repo.count(user), animate = false)
            if (!localMode) {
                if (System.currentTimeMillis() - lastPullAt > 60_000) {
                    lastPullAt = System.currentTimeMillis()
                    Sync.requestSync(pull = true)
                }
                // 回到前台先补一次心跳和推送检查，然后按节奏跑
                Sync.heartbeat()
                ui.removeCallbacks(heartbeatTick)
                ui.postDelayed(heartbeatTick, HEARTBEAT_MS)
                pollPush()
                ui.removeCallbacks(pushTick)
                ui.postDelayed(pushTick, Updater.PUSH_POLL_MS)
                ui.removeCallbacks(poolTick)
                ui.post(poolTick)          // 进入前台先传一次，再每 5 分钟一次
                // 商店买完回来，金币数与皮肤立刻刷新
                rebaseCoins()
                renderCoinBadge(animate = false)
                woodfish.setSkin(ShopKit.palette(Cfg.shopSkin), ShopKit.motif(Cfg.shopSkin))
                refreshChips()
                // 着装 / 天幕 / 音色以服务端为准：别的设备换了装，回到前台 30 秒内拉一次
                val now = System.currentTimeMillis()
                if (now - lastShopSync > 30_000) {
                    lastShopSync = now
                    loadShop()
                }
            }
        }
    }

    override fun onPause() {
        super.onPause()
        ui.removeCallbacks(heartbeatTick)
        ui.removeCallbacks(pushTick)
        ui.removeCallbacks(poolTick)
        // 自动敲击只在看得见的时候跑：切后台、锁屏一律停，免得在兜里偷偷加功德
        if (autoOn) stopAuto(silent = true)
        // 离开界面前把攒着的敲击送出去，别让它一直躺在本地
        if (user.isNotEmpty() && !localMode) Sync.flushNow()
    }

    override fun onDestroy() {
        Sync.listener = null
        ui.removeCallbacksAndMessages(null)
        if (::soundPool.isInitialized) soundPool.release()
        super.onDestroy()
    }

    // ---------------- 敲击 ----------------

    private fun onStrike() {
        if (user.isEmpty()) return
        val now = SystemClock.uptimeMillis()
        combo = if (now - lastTapAt <= 900) combo + 1 else 1
        lastTapAt = now

        // 分段保护：任何一段挂了都不许牵连后面的反馈。
        // 以前是一条直线，中间抛个异常后面全不执行，表现就是「敲了没反应」。
        var count = -1L
        try {
            count = Repo.bump(user)
            if (count >= 0) renderCount(count, animate = true)
        } catch (t: Throwable) {
            recordDiag("bump", t)
            // 计数写失败也要让屏幕动一下，至少不是「死的」
            tvCount.animate().cancel()
            tvCount.scaleX = 1.10f
            tvCount.scaleY = 1.10f
            tvCount.animate().scaleX(1f).scaleY(1f).setDuration(160).start()
        }

        // 金币紧跟功德总数：只要这次敲击把百位推过去了，徽标当场 +1。
        // 必须放在 bump 之后 —— 早先放在前面时看的还是上一次的功德数。
        try {
            refreshCoins(if (count >= 0) count else Repo.count(user), animate = true)
        } catch (t: Throwable) {
            recordDiag("coin", t)
        }

        try {
            updateComboBadge()
            playSound()
            haptic()
        } catch (t: Throwable) {
            recordDiag("feedback", t)
        }

        try {
            showBlessing()
        } catch (t: Throwable) {
            recordDiag("blessing", t)
        }

        try {
            woodfish.setCombo(combo)
            if (combo > 1 && combo % 10 == 0) {
                woodfish.burst(2)
                showMilestone(combo)
            }
        } catch (t: Throwable) {
            recordDiag("combo", t)
        }

        if (!localMode) {
            try {
                Sync.onTap()
            } catch (t: Throwable) {
                recordDiag("sync", t)
            }
        }

        ui.removeCallbacks(comboReset)
        ui.postDelayed(comboReset, 1400)
    }

    /**
     * 重设金币锚点：用本地缓存的「服务端 taps / coins」这一对坐标。
     * 冷启动、回到前台、买东西回来都走它。
     */
    private fun rebaseCoins(taps: Long = Cfg.shopTaps.toLong(), coins: Int = Cfg.shopCoins) {
        if (localMode) {
            // 本机模式没有云端账本，从 0 起算，免得残留上一个账号的坐标
            coinBaseTaps = 0L
            coinBaseCoins = 0
        } else {
            coinBaseTaps = taps
            coinBaseCoins = coins
        }
        refreshCoins(Repo.count(user), animate = false)
    }

    /**
     * 按当前功德总数重算金币显示。
     *
     * 显示值 = 锚点金币 + (功德/100 - 锚点功德/100)，只把「百位跨越」算成金币。
     * 中途切后台、进商店、同步插队都不会再把节拍打乱 —— 这是上一版真正的问题：
     * 累加器每次 onResume 归零，用户敲到 100 时它才数到 60 多，徽标自然不动。
     */
    private fun refreshCoins(count: Long, animate: Boolean) {
        if (!::tvCoinBadge.isInitialized) return
        val base = coinBaseTaps / 100
        var now = count / 100
        if (now < base) now = base          // 换机 / 后台改了功德：先别把显示拽低
        val value = (coinBaseCoins + (now - base)).toInt().coerceAtLeast(0)
        val gained = value > coinBalance
        coinBalance = value
        renderCoinBadge(animate = animate && gained)
    }

    /**
     * 刷新金币徽标。攒到新金币时轻轻弹一下，让人能「看见」自己又赚了一枚，
     * 而不是只有进商店才发现余额变了。
     */
    private fun renderCoinBadge(animate: Boolean) {
        if (!::tvCoinBadge.isInitialized) return
        tvCoinBadge.text = "◎$coinBalance"
        if (!animate) return
        tvCoinBadge.animate().cancel()
        tvCoinBadge.scaleX = 1.28f
        tvCoinBadge.scaleY = 1.28f
        tvCoinBadge.animate().scaleX(1f).scaleY(1f).setDuration(220)
            .setInterpolator(android.view.animation.DecelerateInterpolator()).start()
    }

    private fun renderCount(count: Long, animate: Boolean) {        tvCount.text = String.format(Locale.CHINA, "%,d", count)
        if (animate) {
            tvCount.animate().cancel()
            tvCount.scaleX = 1.08f
            tvCount.scaleY = 1.08f
            tvCount.animate().scaleX(1f).scaleY(1f).setDuration(180)
                .setInterpolator(android.view.animation.DecelerateInterpolator()).start()
            floatPlusOne()
        }
    }

    private fun floatPlusOne() {
        if (blessingLayer.height == 0) return
        val plus = TextView(this).apply {
            text = "+1"
            setTextColor(0xFFE3B661.toInt())
            textSize = 15f
            letterSpacing = 0.1f
            alpha = 0.95f
        }
        val params = FrameLayout.LayoutParams(
            ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT
        )
        params.gravity = Gravity.TOP or Gravity.CENTER_HORIZONTAL
        blessingLayer.addView(plus, params)
        plus.translationY = blessingLayer.height * 0.30f
        plus.translationX = (Random.nextFloat() - 0.5f) * 90f
        plus.animate().translationYBy(-70f).alpha(0f).setDuration(650)
            .withEndAction { blessingLayer.removeView(plus) }.start()
    }

    private fun updateComboBadge() {
        if (combo >= 3) {
            tvCombo.text = "连击 x$combo"
            tvCombo.animate().cancel()
            tvCombo.alpha = 1f
            tvCombo.scaleX = 1.14f
            tvCombo.scaleY = 1.14f
            tvCombo.animate().scaleX(1f).scaleY(1f).setDuration(150).start()
        }
    }

    private fun showBlessing() {
        val phrase = if (Cfg.shopBless == "bless_horse")
            ShopKit.horsePhrases.filter { it != lastPhrase }.random()
        else Blessings.next(Cfg.blessIndex, lastPhrase)
        lastPhrase = phrase
        val style = Styles.all[Cfg.styleIndex.coerceIn(0, Styles.all.size - 1)]
        // 直接画在木鱼上，不再走 TextView + 属性动画那套
        woodfish.popBlessing(phrase, style)
    }

    private fun showMilestone(level: Int) {
        woodfish.popBlessing("连击 x$level", Styles.all[0], comboLevel = level)
    }

    // ---------------- 声音 / 震动 ----------------

    private fun initSound() {
        soundPool = SoundBank.buildPool()
        soundIds = SoundBank.load(this, soundPool)
    }

    private fun playSound(preview: Boolean = false) {
        val index = ShopKit.soundIndex(Cfg.shopSound).coerceIn(0, soundIds.size - 1)
        val id = soundIds.getOrNull(index) ?: return
        val rate = ShopKit.soundRate(Cfg.shopSound) *
            (0.97f + Random.nextFloat() * 0.07f + min(combo, 12) * 0.003f)
        val volume = if (preview) 1f else 0.9f
        soundPool.play(id, volume, volume, 1, 0, rate)
    }

    /**
     * 敲击的弱振动。
     *
     * 之前写 12ms，很多 ROM 的振动器最短响应就是 20~30ms，12ms 直接被吞掉 ——
     * 所以「加了振动但没感觉」。这里给 25ms + 幅度 80（有幅度控制时），
     * 是「嗒」一下而不是「嗡」，属于弱反馈。
     */
    private fun haptic() {
        if (!Cfg.haptic) return
        runCatching {
            val vibrator = getSystemService(Vibrator::class.java) ?: return
            if (!vibrator.hasVibrator()) return
            // 双段波形：先一记 45ms 满幅的「笃」，歇 15ms，再补 40ms 稍弱的余震。
            // 单段 55ms 在 X 轴线性马达上还是偏「薄」，两段叠起来才有木头的实体感。
            val timing = longArrayOf(0L, 45L, 15L, 40L)
            val amps = if (vibrator.hasAmplitudeControl()) {
                intArrayOf(0, 255, 0, 210)
            } else {
                intArrayOf(0, 255, 0, 255)
            }
            vibrator.vibrate(VibrationEffect.createWaveform(timing, amps, -1))
        }
    }

    // ---------------- 底部选项 ----------------

    private fun bindChips() {
        findViewById<TextView>(R.id.chipPk).setOnClickListener {
            if (localMode) {
                toast("PK 需要登录账号（云端匹配与计分）")
            } else {
                startActivity(android.content.Intent(this, PkActivity::class.java))
            }
        }
        findViewById<TextView>(R.id.chipJam).setOnClickListener {
            if (localMode) {
                toast("合奏需要登录账号（房间与时钟同步）")
            } else {
                startActivity(android.content.Intent(this, JamActivity::class.java))
            }
        }
        // 2.0.0：登录账号的三种外观统一从商店兑换；本地模式没有金币，保留老选择器。
        chipSound.setOnClickListener {
            if (!localMode) openShop("sound") else
                Sheet.pick(this, "木鱼音色", SOUND_NAMES, Cfg.soundIndex) { index ->
                    Cfg.soundIndex = index
                    refreshChips()
                    playSound(preview = true)
                }
        }
        chipBless.setOnClickListener {
            if (!localMode) openShop("bless") else
                Sheet.pick(this, "祝福主题", Blessings.sets.map { it.label }, Cfg.blessIndex) { index ->
                    Cfg.blessIndex = index
                    refreshChips()
                    showBlessing()
                }
        }
        chipStyle.setOnClickListener {
            if (!localMode) openShop("font") else
                Sheet.pick(this, "字体样式", Styles.all.map { it.key }, Cfg.styleIndex) { index ->
                    Cfg.styleIndex = index
                    refreshChips()
                    showBlessing()
                }
        }
        chipAuto.setOnClickListener { toggleAuto() }
        chipReset.setOnClickListener { confirmReset() }
    }

    private fun refreshChips() {
        val sound = if (localMode) SOUND_NAMES[Cfg.soundIndex.coerceIn(0, SOUND_NAMES.size - 1)]
        else ShopKit.name(Cfg.shopSound)
        val bless = if (localMode) Blessings.sets[Cfg.blessIndex.coerceIn(0, Blessings.sets.size - 1)].label
        else ShopKit.name(Cfg.shopBless)
        val style = if (localMode) Styles.all[Cfg.styleIndex.coerceIn(0, Styles.all.size - 1)].key
        else ShopKit.name(Cfg.shopFont)
        chipSound.text = "音·$sound"
        chipBless.text = "祝·$bless"
        chipStyle.text = "字·$style"
        chipReset.text = "归零"
        if (autoOn) {
            chipAuto.text = "自动 · 开"
            chipAuto.setTextColor(0xFFE3B661.toInt())
        } else {
            chipAuto.text = "自动"
            chipAuto.setTextColor(0xFFF3E9D6.toInt())
        }
        tvMeta.text = "$sound · $bless · $style"
        tvWear.text = "穿戴　${ShopKit.name(Cfg.shopSkin).ifBlank { "经典檀木" }} / ${ShopKit.name(Cfg.shopScene).ifBlank { "夜色" }}"
    }

    /**
     * 自动敲击。必须由用户主动点、并在弹窗里确认才会开始 ——
     * 这是「会自己涨数字」的功能，不能让它在没人知道的情况下跑起来。
     */
    private fun toggleAuto() {
        if (autoOn) {
            stopAuto()
            toast("已关闭自动敲击")
            return
        }
        MaterialAlertDialogBuilder(this)
            .setTitle("自动敲击")
            .setMessage(
                "开启后每 1 秒自动敲一下，功德会一直累加。\n\n" +
                    "· 切到后台 / 锁屏会自动关闭\n" +
                    "· 随时再点一次「自动 · 开」即可停止\n" +
                    "· 离开 APP 不会偷偷继续敲"
            )
            .setNegativeButton("取消", null)
            .setPositiveButton("开启") { _, _ -> startAuto() }
            .show()
    }

    private fun startAuto() {
        if (autoOn) return
        autoOn = true
        refreshChips()
        ui.removeCallbacks(autoTick)
        ui.postDelayed(autoTick, AUTO_INTERVAL_MS)
        toast("自动敲击中 · 每秒一下")
    }

    private fun stopAuto(silent: Boolean = false) {
        if (!autoOn) return
        autoOn = false
        ui.removeCallbacks(autoTick)
        refreshChips()
        if (!silent) toast("已停止")
    }

    private fun confirmReset() {
        if (localMode) {
            val total = Repo.count(user)
            MaterialAlertDialogBuilder(this)
                .setTitle("归零")
                .setMessage("把本机累计的 ${"%,d".format(total)} 次功德清零？\n只影响这台手机，且不可恢复。")
                .setNegativeButton("算了") { d, _ -> d.dismiss() }
                .setPositiveButton("归零") { _, _ ->
                    runCatching {
                        Repo.clearOps(user)
                        Repo.forceZero(user, 0)
                    }.onFailure { recordDiag("reset", it) }
                    renderCount(Repo.count(user), animate = false)
                    toast("已归零")
                }
                .show()
            return
        }
        MaterialAlertDialogBuilder(this)
            .setTitle("归零")
            .setMessage("把累计功德清零？\n云端与本地会一起归零，且会上报服务器。")
            .setNegativeButton("算了") { d, _ -> d.dismiss() }
            .setPositiveButton("归零") { _, _ ->
                Sync.reset { ok, message ->
                    if (ok) {
                        renderCount(0, animate = false)
                        toast("已归零")
                    } else {
                        renderCount(Repo.count(user), animate = false)
                        toast(message ?: "归零失败")
                    }
                }
            }
            .show()
    }

    private fun toast(text: String) {
        android.widget.Toast.makeText(this, text, android.widget.Toast.LENGTH_SHORT).show()
    }

    /** 右下角齿轮的设置面板：自检 / 检查更新，风格与音色、祝福面板一致。 */
    private fun showSettingsMenu() {
        val glassLabel = if (Cfg.glassUi) "液态玻璃按钮：开" else "液态玻璃按钮：关"
        Sheet.pick(
            this,
            "设置",
            listOf("个人信息", "意见反馈", "同步自检", "检查更新", glassLabel),
            -1
        ) { index ->
            when (index) {
                0 -> startActivity(android.content.Intent(this, ProfileActivity::class.java))
                1 -> startActivity(android.content.Intent(this, FeedbackActivity::class.java))
                2 -> showDiagnostics()
                3 -> checkUpdateNow()
                4 -> {
                    Cfg.glassUi = !Cfg.glassUi
                    toast(if (Cfg.glassUi) "液态玻璃已开启" else "液态玻璃已关闭")
                    recreate()          // 重新加载布局，按钮样式立刻切换
                }
            }
        }
    }

    /** 个人信息：改用户名 / 改密码（改密码要过短信验证）。 */
    private fun showProfileMenu() {
        val s = SessionStore.load() ?: run { toast("还没登录"); return }
        val k = SessionStore.activation()?.let {
            com.muyu.woodfish.core.Identity.of(it)
        } ?: run { toast("本机没有私钥，请重新登录"); return }
        val info = listOfNotNull(
            "用户名　${s.username}",
            "编　号　${Cfg.userNo.ifBlank { "—" }}",
            "手机号　${Cfg.phoneMasked.ifBlank { "—" }}"
        )
        Sheet.pick(this, "个人信息",
            listOf("修改用户名", "修改密码"), -1, { i ->
            when (i) {
                0 -> {
                    val et = android.widget.EditText(this).apply {
                        setText(s.username)
                        setSelection(s.username.length)
                    }
                    com.google.android.material.dialog.MaterialAlertDialogBuilder(this)
                        .setTitle("修改用户名")
                        .setMessage("账号名用于登录和展示，2-32 位字母/数字/下划线/点/横线")
                        .setView(et)
                        .setNegativeButton("取消", null)
                        .setPositiveButton("保存") { _, _ ->
                            val name = et.text.toString().trim()
                            if (name.isEmpty()) return@setPositiveButton
                            Thread {
                                val r = runCatching { Api.setUsername(s, k, name) }
                                runOnUiThread {
                                    r.onSuccess {
                                        SessionStore.save(com.muyu.woodfish.core.Session(name, s.token, s.expiresAt))
                                        Cfg.lastUser = name
                                        toast("用户名已改成 $name")
                                        recreate()
                                    }.onFailure { e ->
                                        toast(if (e is com.muyu.woodfish.net.ApiException) e.message else "改名失败")
                                    }
                                }
                            }.start()
                        }
                        .show()
                }
                1 -> changePasswordFlow(s, k)
            }
        }, info)
    }

    private fun changePasswordFlow(s: com.muyu.woodfish.core.Session,
                                   k: com.muyu.woodfish.core.IdentityKey) {
        val box = android.widget.LinearLayout(this).apply {
            orientation = android.widget.LinearLayout.VERTICAL
            val pad = (20 * resources.displayMetrics.density).toInt()
            setPadding(pad, pad / 2, pad, 0)
        }
        val code = android.widget.EditText(this).apply {
            hint = "短信验证码"
            inputType = android.text.InputType.TYPE_CLASS_NUMBER
        }
        val pwd = android.widget.EditText(this).apply {
            hint = "新密码（字母+数字，8-32 位）"
            inputType = android.text.InputType.TYPE_CLASS_TEXT or
                android.text.InputType.TYPE_TEXT_VARIATION_PASSWORD
        }
        val sendKey = "pwd_change"
        var cd: com.muyu.woodfish.core.SmsCountdown.Handle? = null
        val send = android.widget.TextView(this).apply {
            text = "获取验证码（发到绑定手机号）"
            setTextColor(android.graphics.Color.parseColor("#C9A96A"))
            setPadding(0, (10 * resources.displayMetrics.density).toInt(), 0, 0)
            setOnClickListener {
                if (com.muyu.woodfish.core.SmsCountdown.remaining(this@MainActivity, sendKey) > 0) return@setOnClickListener
                text = "发送中…"
                Thread {
                    val r = runCatching { Api.pwdSend(s, k) }
                    runOnUiThread {
                        r.onSuccess {
                            com.muyu.woodfish.core.SmsCountdown.mark(this@MainActivity, sendKey)
                            cd?.refresh()
                        }.onFailure { e ->
                            cd?.refresh()
                            toast(if (e is com.muyu.woodfish.net.ApiException) e.message else "发送失败")
                        }
                    }
                }.start()
            }
        }
        box.addView(code); box.addView(pwd); box.addView(send)
        cd = com.muyu.woodfish.core.SmsCountdown.bind(send, { sendKey }, "获取验证码（发到绑定手机号）")
        com.google.android.material.dialog.MaterialAlertDialogBuilder(this)
            .setOnDismissListener { cd?.cancel() }
            .setTitle("修改密码")
            .setView(box)
            .setNegativeButton("取消", null)
            .setPositiveButton("保存") { _, _ ->
                val c = code.text.toString().trim()
                val p = pwd.text.toString()
                if (c.length != 6) { toast("验证码是 6 位"); return@setPositiveButton }
                Thread {
                    val r = runCatching { Api.pwdChange(s, k, c, p) }
                    runOnUiThread {
                        r.onSuccess { toast("密码已修改，下次用新密码登录") }
                            .onFailure { e ->
                                toast(if (e is com.muyu.woodfish.net.ApiException) e.message else "修改失败")
                            }
                    }
                }.start()
            }
            .show()
    }

    private fun checkUpdateNow() {
        toast("正在检查更新…")
        Updater.check(manual = true) { release ->
            if (isFinishing || isDestroyed) return@check
            if (release != null) showUpdateDialog(release)
            else toast("已是最新版本 ${com.muyu.woodfish.BuildConfig.VERSION_NAME}")
        }
    }

    /** 把敲击链路里任何一段的异常记下来，长按数字能看到 —— 免得只剩「没反应」三个字。 */
    private fun recordDiag(where: String, t: Throwable? = null) {
        runCatching {
            val sp = getSharedPreferences("muyu_diag", MODE_PRIVATE)
            val line = "%d %s: %s".format(
                System.currentTimeMillis() / 1000,
                where,
                t?.let { (it.message ?: it.javaClass.simpleName) }?.take(120) ?: "-"
            )
            val lines = ((sp.getString("log", "") ?: "").lines().filter { it.isNotBlank() } + line)
                .takeLast(6)
            sp.edit().putString("log", lines.joinToString("\n")).apply()
        }
    }

    private fun recentDiag(): String =
        runCatching {
            getSharedPreferences("muyu_diag", MODE_PRIVATE)
                .getString("log", "")?.lines()?.takeLast(3)?.joinToString("\n").orEmpty()
        }.getOrDefault("")

    private fun showDiagnostics() {
        val local = Repo.count(user)
        val pending = Repo.pendingCount(user)
        val pin = com.muyu.woodfish.BuildConfig.CERT_PIN_SHA256.take(16)
        val text = buildString {
            appendLine("模式：${if (localMode) "仅本地（不联网）" else "云端同步"}")
            appendLine("账号：${if (localMode) "未登录" else user}")
            appendLine("本地累计：$local")
            if (!localMode) {
                appendLine("待上传：$pending 条")
                appendLine("同步状态：${tvSync.text}")
                appendLine("服务器：${Cfg.serverUrl}")
                appendLine("证书锁定：$pin…")
                appendLine("在线：${if (Sync.onlineCount >= 0) "${Sync.onlineCount} 人" else "未上报"}")
            }
            appendLine("帧率：${woodfish.fpsEstimate} fps · 画质 ${woodfish.qualityName}")
            // 2.2.0：把「主线程每帧画多久」摊开给人看——它比帧率更能说明卡在哪。
            // 正常情况下这个值应该在 2~4ms 之间，纹理缓存生效后木鱼本体只占 0.x ms。
            appendLine("绘制耗时：${String.format("%.1f", woodfish.drawCostMs)} ms/帧"
                + " · " + if (woodfish.hardwareAccelerated) "GPU 硬件加速" else "软件绘制")
            appendLine("自动敲击：${if (autoOn) "开（每秒 1 下）" else "关"}")
            appendLine("版本：${com.muyu.woodfish.BuildConfig.VERSION_NAME}")
            val diag = recentDiag()
            if (diag.isNotBlank()) {
                appendLine("最近异常：")
                append(diag)
            }
        }
        val builder = MaterialAlertDialogBuilder(this)
            .setTitle(if (localMode) "本机自检" else "同步自检")
            .setMessage(text)
        if (localMode) {
            builder.setPositiveButton("登录云同步") { _, _ ->
                // 本地数据留在本机不动，登录后切到云端账号
                startActivity(Intent(this, LoginActivity::class.java))
                finish()
            }
        } else {
            builder.setPositiveButton("立即上传") { _, _ ->
                Sync.flushNow()
                toast("已触发上传，看右上角状态")
            }
        }
        builder.setNeutralButton(if (localMode) "用户协议" else "切换账号") { _, _ ->
            if (localMode) Agreement.show(this) else confirmSwitchAccount()
        }
            .setNegativeButton("关闭", null)
            .show()
    }

    private fun onSyncStatus(status: Sync.Status) {
        if (isFinishing) return
        tvSync.tag = null
        when (status.state) {
            Sync.State.IDLE -> {
                tvSync.text = if (status.pending > 0) "待传 ${status.pending}" else "已同步"
                tvSync.setTextColor(0xFF7A6A55.toInt())
                // 计数只认本地库：Repo 已经把服务端结果合并进去了。
                // 同步状态是异步投递的，拿 status.count 覆盖会把刚 +1 的数字按回去。
                if (user.isNotEmpty()) renderCount(Repo.count(user), animate = false)
            }
            Sync.State.SYNCING -> {
                tvSync.text = "同步中…"
                tvSync.setTextColor(0xFF8C6B35.toInt())
            }
            Sync.State.OFFLINE -> {
                tvSync.text = if (status.pending > 0) "本地 · ${status.pending} 待传" else "离线"
                tvSync.setTextColor(0xFFB07A4A.toInt())
            }
            Sync.State.ERROR -> {
                tvSync.text = status.message ?: "同步异常"
                tvSync.setTextColor(0xFFE8756A.toInt())
            }
            Sync.State.NEED_LOGIN -> {
                tvSync.text = "登录已失效 · 点此重登"
                tvSync.setTextColor(0xFFE8756A.toInt())
                tvSync.tag = "need_login"
                if (!needLoginShown) {
                    needLoginShown = true
                    // 账号同一时间只允许一台设备在线：在别处（另一台手机 / 模拟器）登录过，
                    // 这台就会被顶下线，这是设计如此。另一种是重装（换签名）后本地密钥变了。
                    toast("登录已失效：账号在另一台设备登录过，或重装后需要重新登录")
                }
            }
        }
    }

    /**
     * 换账号。只清会话和本机保存的激活码，**不动功德计数**（本地和云端都留着），
     * 下次用另一个账号的验证码 + 激活码登录即可。
     */
    private fun confirmSwitchAccount() {
        MaterialAlertDialogBuilder(this)
            .setTitle("切换账号")
            .setMessage(
                "会退出当前账号「$user」，并清掉本机保存的激活码。\n\n" +
                    "· 功德计数不会删除（本地和云端都保留）\n" +
                    "· 下次登录需要对应账号的验证码 + 激活码\n" +
                    "· 激活码由管理员在 NAS 上创建账号时生成"
            )
            .setNegativeButton("取消", null)
            .setPositiveButton("退出") { _, _ ->
                if (autoOn) stopAuto(silent = true)
                Sync.logout()                                  // 顺手吊销服务端会话
                SessionStore.clear(keepActivation = false)     // 激活码也要清，否则会把旧钥匙带去新账号
                Cfg.localMode = false
                goLogin()
            }
            .show()
    }

    // ---------------- 自动升级 ----------------

    private var updateDialog: Dialog? = null

    private fun autoCheckUpdate() {
        if (isFinishing || isDestroyed) return
        if (!Updater.shouldAutoCheck()) return
        Updater.check(manual = false) { release ->
            if (release != null && !isFinishing && !isDestroyed) showUpdateDialog(release)
        }
    }

    /** 只问管理员有没有推送。有新推送就弹窗，没有就静默。 */
    private fun pollPush() {
        if (localMode || isFinishing || isDestroyed) return
        Updater.pollPush { release ->
            if (release != null && !isFinishing && !isDestroyed) {
                showUpdateDialog(release)
                if (release.force) {
                    // 强制更新没升级完就一直盯着：30 秒后再查，弹窗关闭后也会再次打断
                    ui.removeCallbacks(pushTick)
                    ui.postDelayed(pushTick, 30_000L)
                }
            }
        }
    }

    /** 打开功德商店；本地模式没有账号，只给一句提示。 */
    private fun openShop(cat: String) {
        if (localMode) {
            toast("商店需要登录账号（金币按云端功德累计）")
            return
        }
        val intent = Intent(this, ShopActivity::class.java).putExtra("cat", cat)
        startActivity(intent)
    }

    /** 拉商店目录：金币数、已拥有、当前装备一并落到 Cfg，木鱼皮肤立刻换。 */
    private fun loadShop() {
        if (localMode) return
        val s = SessionStore.load() ?: return
        val k = SessionStore.activation()?.let { com.muyu.woodfish.core.Identity.of(it) } ?: return
        Thread {
            val result = runCatching { ShopKit.parse(Api.shopCatalog(s, k)) }
            ui.post {
                if (isFinishing || isDestroyed) return@post
                result.onSuccess { st ->
                    val changed = ShopKit.apply(st)
                    // 服务端余额是权威值：锚点成对换成 (taps, coins)。
                    // 本地已敲但还没上传的那些功德，靠「当前功德数 - 服务端 taps」自然补回来，
                    // 不会再出现「本地加一次、同步又加一次」或者「同步回来把刚赚的抹掉」。
                    rebaseCoins(st.taps.toLong(), st.coins)
                    renderCoinBadge(animate = false)
                    woodfish.setSkin(ShopKit.palette(Cfg.shopSkin), ShopKit.motif(Cfg.shopSkin))
                    refreshChips()   // 天幕/皮肤名也要跟着服务端装备刷新
                    if (changed) showBlessing()
                }
            }
        }.start()
    }

    private fun refreshProfile() {
        if (localMode) return
        val s = SessionStore.load() ?: return
        val key = SessionStore.activation()?.let { com.muyu.woodfish.core.Identity.of(it) } ?: return
        Thread {
            val result = runCatching { Api.profile(s, key) }
            ui.post {
                if (isFinishing || isDestroyed) return@post
                val d = result.getOrNull() ?: return@post
                val internal = d.optBoolean("internal", false)
                Cfg.lastUserInternal = internal
                Cfg.userNo = d.optString("userNo", Cfg.userNo)
                Cfg.phoneMasked = d.optString("phoneMasked", Cfg.phoneMasked)
                Cfg.lastLoginIp = d.optString("clientIp", Cfg.lastLoginIp)
                Cfg.lastLoginHome = d.optBoolean("homeNet", Cfg.lastLoginHome)
                findViewById<TextView>(R.id.tvDevWatermark).visibility =
                    if (internal) View.VISIBLE else View.GONE
                if (internal) showWelcomeDialog()
            }
        }.start()
    }

    /**
     * 内部研发人员欢迎框：设备、版本、登录网络。
     * 家里（专网）只说「内部研发专网登录」；外网则把服务端看到的公网 IP 一并亮出来。
     * 每次打开应用（MainActivity 冷启动）都会弹一次，不只在登录那一刻。
     */
    private fun showWelcomeDialog() {
        Cfg.pendingWelcome = false
        if (localMode || !Cfg.lastUserInternal) return
        val user = Cfg.lastUser

        val dialog = Dialog(this)
        dialog.requestWindowFeature(Window.FEATURE_NO_TITLE)
        val v = layoutInflater.inflate(R.layout.dialog_welcome, null)
        dialog.setContentView(v)
        dialog.window?.setBackgroundDrawable(ColorDrawable(Color.TRANSPARENT))

        val device = listOf(Build.MANUFACTURER, Build.MODEL)
            .filter { it.isNotBlank() }
            .joinToString(" ")
            .replaceFirstChar { it.uppercase() }
            .ifBlank { "未知设备" }
        val ver = com.muyu.woodfish.BuildConfig.VERSION_NAME +
            "（" + com.muyu.woodfish.BuildConfig.VERSION_CODE + "）"
        v.findViewById<TextView>(R.id.tvWelcomeBody).text =
            "登录账号　$user\n登录设备　$device\n登录版本　$ver"

        val ip = Cfg.lastLoginIp
        v.findViewById<TextView>(R.id.tvWelcomeNet).text =
            if (Cfg.lastLoginHome || ip.isBlank()) {
                "登录网络　内部研发专网登录"
            } else {
                "登录网络　外网研发网络登录\nIP 地址　$ip"
            }

        v.findViewById<TextView>(R.id.btnWelcomeOk).setOnClickListener { dialog.dismiss() }
        dialog.show()
        val width = min((resources.displayMetrics.widthPixels * 0.92f).toInt(),
            (400 * resources.displayMetrics.density).toInt())
        dialog.window?.setLayout(width, ViewGroup.LayoutParams.WRAP_CONTENT)
    }

    /**
     * 更新弹窗：深檀木卡片 + 金色主按钮，和主界面同一套视觉语言。
     * 下载进度直接长在卡片里，不再额外弹一个系统对话框。
     */
    private fun showUpdateDialog(release: Updater.Release) {
        if (isFinishing || isDestroyed) return
        if (updateDialog?.isShowing == true) return

        val size = if (release.size > 0) {
            String.format(Locale.CHINA, "%.1f MB", release.size / 1048576.0)
        } else {
            "未知大小"
        }

        val dialog = Dialog(this)
        dialog.requestWindowFeature(Window.FEATURE_NO_TITLE)
        val v = layoutInflater.inflate(R.layout.dialog_update, null)
        dialog.setContentView(v)
        dialog.setCancelable(false)
        dialog.setCanceledOnTouchOutside(false)
        dialog.window?.setBackgroundDrawable(ColorDrawable(Color.TRANSPARENT))
        // 宽度在 show 之后再设：部分 ROM 在 show 之前设会被窗口默认值覆盖
        val width = min((resources.displayMetrics.widthPixels * 0.92f).toInt(),
            (400 * resources.displayMetrics.density).toInt())

        val tvTitle = v.findViewById<TextView>(R.id.tvUpTitle)
        val tvBadge = v.findViewById<TextView>(R.id.tvUpBadge)
        val tvSub = v.findViewById<TextView>(R.id.tvUpSub)
        val tvFrom = v.findViewById<TextView>(R.id.tvUpFrom)
        val tvTo = v.findViewById<TextView>(R.id.tvUpTo)
        val tvSize = v.findViewById<TextView>(R.id.tvUpSize)
        val tvPush = v.findViewById<TextView>(R.id.tvUpPushMsg)
        val tvNotes = v.findViewById<TextView>(R.id.tvUpNotes)
        val tvHint = v.findViewById<TextView>(R.id.tvUpHint)
        val llProgress = v.findViewById<View>(R.id.llUpProgress)
        val pb = v.findViewById<android.widget.ProgressBar>(R.id.pbUp)
        val tvPct = v.findViewById<TextView>(R.id.tvUpPct)
        val btnNow = v.findViewById<TextView>(R.id.btnUpNow)
        val btnLater = v.findViewById<TextView>(R.id.btnUpLater)

        tvTitle.text = when {
            release.force -> "强制更新"
            release.isPush -> "收到新版本"
            else -> "发现新版本"
        }
        tvBadge.visibility = if (release.force) View.VISIBLE else View.GONE
        tvSub.text = if (release.force) "需要更新后才能继续使用" else "电子木鱼 · 自动升级"
        tvFrom.text = "当前 " + com.muyu.woodfish.BuildConfig.VERSION_NAME
        tvTo.text = release.name
        tvSize.text = size
        val pushMsg = release.pushMessage.trim()
        tvPush.text = pushMsg
        tvPush.visibility = if (pushMsg.isBlank()) View.GONE else View.VISIBLE
        tvNotes.text = release.notes.ifBlank { "包含若干修复与优化。" }
        tvHint.text = "安装包 " + size + " · 下载后校验 SHA-256，再交给系统安装器（需点一次「安装」）"
        btnLater.text = if (release.force) "退出应用" else "以后再说"

        var downloading = false
        btnNow.setOnClickListener {
            if (downloading) return@setOnClickListener
            downloading = true
            llProgress.visibility = View.VISIBLE
            btnNow.isEnabled = false
            btnNow.alpha = 0.55f
            btnLater.isEnabled = false
            btnLater.alpha = 0.4f
            Updater.markHandled(release)
            Updater.downloadAndInstall(
                this, release,
                onProgress = { percent ->
                    runOnUiThread {
                        pb.progress = percent
                        tvPct.text = percent.toString() + "%"
                    }
                },
                onError = { message ->
                    runOnUiThread {
                        downloading = false
                        llProgress.visibility = View.GONE
                        btnNow.isEnabled = true
                        btnNow.alpha = 1f
                        btnLater.isEnabled = true
                        btnLater.alpha = 1f
                        toast(message)
                    }
                }
            )
        }
        btnLater.setOnClickListener {
            if (downloading) return@setOnClickListener
            dialog.dismiss()
            if (release.force) {
                finishAffinity()
            } else {
                Updater.markHandled(release, seenPush = true)
                Cfg.dismissedCode = release.code
            }
        }
        dialog.setOnDismissListener { updateDialog = null }
        dialog.show()
        dialog.window?.setLayout(width, ViewGroup.LayoutParams.WRAP_CONTENT)
        // 卡片不许高过屏幕的 86%：更新说明一长，ScrollView 的「maxHeight」根本不起作用
        // （View 没实现这个属性），整张卡片会一路撑出屏幕，底部按钮直接看不见 ——
        // 用户看到的「更新按钮显示不出来」就是这个。这里按实测高度把多余的空间
        // 从说明区域扣掉，按钮永远留在屏幕内。
        v.post {
            runCatching {
                val metrics = resources.displayMetrics
                val sv = v.findViewById<android.widget.ScrollView>(R.id.svUpNotes)
                val title = v.findViewById<View>(R.id.tvUpNotes)
                if (v.height <= 0) return@runCatching     // 还没量完，下一帧再算
                val maxCard = (metrics.heightPixels * 0.86f).toInt()
                val other = v.height - sv.height           // 除说明之外的所有部分
                var limit = maxCard - other
                if (limit < (72 * metrics.density).toInt()) {
                    limit = (72 * metrics.density).toInt()  // 至少留三行，别缩成一条缝
                }
                if (title.height > limit) {
                    sv.layoutParams = sv.layoutParams.also { it.height = limit }
                    v.requestLayout()
                }
            }
        }
        updateDialog = dialog
        // 弹过就记下来：同一个推送不再重复弹，例行检查也不会为它再弹一次。
        // 强制更新不记 —— 记了下次轮询就不再打扰，违背「打断直到升级」的本意。
        if (!release.force) Updater.markHandled(release)
    }

    private fun goLogin() {
        startActivity(Intent(this, LoginActivity::class.java))
        finish()
    }

    private fun dp(value: Float): Float = value * resources.displayMetrics.density

    companion object {
        private val SOUND_NAMES = listOf("老檀木", "枣木", "桐木", "楠木")
        // 和服务端 session_grace_seconds 保持一致：过期 30 天内还能靠私钥续上
        private const val LOGIN_GRACE_SECONDS = 30L * 86400
        // 自动敲击间隔
        private const val AUTO_INTERVAL_MS = 1000L
        // 心跳间隔（服务端按 5 分钟内活跃算在线，60 秒报一次足够稳）
        private const val HEARTBEAT_MS = 60_000L
    }
}
