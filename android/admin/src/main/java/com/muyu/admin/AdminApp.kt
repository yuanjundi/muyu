package com.muyu.admin

import android.app.Application
import com.muyu.admin.data.Prefs
import com.muyu.admin.net.Api

class AdminApp : Application() {

    lateinit var prefs: Prefs
        private set
    lateinit var api: Api
        private set

    override fun onCreate() {
        super.onCreate()
        prefs = Prefs(this)
        api = Api(prefs)
    }
}
