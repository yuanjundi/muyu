package com.muyu.woodfish.net

import android.media.AudioAttributes
import android.media.MediaPlayer
import android.media.audiofx.EnvironmentalReverb
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import com.muyu.woodfish.core.Cfg
import java.io.File
import java.net.URL
import javax.net.ssl.HttpsURLConnection

/**
 * 合奏的「云端曲库 → 手机本地」链路。
 *
 * 一首歌只下载一次：下完放 filesDir/jam_audio/<id>.<ext>，之后同房间再开奏
 * 直接命中缓存。下载进度喂给准备界面的进度条，进度没走完「开始合奏」是灰的。
 *
 * 播放用 MediaPlayer，混响用 EnvironmentalReverb 挂在**它自己的 audio session**
 * 上（不是全局输出混音）——每台手机一套独立参数，7 台设备的尾音彼此错开，
 * 就是「异步混响」：同一首歌，七个不同的房间。
 */
object JamAudio {

    private const val CHUNK = 64 * 1024

    fun cacheDir(base: File): File = File(base, "jam_audio").apply { mkdirs() }

    fun cacheFile(base: File, songId: String, ext: String): File {
        val safe = songId.replace(Regex("[^A-Za-z0-9]"), "").take(32)
        val e = ext.lowercase().ifEmpty { "mp3" }
        return File(cacheDir(base), "$safe.$e")
    }

    /**
     * 下载（HTTP Range 断点续传）。返回是否完整落盘。
     * @param expectedSize 服务端给的字节数；0 表示未知，按实际下载量算
     */
    fun download(
        url: String,
        dest: File,
        expectedSize: Long,
        onProgress: (Int) -> Unit,
        cancelled: () -> Boolean
    ): Boolean {
        var existing = if (dest.isFile) dest.length() else 0L
        if (expectedSize > 0 && existing == expectedSize) {
            onProgress(100)
            return true
        }
        if (expectedSize > 0 && existing > expectedSize) {
            dest.delete()
            existing = 0
        }
        val total = if (expectedSize > 0) expectedSize else 0L
        val conn = (URL(Cfg.serverUrl + url).openConnection() as HttpsURLConnection).apply {
            sslSocketFactory = Api.sslSocketFactory()
            connectTimeout = 8000
            readTimeout = 20000
            instanceFollowRedirects = false
            useCaches = false
            setRequestProperty("Connection", "close")
            if (existing > 0) setRequestProperty("Range", "bytes=$existing-")
        }
        try {
            val status = conn.responseCode
            if (status != 200 && status != 206) {
                throw java.io.IOException("下载失败（$status）")
            }
            if (status == 200) existing = 0          // 服务端不支持续传，从头来
            val contentLength = conn.contentLengthLong
            val size = when {
                total > 0 -> total
                contentLength > 0 -> existing + contentLength
                else -> 0L
            }
            var done = existing
            var lastPct = -1
            var lastAt = 0L
            conn.inputStream.use { input ->
                java.io.FileOutputStream(dest, existing > 0).use { out ->
                    val buf = ByteArray(CHUNK)
                    while (true) {
                        if (cancelled()) return false
                        val n = input.read(buf)
                        if (n <= 0) break
                        out.write(buf, 0, n)
                        done += n
                        if (size > 0) {
                            val pct = ((done * 100) / size).toInt().coerceIn(0, 99)
                            val now = SystemClock.elapsedRealtime()
                            if (pct != lastPct && now - lastAt > 120) {
                                lastPct = pct
                                lastAt = now
                                onProgress(pct)
                            }
                        }
                    }
                    out.flush()
                }
            }
            val ok = size <= 0 || dest.length() == size
            if (ok) onProgress(100)
            return ok
        } finally {
            conn.disconnect()
        }
    }
}

/**
 * 云端曲库音频播放器：预加载 → 按服务端绝对时刻起播 → 挂本机混响。
 *
 * 同步思路与 JamPlayer 一致：所有设备锚定 startedAt（服务端毫秒），
 * 这里用调用方给的 serverNow() 换算本地延时，提前 40ms 调 start 补偿
 * MediaPlayer 的起播延迟。误差在几十毫秒量级，加上各端混响不同，
 * 听感上是「几个人在同一个大厅里合奏」，而不是机械对齐。
 */
class JamAudioPlayer {

    private val handler = Handler(Looper.getMainLooper())
    private var mp: MediaPlayer? = null
    private var reverb: EnvironmentalReverb? = null
    private var pending: Runnable? = null

    /** 异步混响总开关（4 人以下自动关，用户也可以手动关） */
    @Volatile
    private var reverbOn: Boolean = true

    /** 原曲开关：关掉只留木鱼声（MediaPlayer 静音，不打断时间轴） */
    @Volatile
    private var originalOn: Boolean = true
    private var baseVolume = 1.0f

    val reverbEnabled: Boolean get() = reverbOn

    var durationMs: Long = 0L
        private set

    fun setReverbEnabled(on: Boolean) {
        reverbOn = on
        runCatching { reverb?.setEnabled(on) }
    }

    fun setOriginalEnabled(on: Boolean) {
        originalOn = on
        applyVolume()
    }

    private fun applyVolume() {
        val v = if (originalOn) baseVolume else 0f
        runCatching { mp?.setVolume(v, v) }
    }

    /** 预加载（后台线程调）。slot 决定这套混响的房间参数。 */
    fun load(file: File, slot: Int): Boolean {
        release()
        val player = MediaPlayer()
        return try {
            player.setAudioAttributes(
                AudioAttributes.Builder()
                    .setUsage(AudioAttributes.USAGE_MEDIA)
                    .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC)
                    .build()
            )
            player.setDataSource(file.absolutePath)
            player.prepare()
            player.setOnCompletionListener { /* 服务端会到点收尾，这里只静音 */ }
            mp = player
            durationMs = player.duration.toLong()
            applyVolume()
            if (reverbEnabled) attachReverb(player.audioSessionId, slot)
            true
        } catch (e: Exception) {
            android.util.Log.w("JamAudio", "load failed: ${e.message}")
            runCatching { player.release() }
            false
        }
    }

    /**
     * 每台设备一个「房间」：衰减时间、湿度、反射密度都不同。
     * 七台手机叠在一起，尾音自然散开——这就是异步混响。
     */
    private fun attachReverb(sessionId: Int, slot: Int) {
        val decay = intArrayOf(800, 1400, 2100, 2900, 3800, 4800, 6000)
        val wet = intArrayOf(-1500, -1250, -1050, -900, -750, -620, -520)
        val room = intArrayOf(-2200, -1900, -1650, -1450, -1250, -1100, -950)
        val i = slot.coerceIn(0, 6)
        runCatching {
            val rv = EnvironmentalReverb(0, sessionId)
            rv.decayTime = decay[i]
            rv.decayHFRatio = (700 - i * 40).toShort()
            rv.reverbLevel = wet[i].toShort()
            rv.reverbDelay = 40 + i * 8
            rv.roomLevel = room[i].toShort()
            rv.roomHFLevel = (-600).toShort()
            rv.reflectionsLevel = (-1800).toShort()
            rv.reflectionsDelay = 18 + i * 6
            rv.diffusion = (600 + i * 45).coerceAtMost(1000).toShort()
            rv.density = (800 + i * 25).coerceAtMost(1000).toShort()
            rv.setEnabled(true)
            reverb = rv
        }.onFailure { android.util.Log.w("JamAudio", "reverb unavailable: ${it.message}") }
    }

    /**
     * 在服务端时刻 [serverStartedAt] 起播，从曲内 [offsetMs] 开始。
     * @param volume 声部力度（0.05~1.0），各端音量分层
     */
    fun startAt(serverStartedAt: Long, offsetMs: Long, serverNow: () -> Long, volume: Float) {
        val player = mp ?: return
        cancelPending()
        baseVolume = volume.coerceIn(0.05f, 1f)
        runCatching {
            player.seekTo(offsetMs.coerceAtLeast(0).toInt())
            applyVolume()
        }
        val delay = serverStartedAt - serverNow() - 40L
        if (delay <= 0) {
            // 已经过了起播点：从头补播会明显错位，直接从对应进度切进去
            val catchUp = (-delay).coerceAtLeast(0)
            runCatching {
                player.seekTo((offsetMs + catchUp).coerceAtLeast(0).toInt())
                player.start()
            }
            return
        }
        val r = Runnable { runCatching { mp?.start() } }
        pending = r
        handler.postDelayed(r, delay)
    }

    fun pause() {
        cancelPending()
        runCatching { if (mp?.isPlaying == true) mp?.pause() }
    }

    fun stop() {
        cancelPending()
        runCatching {
            mp?.let {
                if (it.isPlaying) it.stop()
                it.seekTo(0)
            }
        }
    }

    fun release() {
        cancelPending()
        runCatching { reverb?.release() }
        reverb = null
        runCatching { mp?.release() }
        mp = null
        durationMs = 0
    }

    private fun cancelPending() {
        pending?.let { handler.removeCallbacks(it) }
        pending = null
    }
}
