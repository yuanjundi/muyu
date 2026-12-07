package com.muyu.woodfish.core

import android.content.Context
import android.content.SharedPreferences
import com.muyu.woodfish.BuildConfig

/**
 * 普通偏好设置（非敏感）：服务器地址、音色、祝福集、字体样式、上次登录账号。
 * 令牌与私钥不放这里，走 [SecureStore]。
 */
object Cfg {
    private lateinit var sp: SharedPreferences

    fun init(ctx: Context) {
        sp = ctx.getSharedPreferences("muyu_cfg", Context.MODE_PRIVATE)
    }

    /**
     * 服务器地址。
     *
     * 通用版（BuildConfig.LOCK_SERVER=false）：默认取内置值，用户可以在登录页改；
     * 编译版（LOCK_SERVER=true）：永远返回内置值，本地存的东西一律忽略 ——
     * 这样「编译进去的地址」才是真的改不掉，不是界面上藏个输入框那么简单。
     */
    var serverUrl: String
        get() {
            if (BuildConfig.LOCK_SERVER) return BuildConfig.DEFAULT_SERVER_URL.trimEnd('/')
            return sp.getString("server_url", BuildConfig.DEFAULT_SERVER_URL)?.trim()
                ?.trimEnd('/') ?: BuildConfig.DEFAULT_SERVER_URL
        }
        set(value) {
            // 锁定时写入无效，避免 SP 里留一份和内置值不一致的脏数据
            if (BuildConfig.LOCK_SERVER) return
            sp.edit().putString("server_url", value.trim().trimEnd('/')).apply()
        }

    var soundIndex: Int
        get() = sp.getInt("sound", 0)
        set(value) = sp.edit().putInt("sound", value).apply()

    var blessIndex: Int
        get() = sp.getInt("bless", 0)
        set(value) = sp.edit().putInt("bless", value).apply()

    var styleIndex: Int
        get() = sp.getInt("style", 0)
        set(value) = sp.edit().putInt("style", value).apply()

    var lastUser: String
        get() = sp.getString("last_user", "") ?: ""
        set(value) = sp.edit().putString("last_user", value).apply()

    /** 账号专属纯数字编号（服务端下发，个人信息界面展示）。 */
    var userNo: String
        get() = sp.getString("user_no", "") ?: ""
        set(value) = sp.edit().putString("user_no", value).apply()

    /** 绑定手机号掩码（服务端下发，已隐藏中间四位；只存掩码不存全号）。 */
    var phoneMasked: String
        get() = sp.getString("phone_masked", "") ?: ""
        set(value) = sp.edit().putString("phone_masked", value).apply()

    /** 是否自愿参与全网匹配池；只上传用户名、历史功德、最近 5 分钟敲击次数。 */
    var poolOptIn: Boolean
        // 自己的签名包 POOL_AUTO=true：默认就加入；通用包默认 false，等用户勾选
        get() = sp.getBoolean("pool_opt_in", com.muyu.woodfish.BuildConfig.POOL_AUTO)
        set(value) = sp.edit().putBoolean("pool_opt_in", value).apply()

    /** 液态玻璃按钮：设置里可关，关掉就是原来的实心金/描边胶囊。 */
    var glassUi: Boolean
        get() = sp.getBoolean("glass_ui", true)
        set(value) = sp.edit().putBoolean("glass_ui", value).apply()

    var haptic: Boolean
        get() = sp.getBoolean("haptic", true)
        set(value) = sp.edit().putBoolean("haptic", value).apply()

    /**
     * 合奏异步混响的**用户意愿**。实际是否生效还要看房间人数：
     * 少于 4 人时错位回声听起来像拖拍，会自动关掉（见 JamActivity）。
     */
    var jamReverb: Boolean
        get() = sp.getBoolean("jam_reverb", true)
        set(value) = sp.edit().putBoolean("jam_reverb", value).apply()

    /** 上次成功续期的时间戳（秒），用来避免每次启动都去敲一次服务器。 */
    var lastRenewAt: Long
        get() = sp.getLong("last_renew", 0L)
        set(value) = sp.edit().putLong("last_renew", value).apply()

    /** 上次检查更新的时间戳（毫秒），用来避免每次启动都去问服务器。 */
    var lastUpdateCheck: Long
        get() = sp.getLong("last_update_check", 0L)
        set(value) = sp.edit().putLong("last_update_check", value).apply()

    /** 上次轮询推送的时间戳（毫秒）。前台每 5 分钟拉一次。 */
    var lastPushPoll: Long
        get() = sp.getLong("last_push_poll", 0L)
        set(value) = sp.edit().putLong("last_push_poll", value).apply()

    /** 已处理过的推送时间戳（秒）。同一个推送只弹一次窗。 */
    var lastPushAt: Long
        get() = sp.getLong("last_push_at", 0L)
        set(value) = sp.edit().putLong("last_push_at", value).apply()

    /** 用户点过「以后再说」的 versionCode；自动检查不再为它弹窗。 */
    var dismissedCode: Int
        get() = sp.getInt("dismissed_code", 0)
        set(value) = sp.edit().putInt("dismissed_code", value).apply()

    /**
     * 本地模式：不登录、不联网，计数只存在这台手机的 SQLite 里。
     * 一旦用账号登录成功就会置回 false（走云端同步）。
     */
    var localMode: Boolean
        get() = sp.getBoolean("local_mode", false)
        set(value) = sp.edit().putBoolean("local_mode", value).apply()

    /**
     * 服务端下发的登录方式，决定登录页显示「手机号 + 验证码」还是「激活码」。
     * `sms` / `activation`；缓存下来是为了冷启动时不用等网络就能画出正确的界面。
     */
    var authMode: String
        get() = sp.getString("auth_mode", "sms") ?: "sms"
        set(value) = sp.edit().putString("auth_mode", value).apply()

    /** 已同意的用户协议版本；版本号变了就要重新弹一次。 */
    var agreedVersion: String
        get() = sp.getString("agreement_version", "") ?: ""
        set(value) = sp.edit().putString("agreement_version", value).apply()

    /** 上次登录时服务端看到的来源 IP，以及是否判定为家里内网。 */
    var lastLoginIp: String
        get() = sp.getString("last_login_ip", "") ?: ""
        set(value) = sp.edit().putString("last_login_ip", value).apply()

    var lastLoginHome: Boolean
        get() = sp.getBoolean("last_login_home", false)
        set(value) = sp.edit().putBoolean("last_login_home", value).apply()

    /** 服务端下发的「内部研发账号」标记：水印与欢迎框都看它。 */
    var lastUserInternal: Boolean
        get() = sp.getBoolean("last_user_internal", false)
        set(value) = sp.edit().putBoolean("last_user_internal", value).apply()

    /** 内部研发账号登录后，主界面要弹一次欢迎框。 */
    var pendingWelcome: Boolean
        get() = sp.getBoolean("pending_welcome", false)
        set(value) = sp.edit().putBoolean("pending_welcome", value).apply()

    /**
     * 清掉「上一次云端登录」留下的身份展示信息。
     * 退出账号 / 切本地模式必须调：否则 internal、IP、账号名会残留，
     * 本地模式下还会拿旧账号的名字弹内部欢迎框、叠内部水印。
     * lastUser 只作为登录框预填，退出时一并清掉，避免隐私残留。
     */
    fun clearLoginProfile() {
        sp.edit()
            .remove("last_user")
            .remove("last_user_internal")
            .remove("last_login_ip")
            .remove("last_login_home")
            .remove("user_no")
            .remove("phone_masked")
            .remove("pool_opt_in")
            .remove("pending_welcome")
            .apply()
    }

    /** 合奏：是否播放原曲（关掉只留木鱼） */
    var jamPlayOriginal: Boolean
        get() = sp.getBoolean("jam_play_original", true)
        set(value) = sp.edit().putBoolean("jam_play_original", value).apply()

    /** 合奏：定速节奏（开 = 固定 BPM 节拍，关 = 按歌曲鼓点走） */
    var jamFixedBeat: Boolean
        get() = sp.getBoolean("jam_fixed_beat", false)
        set(value) = sp.edit().putBoolean("jam_fixed_beat", value).apply()

    /** 上次启动时的 versionCode：用来识别「刚升级」，升级后的首个请求要带上标记。 */
    var lastVersionCode: Int
        get() = sp.getInt("last_version_code", 0)
        set(value) = sp.edit().putInt("last_version_code", value).apply()
    /** 同意协议的时间戳（秒）。 */
    var agreedAt: Long
        get() = sp.getLong("agreement_at", 0L)
        set(value) = sp.edit().putLong("agreement_at", value).apply()

    // ---- 2.0.0 装扮商店：服务端为准，本地只做冷启动兜底 ----
    var shopSkin: String
        get() = sp.getString("shop_skin", "skin_default") ?: "skin_default"
        set(value) = sp.edit().putString("shop_skin", value).apply()

    var shopSound: String
        get() = sp.getString("shop_sound", "sound_default") ?: "sound_default"
        set(value) = sp.edit().putString("shop_sound", value).apply()

    var shopBless: String
        get() = sp.getString("shop_bless", "bless_default") ?: "bless_default"
        set(value) = sp.edit().putString("shop_bless", value).apply()

    var shopFont: String
        get() = sp.getString("shop_font", "font_default") ?: "font_default"
        set(value) = sp.edit().putString("shop_font", value).apply()

    /** 天幕（入场背景）：scene_none 表示沿用默认半透明黑。 */
    var shopScene: String
        get() = sp.getString("shop_scene", "scene_none") ?: "scene_none"
        set(value) = sp.edit().putString("shop_scene", value).apply()

    var shopEntry: String
        get() = sp.getString("shop_entry", "entry_none") ?: "entry_none"
        set(value) = sp.edit().putString("shop_entry", value).apply()

    var shopCoins: Int
        get() = sp.getInt("shop_coins", 0)
        set(value) = sp.edit().putInt("shop_coins", value).apply()

    var shopTaps: Int
        get() = sp.getInt("shop_taps", 0)
        set(value) = sp.edit().putInt("shop_taps", value).apply()

    /** 木鱼皮肤调色板（服务端下发："#亮,#中,#暗,#最深"），本地缓存给房间展示用。 */
    var shopPalette: String
        get() = sp.getString("shop_palette", "") ?: ""
        set(value) = sp.edit().putString("shop_palette", value).apply()

    var shopAccent: String
        get() = sp.getString("shop_accent", "#F0C98A") ?: "#F0C98A"
        set(value) = sp.edit().putString("shop_accent", value).apply()

    var shopMotif: String
        get() = sp.getString("shop_motif", "") ?: ""
        set(value) = sp.edit().putString("shop_motif", value).apply()
}
