import io

# 1) Ui.kt：按钮/胶囊走玻璃底
p = 'Ui.kt'
s = io.open(p, encoding='utf-8').read()

s = s.replace("object Ui {", "object Ui {\n\n    /** 液态玻璃按钮开关（各 Activity 启动时按偏好设置）。 */\n    var glass = true\n", 1)

old_btn = """    fun button(ctx: Context, text: CharSequence, primary: Boolean = false): TextView {
        val t = tv(ctx, text, 13f, if (primary) 0xFF16120E.toInt() else TEXT, bold = primary)
        t.gravity = Gravity.CENTER
        val h = dp(ctx, 14)
        val v = dp(ctx, 9)
        t.setPadding(h, v, h, v)
        t.background = if (primary) round(ctx, GOLD, 10f)
        else round(ctx, CARD2, 10f, 1, LINE)
        t.isClickable = true
        return t
    }"""
new_btn = """    fun button(ctx: Context, text: CharSequence, primary: Boolean = false): TextView {
        val ink = if (primary) 0xFF16120E.toInt() else TEXT
        val t = tv(ctx, text, 13f,
            if (glass) (if (primary) 0xFFFFF2D6.toInt() else 0xFFEDE4D4.toInt()) else ink,
            bold = primary)
        t.gravity = Gravity.CENTER
        val h = dp(ctx, 14)
        val v = dp(ctx, 9)
        t.setPadding(h, v, h, v)
        t.background = when {
            glass -> GlassDrawable.background(ctx, primary, 12f)
            primary -> round(ctx, GOLD, 10f)
            else -> round(ctx, CARD2, 10f, 1, LINE)
        }
        t.isClickable = true
        return t
    }"""
assert old_btn in s
s = s.replace(old_btn, new_btn, 1)

old_chip = """    fun chip(ctx: Context, text: CharSequence, active: Boolean = false): TextView {
        val t = tv(ctx, text, 12f, if (active) 0xFF16120E.toInt() else TEXT, bold = active)
        t.gravity = Gravity.CENTER
        t.setPadding(dp(ctx, 12), dp(ctx, 6), dp(ctx, 12), dp(ctx, 6))
        t.background = if (active) round(ctx, GOLD, 20f) else round(ctx, CARD2, 20f, 1, LINE)
        t.isClickable = true
        return t
    }"""
new_chip = """    fun chip(ctx: Context, text: CharSequence, active: Boolean = false): TextView {
        val ink = if (active) 0xFF16120E.toInt() else TEXT
        val t = tv(ctx, text, 12f,
            if (glass) (if (active) 0xFFFFF2D6.toInt() else 0xFFEDE4D4.toInt()) else ink,
            bold = active)
        t.gravity = Gravity.CENTER
        t.setPadding(dp(ctx, 12), dp(ctx, 6), dp(ctx, 12), dp(ctx, 6))
        t.background = when {
            glass -> GlassDrawable.background(ctx, active, 20f)
            active -> round(ctx, GOLD, 20f)
            else -> round(ctx, CARD2, 20f, 1, LINE)
        }
        t.isClickable = true
        return t
    }"""
assert old_chip in s
s = s.replace(old_chip, new_chip, 1)
io.open(p, 'w', encoding='utf-8', newline='').write(s)

# 2) Prefs：加开关
p = 'data/Prefs.kt'
s = io.open(p, encoding='utf-8').read()
anchor = "    var autoLogin: Boolean"
add = """    /** 液态玻璃按钮（默认开）。 */
    var glassUi: Boolean
        get() = sp.getBoolean("glass_ui", true)
        set(v) = sp.edit().putBoolean("glass_ui", v).apply()

    var autoLogin: Boolean"""
assert anchor in s
s = s.replace(anchor, add, 1)
io.open(p, 'w', encoding='utf-8', newline='').write(s)
print('ui + prefs ok')
