package com.muyu.woodfish.ui

import android.app.Activity
import android.graphics.Color
import android.util.TypedValue
import android.widget.ScrollView
import android.widget.TextView
import com.google.android.material.dialog.MaterialAlertDialogBuilder
import com.muyu.woodfish.core.Cfg

/**
 * 用户协议：登录页可点开，长按主界面的数字也能看。
 *
 * 文本分定制版/通用版两套，分别对应 docs/用户协议-定制版.md 与 -通用版.md。
 */
object Agreement {
    const val VERSION = "1.4"
    const val EFFECTIVE = "2026-12-08"

    /** 定制版与通用版的匹配池条款不同：定制版固定开启，通用版由部署管理员控制。 */
    private val POOL_RULE = if (com.muyu.woodfish.BuildConfig.POOL_AUTO) """
        3.6 全网匹配池默认开启。定制版客户端不提供勾选入口，服务端固定允许上传。

            同步到总服务器（全国匹配池）的只有四项：
            （1）用户名；（2）历史功德总数；（3）最近 5 分钟的敲击次数（由服务器统计）；
            （4）根据请求 IP 解析出的省份，用于显示对手属地（不保存原始 IP 到池表）。

            需要区分两件事：为了「匹配附近的人」能快速配对，客户端会向**你自己所在的本台服务器**
            上传 GPS 粗化坐标、Wi-Fi SSID、蓝牙设备名，仅用于本服务器内的距离与同网排序，
            不会随匹配池同步到总服务器。手机号、编号、设备指纹、逐次敲击明细一律不上传。
    """.trimIndent() else """
        3.6 全网匹配池默认参与，客户端不提供勾选入口；是否上传到总服务器由部署管理员在后台设置页控制。
            管理员开启后，同步到总服务器（全国匹配池）的只有四项：
            （1）用户名；（2）历史功德总数；（3）最近 5 分钟的敲击次数（由服务器统计）；
            （4）根据请求 IP 解析出的省份，用于显示对手属地（不保存原始 IP 到池表）。

            需要区分两件事：为了「匹配附近的人」能快速配对，客户端会向**你自己所在的本台服务器**
            上传 GPS 粗化坐标、Wi-Fi SSID、蓝牙设备名，仅用于本服务器内的距离与同网排序，
            不会随匹配池同步到总服务器。手机号、编号、设备指纹、逐次敲击明细一律不上传。
    """.trimIndent()

    val TEXT = """
        电子木鱼 · 用户协议
        版本 $VERSION　生效日期：$EFFECTIVE

        一、这是什么

        1.1 电子木鱼（以下简称「本应用」）是一个单机敲击计数小工具，敲一下记一次「功德」。
        1.2 本应用由个人自建、自用，不面向公众提供商业服务，不收取任何费用。
        1.3 本应用提供两种使用方式：
            （1）本地模式：不登录、不联网，计数只保存在你的手机里；
            （2）账号模式：用管理员分配的账号登录，计数同步到你自己的 NAS 服务器。

        二、账号与私钥

        2.1 本应用不提供注册。账号由管理员在本人 NAS 上创建，仅发给指定使用者。
        2.2 每个账号配有一把独立的 ECDSA P-256 私钥（以「激活码」形式交付）。
            该私钥用于给每一次请求签名，是账号的唯一凭据。
        2.3 请勿截图、转发或公开你的激活码。私钥一旦泄露，持有者即可冒充你读写你的计数。
        2.4 私钥只能由管理员在服务端执行轮换（rotate-key）来更换，旧密钥会立即失效。

        三、数据与隐私

        3.1 本地模式下，本应用不发起任何网络请求，不收集、不上传任何信息。
            卸载应用或清除应用数据会导致计数永久丢失，本应用不提供本地备份。
        3.2 账号模式下，只会上传以下内容：
            （1）账号名；
            （2）每次敲击产生的一个随机操作 id、增量（固定为 1）与时间戳；
            （3）设备指纹（由 ANDROID_ID、厂商、型号、包名经 SHA-256 计算得到的字符串）。
        3.3 本应用不收集：通讯录、短信、位置、相册、IMEI、手机号。
            剪贴板内容只在你主动点击「从剪贴板粘贴」时读取。
        3.4 所有数据存放在你自己的 NAS 上，管理员（设备所有者）可以查看、导出、删除。
        3.5 服务端会记录访问日志（时间、IP、接口、结果），用于排查故障与拦截异常请求，保留约 180 天。
        $POOL_RULE
        3.7 意见反馈统一转发到项目总服务器（维护者的 NAS）查看与处理；
            你当前连接的部署服务器不保留反馈副本，后台也不提供反馈回看。
            反馈内容只有你填写的文字、主动附加的截图/视频和客户端版本，不包含私钥。

        四、使用规范

        4.1 请勿对服务器发起自动化高频请求、压力测试或任何形式的攻击。
        4.2 请勿尝试绕过鉴权、伪造签名或重放请求。
        4.3 违反上述约定时，管理员有权撤销会话、停用账号，无需事先通知。

        五、可用性与免责

        5.1 本应用按「现状」提供，不承诺任何可用性、连续性或数据完整性。
        5.2 NAS 可能因断电、断网、硬盘故障或系统升级而不可用。账号模式下未上传的敲击会暂存在手机本地，
            恢复连接后自动补传，但不保证一定能补上。
        5.3 因设备丢失、私钥泄露、误操作「归零」、卸载应用等原因造成的数据丢失，由使用者自行承担。
        5.4 本应用是计数玩具，不构成任何宗教、医疗、心理咨询或投资建议。

        六、协议变更

        6.1 协议可能随功能调整而更新，版本号与生效日期会同步修改。
        6.2 更新后继续使用即视为接受新版本；不接受请停止使用并卸载本应用。

        七、其他

        7.1 本协议适用中华人民共和国法律。
        7.2 本应用为个人自用项目，不构成任何商业要约。
    """.trimIndent()

    /** 当前版本是否已经同意过。 */
    fun isAccepted(): Boolean = Cfg.agreedVersion == VERSION

    /** 记下同意（带时间戳，将来要追溯也有据可查）。 */
    fun accept() {
        Cfg.agreedVersion = VERSION
        Cfg.agreedAt = System.currentTimeMillis() / 1000
    }

    /** 弹窗展示。文本较长，套一层 ScrollView，别让对话框被撑爆。 */
    fun show(activity: Activity) {
        if (activity.isFinishing) return
        val density = activity.resources.displayMetrics.density
        val body = TextView(activity).apply {
            text = TEXT
            setTextColor(Color.parseColor("#D9CDB8"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 12.5f)
            setLineSpacing(4f * density, 1f)
            val pad = (18 * density).toInt()
            setPadding(pad, (10 * density).toInt(), pad, (6 * density).toInt())
        }
        val scroll = ScrollView(activity).apply { addView(body) }
        MaterialAlertDialogBuilder(activity)
            .setTitle("用户协议")
            .setView(scroll)
            .setPositiveButton("知道了", null)
            .show()
    }
}
