package com.muyu.woodfish.ui

import android.app.Activity
import android.graphics.Color
import android.graphics.drawable.ColorDrawable
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.widget.LinearLayout
import android.widget.TextView
import com.google.android.material.bottomsheet.BottomSheetDialog

/** 统一的深色底部选择面板。 */
object Sheet {
    fun pick(
        activity: Activity,
        title: String,
        items: List<String>,
        selected: Int,
        onPick: (Int) -> Unit,
        info: List<String>
    ) {
        val dialog = BottomSheetDialog(activity)
        val density = activity.resources.displayMetrics.density
        fun dp(v: Int) = (v * density).toInt()

        val root = LinearLayout(activity).apply {
            orientation = LinearLayout.VERTICAL
            setPadding(dp(20), dp(18), dp(20), dp(28))
            setBackgroundColor(Color.parseColor("#F217110B"))
        }
        root.addView(TextView(activity).apply {
            text = title
            setTextColor(Color.parseColor("#8C6B35"))
            setTextSize(TypedValue.COMPLEX_UNIT_SP, 12f)
            letterSpacing = 0.3f
            setPadding(dp(6), 0, 0, dp(10))
        })
        info.forEach { line ->
            root.addView(TextView(activity).apply {
                text = line
                setTextColor(Color.parseColor("#EDE0C8"))
                setTextSize(TypedValue.COMPLEX_UNIT_SP, 13f)
                setPadding(dp(6), 0, 0, dp(5))
            })
        }
        if (info.isNotEmpty()) root.addView(android.view.View(activity).apply {
            layoutParams = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(1)).also { it.topMargin = dp(8) }
            setBackgroundColor(Color.parseColor("#33E3B661"))
        })
        items.forEachIndexed { index, label ->
            val row = TextView(activity).apply {
                text = label
                setTextSize(TypedValue.COMPLEX_UNIT_SP, 16f)
                gravity = Gravity.CENTER_VERTICAL
                setTextColor(
                    if (index == selected) Color.parseColor("#E3B661")
                    else Color.parseColor("#EDE0C8")
                )
                setPadding(dp(14), dp(15), dp(14), dp(15))
                if (index == selected) setBackgroundResource(com.muyu.woodfish.R.drawable.bg_row_selected)
                setOnClickListener {
                    onPick(index)
                    dialog.dismiss()
                }
            }
            val params = LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT,
                LinearLayout.LayoutParams.WRAP_CONTENT
            )
            params.topMargin = dp(4)
            root.addView(row, params)
        }

        dialog.setContentView(root)
        dialog.setOnShowListener {
            val sheet = dialog.findViewById<View>(com.google.android.material.R.id.design_bottom_sheet)
            sheet?.setBackgroundDrawable(ColorDrawable(Color.TRANSPARENT))
        }
        dialog.show()
    }

    /** 老调用点继续用尾 lambda；带 info 的走上面的完整签名。 */
    fun pick(
        activity: Activity,
        title: String,
        items: List<String>,
        selected: Int,
        onPick: (Int) -> Unit
    ) = pick(activity, title, items, selected, onPick, emptyList())
}
