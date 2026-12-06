package com.muyu.woodfish.ui

import android.graphics.RectF
import android.media.AudioAttributes
import android.media.SoundPool
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.view.View
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.TextView
import android.widget.Toast
import androidx.appcompat.app.AppCompatActivity
import com.google.android.material.dialog.MaterialAlertDialogBuilder
import com.muyu.woodfish.R
import com.muyu.woodfish.core.Cfg
import com.muyu.woodfish.core.Identity
import com.muyu.woodfish.core.IdentityKey
import com.muyu.woodfish.core.JamPlayer
import com.muyu.woodfish.core.Session
import com.muyu.woodfish.core.SessionStore
import com.muyu.woodfish.core.SoundBank
import com.muyu.woodfish.net.Api
import com.muyu.woodfish.net.ApiException
import com.muyu.woodfish.net.JamAudio
import com.muyu.woodfish.net.JamAudioPlayer
import org.json.JSONArray
import org.json.JSONObject
import java.io.File

/**
 * 木鱼合奏：最多 6 台手机连接同一虚拟房间，同步演奏一首曲子。
 *
 * 分工：
 *  - 服务端：房间 / 成员声部分配 / 播放状态机 / 时钟权威（详见 server/jam.py）
 *  - JamPlayer：时钟同步（NTP）+ 音符调度（服务端绝对时间轴）+ 变调/力度/混响
 *  - 本 Activity：房间 UI、曲库搜索选曲、播放控制、成员与状态展示
 *
 * 播放时木鱼按谱面节奏自动敲击（发声明 + 敲击动画），所有设备同一条时间轴，
 * 所以各台手机的动画与声音天然同步——不需要逐击转发。
 */
class JamActivity : AppCompatActivity() {

    private lateinit var woodfish: WoodfishView
    private lateinit var tvJamCode: TextView
    private lateinit var tvJamPart: TextView
    private lateinit var tvJamStatus: TextView
    private lateinit var llMembers: LinearLayout
    private lateinit var stage: RoomStageView
    private lateinit var jamIntro: RoomIntroView
    private lateinit var jamWaiting: View
    private lateinit var tvWaitTitle: TextView
    private lateinit var tvWaitBody: TextView
    private lateinit var chipWaitLeave: TextView
    /** 在等候室里排着（还没进房）。 */
    private var waiting = false
    private lateinit var llScores: LinearLayout
    private lateinit var etScoreQuery: EditText
    private lateinit var chipSearch: TextView
    private lateinit var chipPlay: TextView
    private lateinit var chipStop: TextView
    private lateinit var chipLeave: TextView
    private lateinit var overlay: View
    private lateinit var chipJamCreate: TextView
    private lateinit var chipJamJoin: TextView
    private lateinit var llJamPrep: LinearLayout
    private lateinit var pbJamPrep: ProgressBar
    private lateinit var tvJamPrepLabel: TextView
    private lateinit var tvJamPrepPct: TextView
    private lateinit var cbReverb: android.widget.CheckBox
    private lateinit var cbOriginal: android.widget.CheckBox
    private lateinit var cbFixed: android.widget.CheckBox

    private lateinit var soundPool: SoundPool
    private lateinit var player: JamPlayer
    private val audioPlayer = JamAudioPlayer()

    private val ui = Handler(Looper.getMainLooper())
    private val session: Session? by lazy { SessionStore.load() }
    private val key: IdentityKey? by lazy { SessionStore.activation()?.let { Identity.of(it) } }

    private val scoreCache = HashMap<String, JSONArray>()
    private var roomCode = ""
    private var inRoom = false
    /** 进房时的整排入场动画是否播过（轮询会反复 applyState）。 */
    private var entryPlayed = false
    /** 本场「开始合奏」的开场动画是否已播（按 epoch 记，轮询不会重播）。 */
    private var introEpoch = Int.MIN_VALUE
    private var introRunning = false
    private var isHost = false
    private var currentScoreId = ""
    private var epochSeen = Int.MIN_VALUE
    private var pollRunning = false

    // ---- 云端曲库 / 曲目准备状态 ----
    private var cloudAudioId = ""
    private var cloudAudioName = ""
    private var cloudAudioSize = 0L
    private var audioReady = true          // 没有云端音源时视为就绪
    private var mySlot = 0
    private var myVel = 1.0f
    private var prepPct = 0
    private var downloadSeq = 0
    private var prepRunning = false
    private var lastPrepFailAt = 0L
    /** 云端曲目的节奏谱（服务端 onset 分析结果），按 songId 缓存 */
    private val audioNotesCache = HashMap<String, JSONArray>()
    private var audioNotesPending = false
    private var audioNotesTries = 0
    private var sourceKey = ""             // 当前音源标识（内置谱 id 或 audio:id）
    private var activeNotes: JSONArray? = null
    private var lastRoom: JSONObject? = null
    private var lastMembers = org.json.JSONArray()
    private var memberCount = 0
    private var updatingReverbUi = false

    // ---- 2.0.0 房间内多人木鱼展示 ----
    private var lastEventSeq = 0L
    private var eventsRunning = false
    /** 自己每次自动敲击的服务端时刻，攒够一批上报，别人就能看到我的木鱼在敲。 */
    private val pendingTaps = java.util.Collections.synchronizedList(ArrayList<Long>())

    private val pollTick = object : Runnable {
        override fun run() {
            if (isFinishing || isDestroyed || (!inRoom && !waiting)) return
            pollRoomExtras()
            pollState()
            ui.postDelayed(this, 1500)
        }
    }

    private val clockTick = object : Runnable {
        override fun run() {
            if (isFinishing || isDestroyed || !inRoom) return
            player.syncClock(session!!, key!!)
            ui.postDelayed(this, 5000)
        }
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_jam)
        woodfish = findViewById(R.id.jamWoodfish)
        tvJamCode = findViewById(R.id.tvJamCode)
        tvJamPart = findViewById(R.id.tvJamPart)
        tvJamStatus = findViewById(R.id.tvJamStatus)
        llMembers = findViewById(R.id.llMembers)
        stage = findViewById(R.id.jamStage)
        jamIntro = findViewById(R.id.jamIntro)
        jamWaiting = findViewById(R.id.jamWaiting)
        tvWaitTitle = findViewById(R.id.tvWaitTitle)
        tvWaitBody = findViewById(R.id.tvWaitBody)
        chipWaitLeave = findViewById(R.id.chipWaitLeave)
        chipWaitLeave.setOnClickListener {
            Thread {
                val s = session; val k = key
                if (s != null && k != null) runCatching { Api.jamLeave(s, k) }
                ui.post { waiting = false; showLobby() }
            }.start()
        }
        stage.gridColumns = 3            // 合奏：三列固定六宫格，一格一人
        stage.gridCells = 6              // 只有两人时也只占前两个宫格，格子大小/位置不变
        llScores = findViewById(R.id.llScores)
        etScoreQuery = findViewById(R.id.etScoreQuery)
        chipSearch = findViewById(R.id.chipSearch)
        chipPlay = findViewById(R.id.chipPlay)
        chipStop = findViewById(R.id.chipStop)
        chipLeave = findViewById(R.id.chipJamLeave)
        overlay = findViewById(R.id.jamOverlay)
        chipJamCreate = findViewById(R.id.chipJamCreate)
        chipJamJoin = findViewById(R.id.chipJamJoin)
        llJamPrep = findViewById(R.id.llJamPrep)
        pbJamPrep = findViewById(R.id.pbJamPrep)
        tvJamPrepLabel = findViewById(R.id.tvJamPrepLabel)
        tvJamPrepPct = findViewById(R.id.tvJamPrepPct)
        cbReverb = findViewById(R.id.cbJamReverb)
        cbOriginal = findViewById(R.id.cbJamOriginal)
        cbFixed = findViewById(R.id.cbJamFixed)

        if (session == null || key == null) {
            toast("请先登录")
            finish()
            return
        }

        initSound()
        cbReverb.isChecked = Cfg.jamReverb
        cbReverb.setOnCheckedChangeListener { _, checked ->
            if (updatingReverbUi) return@setOnCheckedChangeListener
            Cfg.jamReverb = checked
            applyReverbPolicy(memberCount)
        }

        // 原曲开关：关掉只留木鱼，时间轴不变（静音而不是暂停）
        cbOriginal.isChecked = Cfg.jamPlayOriginal
        audioPlayer.setOriginalEnabled(Cfg.jamPlayOriginal)
        cbOriginal.setOnCheckedChangeListener { _, checked ->
            Cfg.jamPlayOriginal = checked
            audioPlayer.setOriginalEnabled(checked)
        }
        // 定速节奏：开 = 固定 BPM 节拍（自动关掉按鼓点走的节奏变化）
        cbFixed.isChecked = Cfg.jamFixedBeat
        cbFixed.setOnCheckedChangeListener { _, checked ->
            Cfg.jamFixedBeat = checked
            rebuildBeatNotes()
        }

        woodfish.setOnLongClickListener { true }   // 合奏不让长按彩蛋捣乱
        // 房间里的木鱼跟主界面同一套装扮（配色 + 纹样），进页面就套上
        woodfish.setSkin(com.muyu.woodfish.core.ShopKit.palette(Cfg.shopSkin),
            com.muyu.woodfish.core.ShopKit.motif(Cfg.shopSkin))

        chipJamCreate.setOnClickListener { createJam() }
        chipJamJoin.setOnClickListener { showJoinDialog() }
        chipSearch.setOnClickListener { searchScores() }
        chipLeave.setOnClickListener { confirmLeave() }
        chipPlay.setOnClickListener { onPlayClicked() }
        chipStop.setOnClickListener { onStopClicked() }
        etScoreQuery.setOnEditorActionListener { _, _, _ ->
            searchScores(); true
        }
    }

    private fun initSound() {
        soundPool = SoundBank.buildPool()
        val ids = SoundBank.load(this, soundPool)
        player = JamPlayer(soundPool, ids, ui) { _ ->
            woodfish.strike()
            val t = player.serverNow()
            if (t > 0) pendingTaps.add(t)
        }
        player.soundIndexProvider = { com.muyu.woodfish.core.ShopKit.soundIndex(Cfg.shopSound) }
        player.soundRateProvider = { com.muyu.woodfish.core.ShopKit.soundRate(Cfg.shopSound) }
    }

    override fun onResume() {
        super.onResume()
        // 从商店换完皮肤回到房间：立刻重贴一次
        if (::woodfish.isInitialized) {
            woodfish.setSkin(com.muyu.woodfish.core.ShopKit.palette(Cfg.shopSkin),
                com.muyu.woodfish.core.ShopKit.motif(Cfg.shopSkin))
        }
    }

    override fun onDestroy() {
        super.onDestroy()
        ui.removeCallbacksAndMessages(null)
        downloadSeq++
        audioPlayer.release()
        player.release()
        if (inRoom) {
            val s = session; val k = key
            if (s != null && k != null) {
                Thread { runCatching { Api.jamLeave(s, k) } }.start()
            }
        }
    }

    @Deprecated("Deprecated in Java")
    override fun onBackPressed() {
        if (overlay.visibility == View.VISIBLE) { finish(); return }
        confirmLeave()
    }

    // ---------------- 大厅 ----------------

    private fun showLobby() {
        inRoom = false
        lastEventSeq = 0L
        pendingTaps.clear()
        lastRoom = null
        entryPlayed = false
        cancelIntro()
        stage.clear()
        stage.fishHidden = true          // 大厅（匹配 / 等待）里席位是空的
        overlay.visibility = View.VISIBLE
    }

    /** 收起开场动画，把木鱼和敲击区恢复原样。 */
    private fun cancelIntro() {
        if (::jamIntro.isInitialized) {
            jamIntro.cancel()
            jamIntro.visibility = View.GONE
        }
        introRunning = false
        if (::woodfish.isInitialized) {
            woodfish.alpha = 1f
            woodfish.isEnabled = true
        }
        if (::stage.isInitialized) stage.fishHidden = false
    }

    private fun createJam() {
        val s = session ?: return; val k = key ?: return
        busy(chipJamCreate) {
            Thread {
                runCatching { Api.jamCreate(s, k) }
                    .onSuccess { d ->
                        ui.post {
                            roomCode = d.optString("code")
                            applyPart(d.optInt("slot"), d.optInt("pitch"), d.optDouble("vel", 1.0))
                            enterRoom()
                        }
                    }
                    .onFailure { e -> ui.post { toast(errMsg(e)); } }
            }.start()
        }
    }

    private fun showJoinDialog() {
        val input = EditText(this).apply {
            hint = "房间码（5 位）"
            setSingleLine()
            val pad = (16 * resources.displayMetrics.density).toInt()
            setPadding(pad, pad / 2, pad, pad / 2)
        }
        MaterialAlertDialogBuilder(this)
            .setTitle("加入合奏房间")
            .setView(input)
            .setNegativeButton("取消", null)
            .setPositiveButton("加入") { d, _ ->
                d.dismiss()
                val code = input.text.toString().trim()
                if (code.isNotEmpty()) joinJam(code)
            }
            .show()
    }

    private fun joinJam(code: String) {
        val s = session ?: return; val k = key ?: return
        Thread {
            runCatching { Api.jamJoin(s, k, code) }
                .onSuccess { d ->
                    ui.post {
                        roomCode = d.optString("code")
                        applyPart(d.optInt("slot"), d.optInt("pitch"), d.optDouble("vel", 1.0))
                        enterRoom()
                    }
                }
                .onFailure { e -> ui.post { toast(errMsg(e)) } }
        }.start()
    }

    private fun applyPart(slot: Int, pitch: Int, vel: Double) {
        mySlot = slot
        myVel = vel.toFloat()
        player.setPart(slot, pitch, vel.toFloat())
        tvJamPart.text = "声部 ${slot + 1} · " + partLabel(pitch, vel)
    }

    private fun partLabel(pitch: Int, vel: Double): String =
        "${if (pitch >= 0) "+$pitch" else "$pitch"} 半音 · ${(vel * 100).toInt()}%"

    private fun enterRoom() {
        inRoom = true
        stage.fishHidden = false         // 进房才让木鱼落座（进场特效随之一起播）
        epochSeen = Int.MIN_VALUE
        introEpoch = Int.MIN_VALUE
        currentScoreId = ""
        sourceKey = ""
        activeNotes = null
        cloudAudioId = ""
        cloudAudioName = ""
        cloudAudioSize = 0
        audioReady = true
        prepPct = 0
        downloadSeq++
        audioPlayer.release()
        llJamPrep.visibility = View.GONE
        lastRoom = null
        overlay.visibility = View.GONE
        tvJamCode.text = "房间 $roomCode"
        // 时钟先连采三次，偏差尽快收敛；之后每 5 秒一次维持
        repeat(3) { player.syncClock(session!!, key!!) }
        ui.removeCallbacks(pollTick); ui.postDelayed(pollTick, 600)
        ui.removeCallbacks(clockTick); ui.postDelayed(clockTick, 6000)
        searchScores()   // 默认展示全部曲库
    }

    // ---------------- 状态轮询 ----------------

    /**
     * 房间内敲击同步：自己的自动敲击攒批上报，别人的敲击/入场从事件流增量拉取。
     * 和状态轮询分开，避免一 Requests 阻塞另一条；失败都静默，下一轮自然补上。
     */
    private fun pollRoomExtras() {
        val s = session ?: return
        val k = key ?: return
        val rid = lastRoom?.optLong("id") ?: return
        if (rid <= 0L || eventsRunning) return
        eventsRunning = true
        val taps = synchronized(pendingTaps) {
            val copy = pendingTaps.toList()
            pendingTaps.clear()
            copy
        }
        Thread {
            val ev = runCatching { Api.roomEvents(s, k, "jam", rid, lastEventSeq) }
            if (taps.isNotEmpty()) {
                runCatching { Api.roomTaps(s, k, "jam", rid, taps.toLongArray()) }
            }
            ui.post {
                eventsRunning = false
                if (isFinishing || isDestroyed) return@post
                ev.onSuccess { d ->
                    val arr = d.optJSONArray("events") ?: return@onSuccess
                    for (i in 0 until arr.length()) {
                        val e = arr.optJSONObject(i) ?: continue
                        val seq = e.optLong("seq")
                        if (seq > lastEventSeq) lastEventSeq = seq
                        when (e.optString("type")) {
                            "tap" -> stage.tap(e.optLong("uid"))
                            "enter" -> stage.entry(e.optLong("uid"), e.optString("effect"))
                            "leave" -> stage.submit(stageSeatsFrom(lastRoom))
                        }
                    }
                }
            }
        }.start()
    }

    private fun stageSeatsFrom(room: JSONObject?): List<RoomStageView.Seat> {
        if (room == null) return emptyList()
        val members = lastMembers
        val out = ArrayList<RoomStageView.Seat>()
        for (i in 0 until members.length()) {
            val m = members.optJSONObject(i) ?: continue
            out.add(RoomStageView.Seat(
                uid = m.optLong("uid"), name = m.optString("username"),
                skinId = m.optString("skin", "skin_default"),
                slot = m.optInt("slot"), isMe = m.optBoolean("isMe"),
                effect = m.optString("entry", "")))
        }
        return out
    }

    private fun pollState() {
        if (pollRunning) return
        pollRunning = true
        val s = session ?: run { pollRunning = false; return }
        val k = key ?: run { pollRunning = false; return }
        Thread {
            val result = runCatching { Api.jamState(s, k) }
            ui.post {
                pollRunning = false
                if (isFinishing || isDestroyed) return@post
                result.onSuccess { d -> applyState(d) }
                    .onFailure { e ->
                        if ((e as? ApiException)?.code == "NO_ROOM") {
                            toast("合奏房间已解散")
                            showLobby()
                        }
                        // 其它错误静默，下一轮再试
                    }
            }
        }.start()
    }

    private fun applyState(d: JSONObject) {
        if (!d.optBoolean("inRoom")) {
            // 演奏中进来的人会在等候室里排队：显示剩余时长、房内成员、队列顺序
            if (d.optBoolean("waiting")) showWaiting(d) else showLobby()
            return
        }
        if (waiting) {
            waiting = false
            jamWaiting.visibility = View.GONE
        }
        val room = d.optJSONObject("room") ?: return
        val members = d.optJSONArray("members") ?: JSONArray()
        lastRoom = room
        lastMembers = members

        isHost = room.optBoolean("hostIsMe")
        renderMembers(members, room.optString("host"))
        // 进房那一刻：按座次（加入先后 = 长辈顺序）依次播一遍入场，和 PK 开局一致。
        // 之后陆续进来的人由 enter 事件各自播自己的，两端都看得到。
        if (!entryPlayed) {
            entryPlayed = true
            stage.playEntriesInOrder(startDelayMs = 300L, stepMs = 620L)
        }
        applyReverbPolicy(members.length())
        maybePlayIntro(room, members)

        val scoreId = room.optString("scoreId")
        val audioId = room.optString("audioId")
        val state = room.optString("state")
        val n = members.length()
        val stateTxt = when (state) {
            "playing" -> "演奏中"
            "paused" -> "已暂停"
            else -> "待命"
        }
        val sourceTxt = when {
            audioId.isNotEmpty() -> "云端曲目「${room.optString("audioName")}」"
            scoreId.isNotEmpty() -> "当前曲目 ${room.optString("scoreName")}"
            else -> "还没选曲"
        }
        val reverbTxt = when {
            !Cfg.jamReverb -> "混响关"
            n >= 4 -> "混响开"
            else -> "混响 ${n}人未生效"
        }
        tvJamStatus.text = "成员 $n/6 · ${if (isHost) "我是房主" else "房主 ${room.optString("host")}"} · " +
            "$sourceTxt · $stateTxt · $reverbTxt"

        // 我的声部（成员变动/重排时刷新）
        for (i in 0 until n) {
            val m = members.optJSONObject(i) ?: continue
            if (m.optBoolean("isMe")) {
                applyPart(m.optInt("slot"), m.optInt("pitch"), m.optDouble("vel", 1.0))
            }
        }

        // 音源切换：内置木鱼谱 or 云端音频（后者要先把文件下到手机）
        if (audioId != cloudAudioId) switchAudio(room)
        // 下载失败后自动重试（间隔 5 秒，不打断用户手上的操作）
        if (audioId.isNotEmpty() && audioId == cloudAudioId && !audioReady && !prepRunning &&
            SystemClock.elapsedRealtime() - lastPrepFailAt > 5000) {
            startDownload(room)
        }

        val key = if (audioId.isNotEmpty()) "a:$audioId" else "s:$scoreId"
        if (key != sourceKey) {
            sourceKey = key
            activeNotes = null
            if (audioId.isEmpty() && scoreId.isEmpty()) {
                player.cancelAll()
                audioPlayer.stop()
                epochSeen = room.optInt("epoch", 0)
                updatePlayButton()
                return
            }
            if (scoreId.isNotEmpty()) {
                fetchScore(scoreId) { notes ->
                    activeNotes = notes
                    maybeSchedule(room, notes)
                    updatePlayButton()
                }
                updatePlayButton()
                return   // 谱子到位后再统一调度
            }
            // 云端音频：优先用服务端按歌曲节奏分析出的 onset 谱（跟着鼓点走），
            // 还没算好时先用本地定速节拍顶着，拿到真谱后无缝换上。
            // 定速开关打开时，即使已经缓存了 onset 谱也必须用定速节拍
            val cached = audioNotesCache[audioId]
            if (!Cfg.jamFixedBeat && cached != null && cached.length() > 0) {
                activeNotes = cached
                maybeSchedule(room, cached)
            } else {
                val fallback = beatNotes(room.optDouble("audioBpm", 110.0),
                    room.optLong("audioDuration", 0))
                activeNotes = fallback
                maybeSchedule(room, fallback)
                if (!Cfg.jamFixedBeat) fetchAudioNotes(room, audioId)
            }
            updatePlayButton()
            return
        }
        maybeSchedule(room, activeNotes)
        updatePlayButton()
    }

    /**
     * 拉服务端分析出来的节奏谱：每一下对应歌曲里的鼓点/重音，力度与音高都跟着歌走。
     * 服务端还在算（首次分析约 1-3 秒）时 2 秒后再问，最多 8 次；期间用本地节拍兜底。
     */
    private fun fetchAudioNotes(room: JSONObject, audioId: String) {
        if (audioNotesPending || audioNotesCache.containsKey(audioId)) return
        val s = session ?: return
        val k = key ?: return
        audioNotesPending = true
        Thread {
            val result = runCatching { Api.jamAudioScore(s, k, audioId) }
            ui.post {
                audioNotesPending = false
                if (cloudAudioId != audioId) return@post
                val notes = result.getOrNull()?.optJSONObject("score")?.optJSONArray("notes")
                if (notes != null && notes.length() > 0) {
                    audioNotesCache[audioId] = notes
                    // 用户勾了定速就别换上 onset 谱；还没开奏才换，
                    // 正在演奏等下一次起播（epoch 变化）生效，不在中途换谱。
                    if (!Cfg.jamFixedBeat && room.optString("state") != "playing") {
                        activeNotes = notes
                        epochSeen = Int.MIN_VALUE
                        maybeSchedule(room, notes)
                    }
                    android.util.Log.i("JamActivity",
                        "onset score ready: ${notes.length()} notes")
                } else if (audioNotesTries++ < 8) {
                    ui.postDelayed({ fetchAudioNotes(room, audioId) }, 2000)
                }
            }
        }.start()
    }

    /** 定速 / 节奏变化切换后重算当前谱面。演奏中只换「下次起播」用的谱，不中途重排。 */
    private fun rebuildBeatNotes() {
        val room = lastRoom ?: return
        if (cloudAudioId.isEmpty()) return
        val fixed = beatNotes(room.optDouble("audioBpm", 110.0),
            room.optLong("audioDuration", 0))
        val notes = if (Cfg.jamFixedBeat) fixed else (audioNotesCache[cloudAudioId] ?: fixed)
        activeNotes = notes
        if (room.optString("state") == "playing") {
            toast(if (Cfg.jamFixedBeat) "已切换定速节奏，下次开奏生效" else "已切回节奏变化，下次开奏生效")
            return
        }
        epochSeen = Int.MIN_VALUE
        maybeSchedule(room, notes)
        updatePlayButton()
    }

    /** 云端曲目按 BPM 生成木鱼节拍：4/4 拍，每拍一击，每小节第一拍加重。 */
    private fun beatNotes(bpm: Double, durationMs: Long): JSONArray {
        val arr = JSONArray()
        val b = if (bpm in 40.0..220.0) bpm else 110.0
        val beat = 60000.0 / b
        val total = if (durationMs > 3000) durationMs else 180000L
        var t = 0.0
        var i = 0
        while (t < total - 600) {
            arr.put(JSONObject()
                .put("t", t.toLong())
                .put("p", 0)
                .put("v", if (i % 4 == 0) 108 else 68))
            t += beat
            i++
        }
        return arr
    }

    // ---------------- 云端曲目准备（下载 → 解码 → 按钮变亮） ----------------

    private fun switchAudio(room: JSONObject) {
        cloudAudioId = room.optString("audioId")
        cloudAudioName = room.optString("audioName")
        cloudAudioSize = room.optLong("audioSize")
        downloadSeq++                     // 作废上一首还没下完的任务
        audioNotesTries = 0
        audioNotesPending = false
        prepRunning = false
        lastPrepFailAt = 0
        audioPlayer.release()
        audioReady = false
        prepPct = 0
        if (cloudAudioId.isEmpty()) {
            audioReady = true
            llJamPrep.visibility = View.GONE
            return
        }
        llJamPrep.visibility = View.VISIBLE
        pbJamPrep.progress = 0
        tvJamPrepPct.text = "0%"
        tvJamPrepLabel.text = "正在把「$cloudAudioName」下载到本机…"
        startDownload(room)
    }

    private fun startDownload(room: JSONObject) {
        if (prepRunning) return
        val url = room.optString("audioUrl")
        if (url.isEmpty()) {
            tvJamPrepLabel.text = "下载地址无效，请让房主重新选曲"
            updatePlayButton()
            return
        }
        val songId = cloudAudioId
        val size = cloudAudioSize
        val seq = ++downloadSeq
        prepRunning = true
        val file = JamAudio.cacheFile(filesDir, songId, "audio")
        Thread {
            val ok = runCatching {
                JamAudio.download(url, file, size, { pct ->
                    ui.post {
                        if (seq != downloadSeq) return@post
                        prepPct = pct
                        pbJamPrep.progress = pct
                        tvJamPrepPct.text = "$pct%"
                        updatePlayButton()
                    }
                }, { seq != downloadSeq })
            }.getOrDefault(false)

            if (!ok) {
                ui.post {
                    if (seq != downloadSeq) return@post
                    prepRunning = false
                    lastPrepFailAt = SystemClock.elapsedRealtime()
                    tvJamPrepLabel.text = "下载失败，5 秒后自动重试…"
                    audioReady = false
                    updatePlayButton()
                }
                return@Thread
            }
            // 本地解码：MediaPlayer prepare + 挂这台手机的混响参数
            ui.post { tvJamPrepLabel.text = "正在本机解码与配置混响…"; pbJamPrep.progress = 100 }
            val loaded = runCatching { audioPlayer.load(file, mySlot) }.getOrDefault(false)
            ui.post {
                if (seq != downloadSeq) return@post
                prepRunning = false
                lastPrepFailAt = if (loaded) 0 else SystemClock.elapsedRealtime()
                audioReady = loaded
                pbJamPrep.progress = 100
                tvJamPrepPct.text = "100%"
                tvJamPrepLabel.text = if (loaded) "曲目就绪 · 点「开始合奏」"
                else "音频解码失败，换一首试试"
                updatePlayButton()
            }
        }.start()
    }

    /** 按钮只在「选好曲 + 本机准备好 + 是房主」时点亮。 */
    private fun updatePlayButton() {
        val room = lastRoom
        val scoreId = room?.optString("scoreId").orEmpty()
        val hasSource = cloudAudioId.isNotEmpty() || scoreId.isNotEmpty()
        val ready = if (cloudAudioId.isEmpty()) true else audioReady
        val state = room?.optString("state").orEmpty()
        val can = isHost && hasSource && ready
        chipPlay.isEnabled = can
        chipPlay.alpha = if (can) 1f else 0.4f
        chipPlay.text = when {
            !hasSource -> "选一首曲子"
            cloudAudioId.isNotEmpty() && !ready -> "准备中 $prepPct%"
            state == "playing" -> "暂 停"
            state == "paused" -> "继 续"
            else -> "开始合奏"
        }
        chipStop.isEnabled = isHost && hasSource
        chipStop.alpha = if (isHost && hasSource) 1f else 0.4f
    }

    private fun maybeSchedule(room: JSONObject, notes: JSONArray?) {
        val epoch = room.optInt("epoch", 0)
        if (epoch == epochSeen) return        // 这个纪元已经调度过，避免轮询叠加重复触发
        if (room.optString("state") == "playing" && !player.clockReady()) {
            return                            // 时钟未对表：不推进纪元，下一轮轮询重试
        }
        player.applyRoomState(room, notes)
        applyAudioRoom(room)
        epochSeen = epoch
    }

    /**
     * 合奏开场动画：房主点「开始合奏」后，全员按声部顺序（1 → 7）依次入场，
     * 每人「全屏入场特效 → 信息卡（皮肤 / 累计功德 / 段位）→ 木鱼滑进自己的宫格」，
     * 最后 3 秒大号数字倒计时，归零那一刻曲子正好开始 —— 与 PK 完全同一套节奏。
     *
     * 服务端 `jam.intro_lead_ms(n)` 按人数算出窗口（两人 5+3 秒，六人封顶 11+3 秒），
     * 这里直接拿 `startedAt - 服务端此刻` 当总时长，网络慢一点也演得完。
     * 暂停后恢复（positionMs > 0）不重播；同一 epoch 只播一次。
     */
    private fun maybePlayIntro(room: JSONObject, members: JSONArray) {
        if (room.optString("state") != "playing") {
            if (introRunning) cancelIntro()
            return
        }
        if (introRunning) return
        val epoch = room.optInt("epoch", 0)
        if (epoch == introEpoch) return
        if (room.optLong("positionMs", 0) > 0) { introEpoch = epoch; return }   // 续播不重演
        val startedAt = room.optLong("startedAt", 0)
        if (startedAt <= 0) return
        val remain = startedAt - player.serverNow()
        if (remain < 2500) { introEpoch = epoch; return }   // 拉得太晚，别演一半又被切断
        val n = members.length()
        if (n <= 0) return
        val seats = introSeats(n)
        if (seats.size < n) return                          // 还没量完布局，下一轮再来
        val list = ArrayList<RoomIntroView.Player>(n)
        for (i in 0 until n) {
            val m = members.optJSONObject(i) ?: continue
            list.add(RoomIntroView.Player(
                name = m.optString("username", "木鱼"),
                skinId = m.optString("skin", "skin_default"),
                effect = m.optString("entry", ""),
                merit = m.optLong("merit", 0L),
                rank = "木鱼学徒",
                isMe = m.optBoolean("isMe"),
                sceneKind = m.optString("sceneKind", "none")))
        }
        if (list.size != n) return
        introEpoch = epoch
        overlay.visibility = View.GONE
        // 席位保持可见但空着：动画把木鱼一个个演进来，落座后才交回 stage 画
        stage.fishHidden = true
        woodfish.alpha = 0f
        woodfish.isEnabled = false
        jamIntro.visibility = View.VISIBLE
        jamIntro.bringToFront()
        introRunning = true
        jamIntro.play(list, seats, remain) {
            jamIntro.visibility = View.GONE
            introRunning = false
            stage.fishHidden = false
            woodfish.alpha = 1f
            woodfish.isEnabled = true
        }
    }

    /**
     * 等候室界面：房间正在演奏时新来的人在这里等，不打断里面的人。
     * 服务端按「先来后到」补位；这里只负责把剩余时长、房内成员、队列顺序摆清楚。
     */
    private fun showWaiting(d: JSONObject) {
        waiting = true
        inRoom = false
        val room = d.optJSONObject("room") ?: JSONObject()
        roomCode = room.optString("code", roomCode)
        val remain = d.optLong("remainMs", 0L)
        val sec = (remain / 1000).coerceAtLeast(0)
        val mm = sec / 60
        val ss = sec % 60

        val members = d.optJSONArray("members") ?: JSONArray()
        val names = ArrayList<String>()
        for (i in 0 until members.length()) {
            val m = members.optJSONObject(i) ?: continue
            names.add(m.optString("username") + if (m.optBoolean("isHost")) "（房主）" else "")
        }
        val waits = d.optJSONArray("waiters") ?: JSONArray()
        val queue = StringBuilder()
        for (i in 0 until waits.length()) {
            val w = waits.optJSONObject(i) ?: continue
            queue.append("  ").append(w.optInt("position")).append(". ")
                .append(w.optString("username"))
                .append(if (w.optBoolean("isMe")) "（我）" else "").append('\n')
        }

        tvWaitTitle.text = "正在等候 · 第 ${d.optInt("position", 1)} 位"
        tvWaitBody.text = buildString {
            append("房间码  ").append(roomCode).append('\n')
            append("这首曲子还剩  ").append(String.format("%d:%02d", mm, ss)).append('\n')
            append("演奏结束会自动进来，不用重新加入\n\n")
            append("合奏室内（").append(names.size).append("/6）\n")
            if (names.isEmpty()) append("  —\n") else names.forEach { append("  ").append(it).append('\n') }
            append("\n等候队列\n")
            if (queue.isEmpty()) append("  —\n") else append(queue)
        }
        jamWaiting.visibility = View.VISIBLE
        overlay.visibility = View.GONE
        jamIntro.visibility = View.GONE
    }

    /** stage 的宫格几何换算到 intro 坐标系（两者同一窗口，只差一个屏幕偏移）。 */
    private fun introSeats(n: Int): List<RoomIntroView.Seat> {
        val parent = jamIntro.parent as? View ?: return emptyList()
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

    /** 云端音频与木鱼调度共用同一条服务端时间轴：epoch 变了才重新对齐。 */
    private fun applyAudioRoom(room: JSONObject) {
        if (cloudAudioId.isEmpty()) return
        when (room.optString("state")) {
            "playing" -> {
                if (!audioReady) return
                audioPlayer.startAt(
                    room.optLong("startedAt", 0),
                    room.optLong("positionMs", 0),
                    { player.serverNow() },
                    myVel
                )
            }
            "paused" -> audioPlayer.pause()
            else -> audioPlayer.stop()
        }
    }

    /**
     * 异步混响只在 4 人以上生效：人少时七台设备的错位余响听着像拖拍，
     * 反而糊。用户可在界面手动关掉，但人数不足时即使勾着也不会启用。
     */
    private fun applyReverbPolicy(count: Int) {
        memberCount = count
        val want = Cfg.jamReverb
        val effective = want && count >= 4
        player.setReverbEnabled(effective)
        audioPlayer.setReverbEnabled(effective)
        updatingReverbUi = true
        if (cbReverb.isChecked != want) cbReverb.isChecked = want
        cbReverb.text = "混响"
        updatingReverbUi = false
    }

    private fun fetchScore(scoreId: String, onDone: (JSONArray) -> Unit) {
        scoreCache[scoreId]?.let { onDone(it); return }
        val s = session ?: return; val k = key ?: return
        Thread {
            runCatching { Api.jamScore(s, k, scoreId) }
                .onSuccess { d ->
                    val notes = d.optJSONObject("score")?.optJSONArray("notes") ?: JSONArray()
                    scoreCache[scoreId] = notes
                    ui.post { onDone(notes) }
                }
                .onFailure { e -> ui.post { toast(errMsg(e)) } }
        }.start()
    }

    private fun renderMembers(members: JSONArray, hostName: String) {
        llMembers.removeAllViews()
        val seats = ArrayList<RoomStageView.Seat>()
        for (i in 0 until members.length()) {
            val m = members.optJSONObject(i) ?: continue
            seats.add(RoomStageView.Seat(
                uid = m.optLong("uid"), name = m.optString("username"),
                skinId = m.optString("skin", "skin_default"),
                slot = m.optInt("slot"), isMe = m.optBoolean("isMe"),
                effect = m.optString("entry", "")))
            val tv = TextView(this).apply {
                val who = m.optString("username") +
                    (if (m.optBoolean("isHost")) "（房主）" else "") +
                    (if (m.optBoolean("isMe")) " · 我" else "")
                text = "$who —— 声部${m.optInt("slot") + 1} · " +
                    partLabel(m.optInt("pitch"), m.optDouble("vel", 1.0))
                setTextColor(if (m.optBoolean("isMe")) 0xFFE3B661.toInt() else 0xFF93826C.toInt())
                textSize = 11f
                maxLines = 1
                ellipsize = android.text.TextUtils.TruncateAt.END
                setPadding(0, (2 * resources.displayMetrics.density).toInt(), 0,
                    (2 * resources.displayMetrics.density).toInt())
            }
            llMembers.addView(tv)
        }
        stage.submit(seats)
    }

    // ---------------- 曲库 ----------------

    private fun searchScores() {
        val s = session ?: return; val k = key ?: return
        val q = etScoreQuery.text.toString().trim()
        chipSearch.isEnabled = false
        Thread {
            // 内置谱 + 云端曲库一起搜：房主看到的是一张合并的曲库
            val builtin = runCatching { Api.jamScores(s, k, q) }.getOrNull()
            val cloud = runCatching { Api.jamLibrary(s, k, q, 0, 30) }.getOrNull()
            ui.post {
                chipSearch.isEnabled = true
                renderScores(
                    builtin?.optJSONArray("scores") ?: JSONArray(),
                    cloud?.optJSONArray("songs") ?: JSONArray(),
                    cloud?.optInt("total", 0) ?: 0
                )
            }
        }.start()
    }

    private fun renderScores(scores: JSONArray, cloud: JSONArray, cloudTotal: Int) {
        llScores.removeAllViews()
        if (scores.length() == 0 && cloud.length() == 0) {
            addScoreRow("没有找到匹配的曲目", null, "", muted = true)
            return
        }
        for (i in 0 until scores.length()) {
            val sc = scores.optJSONObject(i) ?: continue
            val id = sc.optString("id")
            val name = sc.optString("name")
            val dur = sc.optInt("duration")
            val meta = "内置 · %d 秒 · %d 击 · %d BPM".format(
                dur / 1000, sc.optInt("noteCount"), sc.optInt("bpm"))
            addScoreRow(name, id, meta)
        }
        if (cloud.length() > 0) {
            addScoreRow("云端曲库 · 共 $cloudTotal 首（选中后需下载到本机）", null, "", muted = true)
            for (i in 0 until cloud.length()) {
                val song = cloud.optJSONObject(i) ?: continue
                val id = song.optString("id")
                val title = listOf(song.optString("artist"), song.optString("title"))
                    .filter { it.isNotBlank() }.joinToString(" - ")
                val mb = song.optLong("size") / 1048576.0
                addScoreRow(title.ifBlank { "未命名曲目" }, null,
                    "云端 · %.1f MB · %s".format(mb, song.optString("ext").uppercase()),
                    audioId = id)
            }
        }
    }

    private fun addScoreRow(title: String, scoreId: String?, meta: String,
                            muted: Boolean = false, audioId: String? = null) {
        val tv = TextView(this).apply {
            text = if (meta.isNotEmpty()) "$title   ·   $meta" else title
            setTextColor(if (muted) 0xFF7A6B57.toInt() else 0xFFEAE0D1.toInt())
            textSize = if (muted) 11f else 13f
            val pad = (10 * resources.displayMetrics.density).toInt()
            setPadding(pad, pad / 2, pad, pad / 2)
            if (scoreId != null) {
                val sId = scoreId
                setOnClickListener {
                    if (!isHost) {
                        toast("只有房主能选曲")
                        return@setOnClickListener
                    }
                    selectScore(sId)
                }
            } else if (audioId != null) {
                val aId = audioId
                setOnClickListener {
                    if (!isHost) {
                        toast("只有房主能选曲")
                        return@setOnClickListener
                    }
                    selectAudio(aId)
                }
            }
        }
        llScores.addView(tv)
    }

    private fun selectAudio(audioId: String) {
        val s = session ?: return; val k = key ?: return
        Thread {
            runCatching { Api.jamSelectAudio(s, k, audioId) }
                .onSuccess { ui.post { toast("已选云端曲目，各端开始下载…") } }
                .onFailure { e -> ui.post { toast(errMsg(e)) } }
        }.start()
    }

    private fun selectScore(scoreId: String) {
        val s = session ?: return; val k = key ?: return
        Thread {
            runCatching { Api.jamSelect(s, k, scoreId) }
                .onSuccess { ui.post { toast("已选曲，全员就位后点「开奏」") } }
                .onFailure { e -> ui.post { toast(errMsg(e)) } }
        }.start()
    }

    // ---------------- 播放控制 ----------------

    private fun onPlayClicked() {
        if (!isHost) { toast("只有房主能控制播放"); return }
        val s = session ?: return; val k = key ?: return
        // 播放/暂停的语义由服务端状态机决定：idle/paused → play；playing → pause
        // 这里统一调 play；若在演奏中先 pause。
        Thread {
            val st = runCatching { Api.jamState(s, k) }
            val playing = st.getOrNull()?.optJSONObject("room")?.optString("state") == "playing"
            val result = if (playing) runCatching { Api.jamPause(s, k) }
                         else runCatching { Api.jamPlay(s, k) }
            ui.post {
                result.onSuccess { /* 轮询会带出新状态 */ }
                    .onFailure { e -> toast(errMsg(e)) }
            }
        }.start()
    }

    private fun onStopClicked() {
        if (!isHost) { toast("只有房主能控制播放"); return }
        val s = session ?: return; val k = key ?: return
        Thread {
            runCatching { Api.jamStop(s, k) }
                .onFailure { e -> ui.post { toast(errMsg(e)) } }
        }.start()
    }

    // ---------------- 离开 ----------------

    private fun confirmLeave() {
        MaterialAlertDialogBuilder(this)
            .setTitle("退出合奏")
            .setMessage(if (isHost) "你是房主，退出后房主会移交给最早的成员。"
                else "退出后可以再用房间码加入。")
            .setNegativeButton("留下", null)
            .setPositiveButton("退出") { d, _ ->
                d.dismiss()
                leaveRoom()
                finish()
            }
            .show()
    }

    private fun leaveRoom() {
        inRoom = false
        player.cancelAll()
        downloadSeq++
        audioPlayer.stop()
        audioPlayer.release()
        val s = session; val k = key
        if (s != null && k != null) {
            Thread { runCatching { Api.jamLeave(s, k) } }.start()
        }
    }

    // ---------------- 杂项 ----------------

    private fun busy(chip: TextView, body: () -> Unit) {
        chip.isEnabled = false
        body()
        chip.isEnabled = true
    }

    private fun errMsg(e: Throwable): String = (e as? ApiException)?.message ?: "网络异常，稍后再试"

    private fun toast(msg: String) = Toast.makeText(this, msg, Toast.LENGTH_SHORT).show()
}
