package com.muyu.woodfish.core

import android.media.SoundPool
import android.os.Handler
import android.os.SystemClock
import com.muyu.woodfish.net.Api
import org.json.JSONArray
import org.json.JSONObject
import kotlin.math.pow

/**
 * 多人合奏演奏引擎。
 *
 * 同步模型（与服务端 jam.py 的约定一一对应）：
 *  - 服务端是唯一时钟权威。房主点播放后服务端记 startedAt（绝对毫秒），
 *    每个音符的服务端播放时刻 = startedAt + note.t。
 *  - 本引擎用 NTP 四时间戳法（/jam/clock）多次采样估算「服务端毫秒 − 本地
 *    elapsedRealtime」的偏差 offset，把绝对时刻换算成本地触发时刻——
 *    所有设备锚定同一条时间轴，进度、节奏与敲击时机天然一致。
 *  - epoch 变化（选曲/播放/暂停/停止/成员变动）即取消全部未触发调度并重排。
 *
 * 音色：
 *  - 音调：SoundPool 的 rate = 2^((谱面音高 + 声部偏移)/12)，不同设备被分配
 *    不同声部（服务端 PARTS 表），合奏形成高低声部层次；
 *  - 力度：音量 = 音符力度/127 × 声部力度系数；谱面强拍自动重音；
 *  - 混响：**异步混响**——每一声木鱼自己挂 3 条逐渐衰减、轻微走音的延时回声，
 *    延迟时间按声部（slot）整体错开，7 台手机的余响互相错过而不是整齐叠在一起。
 *    这样听到的是一层散开的厅堂尾音，而不是所有设备同时「嗡」一下的同步混响。
 */
class JamPlayer(
    private val soundPool: SoundPool,
    private val soundIds: IntArray,
    private val ui: Handler,
    private val onStrike: (volume: Float) -> Unit,   // 敲击动画回调（主线程）
) {

    private var offsetMs = 0L                    // serverMs - elapsedRealtime
    private var offsetReady = false
    private var bestRtt = Long.MAX_VALUE

    @Volatile private var myPitch = 0
    @Volatile private var myVel = 1.0f
    @Volatile private var mySlot = 0

    private var epochSeen = Int.MIN_VALUE
    private val pending = mutableListOf<Runnable>()

    /** 异步混响开关：人少时七台手机的错位回声听起来像「拖拍」，
     *  所以默认只在 4 人以上开启；用户也可以在合奏页手动勾选/取消。 */
    @Volatile private var reverbOn = true

    fun setReverbEnabled(on: Boolean) {
        reverbOn = on
    }

    /** 异步混响的每条回声：(基准延迟 ms, 音量系数, 变调系数)。
     *  三条错开、逐条衰减、轻微走音，模拟厅堂里的多次反射。 */
    private val echoTaps = arrayOf(
        Triple(56L, 0.30f, 0.9965f),
        Triple(123L, 0.17f, 0.9925f),
        Triple(215L, 0.09f, 0.9885f),
    )

    fun setPart(slot: Int, pitch: Int, vel: Float) {
        mySlot = slot
        myPitch = pitch
        myVel = vel
        android.util.Log.i("JamPlayer",
            "part slot=$slot pitch=$pitch vel=$vel echoShift=${slot * 11}ms taps=${echoTaps.size}")
    }

    /** NTP 采样一次。多调几次取 RTT 最小的样本，偏差最可信。 */
    fun syncClock(session: Session, key: IdentityKey, onDone: (() -> Unit)? = null) {
        Thread {
            val t0 = SystemClock.elapsedRealtime()
            val result = runCatching { Api.jamClock(session, key) }
            val t3 = SystemClock.elapsedRealtime()
            result.onSuccess { d ->
                val srv = d.optLong("srvMs", 0)
                if (srv > 0) {
                    val rtt = t3 - t0
                    if (rtt < bestRtt) {
                        bestRtt = rtt
                        offsetMs = srv - (t0 + t3) / 2
                        offsetReady = true
                    }
                }
            }
            if (onDone != null) ui.post { onDone() }
        }.start()
    }

    /** 当前服务端毫秒时间（未同步过时返回 0）。 */
    fun serverNow(): Long =
        if (offsetReady) SystemClock.elapsedRealtime() + offsetMs else 0L

    fun clockReady(): Boolean = offsetReady

    /**
     * 应用房间状态。epoch 变化会先清掉旧调度；playing 才排音符。
     * @param notes 谱面音符数组 [{t,p,v}]；state 为 playing 时必须已拿到谱子
     */
    fun applyRoomState(room: JSONObject, notes: JSONArray?) {
        val epoch = room.optInt("epoch", 0)
        if (epoch != epochSeen) {
            cancelAll()
            epochSeen = epoch
        }
        val state = room.optString("state")
        if (state != "playing") return
        if (notes == null || notes.length() == 0) return
        val startedAt = room.optLong("startedAt", 0)
        if (startedAt <= 0) return
        scheduleFrom(startedAt, notes)
    }

    private fun scheduleFrom(startedAt: Long, notes: JSONArray) {
        if (!offsetReady) {
            android.util.Log.w("JamPlayer", "schedule skipped: clock not ready")
            return
        }
        val nowLocal = SystemClock.elapsedRealtime()
        for (i in 0 until notes.length()) {
            val n = notes.optJSONObject(i) ?: continue
            val atServer = startedAt + n.optLong("t", 0)
            val localAt = atServer - offsetMs          // 换算成本地 elapsedRealtime
            val delay = localAt - nowLocal
            if (delay < -180) continue                 // 已过很久的音符跳过
            val runnable = Runnable { strikeNote(n) }
            pending.add(runnable)
            if (delay <= 0) {
                runnable.run()                         // 刚过的音符立即补上
            } else {
                ui.postDelayed(runnable, delay)
            }
        }
    }

    private fun strikeNote(n: JSONObject) {
        val sid = soundIds.getOrNull(soundIndexProvider().coerceIn(0, soundIds.size - 1)) ?: return
        val raw = n.optInt("p", 0) + myPitch
        val semis = foldOctave(raw)
        if (semis != raw) {
            android.util.Log.i("JamPlayer", "octave folded: $raw -> $semis (pitch=$myPitch)")
        }
        val rate = (2.0.pow(semis / 12.0) * soundRateProvider()).toFloat().coerceIn(0.5f, 2.0f)
        val vol = (n.optInt("v", 90) / 127f) * myVel
        val v = vol.coerceIn(0.05f, 1.0f)
        soundPool.play(sid, v, v, 1, 0, rate)
        onStrike(v)
        scheduleEchoes(sid, v, rate)
    }

    /**
     * 异步混响：这一声木鱼自己带三条延时回声，延迟/走音按声部整体错开，
     * 每台手机的余响落在不同时刻，合起来是一层散开的尾音，而不是齐刷刷的同步混响。
     * 回声只出声、不触发敲击动画，也不计入任何计数。
     */
    private fun scheduleEchoes(sid: Int, vol: Float, rate: Float) {
        if (!reverbOn) return
        val slotShift = mySlot * 11L
        for ((i, tap) in echoTaps.withIndex()) {
            val (base, gain, detune) = tap
            val delay = base + slotShift + i * (mySlot * 4L)
            val g = (vol * gain).coerceIn(0.02f, 0.55f)
            val r = Runnable {
                soundPool.play(sid, g, g, 1, 0,
                    (rate * detune).coerceIn(0.5f, 2.0f))
            }
            pending.add(r)
            ui.postDelayed(r, delay)
        }
    }

    /**
     * 声部预案：SoundPool 的 rate 有效范围是 0.5~2.0（±12 半音）。
     * 低八度声部（-12）遇到谱面低音（如两只老虎 -5）、高八度声部（+12）
     * 遇到谱面高音时会越界 —— 把整体音高折叠一个八度，音程关系保持不变，
     * 保证每个声部、每首曲子的每一击都在可发声范围内。
     */
    private fun foldOctave(semis: Int): Int {
        var s = semis
        while (s > 12) s -= 12
        while (s < -12) s += 12
        return s
    }

    /** 用户选的木鱼音色（与主界面一致），JamActivity 构造时注入。 */
    var soundIndexProvider: () -> Int = { 0 }

    /** 2.0.0 商店音色可能带变调（如马年铃鼓），与谱面/声部的 rate 相乘。 */
    var soundRateProvider: () -> Float = { 1f }

    fun cancelAll() {
        pending.forEach { ui.removeCallbacks(it) }
        pending.clear()
    }

    fun release() {
        cancelAll()
    }

    /** 演奏信息给 UI 显示用：声部描述（如「+7 半音 · 力度 70%」）。 */
    fun partLabel(): String =
        "音调 ${if (myPitch >= 0) "+$myPitch" else "$myPitch"} · 力度 ${(myVel * 100).toInt()}%"
}
