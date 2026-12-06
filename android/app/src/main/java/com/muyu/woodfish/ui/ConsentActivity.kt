package com.muyu.woodfish.ui

import android.content.Intent
import android.os.Bundle
import android.view.View
import android.widget.ScrollView
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import com.google.android.material.dialog.MaterialAlertDialogBuilder
import com.muyu.woodfish.R

/**
 * 启动后的第一屏：用户协议。
 *
 * - 已同意过当前版本 → 直接进主界面，用户不会看到这一屏
 * - 没同意过 → 显示完整协议全文，必须点「同意并继续」才能往下走
 * - 点「不同意」或按返回键 → 二次确认后退出应用
 *
 * 同意状态记在 Cfg.agreedVersion 里；以后协议版本号一改，所有人会重新过一遍。
 * 注意这一屏不发起任何网络请求，也不读取账号信息，纯粹是个看门人。
 */
class ConsentActivity : AppCompatActivity() {

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        if (Agreement.isAccepted()) {
            proceed()
            return
        }

        setContentView(R.layout.activity_consent)

        findViewById<TextView>(R.id.tvAgreementVersion).text =
            "版本 ${Agreement.VERSION} · 生效 ${Agreement.EFFECTIVE}"
        findViewById<TextView>(R.id.tvAgreementBody).text = Agreement.TEXT

        val scroll = findViewById<ScrollView>(R.id.svAgreement)
        val hint = findViewById<TextView>(R.id.tvScrollHint)
        scroll.viewTreeObserver.addOnScrollChangedListener {
            if (hint.visibility == View.VISIBLE && !scroll.canScrollVertically(1)) {
                hint.visibility = View.GONE
            }
        }

        findViewById<TextView>(R.id.btnAgree).setOnClickListener {
            Agreement.accept()
            proceed()
        }
        findViewById<TextView>(R.id.btnDecline).setOnClickListener { confirmDecline() }
    }

    private fun proceed() {
        startActivity(Intent(this, MainActivity::class.java))
        finish()
    }

    private fun confirmDecline() {
        MaterialAlertDialogBuilder(this)
            .setTitle("不同意用户协议")
            .setMessage(
                "不同意就无法使用本应用。\n\n" +
                    "已存在的本地计数不会被删除，下次打开时可以重新选择。"
            )
            .setNegativeButton("再看看", null)
            .setPositiveButton("退出") { _, _ -> finishAffinity() }
            .show()
    }

    @Suppress("DEPRECATION")
    override fun onBackPressed() {
        // 返回键等同于「不同意」，不给绕过协议的后门
        confirmDecline()
    }
}
