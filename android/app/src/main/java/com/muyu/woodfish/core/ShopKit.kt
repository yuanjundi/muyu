package com.muyu.woodfish.core

import org.json.JSONObject

/**
 * 2.0.0 装扮商店的客户端映射层。
 * 服务端是唯一权威（拥有/装备/金币），这里只负责把 itemId 翻译成现有播放/祝福/字体/绘制逻辑
 * 能用的索引与调色板。离线时按本地缓存的装备继续显示，不阻塞敲木鱼。
 *
 * 2.1.0：商品目录扩到 60+ 件，同时补上「预览」能力所需的字段
 * （调色板 / 纹样 / 音色索引与变调 / 祝福主题索引 / 字体样式索引 / 入场特效名）。
 */
object ShopKit {

    data class Item(
        val id: String, val cat: String, val name: String, val price: Int,
        val desc: String, val owned: Boolean,
        val palette: List<String>, val accent: String, val motif: String,
        val effect: String, val soundIndex: Int, val soundRate: Float,
        val blessIndex: Int, val styleIndex: Int, val sceneKind: String
    )

    data class State(
        val coins: Int, val taps: Int, val progress: Int, val internal: Boolean,
        val equipped: Map<String, String>, val items: List<Item>
    ) {
        fun item(id: String?): Item? = items.firstOrNull { it.id == id }
        fun equippedItem(cat: String): Item? = item(equipped[cat])
    }

    /** 本地外观表：房间事件只带 itemId，收到后直接按这张表画，不用再问服务器。 */
    private val SKINS = mapOf(
        "skin_default" to Skin("#A86B36", "#7E4A22", "#532C13", "#261305", "#F0C98A", ""),
        "skin_panda" to Skin("#FAF7EF", "#D7D2C6", "#3A3A3A", "#171717", "#7FBF6A", "panda"),
        "skin_horse" to Skin("#F0924B", "#D45234", "#932716", "#4A1006", "#FFD183", "horse"),
        "skin_frog" to Skin("#A3D96B", "#5FAE48", "#2E7A39", "#154522", "#F6E56C", "frog"),
        "skin_star" to Skin("#7FA6F5", "#495FC4", "#2B337E", "#12144A", "#FFF1A8", "star"),
        "skin_dragon" to Skin("#6FD6C2", "#2D9DA4", "#145C7A", "#082A4A", "#F2D99B", "dragon"),
        "skin_gold" to Skin("#FFE28A", "#E8B94A", "#B77A21", "#6E430D", "#FFF6C8", "gold"),
        // 2.1.0 新增
        "skin_cat" to Skin("#F7C173", "#D99246", "#A85F27", "#5C2F0E", "#FFE07A", "cat"),
        "skin_celadon" to Skin("#D9EFE4", "#9EC9B8", "#5E9A88", "#274E45", "#EAF7F0", "celadon"),
        "skin_cream" to Skin("#FCEFD8", "#E7C79C", "#B98F5C", "#6A4A26", "#FF8FA3", "cream"),
        "skin_bamboo" to Skin("#CBE58C", "#8FBC53", "#558C31", "#245016", "#EAF7C4", "bamboo"),
        "skin_koi" to Skin("#F6B08A", "#DE6A43", "#9E2F1E", "#4E100A", "#FFF0D8", "koi"),
        "skin_cyber" to Skin("#5A6BE0", "#3B45A8", "#222A6B", "#0C1030", "#48E8FF", "cyber"),
        "skin_aurora" to Skin("#B6E6D6", "#6FC3A9", "#3E8A7C", "#16403C", "#C7A6FF", "aurora"),
        "skin_gilded" to Skin("#F2D89A", "#C79A45", "#8A5A18", "#3E2708", "#FFF3CE", "gilded")
    )
    private data class Skin(val c0: String, val c1: String, val c2: String,
                            val c3: String, val accent: String, val motif: String)

    /** 音色索引 = SoundBank.resIds 的下标，变调 rate 用来区分同源不同调。 */
    private val SOUND = mapOf(
        "sound_default" to Pair(0, 1.0f), "sound_bamboo" to Pair(1, 1.0f),
        "sound_bell" to Pair(2, 1.0f), "sound_electro" to Pair(3, 0.94f),
        "sound_horsebell" to Pair(2, 1.26f),
        // 2.1.0 新增
        "sound_glass" to Pair(4, 1.0f), "sound_zhujian" to Pair(5, 1.0f),
        "sound_taiko" to Pair(6, 1.0f), "sound_marimba" to Pair(7, 1.0f),
        "sound_block" to Pair(8, 1.0f), "sound_horse_gallop" to Pair(6, 1.38f)
    )

    /** 祝福主题索引 = Blessings.sets 的下标。 */
    private val BLESS = mapOf(
        "bless_default" to 0, "bless_wealth" to 1, "bless_exam" to 2,
        "bless_zen" to 3, "bless_horse" to 5,
        // 2.1.0 新增
        "bless_love" to 6, "bless_family" to 7, "bless_health" to 8,
        "bless_travel" to 9, "bless_friend" to 10, "bless_dream" to 11,
        "bless_catyear" to 12
    )

    /** 字体样式索引 = Styles.all 的下标。 */
    private val STYLE = mapOf(
        "font_default" to 0, "font_kai" to 1, "font_round" to 5, "font_seal" to 4,
        // 2.1.0 新增
        "font_neon" to 3, "font_red" to 1, "font_ink" to 2, "font_white" to 5,
        "font_round2" to 6, "font_pen" to 7
    )

    /** 入场特效名 = SkinArt.drawEntry 认识的 kind。 */
    private val ENTRY = mapOf(
        "entry_none" to "", "entry_petal" to "petal", "entry_seal" to "seal",
        "entry_horse" to "horse", "entry_gold" to "gold", "entry_firework" to "firework",
        // 2.1.0 新增
        "entry_lantern" to "lantern", "entry_sakura" to "sakura",
        "entry_ribbon" to "ribbon", "entry_snow" to "snow",
        "entry_rainbow" to "rainbow", "entry_dragon" to "dragoncloud"
    )

    fun palette(id: String?): List<String> {
        val s = SKINS[id] ?: SKINS.getValue("skin_default")
        return listOf(s.c0, s.c1, s.c2, s.c3)
    }

    fun accent(id: String?): String = (SKINS[id] ?: SKINS.getValue("skin_default")).accent
    fun motif(id: String?): String = (SKINS[id] ?: SKINS.getValue("skin_default")).motif
    fun entryEffect(id: String?): String = ENTRY[id] ?: ""
    fun soundIndex(id: String?): Int = SOUND[id]?.first ?: 0
    fun soundRate(id: String?): Float = SOUND[id]?.second ?: 1f
    fun blessIndex(id: String?): Int = BLESS[id] ?: 0
    fun styleIndex(id: String?): Int = STYLE[id] ?: 0

    fun parse(d: JSONObject): State {
        val eq = HashMap<String, String>()
        d.optJSONObject("equipped")?.let { e ->
            for (k in listOf("skin", "sound", "bless", "font", "entry", "scene")) {
                eq[k] = e.optString(k, "")
            }
        }
        val items = ArrayList<Item>()
        val arr = d.optJSONArray("items")
        if (arr != null) for (i in 0 until arr.length()) {
            val o = arr.optJSONObject(i) ?: continue
            val id = o.optString("id")
            if (id.isEmpty()) continue
            // 服务端下发的预览字段优先，本地表兜底（老服务端只发 id 时也能画）
            val srvPalette = o.optJSONArray("palette")
            val palette = if (srvPalette != null && srvPalette.length() >= 4) {
                (0 until srvPalette.length()).map { srvPalette.optString(it, "") }
                    .filter { it.isNotEmpty() }
            } else SKINS[id]?.let { listOf(it.c0, it.c1, it.c2, it.c3) } ?: emptyList()
            items.add(Item(
                id = id, cat = o.optString("cat"), name = o.optString("name"),
                price = o.optInt("price"), desc = o.optString("desc"),
                owned = o.optBoolean("owned"),
                palette = palette,
                accent = o.optString("accent").ifEmpty { SKINS[id]?.accent ?: "" },
                motif = o.optString("motif").ifEmpty { SKINS[id]?.motif ?: "" },
                effect = if (o.has("effect")) o.optString("effect") else (ENTRY[id] ?: ""),
                soundIndex = if (o.has("soundIndex")) o.optInt("soundIndex")
                    else (SOUND[id]?.first ?: 0),
                soundRate = if (o.has("soundRate")) o.optDouble("soundRate", 1.0).toFloat()
                    else (SOUND[id]?.second ?: 1f),
                blessIndex = if (o.has("blessSet")) o.optInt("blessSet")
                    else (BLESS[id] ?: 0),
                styleIndex = if (o.has("fontStyle")) o.optInt("fontStyle")
                    else (STYLE[id] ?: 0),
                sceneKind = o.optString("scene").ifEmpty { sceneKind(id) }
            ))
        }
        return State(
            coins = d.optInt("coins"), taps = d.optInt("taps"),
            progress = d.optInt("progress"), internal = d.optBoolean("internal"),
            equipped = eq, items = items
        )
    }

    /** 把服务端下发的装备写进本地偏好；返回皮肤是否变化（变化才要重建渐变）。 */
    fun apply(state: State): Boolean {
        val oldSkin = Cfg.shopSkin
        state.equipped["skin"]?.takeIf { it.isNotEmpty() }?.let { Cfg.shopSkin = it }
        state.equipped["sound"]?.takeIf { it.isNotEmpty() }?.let { Cfg.shopSound = it }
        state.equipped["bless"]?.takeIf { it.isNotEmpty() }?.let { Cfg.shopBless = it }
        state.equipped["font"]?.takeIf { it.isNotEmpty() }?.let { Cfg.shopFont = it }
        state.equipped["entry"]?.takeIf { it.isNotEmpty() }?.let { Cfg.shopEntry = it }
        state.equipped["scene"]?.takeIf { it.isNotEmpty() }?.let { Cfg.shopScene = it }
        Cfg.shopCoins = state.coins
        Cfg.shopTaps = state.taps
        val colors = palette(Cfg.shopSkin)
        Cfg.shopPalette = colors.joinToString(",")
        Cfg.shopAccent = accent(Cfg.shopSkin)
        Cfg.shopMotif = motif(Cfg.shopSkin)
        // 老选择器与商店装备保持同步，避免两处显示不一致
        Cfg.soundIndex = soundIndex(Cfg.shopSound)
        Cfg.blessIndex = blessIndex(Cfg.shopBless)
        Cfg.styleIndex = styleIndex(Cfg.shopFont)
        return Cfg.shopSkin != oldSkin
    }

    private val NAMES = mapOf(
        "skin_default" to "经典檀木", "skin_panda" to "熊猫团团",
        "skin_horse" to "丙午赤兔", "skin_frog" to "青蛙旺财",
        "skin_star" to "星河萌宠", "skin_dragon" to "云龙出海", "skin_gold" to "金蟾送福",
        "skin_cat" to "招财猫", "skin_celadon" to "青瓷冰裂", "skin_cream" to "奶油泡芙",
        "skin_bamboo" to "竹影清风", "skin_koi" to "锦鲤小福", "skin_cyber" to "赛博红警",
        "skin_aurora" to "极光雪狐", "skin_gilded" to "鎏金神佛",
        "sound_default" to "老檀木", "sound_bamboo" to "竹板清音",
        "sound_bell" to "铜磬悠远", "sound_electro" to "电子木鱼", "sound_horsebell" to "马年铃鼓",
        "sound_glass" to "玻璃清音", "sound_zhujian" to "竹简脆响",
        "sound_taiko" to "太鼓重音", "sound_marimba" to "马林巴",
        "sound_block" to "方块积木", "sound_horse_gallop" to "万马奔腾",
        "bless_default" to "平安", "bless_horse" to "马到成功", "bless_wealth" to "财源广进",
        "bless_exam" to "金榜题名", "bless_zen" to "禅心",
        "bless_love" to "甜蜜爱情", "bless_family" to "阖家安康",
        "bless_health" to "身体健康", "bless_travel" to "一路顺风",
        "bless_friend" to "友谊长存", "bless_dream" to "梦想成真",
        "bless_catyear" to "喵星护体",
        "font_default" to "鎏金", "font_kai" to "楷韵", "font_round" to "卡通圆圆",
        "font_seal" to "古篆", "font_neon" to "赛博霓虹", "font_red" to "朱砂手札",
        "font_ink" to "水墨留白", "font_white" to "素白极简",
        "font_round2" to "圆体软糖", "font_pen" to "手写钢笔",
        "entry_none" to "朴素", "entry_petal" to "花瓣雨",
        "entry_seal" to "福印降临", "entry_horse" to "马踏飞燕",
        "entry_gold" to "金光万道", "entry_firework" to "满堂烟火",
        "entry_lantern" to "红灯笼", "entry_sakura" to "樱花飘落",
        "entry_ribbon" to "彩带礼花", "entry_snow" to "初雪轻落",
        "entry_rainbow" to "彩虹拱门", "entry_dragon" to "祥龙腾云",
        "scene_none" to "夜色", "scene_stars" to "星河", "scene_aurora" to "极光",
        "scene_sakura" to "落樱", "scene_ocean" to "深海", "scene_snow" to "雪夜",
        "scene_fire" to "流火"
    )

    fun name(id: String?): String = NAMES[id] ?: id.orEmpty()

    /** 天幕 id → 动画类型；未知/未装备一律 none（默认黑场）。 */
    fun sceneKind(id: String?): String = when (id) {
        "scene_stars" -> "stars"
        "scene_aurora" -> "aurora"
        "scene_sakura" -> "sakura"
        "scene_ocean" -> "ocean"
        "scene_snow" -> "snow"
        "scene_fire" -> "fire"
        else -> "none"
    }

    /**
     * 祝福主题的样张句：商店右上角缩略图用。
     * 取主题里的第一句，看一眼就知道这个主题大概是什么调调。
     */
    fun blessSample(item: Item): String {
        val set = item.blessIndex.coerceIn(0, MAX_BLESS_SET)
        if (item.id == "bless_horse") return horsePhrases.first()
        return BLESS_SAMPLES[set] ?: "平安喜乐"
    }

    /** 各祝福主题的样张句，索引与 Blessings.sets 对齐。 */
    private val BLESS_SAMPLES = listOf(
        "平安喜乐", "财源广进", "金榜题名", "一念清净", "好运连连",
        "马到成功", "两情相悦", "阖家安康", "身体康健", "一路顺风",
        "友谊长存", "梦想成真", "喵星护体"
    )
    private const val MAX_BLESS_SET = 12

    /** 马年限定的专属祝福词；其他主题沿用 Blessings.sets 的索引。 */
    val horsePhrases = listOf(
        "马到成功", "一马当先", "策马扬鞭", "马不停蹄", "马上发财",
        "一马平川", "万马奔腾", "马上有喜", "老马识途", "快马加鞭"
    )

    val cats = listOf("skin" to "皮肤", "sound" to "音色", "bless" to "祝福",
        "font" to "字体", "entry" to "入场", "scene" to "天幕")
}
