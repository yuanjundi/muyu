package com.muyu.woodfish.core

import android.content.Context
import android.media.AudioAttributes
import android.media.SoundPool
import com.muyu.woodfish.R

/**
 * 2.1.0 音色资源表：主界面敲击、合奏演奏、商店试听三处共用同一份索引。
 *
 * 之前三处各自写了一遍 soundPool.load 顺序，加新音色时只要漏改一处，
 * 「商店里听的」和「实际敲的」就对不上。现在只在这里定义一次。
 *
 * 索引必须与 server/shop.py 里 CATALOG 的 "index" 字段一一对应。
 */
object SoundBank {

    /** 音色顺序 = 商品目录的 index 0..8，改动时两边都要同步。 */
    val resIds = intArrayOf(
        R.raw.wood_tanmu,     // 0 老檀木
        R.raw.wood_zaomu,     // 1 枣木
        R.raw.wood_tongmu,    // 2 桐木
        R.raw.wood_nanmu,     // 3 楠木
        R.raw.wood_glass,     // 4 玻璃清音
        R.raw.wood_bamboo,    // 5 竹简脆响
        R.raw.wood_taiko,     // 6 太鼓重音
        R.raw.wood_marimba,   // 7 马林巴
        R.raw.wood_block      // 8 方块积木
    )

    /** 供本地模式（未登录）使用的旧名字表，索引与 resIds 对齐。 */
    val localNames = listOf(
        "老檀木", "枣木", "桐木", "楠木",
        "玻璃清音", "竹简脆响", "太鼓重音", "马林巴", "方块积木"
    )

    fun buildPool(): SoundPool = SoundPool.Builder()
        .setMaxStreams(8)
        .setAudioAttributes(
            AudioAttributes.Builder()
                .setUsage(AudioAttributes.USAGE_GAME)
                .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                .build())
        .build()

    /** 载入全部音色，返回可播放的 id 数组。 */
    fun load(ctx: Context, pool: SoundPool): IntArray =
        IntArray(resIds.size) { pool.load(ctx, resIds[it], 1) }
}
