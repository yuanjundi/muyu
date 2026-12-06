package com.muyu.woodfish

import android.app.Activity
import android.app.Application
import android.os.Bundle
import com.muyu.woodfish.core.Cfg
import com.muyu.woodfish.core.SecureStore
import com.muyu.woodfish.data.Repo
import com.muyu.woodfish.net.Api
import com.muyu.woodfish.ui.DevWatermark
import com.muyu.woodfish.ui.GlassSkin

class App : Application() {
    override fun onCreate() {
        super.onCreate()
        instance = this
        Cfg.init(this)
        SecureStore.init(this)
        Repo.init(this)

        // 升级后的第一次启动：让服务端把「同一台手机在旧版本下的影子设备」删掉，
        // 后台的版本分布里就不会留着上一个版本号。
        //
        // last == 0 也要带上标记：换签名后旧版没法覆盖安装，用户只能先卸载再装，
        // 而卸载会把偏好清空（lastVersionCode 归零）。ANDROID_ID 从 Android 8 起
        // 是按「签名 + 用户 + 设备」派生的，签名一变它跟着变，设备指纹也就变了，
        // 服务端会当成一台新设备。这时候如果不带标记，旧记录就永远清不掉。
        val last = Cfg.lastVersionCode
        if (last != BuildConfig.VERSION_CODE) {
            Api.markUpgraded()
        }
        Cfg.lastVersionCode = BuildConfig.VERSION_CODE

        // 内部研发账号水印：除主界面（布局里已有）与未登录页外，每个页面都叠一层
        registerActivityLifecycleCallbacks(object : ActivityLifecycleCallbacks {
            override fun onActivityCreated(activity: Activity, savedInstanceState: Bundle?) {}
            override fun onActivityStarted(activity: Activity) {}
            override fun onActivityResumed(activity: Activity) {
                runCatching { DevWatermark.attach(activity) }
                // 液态玻璃按钮：设置里关掉就什么都不做（重新加载布局即恢复原样式）
                runCatching {
                    activity.window?.decorView?.let { GlassSkin.apply(it) }
                }
            }
            override fun onActivityPaused(activity: Activity) {}
            override fun onActivityStopped(activity: Activity) {}
            override fun onActivitySaveInstanceState(activity: Activity, outState: Bundle) {}
            override fun onActivityDestroyed(activity: Activity) {}
        })
    }

    companion object {
        lateinit var instance: App
            private set
    }
}
