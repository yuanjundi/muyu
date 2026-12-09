package com.muyu.woodfish.ui

import android.Manifest
import android.annotation.SuppressLint
import android.content.pm.PackageManager
import android.graphics.RectF
import android.location.LocationManager
import android.net.wifi.WifiManager
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.VibrationEffect
import android.os.Vibrator
import android.view.View
import android.widget.FrameLayout
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import androidx.core.app.ActivityCompat
import androidx.core.content.ContextCompat
import com.google.android.material.dialog.MaterialAlertDialogBuilder
import com.muyu.woodfish.R
import com.muyu.woodfish.core.Cfg
import com.muyu.woodfish.core.Identity
import com.muyu.woodfish.core.IdentityKey
import com.muyu.woodfish.core.Session
import com.muyu.woodfish.core.SessionStore
import com.muyu.woodfish.core.ShopKit
import com.muyu.woodfish.net.Api
import com.muyu.woodfish.net.ApiException
import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.abs
import kotlin.math.min

/**
 * PK 对战界面。
 *
 * 流程：大厅 →（匹配附近的人｜创建邀请码房间｜输入邀请码）
 *   → 匹配中（正计时，自动发现并加入附近等待中的房间）
 *   → 准备界面（双方各点「准备」，邀请码房间同样要准备）
 *   → 开场动画（约 5 秒入场 + 3 秒倒计时）→ 对战 60 秒 → 结算。
 *
 * 匹配规则（长辈优先，防双开）：匹配时自己也会建一个等待中的房间；
 * 只自动加入「创建时间早于自己房间」的房间 —— 双方互相发现时不会互加入打两局。
 *
 * 数据流（服务器中继，全程 HTTPS + 签名）：
 *  - 我方点击：本地立即渲染（+1、加油语、震动），同时异步上报 /pk/hit；
 *    间隔 <60ms 的点击不上报（服务端也会拦，双保险）。
 *  - 对方进度：每 1 秒轮询 /pk/state，红蓝条平滑移动。
 *  - 蓝牙/Wi-Fi/GPS 只用于「附近的人」匹配排序（SSID 交集、粗化坐标），
 *    不用于传输对战数据 —— 对战数据一律走服务器中继，配对简单且可靠。
 */
class PkActivity : AppCompatActivity() {

    private lateinit var woodfish: WoodfishView
    private lateinit var versusBar: VersusBarView
    private lateinit var tvMyName: TextView
    private lateinit var tvOppName: TextView
    private lateinit var tvMyHits: TextView
    private lateinit var tvOppHits: TextView
    private lateinit var tvTimer: TextView
    private lateinit var tvMySpeed: TextView
    private lateinit var tvOppSpeed: TextView
    private lateinit var tvCheer: TextView
    private lateinit var tvRoomHint: TextView
    private lateinit var stage: RoomStageView
    private lateinit var intro: RoomIntroView
    private lateinit var chipCancel: TextView
    private lateinit var overlay: FrameLayout
    private lateinit var tvOverlayTitle: TextView
    private lateinit var tvOverlayBody: TextView
    private lateinit var chipOverlayAction: TextView
    private lateinit var chipSecondary: TextView
    private lateinit var chipJoinCode: TextView

    private val ui = Handler(Looper.getMainLooper())
    private val session: Session? by lazy { SessionStore.load() }
    private val key: IdentityKey? by lazy { SessionStore.activation()?.let { Identity.of(it) } }

    private var roomId = 0L
    private var roomCode = ""
    /** 本局的开场入场动画是否已经播过（倒计时期间轮询会反复进 active 分支）。 */
    private var entryPlayed = false
    /** 开场动画已经演完，只等服务端 started_at 到点就进对战。 */
    private var introDone = false
    private var isHost = false
    private var myHits = 0
    private var oppHits = 0
    /** 服务端已确认的「我」的击数；显示值 = 它 + 本地待补传队列长度。 */
    private var serverHits = 0
    /** 本地击打队列：[clientTsMs, intervalMs]。网络差就攒着，恢复后批量补传。 */
    private val hitQueue = java.util.ArrayDeque<LongArray>()
    private var sendingHits = false
    private val hitRetry = Runnable { flushHits() }
    private var oppName = ""
    private var secondsLeft = 60
    private var countdownSec = 3
    private var lastHitAt = 0L
    private var phase = PHASE_IDLE
    private var pollRunning = false
    /** 房间事件流游标：入场动效与对手敲击都从服务端增量拉取。 */
    private var lastEventSeq = 0L
    private var eventsRunning = false
    private var finishedAnnounced = false
    private var settling = false            // 60 秒后的结算缓冲窗：锁输入、只等服务器汇总
    /** 连点器弹窗只弹一次，避免每批击打都弹 */
    private var autoclickerShown = false

    // 匹配状态
    private var myRoomId = 0L            // 匹配时自己挂出的房间
    private var ownCreatedAt = 0L        // 自己房间的服务端创建时间（长辈优先判据）
    private var matchingStart = 0L       // 本地正计时起点
    private var matchFlip = false
    @Volatile private var joinAttempt = false
    @Volatile private var recreateRunning = false
    private var iAmReady = false

    private val vibrator by lazy {
        @Suppress("DEPRECATION")
        getSystemService(VIBRATOR_SERVICE) as? Vibrator
    }

    // ---- 轮询：对战中 0.5s/次（对手击数、敲击事件都靠它，延迟压到半秒内）；等待/准备 1.5s/次 ----
    private val pollTick = object : Runnable {
        override fun run() {
            if (isFinishing || isDestroyed || roomId == 0L) return
            pollOnce()
            ui.postDelayed(this, when {
                settling -> 400L                        // 结算窗：加密轮询，最后一次对齐
                phase == PHASE_BATTLE -> 500L
                else -> 1500L
            })
        }
    }

    // ---- 匹配：交替查附近房间 / 查自己房间状态 ----
    private val matchTick = object : Runnable {
        override fun run() {
            if (isFinishing || isDestroyed || phase != PHASE_MATCHING) return
            val elapsedSec = (elapsed() - matchingStart) / 1000
            // 匹配满 4 分钟悄悄重建房间：服务端只展示 5 分钟内的等待房间，
            // 重建让自己一直「可被附近的人发现」（对用户透明，正计时不变）
            if (elapsedSec >= 240 && roomId != 0L) recreateMatchRoom()
            if (matchFlip) pollOnce() else pollNearbyOnce(randomPhase = elapsedSec >= 60)
            matchFlip = !matchFlip
            ui.postDelayed(this, 2200)
        }
    }

    // ---- 匹配正计时 ----
    private val matchingTick = object : Runnable {
        override fun run() {
            if (isFinishing || isDestroyed || phase != PHASE_MATCHING) return
            renderMatchingBody()
            ui.postDelayed(this, 1000)
        }
    }

    // ---- 对战倒计时：每秒刷新本地计时，真实判定以服务端为准 ----
    private val timerTick = object : Runnable {
        override fun run() {
            if (isFinishing || isDestroyed || phase != PHASE_BATTLE) return
            if (secondsLeft > 0) secondsLeft--
            tvTimer.text = secondsLeft.toString()
            if (secondsLeft <= 0) {
                // 60 秒到点：锁输入，进入 1.8 秒结算缓冲，等服务端把双方最后一击收齐
                settling = true
                tvTimer.text = "0"
                tvCheer.text = "结算中…"
                pollOnce()
                flushHits()          // 结算缓冲里把攒下的击补传掉
                return
            }
            ui.postDelayed(this, 1000)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_pk)
        woodfish = findViewById(R.id.pkWoodfish)
        versusBar = findViewById(R.id.versusBar)
        tvMyName = findViewById(R.id.tvMyName)
        tvOppName = findViewById(R.id.tvOppName)
        tvMyHits = findViewById(R.id.tvMyHits)
        tvOppHits = findViewById(R.id.tvOppHits)
        tvTimer = findViewById(R.id.tvTimer)
        tvMySpeed = findViewById(R.id.tvMySpeed)
        tvOppSpeed = findViewById(R.id.tvOppSpeed)
        tvCheer = findViewById(R.id.tvCheer)
        tvRoomHint = findViewById(R.id.tvRoomHint)
        stage = findViewById(R.id.pkStage)
        intro = findViewById(R.id.pkIntro)
        chipCancel = findViewById(R.id.chipPkCancel)
        // 之前这里只 findViewById，忘了挂监听 —— 按钮能看见但点了没反应
        chipCancel.setOnClickListener { confirmCancel() }
        overlay = findViewById(R.id.pkOverlay)
        tvOverlayTitle = findViewById(R.id.tvOverlayTitle)
        tvOverlayBody = findViewById(R.id.tvOverlayBody)
        chipOverlayAction = findViewById(R.id.chipOverlayAction)
        chipSecondary = findViewById(R.id.chipSecondary)
        chipJoinCode = findViewById(R.id.chipJoinCode)

        if (session == null || key == null) {
            toast("请先登录再 PK")
            finish()
            return
        }
        tvMyName.text = session!!.username
        woodfish.onStrike = { onPkStrike() }
        // 房间里的木鱼跟主界面用同一套装扮：皮肤（配色 + 纹样）在进页面时就套上
        woodfish.setSkin(ShopKit.palette(Cfg.shopSkin), ShopKit.motif(Cfg.shopSkin))
        chipOverlayAction.setOnClickListener { onOverlayAction() }
        chipSecondary.setOnClickListener { onSecondaryAction() }
        // PK 时禁用自动点击器相关的长按行为，避免被当成连点器
        woodfish.setOnLongClickListener { true }

        showLobby()
        requestPkPermissions()
    }

    override fun onResume() {
        super.onResume()
        // 从商店换完皮肤回到房间：立刻重贴一次，别让房间里还是旧配色
        if (::woodfish.isInitialized) {
            woodfish.setSkin(ShopKit.palette(Cfg.shopSkin), ShopKit.motif(Cfg.shopSkin))
        }
    }

    override fun onDestroy() {
        super.onDestroy()
        ui.removeCallbacksAndMessages(null)
        // 等待/匹配/准备阶段退出 = 解散自己挂出的房间，别占着位置让别人白等
        if (phase in PHASE_PRE_BATTLE && isHost && roomId != 0L) {
            val s = session; val k = key
            if (s != null && k != null) {
                Thread { runCatching { Api.pkCancel(s, k, roomId) } }.start()
            }
        }
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        // 修复：结算页/大厅直接退出，其余阶段先确认（之前对战中按返回会直接消失，
        // 房间还挂着；结算后轮询没停导致界面卡住）
        when (phase) {
            PHASE_IDLE, PHASE_DONE -> finish()
            else -> confirmCancel()
        }
    }

    // ---------------- 大厅：匹配 / 建房 / 邀请码 ----------------

    /**
     * 席位「空着」的状态。
     *
     * 大厅 / 匹配 / 等待 / 准备 / 开场动画这几段，木鱼席上不能有木鱼：
     * 只留底盘和名字，木鱼要等入场动效演完才落座。
     * 同时把下面那只大木鱼一起藏掉 —— 它隔着半透明遮罩会透出来，
     * 正好压在入场特效上，用户看到的就是「动画被挡住了」。
     */
    private fun setSeatsEmpty(empty: Boolean) {
        if (::stage.isInitialized) stage.fishHidden = empty
        if (!::woodfish.isInitialized) return
        woodfish.animate().cancel()
        woodfish.alpha = if (empty) 0f else 1f
    }

    private fun showLobby() {
        phase = PHASE_IDLE
        roomId = 0L; roomCode = ""; isHost = false
        lastEventSeq = 0L
        entryPlayed = false
        introDone = false
        intro.cancel()
        intro.visibility = View.GONE
        stage.alpha = 1f
        stage.clear()
        setSeatsEmpty(true)
        myRoomId = 0L; ownCreatedAt = 0L; iAmReady = false
        overlay.visibility = View.VISIBLE
        overlay.setBackgroundColor(0xCC0D0B09.toInt())
        chipOverlayAction.isEnabled = true
        chipOverlayAction.visibility = View.VISIBLE
        chipOverlayAction.text = "匹配附近的人"
        chipSecondary.visibility = View.VISIBLE
        chipSecondary.text = "创建房间 · 邀请码"
        chipJoinCode.visibility = View.VISIBLE
        tvOverlayTitle.text = "木鱼手速对决"
        tvOverlayBody.text = "一分钟，谁敲得快谁功德多。\n\n" +
            "· 匹配附近的人（Wi-Fi / GPS / 蓝牙自动配对）\n" +
            "· 60 秒没找到附近的人，自动随机匹配\n" +
            "· 双方都点「准备」后 3 秒开战 · 严禁连点器"
        tvCheer.text = ""
        tvRoomHint.text = ""
        updateScore()
    }

    private fun showJoinDialog() {
        val input = android.widget.EditText(this).apply {
            hint = "邀请码（如 AXYZKQ）"
            setSingleLine()
            val pad = (16 * resources.displayMetrics.density).toInt()
            setPadding(pad, pad / 2, pad, pad / 2)
        }
        MaterialAlertDialogBuilder(this)
            .setTitle("输入邀请码")
            .setView(input)
            .setNegativeButton("取消", null)
            .setPositiveButton("加入") { d, _ ->
                d.dismiss()
                val code = input.text.toString().trim()
                if (code.isNotEmpty()) joinByCode(code)
            }
            .show()
    }

    private fun createRoom() {
        val s = session ?: return; val k = key ?: return
        busy { done ->
            Thread {
                runCatching { Api.pkCreate(s, k, collectSignal()) }.onSuccess { d ->
                    ui.post {
                        roomId = d.optLong("roomId")
                        roomCode = d.optString("code")
                        myRoomId = roomId
                        ownCreatedAt = d.optLong("createdAt")
                        isHost = true
                        done()
                        showWaiting(d.optInt("durationSec", 60))
                    }
                }.onFailure { e ->
                    ui.post { toast(errMsg(e)); done() }
                }
            }.start()
        }
    }

    private fun joinByCode(code: String) {
        val s = session ?: return; val k = key ?: return
        val sig = collectSignal()
        busy { done ->
            Thread {
                runCatching { Api.pkJoin(s, k, code.trim().uppercase(), sig) }
                    .onSuccess { d ->
                        ui.post {
                            done()
                            showReady(d.optJSONObject("state"))
                        }
                    }
                    .onFailure { e -> ui.post { toast(errMsg(e)); done() } }
            }.start()
        }
    }

    // ---------------- 匹配附近的人 ----------------

    private fun startMatching() {
        val s = session ?: return; val k = key ?: return
        busy { done ->
            Thread {
                runCatching { Api.pkCreate(s, k, collectSignal()) }.onSuccess { d ->
                    ui.post {
                        myRoomId = d.optLong("roomId")
                        ownCreatedAt = d.optLong("createdAt")
                        roomId = myRoomId          // 自己的房间也占用 roomId，轮询状态用
                        roomCode = d.optString("code")
                        isHost = true
                        matchingStart = elapsed()
                        matchFlip = false
                        done()
                        showMatching()
                        ui.postDelayed(matchTick, 1200)
                    }
                }.onFailure { e ->
                    ui.post { toast(errMsg(e)); done() }
                }
            }.start()
        }
    }

    private fun showMatching() {
        phase = PHASE_MATCHING
        overlay.visibility = View.VISIBLE
        setSeatsEmpty(true)
        chipJoinCode.visibility = View.GONE
        chipSecondary.visibility = View.GONE
        chipOverlayAction.isEnabled = true
        chipOverlayAction.text = "取消匹配"
        tvOverlayTitle.text = "正在匹配附近的人"
        tvRoomHint.text = "我的房间 $roomCode 也会展示给附近的人"
        tvCheer.text = ""
        renderMatchingBody()
        ui.removeCallbacks(matchingTick)
        ui.postDelayed(matchingTick, 1000)
    }

    private fun renderMatchingBody() {
        val sec = ((elapsed() - matchingStart) / 1000).toInt()
        if (sec >= 60) {
            // 用户要求：匹配超过一分钟就随机匹配，不再只找附近的人
            tvOverlayTitle.text = "随机匹配中"
            tvRoomHint.text = "附近没有对手 · 正在全服等待中的玩家里匹配"
            tvOverlayBody.text = "已匹配 %02d:%02d\n\n附近没有人在匹配，已切换为随机匹配 ——\n任何正在等待的玩家都可能与你配对。"
                .format(sec / 60, sec % 60)
            return
        }
        val hint = when {
            sec < 10 -> "正在搜索附近的 Wi-Fi / GPS / 蓝牙信号…"
            sec < 25 -> "附近有人匹配时会自动加入…"
            else -> "还没找到附近的对手，60 秒后将随机匹配"
        }
        tvOverlayBody.text = "已匹配 %02d:%02d\n\n%s".format(sec / 60, sec % 60, hint)
    }

    private fun cancelMatching() {
        val mine = myRoomId
        val s = session; val k = key
        if (mine != 0L && s != null && k != null) {
            Thread { runCatching { Api.pkCancel(s, k, mine) } }.start()
        }
        ui.removeCallbacks(matchTick)
        ui.removeCallbacks(matchingTick)
        showLobby()
    }

    /** 匹配满 4 分钟重建房间（先解散旧房再建新房间），保证一直可被附近列表发现。 */
    private fun recreateMatchRoom() {
        if (recreateRunning) return
        recreateRunning = true
        val s = session ?: run { recreateRunning = false; return }
        val k = key ?: run { recreateRunning = false; return }
        val old = myRoomId
        Thread {
            runCatching { Api.pkCancel(s, k, old) }
            runCatching { Api.pkCreate(s, k, collectSignal()) }
                .onSuccess { d ->
                    ui.post {
                        recreateRunning = false
                        if (phase != PHASE_MATCHING) return@post
                        myRoomId = d.optLong("roomId")
                        ownCreatedAt = d.optLong("createdAt")
                        roomId = myRoomId
                        roomCode = d.optString("code")
                        matchFlip = false
                    }
                }.onFailure { ui.post { recreateRunning = false } }
        }.start()
    }

    /** 查附近等待中的房间；randomPhase=true 时全服随机匹配。发现「长辈房间」就自动加入。 */
    private fun pollNearbyOnce(randomPhase: Boolean) {
        if (joinAttempt) return
        val s = session ?: return; val k = key ?: return
        Thread {
            val result = runCatching {
                val loc = lastKnownLocation()
                Api.pkNearby(s, k, loc?.first, loc?.second, nearbySsids(),
                    bluetoothName(), if (randomPhase) "any" else "nearby")
            }
            ui.post {
                if (phase != PHASE_MATCHING) return@post
                result.onSuccess { d ->
                    val rooms = d.optJSONArray("rooms") ?: JSONArray()
                    for (i in 0 until rooms.length()) {
                        val r = rooms.optJSONObject(i) ?: continue
                        // 长辈优先：只加入创建时间早于自己房间的，避免互加入双开
                        if (ownCreatedAt > 0 && r.optLong("createdAt") >= ownCreatedAt) continue
                        val code = r.optString("code")
                        if (code.isNotEmpty()) { tryJoinNearby(code); break }
                    }
                }.onFailure { /* 网络抖动：下一轮再试 */ }
            }
        }.start()
    }

    private fun tryJoinNearby(code: String) {
        if (joinAttempt || phase != PHASE_MATCHING) return
        joinAttempt = true
        val s = session ?: return; val k = key ?: return
        val mine = myRoomId
        val sig = collectSignal()
        Thread {
            val result = runCatching { Api.pkJoin(s, k, code, sig) }
            ui.post {
                joinAttempt = false
                if (phase != PHASE_MATCHING) return@post
                result.onSuccess { d ->
                    ui.removeCallbacks(matchTick)
                    ui.removeCallbacks(matchingTick)
                    // 丢掉自己挂出的房间，进入对方的房间
                    if (mine != 0L) {
                        Thread { runCatching { Api.pkCancel(s, k, mine) } }.start()
                    }
                    showReady(d.optJSONObject("state"))
                }.onFailure { /* 对方房间刚被占用/解散：下一轮继续找 */ }
            }
        }.start()
    }

    // ---------------- 等待（邀请码房间） ----------------

    private fun showWaiting(durationSec: Int) {
        phase = PHASE_WAITING
        overlay.visibility = View.VISIBLE
        setSeatsEmpty(true)
        chipJoinCode.visibility = View.GONE
        chipSecondary.visibility = View.GONE
        chipOverlayAction.isEnabled = true
        chipOverlayAction.text = "解散房间"
        tvOverlayTitle.text = "等待对手加入"
        tvOverlayBody.text = "把邀请码告诉朋友：\n\n$roomCode\n\n" +
            "附近的人匹配列表里也能看到这个房间。\n被加入后双方点「准备」即可开战。"
        tvRoomHint.text = "房间 $roomCode"
        secondsLeft = durationSec
        tvTimer.text = "—"
        startPolling(2000)
    }

    // ---------------- 准备界面（双方都点准备才开打） ----------------

    private fun showReady(st: JSONObject?) {
        if (st == null) { toast("房间状态异常"); return }
        roomId = st.optLong("id")
        roomCode = st.optString("code")
        isHost = st.optBoolean("isHost")
        phase = PHASE_READY
        iAmReady = false
        finishedAnnounced = false
        ui.removeCallbacks(matchTick)
        ui.removeCallbacks(matchingTick)
        overlay.visibility = View.VISIBLE
        setSeatsEmpty(true)
        chipJoinCode.visibility = View.GONE
        chipSecondary.visibility = View.VISIBLE
        chipSecondary.text = "解散房间"
        chipOverlayAction.isEnabled = true
        chipOverlayAction.visibility = View.VISIBLE
        chipOverlayAction.text = "我准备好了"
        oppName = if (isHost) st.optString("guest") else st.optString("host")
        tvRoomHint.text = "房间 $roomCode"
        tvTimer.text = "—"
        tvCheer.text = ""
        updateScore()
        renderReady(st)
        startPolling(1500)
    }

    private fun renderReady(st: JSONObject?) {
        if (st == null || phase != PHASE_READY) return
        if (oppName.isEmpty()) {
            oppName = if (st.optBoolean("isHost")) st.optString("guest") else st.optString("host")
        }
        val oppReady = if (st.optBoolean("isHost")) st.optBoolean("readyGuest") else st.optBoolean("readyHost")
        val oppBt = st.optString("oppBtName")
        tvOverlayTitle.text = "准备开战"
        tvOverlayBody.text = "你  vs  ${oppName.ifEmpty { "对手" }}\n\n" +
            "我方：${if (iAmReady) "✔ 已准备" else "未准备"}\n" +
            "对方：${if (oppReady) "✔ 已准备" else "未准备"}\n" +
            (if (oppBt.isNotEmpty()) "对方蓝牙名：$oppBt（当面 PK 可核对）\n" else "") +
            "\n" + (if (iAmReady) "等待对方点「准备」…" else "双方都准备后会有一段开场动画，随后倒计时 3 秒开战，共 60 秒。")
        if (iAmReady) {
            chipOverlayAction.isEnabled = false
            chipOverlayAction.text = "已就绪"
        }
    }

    private fun markReady() {
        val s = session ?: return; val k = key ?: return
        val rid = roomId
        chipOverlayAction.isEnabled = false
        chipOverlayAction.text = "已就绪"
        Thread {
            val result = runCatching { Api.pkReady(s, k, rid, true) }
            ui.post {
                if (phase != PHASE_READY) return@post
                result.onSuccess { d ->
                    iAmReady = true
                    renderReady(d.optJSONObject("state"))
                }.onFailure { e ->
                    chipOverlayAction.isEnabled = true
                    chipOverlayAction.text = "我准备好了"
                    toast(errMsg(e))
                }
            }
        }.start()
    }

    // ---------------- 3 秒开局倒计时 ----------------

    private fun showCountdown(st: JSONObject?) {
        if (st == null) { enterBattle(null); return }
        roomId = st.optLong("id")
        isHost = st.optBoolean("isHost")
        oppName = if (isHost) st.optString("guest") else st.optString("host")
        tvOppName.text = oppName
        oppHits = if (isHost) st.optInt("guestHits") else st.optInt("hostHits")
        updateScore()
        phase = PHASE_COUNTDOWN
        overlay.visibility = View.VISIBLE
        setSeatsEmpty(true)
        // 倒计时这层要变透一点：入场特效正在下面的木鱼席上播，
        // 原来 80% 的黑把两边的入场动画压得几乎看不见。
        overlay.setBackgroundColor(0x660D0B09.toInt())
        chipOverlayAction.visibility = View.GONE
        chipSecondary.visibility = View.GONE
        chipJoinCode.visibility = View.GONE
        tvRoomHint.text = "双方已就绪 · 严禁连点器"
        tvCheer.text = "活动手指——"
        countdownSec = st.optInt("countdown", 3).coerceIn(1, 5)
        tvTimer.text = countdownSec.toString()
        tickCountdown()
    }

    private fun tickCountdown() {
        if (isFinishing || isDestroyed || phase != PHASE_COUNTDOWN) return
        if (countdownSec <= 0) {
            enterBattle(null)
            return
        }
        tvOverlayTitle.text = countdownSec.toString()
        vibrate()
        countdownSec--
        tvTimer.text = if (countdownSec > 0) countdownSec.toString() else "GO"
        ui.postDelayed(::tickCountdown, 1000)
    }

    // ---------------- 对战 ----------------

    private fun enterBattle(st: JSONObject?) {
        if (st != null) {
            roomId = st.optLong("id")
            isHost = st.optBoolean("isHost")
            oppName = if (isHost) st.optString("guest") else st.optString("host")
            oppHits = if (isHost) st.optInt("guestHits") else st.optInt("hostHits")
            secondsLeft = st.optInt("secondsLeft", 60).coerceIn(1, 60)
        } else {
            secondsLeft = 60
        }
        myHits = 0
        serverHits = 0
        hitQueue.clear()
        phase = PHASE_BATTLE
        woodfish.isEnabled = true        // 倒计时走完才真正能敲
        setSeatsEmpty(false)             // 木鱼此刻才落座（开场动画已经把它们的落点演完了）
        finishedAnnounced = false
        settling = false
        overlay.visibility = View.GONE
        chipOverlayAction.visibility = View.VISIBLE
        tvOppName.text = oppName
        tvTimer.text = secondsLeft.toString()
        tvCheer.text = Cheering.start()
        tvRoomHint.text = if (roomCode.isNotEmpty()) "房间 $roomCode · 严禁连点器" else "手速对决 · 严禁连点器"
        updateScore()
        woodfish.resetBattle()
        ui.removeCallbacks(pollTick)
        ui.postDelayed(pollTick, 800)
        ui.removeCallbacks(timerTick)
        ui.postDelayed(timerTick, 1000)
    }

    private fun onPkStrike() {
        if (phase != PHASE_BATTLE) return
        if (settling || secondsLeft <= 0) return      // 时间到就锁手，最后一击也认
        val now = elapsed()
        val interval = if (lastHitAt == 0L) 999L else now - lastHitAt
        // 间隔太短：服务端一定会拦，本地也**不能记分** —— 以前先 ++ 再 return，
        // 连点越快本地数字越虚高，最后和对方的屏幕差出一大截（用户截图 194 vs 89）。
        if (interval < 60) {
            tvCheer.text = "手速异常，该击无效！"
            return
        }
        // 先记本地队列：网络差也不丢击，恢复后整批补传（最多等到结算缓冲结束）
        lastHitAt = now
        hitQueue.addLast(longArrayOf(now, interval))
        myHits = serverHits + hitQueue.size
        updateScore()
        tvCheer.text = Cheering.forBattle(myHits, oppHits, secondsLeft)
        vibrate()
        flushHits()
    }

    /**
     * 把本地队列里的击打发给服务端。
     *
     * 一次最多 60 击；成功就按服务端计数对齐，失败**整批放回队首**并 900ms 后重试 ——
     * 比赛结束后的 4 秒结算缓冲里还会继续重试，网络恢复得晚一点也能补上。
     */
    private fun flushHits() {
        if (sendingHits || hitQueue.isEmpty()) return
        if (phase != PHASE_BATTLE && !settling) return
        val s = session ?: return
        val k = key ?: return
        val rid = roomId
        val batch = ArrayList<LongArray>()
        while (batch.size < 60 && hitQueue.isNotEmpty()) batch.add(hitQueue.removeFirst())
        sendingHits = true
        Thread {
            val res = runCatching { Api.pkHits(s, k, rid, batch) }.getOrNull()
            ui.post {
                sendingHits = false
                if (isFinishing || isDestroyed) return@post
                val ok = res != null && res.optBoolean("ok", true)
                // 3.1.0：服务端判连点器 -> 弹窗，用户点确定后退出房间（判对方胜）
                if (res != null && res.optBoolean("flagged", false)) {
                    showAutoclickerDialog(res)
                    return@post
                }
                if (ok) {
                    val cnt = res?.optInt("count") ?: 0
                    if (cnt > serverHits) serverHits = cnt
                    myHits = serverHits + hitQueue.size
                    updateScore()
                    if (hitQueue.isNotEmpty()) flushHits()
                } else {
                    for (i in batch.indices.reversed()) hitQueue.addFirst(batch[i])
                    myHits = serverHits + hitQueue.size
                    updateScore()
                    tvCheer.text = "网络不稳，${hitQueue.size} 击待补传…"
                    ui.removeCallbacks(hitRetry)
                    ui.postDelayed(hitRetry, 900)
                }
            }
        }.start()
    }

    /**
     * 3.1.0：连点器提示。不可取消，点「确定」后自己退出房间并判对方胜。
     * 累计到上限会顺带说明封禁。
     */
    private fun showAutoclickerDialog(res: org.json.JSONObject) {
        if (isFinishing || isDestroyed) return
        if (autoclickerShown) return
        autoclickerShown = true
        val count = res.optInt("cheatCount", 0)
        val limit = res.optInt("cheatLimit", 3)
        val bannedUntil = res.optLong("bannedUntil", 0L)
        val banned = bannedUntil > System.currentTimeMillis() / 1000
        val msg = buildString {
            append("检测到异常连点（节奏过于均匀），本局成绩无效。\n\n")
            append("已判定 ${count}/${limit} 次。")
            if (banned) {
                append("\n\n已达到上限，账号被限制匹配 24 小时，")
                append("联系管理员可在后台提前解除。")
            } else {
                append("\n再累计 ${limit - count} 次将被限制匹配一天。")
            }
            append("\n\n点击「确定」退出本局，对手判胜。")
        }
        android.app.AlertDialog.Builder(this)
            .setTitle("连点器检测")
            .setMessage(msg)
            .setCancelable(false)
            .setPositiveButton("确定") { _, _ -> kickForAutoclicker() }
            .show()
    }

    private fun kickForAutoclicker() {
        val s = session; val k = key; val rid = roomId
        if (s == null || k == null || rid == 0L) { finish(); return }
        Thread {
            runCatching { Api.pkKick(s, k, rid) }
            ui.post {
                toast("已退出本局，对手判胜")
                finish()
            }
        }.start()
    }

    private fun pollOnce() {
        if (pollRunning || roomId == 0L) return
        pollRunning = true
        val s = session ?: run { pollRunning = false; return }
        val k = key ?: run { pollRunning = false; return }
        val rid = roomId
        Thread {
            val result = runCatching { Api.pkState(s, k, rid) }
            ui.post {
                pollRunning = false
                if (isFinishing || isDestroyed) return@post
                result.onSuccess { d -> applyState(d.optJSONObject("state")) }
                    .onFailure { e ->
                        if (phase == PHASE_BATTLE) {
                            val code = (e as? ApiException)?.code
                            if (code == "NO_ROOM") {
                                toast("房间已解散")
                                finish()
                            }
                            // 其它错误静默：下一轮再试
                        }
                    }
            }
        }.start()
    }

    /** 把服务端的双方装备画成两只小木鱼：皮肤不同，入场动效也不同。 */
    private fun renderStage(st: JSONObject, iAmHost: Boolean) {
        val me = session?.username ?: "我"
        val host = RoomStageView.Seat(
            uid = st.optLong("hostUid", 1L), name = if (iAmHost) me else st.optString("host", "房主"),
            skinId = st.optString("hostSkin", "skin_default"),
            effect = st.optString("hostEntry", ""), isMe = iAmHost, slot = -1)
        val guestName = st.optString("guest", "")
        val guest = RoomStageView.Seat(
            uid = st.optLong("guestUid", 2L), name = if (iAmHost) guestName.ifEmpty { "对手" } else me,
            skinId = st.optString("guestSkin", "skin_default"),
            effect = st.optString("guestEntry", ""), isMe = !iAmHost, slot = -1)
        stage.submit(if (guestName.isEmpty() && iAmHost) listOf(host) else listOf(host, guest))
    }

    /**
     * 开场动画：约 5 秒入场（空席位 → 暗场 → 双方依次入场 / 信息卡 / 滑进席位）
     * + 3 秒大数字倒计时。总时长按服务端下发的 countdown 折算，
     * 演完刚好到 started_at —— 倒计时没走完之前服务端也不收敲击，双方公平。
     */
    private fun startIntro(st: JSONObject) {
        val iAmHost = st.optBoolean("isHost")
        val me = session?.username ?: "我"
        val hostName = st.optString("host", "房主").ifEmpty { "房主" }
        val guestName = st.optString("guest", "")
        val list = ArrayList<RoomIntroView.Player>(2)
        list.add(RoomIntroView.Player(
            name = if (iAmHost) me else hostName,
            skinId = st.optString("hostSkin", "skin_default"),
            effect = st.optString("hostEntry", ""),
            merit = st.optLong("hostMerit", 0L),
            rank = "木鱼学徒",
            isMe = iAmHost,
            sceneKind = st.optString("hostSceneKind", "none")))
        if (guestName.isNotEmpty()) {
            list.add(RoomIntroView.Player(
                name = if (iAmHost) guestName else me,
                skinId = st.optString("guestSkin", "skin_default"),
                effect = st.optString("guestEntry", ""),
                merit = st.optLong("guestMerit", 0L),
                rank = "木鱼学徒",
                isMe = !iAmHost,
                sceneKind = st.optString("guestSceneKind", "none")))
        }
        val seats = seatRects(list.size)
        val seconds = st.optInt("countdown", 0)
        woodfish.isEnabled = false       // 开场流程里点木鱼不该有任何反应
        if (seats.isEmpty() || seconds < 2 || list.isEmpty()) {
            // 窗口太短（比如老服务端只给 3 秒）或还没布局好：退回简单流程，别把对局卡住
            stage.alpha = 1f
            setSeatsEmpty(false)
            stage.playEntriesInOrder()
            if (seconds > 0) showCountdown(st) else enterBattle(st)
            return
        }
        overlay.visibility = View.GONE
        // 席位保持可见但**是空的**：这是「弹出对战主界面（双方席位空着）」那一拍，
        // 木鱼席上的木鱼和下面的大木鱼都要藏掉，由开场动画把木鱼演进来。
        stage.alpha = 1f
        setSeatsEmpty(true)
        intro.visibility = View.VISIBLE
        intro.bringToFront()
        intro.play(list, seats, seconds * 1000L) {
            // 动画播完只是「画面」结束；真正开敲要等服务端 started_at 到点
            // （对局时间从那一刻才算），所以这里只标记，由 applyState 接手。
            intro.visibility = View.GONE
            stage.alpha = 1f
            // 木鱼刚好落在席位上：这一刻把席位上的木鱼交回给 stage 画，
            // 落点/半径跟动画里完全一致，切换看不出接缝。
            stage.fishHidden = false
            introDone = true
            pollOnce()
        }
    }

    /**
     * 把 stage 的席位换算到 intro 坐标系（两者同一窗口，只差一个屏幕偏移）。
     * 几何直接问 stage 要（`seatGeoms()`），PK 是单行两格、合奏是宫格，同一套公式，
     * 所以动画里落座的位置和动画结束后 stage 画出来的完全重合。
     */
    private fun seatRects(n: Int): List<RoomIntroView.Seat> {
        // 注意用 intro 的**父容器**当基准：intro 初始是 GONE，自己去量宽度恒为 0，
        // 之前就是因为读了 intro.width 才一直判断「还没布局好」，把对局卡在准备界面。
        val parent = intro.parent as? View ?: return emptyList()
        if (stage.width <= 0 || stage.height <= 0 || parent.width <= 0) return emptyList()
        val geoms = stage.seatGeoms()
        if (geoms.size < n) return emptyList()
        val sl = IntArray(2); stage.getLocationOnScreen(sl)
        val pl = IntArray(2); parent.getLocationOnScreen(pl)
        val dx = (sl[0] - pl[0]).toFloat()
        val dy = (sl[1] - pl[1]).toFloat()
        val out = ArrayList<RoomIntroView.Seat>(n)
        for (i in 0 until n) {
            val g = geoms[i]
            out.add(RoomIntroView.Seat(
                RectF(g.frame.left + dx, g.frame.top + dy,
                    g.frame.right + dx, g.frame.bottom + dy),
                g.cx + dx, g.cy + dy, g.r))
        }
        return out
    }

    /** 对手的每一次敲击都从服务端事件流里取回来，座位上的木鱼同步缩一下。 */
    private fun pollEventsOnce() {
        val s = session ?: return
        val k = key ?: return
        val rid = roomId
        if (rid == 0L || eventsRunning) return
        eventsRunning = true
        Thread {
            val result = runCatching { Api.roomEvents(s, k, "pk", rid, lastEventSeq) }
            ui.post {
                eventsRunning = false
                if (isFinishing || isDestroyed) return@post
                result.onSuccess { d ->
                    val arr = d.optJSONArray("events") ?: return@onSuccess
                    for (i in 0 until arr.length()) {
                        val e = arr.optJSONObject(i) ?: continue
                        val seq = e.optLong("seq")
                        if (seq > lastEventSeq) lastEventSeq = seq
                        when (e.optString("type")) {
                            "tap" -> stage.tap(e.optLong("uid"))
                            "enter" -> stage.entry(e.optLong("uid"), e.optString("effect"))
                        }
                    }
                }
            }
        }.start()
    }

    private fun applyState(st: JSONObject?) {
        if (st == null) return
        val status = st.optString("status")
        val iAmHost = st.optBoolean("isHost")
        oppName = if (iAmHost) st.optString("guest") else st.optString("host")
        tvOppName.text = oppName
        renderStage(st, iAmHost)
        pollEventsOnce()

        when (status) {
            "cancelled" -> {
                toast("房间已解散")
                finish()
                return
            }
            "ready" -> {
                if (phase == PHASE_READY) renderReady(st) else showReady(st)
                return
            }
            "active" -> {
                if (phase != PHASE_BATTLE) {
                    // 双方都准备完 → 播开场动画（约 5 秒入场 + 3 秒大数字倒计时），
                    // 播完才进对战。服务端的 started_at 就是按这个窗口给的，
                    // 所以动画演完正好开敲，60 秒一秒不少。
                    if (!entryPlayed) {
                        entryPlayed = true
                        startIntro(st)
                        return
                    }
                    // 动画已经演完，等服务端 started_at 到点（countdown 归零）再开敲
                    if (introDone && st.optInt("countdown", 0) <= 0) {
                        introDone = false
                        enterBattle(st)
                    }
                    return
                }
                syncBattleData(st)
                if (st.optBoolean("settling")) {
                    settling = true
                    tvTimer.text = "0"
                    tvCheer.text = "结算中…"
                }
            }
            "finished" -> {
                if (phase == PHASE_BATTLE && !finishedAnnounced) {
                    finishedAnnounced = true
                    syncBattleData(st, final = true)
                    phase = PHASE_DONE
                    showResult()
                }
                return
            }
        }
    }

    private fun syncBattleData(st: JSONObject, final: Boolean = false) {
        val iAmHost = st.optBoolean("isHost")
        oppHits = if (iAmHost) st.optInt("guestHits") else st.optInt("hostHits")
        val myFromServer = if (iAmHost) st.optInt("hostHits") else st.optInt("guestHits")
        // 显示值 = 服务端已确认 + 还在路上的；被拦掉的击在回包时已经扣掉了，
        // 所以两台手机的「我」和「对手」最终是同一组数字（以前只上调不回滚，越按越虚高）。
        if (final) {
            if (hitQueue.isNotEmpty()) {
                toast("网络太差，${hitQueue.size} 击未能上传")
                hitQueue.clear()
            }
            serverHits = myFromServer
            myHits = myFromServer
        } else {
            if (myFromServer > serverHits) serverHits = myFromServer
            myHits = serverHits + hitQueue.size
            if (hitQueue.isNotEmpty()) flushHits()      // 每次轮询都顺手再补一次
        }
        val mySpeed = st.optInt(if (iAmHost) "hostSpeed" else "guestSpeed", 0)
        val oppSpeed = st.optInt(if (iAmHost) "guestSpeed" else "hostSpeed", 0)
        tvMySpeed.text = "速度 $mySpeed 击/秒"
        tvOppSpeed.text = "对手 $oppSpeed 击/秒"
        updateScore()
        secondsLeft = st.optInt("secondsLeft", secondsLeft)
        tvTimer.text = secondsLeft.toString()
    }

    private fun showResult() {
        ui.removeCallbacks(timerTick)
        ui.removeCallbacks(pollTick)      // 修复：结算后停止轮询，避免空转
        val win = myHits > oppHits
        val tie = myHits == oppHits
        overlay.visibility = View.VISIBLE
        chipOverlayAction.isEnabled = true
        chipOverlayAction.visibility = View.VISIBLE
        chipOverlayAction.text = "返回"
        chipOverlayAction.setOnClickListener { finish() }
        chipSecondary.visibility = View.GONE
        chipJoinCode.visibility = View.GONE
        tvOverlayTitle.text = when {
            tie -> "平局"
            win -> "功德 +${myHits} · 胜！"
            else -> "惜败"
        }
        tvOverlayBody.text = "你 ${myHits} 击 · ${oppName.ifEmpty { "对手" }} ${oppHits} 击\n" +
            (if (tie) "势均力敌，再来一局？" else if (win) "手速之王！木鱼都服了。" else "差一点，回去练练再来！") +
            "\n\n房间已自动解散。"
        tvCheer.text = if (tie) "平分秋色" else if (win) "胜利属于手快的人！" else "胜负乃兵家常事"
    }

    // ---------------- 解散 / 退出 ----------------

    private fun confirmCancel() {
        when (phase) {
            PHASE_IDLE, PHASE_DONE -> { finish(); return }
            PHASE_BATTLE -> {
                MaterialAlertDialogBuilder(this)
                    .setTitle("退出对局")
                    .setMessage("对局仍在进行，退出后按当前比分结算，本局不能再进入。")
                    .setNegativeButton("继续打", null)
                    .setPositiveButton("退出") { d, _ ->
                        d.dismiss()
                        finish()
                    }
                    .show()
                return
            }
        }
        val tip = when (phase) {
            PHASE_MATCHING -> "取消匹配会解散你挂出的房间。"
            PHASE_READY -> "解散后双方都会退出准备界面。"
            else -> "确定解散等待中的房间？"
        }
        MaterialAlertDialogBuilder(this)
            .setTitle(if (phase == PHASE_MATCHING) "取消匹配" else "解散房间")
            .setMessage(tip)
            .setNegativeButton("取消", null)
            .setPositiveButton("确定") { d, _ ->
                d.dismiss()
                leaveAndCancel()
                finish()
            }
            .show()
    }

    private fun leaveAndCancel() {
        val s = session; val k = key
        if (s != null && k != null && roomId != 0L && isHost) {
            val rid = roomId
            Thread { runCatching { Api.pkCancel(s, k, rid) } }.start()
        }
    }

    private fun onOverlayAction() {
        when (phase) {
            PHASE_IDLE -> startMatching()
            PHASE_MATCHING -> cancelMatching()
            PHASE_WAITING -> confirmCancel()
            PHASE_READY -> markReady()
            PHASE_DONE -> finish()
        }
    }

    private fun onSecondaryAction() {
        when (phase) {
            PHASE_IDLE -> createRoom()
            PHASE_READY -> confirmCancel()
        }
    }

    private fun startPolling(firstDelayMs: Long) {
        ui.removeCallbacks(pollTick)
        ui.postDelayed(pollTick, firstDelayMs)
        pollOnce()
    }

    // ---------------- 信号采集（匹配用，非对战数据传输） ----------------

    private fun requestPkPermissions() {
        val needed = mutableListOf<String>()
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_FINE_LOCATION)
            != PackageManager.PERMISSION_GRANTED) {
            needed += Manifest.permission.ACCESS_FINE_LOCATION
        }
        if (Build.VERSION.SDK_INT >= 31 && ContextCompat.checkSelfPermission(
                this, Manifest.permission.BLUETOOTH_SCAN) != PackageManager.PERMISSION_GRANTED) {
            needed += Manifest.permission.BLUETOOTH_SCAN
            needed += Manifest.permission.BLUETOOTH_CONNECT
        }
        if (needed.isNotEmpty()) {
            ActivityCompat.requestPermissions(this, needed.toTypedArray(), 40101)
        }
    }

    @SuppressLint("MissingPermission")
    private fun lastKnownLocation(): Pair<Double, Double>? {
        if (ContextCompat.checkSelfPermission(this, Manifest.permission.ACCESS_FINE_LOCATION)
            != PackageManager.PERMISSION_GRANTED) return null
        val lm = getSystemService(LOCATION_SERVICE) as? LocationManager ?: return null
        return runCatching {
            val loc = lm.getLastKnownLocation(LocationManager.GPS_PROVIDER)
                ?: lm.getLastKnownLocation(LocationManager.NETWORK_PROVIDER)
                ?: return null
            loc.latitude to loc.longitude
        }.getOrNull()
    }

    @SuppressLint("MissingPermission")
    private fun nearbySsids(): List<String> {
        return runCatching {
            val wm = applicationContext.getSystemService(WIFI_SERVICE) as? WifiManager ?: return emptyList()
            // scanResults 需要定位权限；拿不到就只报当前 SSID，纯 GPS 匹配照样能玩
            val results = wm.scanResults.take(20).mapNotNull { it.SSID?.takeIf { s -> s.isNotBlank() } }
            results
        }.getOrDefault(emptyList())
    }

    private fun collectSignal(): JSONObject {
        // 隐私边界（2026-12-09 修正）：
        //   · GPS 粗化坐标 / Wi-Fi SSID / 蓝牙名 —— 只发给**本台服务器**，
        //     用于「匹配附近的人」排序（同网、同蓝牙、5km 内），服务端存的是
        //     round(坐标, 2) 的粗化值，不保存精确位置。
        //   · 这三样**不会**随全网匹配池同步到总服务器：pool.forward_contribution
        //     只带 username / merit / liveTaps / province 四项。
        //   · 手机号、编号、设备指纹仍然不上传。
        // 之前这里被改成 return JSONObject()，导致服务端 pk_nearby 的
        // isNearby 恒为 false，附近匹配永远空转 60 秒后才随机匹配。
        val sig = JSONObject()
        runCatching {
            val ssids = nearbySsids()
            if (ssids.isNotEmpty()) sig.put("ssids", JSONArray(ssids))
        }
        runCatching {
            lastKnownLocation()?.let { (lat, lng) ->
                sig.put("gps", JSONArray().put(lat).put(lng))
            }
        }
        runCatching {
            bluetoothName()?.let { sig.put("btName", it) }
        }
        return sig
    }

    /** 本机蓝牙名（Android 12+ 需要 BLUETOOTH_CONNECT，没权限就返回 null，不影响匹配）。 */
    @SuppressLint("MissingPermission")
    private fun bluetoothName(): String? {
        return runCatching {
            if (Build.VERSION.SDK_INT >= 31 && ContextCompat.checkSelfPermission(
                    this, Manifest.permission.BLUETOOTH_CONNECT) != PackageManager.PERMISSION_GRANTED) {
                return null
            }
            val adapter = android.bluetooth.BluetoothAdapter.getDefaultAdapter() ?: return null
            adapter.name?.takeIf { it.isNotBlank() }
        }.getOrNull()
    }

    // ---------------- 杂项 ----------------

    private fun updateScore() {
        tvMyHits.text = myHits.toString()
        tvOppHits.text = oppHits.toString()
        versusBar.setCounts(myHits, oppHits)
    }

    private fun vibrate() {
        val v = vibrator ?: return
        runCatching {
            if (Build.VERSION.SDK_INT >= 26) {
                v.vibrate(VibrationEffect.createOneShot(28, VibrationEffect.DEFAULT_AMPLITUDE))
            } else {
                @Suppress("DEPRECATION") v.vibrate(28)
            }
        }
    }

    private fun busy(body: (done: () -> Unit) -> Unit) {
        chipOverlayAction.isEnabled = false
        body { chipOverlayAction.isEnabled = true }
    }

    private fun errMsg(e: Throwable): String = (e as? ApiException)?.message ?: "网络异常，稍后再试"

    private fun toast(msg: String) = Toast.makeText(this, msg, Toast.LENGTH_SHORT).show()

    private fun elapsed(): Long = android.os.SystemClock.elapsedRealtime()

    private fun WoodfishView.resetBattle() {
        // PK 里不显示祝福语/连击环（加油语由 tvCheer 承担）
        setCombo(0)
    }

    companion object {
        private const val PHASE_IDLE = 0        // 大厅
        private const val PHASE_MATCHING = 1    // 匹配附近的人（正计时）
        private const val PHASE_WAITING = 2     // 邀请码房间等待对手
        private const val PHASE_READY = 3       // 双方准备界面
        private const val PHASE_COUNTDOWN = 4   // 开局 3 秒倒计时
        private const val PHASE_BATTLE = 5      // 对战中
        private const val PHASE_DONE = 6        // 结算
        private val PHASE_PRE_BATTLE = listOf(PHASE_MATCHING, PHASE_WAITING, PHASE_READY)
    }
}
