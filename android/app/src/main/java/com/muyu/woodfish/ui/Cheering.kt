package com.muyu.woodfish.ui

/**
 * PK 对战用的加油语（替代平时的祝福语）。
 * 按局势挑话：落后时鼓励，领先时稳住，胶着时挑火药味。
 */
object Cheering {

    private val LEADING = listOf(
        "快了快了，稳住！", "一骑绝尘！", "对面已经慌了", "手速封神！",
        "这个节奏无敌了", "对手在怀疑人生", "木鱼都被你敲冒烟了"
    )

    private val BEHIND = listOf(
        "别慌，还有机会！", "反超就在下一秒！", "深呼吸，加速敲！", "落后不丢人，放弃才丢！",
        "最后一搏，冲！", "手指热起来了吗？", "现在追还来得及！", "拿出真本事来！"
    )

    private val TIED = listOf(
        "旗鼓相当！", "胜负就在毫厘之间！", "快！再快一点！", "百万功德之战！",
        "这局有看头了", "针尖对麦芒", "谁先眨眼谁就输", "神仙打架！"
    )

    private val CRITICAL = listOf(
        "最后十秒，生死时速！", "冲刺！！", "手速拉满！！", "拼了！！",
        "胜负在此一举！", "把木鱼敲穿！"
    )

    private val START = listOf(
        "三、二、一，开敲！", "手速之战，开始！", "为了百万功德，冲！", "谁手快，谁功德多！"
    )

    fun start(): String = START.random()

    /** 差值 >0 表示己方领先。 */
    fun forBattle(myHits: Int, oppHits: Int, secondsLeft: Int): String {
        val diff = myHits - oppHits
        if (secondsLeft <= 10) return CRITICAL.random()
        val total = myHits + oppHits
        return when {
            diff == 0 -> TIED.random()
            diff > 0 && diff <= 3 -> TIED.random()
            diff >= 10 -> "领先 $diff 击，稳如老狗"
            diff > 0 -> LEADING.random()
            diff >= -3 -> TIED.random()
            else -> BEHIND.random()
        }.let { if (total == 0) START.random() else it }
    }
}
