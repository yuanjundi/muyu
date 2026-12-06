package com.muyu.woodfish.ui

import android.content.Intent
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import android.os.Bundle
import android.provider.OpenableColumns
import android.text.Editable
import android.text.TextWatcher
import android.view.Gravity
import android.view.ViewGroup
import android.widget.EditText
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import com.muyu.woodfish.core.Identity
import com.muyu.woodfish.core.SessionStore
import com.muyu.woodfish.net.Api
import com.muyu.woodfish.net.ApiException
import java.io.ByteArrayOutputStream

/**
 * 意见反馈（独立页面）。
 *
 * 客户端只负责：收集文字与文件、做友好提示、把数据上传。
 * **一切判定都在服务端**：字数、文件真实类型（文件头）、大小、频率。
 * 这里的前置校验只是为了少跑一趟网络，不能当作安全边界。
 */
class FeedbackActivity : AppCompatActivity() {

    private lateinit var etText: EditText
    private lateinit var tvCount: TextView
    private lateinit var tvTip: TextView
    private lateinit var btnSubmit: TextView
    private lateinit var rowImages: LinearLayout
    private lateinit var rowVideo: LinearLayout

    private val imageB64 = ArrayList<String>()
    private var videoB64 = ""
    private var videoName = ""
    private var busy = false

    private val MIN_CHARS = 20
    private val MAX_IMAGES = 3
    private val MAX_IMAGE_PX = 1280
    private val MAX_VIDEO_BYTES = 12 * 1024 * 1024

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val root = AuthUi.root(this)
        root.addView(AuthUi.title(this, "意见反馈", "遇到问题？描述清楚，附上截图，我们好定位"), AuthUi.lp(this, 0f))

        root.addView(AuthUi.label(this, "详细描述（至少 $MIN_CHARS 字）"))
        etText = AuthUi.edit(
            this, "请描述你遇到的问题、操作步骤、出现的现象",
            android.text.InputType.TYPE_CLASS_TEXT or
                    android.text.InputType.TYPE_TEXT_FLAG_MULTI_LINE
        ).apply {
            minLines = 5
            gravity = Gravity.TOP
        }
        root.addView(etText, AuthUi.lp(this))
        tvCount = AuthUi.tip(this)
        tvCount.setTextColor(AuthUi.MUTED)
        root.addView(tvCount)
        etText.addTextChangedListener(object : TextWatcher {
            override fun beforeTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
            override fun onTextChanged(s: CharSequence?, a: Int, b: Int, c: Int) {}
            override fun afterTextChanged(s: Editable?) {
                val n = s?.toString()?.trim()?.length ?: 0
                tvCount.text = "$n 字" + if (n < MIN_CHARS) "（还差 ${MIN_CHARS - n} 字）" else ""
                tvCount.setTextColor(if (n < MIN_CHARS) AuthUi.RED else AuthUi.GREEN)
            }
        })

        root.addView(AuthUi.label(this, "截图（必填，最多 $MAX_IMAGES 张）"))
        rowImages = LinearLayout(this).apply { orientation = LinearLayout.HORIZONTAL }
        root.addView(rowImages, AuthUi.lp(this))
        root.addView(AuthUi.link(this, "＋ 添加截图").also {
            it.setOnClickListener { pickImages() }
        })

        root.addView(AuthUi.label(this, "视频（可选，最多 1 个，不超过 12MB）"))
        rowVideo = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL }
        root.addView(rowVideo, AuthUi.lp(this))
        root.addView(AuthUi.link(this, "＋ 添加视频（可选）").also {
            it.setOnClickListener { pickVideo() }
        })

        tvTip = AuthUi.tip(this)
        root.addView(tvTip)

        btnSubmit = AuthUi.primary(this, "提交反馈").apply { setOnClickListener { submit() } }
        root.addView(btnSubmit, AuthUi.lp(this, 22f))
        root.addView(AuthUi.link(this, "返回").apply { setOnClickListener { finish() } })

        setContentView(root)
        refreshImages()
        refreshVideo()
    }

    // ---------------- 选图 ----------------
    private fun pickImages() {
        if (imageB64.size >= MAX_IMAGES) { tip("最多 $MAX_IMAGES 张截图"); return }
        val left = MAX_IMAGES - imageB64.size
        val i = Intent(Intent.ACTION_GET_CONTENT).apply {
            type = "image/*"
            addCategory(Intent.CATEGORY_OPENABLE)
            putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true)
        }
        startActivityForResult(Intent.createChooser(i, "选择截图"), REQ_IMG)
        // left 只用于提示，实际数量在回调里再卡
        if (left <= 0) tip("最多 $MAX_IMAGES 张截图")
    }

    private fun pickVideo() {
        if (videoB64.isNotEmpty()) { tip("已经有视频了，先移除再选"); return }
        val i = Intent(Intent.ACTION_GET_CONTENT).apply {
            type = "video/*"
            addCategory(Intent.CATEGORY_OPENABLE)
        }
        startActivityForResult(Intent.createChooser(i, "选择视频"), REQ_VIDEO)
    }

    @Deprecated("旧式回调，兼容不需要额外依赖")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        super.onActivityResult(requestCode, resultCode, data)
        if (resultCode != RESULT_OK || data == null) return
        when (requestCode) {
            REQ_IMG -> {
                val uris = ArrayList<Uri>()
                val clip = data.clipData
                if (clip != null) {
                    for (i in 0 until clip.itemCount) uris.add(clip.getItemAt(i).uri)
                } else data.data?.let { uris.add(it) }
                for (u in uris) {
                    if (imageB64.size >= MAX_IMAGES) { tip("最多 $MAX_IMAGES 张，多余的已忽略"); break }
                    val b = compressImage(u)
                    if (b == null) { tip("这张图片读取失败，换一张试试"); continue }
                    imageB64.add(b)
                }
                refreshImages()
            }
            REQ_VIDEO -> {
                data.data?.let { u ->
                    val bytes = runCatching { contentResolver.openInputStream(u)?.use { it.readBytes() } }.getOrNull()
                    if (bytes == null) { tip("视频读取失败"); return }
                    if (bytes.size > MAX_VIDEO_BYTES) { tip("视频超过 12MB"); return }
                    videoB64 = android.util.Base64.encodeToString(bytes, android.util.Base64.NO_WRAP)
                    videoName = displayName(u)
                    refreshVideo()
                }
            }
        }
    }

    /** 按短边 ≤1280 采样并压成 JPEG（95 质量），避免 4MB 原图撑爆请求。 */
    private fun compressImage(uri: Uri): String? = runCatching {
        val opts = BitmapFactory.Options().apply { inJustDecodeBounds = true }
        contentResolver.openInputStream(uri)?.use { BitmapFactory.decodeStream(it, null, opts) }
        var sample = 1
        val longSide = maxOf(opts.outWidth, opts.outHeight)
        while (longSide / sample > MAX_IMAGE_PX) sample *= 2
        val dec = BitmapFactory.Options().apply { inSampleSize = sample }
        val bmp = contentResolver.openInputStream(uri)?.use {
            BitmapFactory.decodeStream(it, null, dec)
        } ?: return null
        val bos = ByteArrayOutputStream()
        bmp.compress(Bitmap.CompressFormat.JPEG, 92, bos)
        bmp.recycle()
        android.util.Base64.encodeToString(bos.toByteArray(), android.util.Base64.NO_WRAP)
    }.getOrNull()

    private fun displayName(uri: Uri): String = runCatching {
        contentResolver.query(uri, null, null, null, null)?.use { c ->
            val idx = c.getColumnIndex(OpenableColumns.DISPLAY_NAME)
            if (idx >= 0 && c.moveToFirst()) c.getString(idx) else ""
        } ?: ""
    }.getOrDefault("")

    private fun refreshImages() {
        rowImages.removeAllViews()
        for (i in imageB64.indices) {
            val cell = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                gravity = Gravity.CENTER_HORIZONTAL
            }
            val iv = ImageView(this).apply {
                layoutParams = LinearLayout.LayoutParams(dp(72), dp(72))
                scaleType = ImageView.ScaleType.CENTER_CROP
                setImageBitmap(base64ToBitmap(imageB64[i]))
            }
            cell.addView(iv)
            cell.addView(TextView(this).apply {
                text = "移除"
                textSize = 11f
                setTextColor(AuthUi.RED)
                gravity = Gravity.CENTER
                setOnClickListener {
                    imageB64.removeAt(i)
                    refreshImages()
                }
            })
            val wrap = LinearLayout.LayoutParams(dp(80), ViewGroup.LayoutParams.WRAP_CONTENT)
            wrap.rightMargin = dp(8)
            rowImages.addView(cell, wrap)
        }
    }

    private fun refreshVideo() {
        rowVideo.removeAllViews()
        if (videoB64.isEmpty()) return
        rowVideo.addView(TextView(this).apply {
            text = "已选视频：" + (videoName.ifEmpty { "视频" }) + "（" +
                    (videoB64.length * 3 / 4 / 1024) + " KB） 点此移除"
            textSize = 12f
            setTextColor(AuthUi.GOLD)
            setOnClickListener {
                videoB64 = ""
                videoName = ""
                refreshVideo()
            }
        })
    }

    private fun base64ToBitmap(b64: String): Bitmap? = runCatching {
        val bytes = android.util.Base64.decode(b64, android.util.Base64.DEFAULT)
        BitmapFactory.decodeByteArray(bytes, 0, bytes.size)
    }.getOrNull()

    // ---------------- 提交 ----------------
    private fun submit() {
        if (busy) return
        val text = etText.text.toString().trim()
        if (text.length < MIN_CHARS) { tip("详细描述至少 $MIN_CHARS 个字"); return }
        if (imageB64.isEmpty()) { tip("请至少添加一张截图"); return }
        val session = SessionStore.load() ?: run { tip("请先登录再反馈"); return }
        val act = SessionStore.activation() ?: run { tip("本机登录信息缺失，请重新登录"); return }
        val key = Identity.of(act) ?: run { tip("本机登录信息缺失，请重新登录"); return }

        busy = true
        btnSubmit.isEnabled = false
        btnSubmit.text = "上传中…"
        tip("正在上传，请不要退出")
        Thread {
            val r = runCatching {
                Api.feedback(session, key, text, imageB64.toList(), videoB64)
            }
            runOnUiThread {
                busy = false
                btnSubmit.isEnabled = true
                btnSubmit.text = "提交反馈"
                r.onSuccess {
                    tvTip.setTextColor(AuthUi.GREEN)
                    tvTip.text = "提交成功，感谢反馈！"
                    etText.setText("")
                    imageB64.clear()
                    videoB64 = ""
                    refreshImages()
                    refreshVideo()
                }.onFailure { e ->
                    tip(if (e is ApiException) e.message else "提交失败，检查网络后重试")
                }
            }
        }.start()
    }

    private fun tip(msg: String) {
        tvTip.setTextColor(AuthUi.RED)
        tvTip.text = msg
    }

    private fun dp(v: Int): Int = (v * resources.displayMetrics.density).toInt()

    companion object {
        private const val REQ_IMG = 1001
        private const val REQ_VIDEO = 1002
    }
}
