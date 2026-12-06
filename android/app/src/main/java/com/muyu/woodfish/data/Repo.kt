package com.muyu.woodfish.data

import android.content.ContentValues
import android.content.Context
import android.database.sqlite.SQLiteDatabase
import android.database.sqlite.SQLiteOpenHelper
import android.util.Base64
import com.muyu.woodfish.core.LocalUser
import java.security.SecureRandom

data class Op(val id: String, val delta: Int, val ts: Long)

/**
 * 本地计数 + 待上传操作队列。
 *
 * 每次敲击先落库（本地计数 +1、写一条 op），再异步上传；
 * 服务端按 op_id 幂等，所以断线重传不会多计。
 * state.count 是「界面显示值」，= 服务端已确认值 + 本地未上传增量。
 */
object Repo {
    private lateinit var helper: Helper
    private val lock = Any()
    private val random = SecureRandom()

    fun init(ctx: Context) {
        helper = Helper(ctx.applicationContext)
    }

    private class Helper(ctx: Context) : SQLiteOpenHelper(ctx, "muyu.db", null, 1) {
        override fun onCreate(db: SQLiteDatabase) {
            db.execSQL(
                "CREATE TABLE state(username TEXT PRIMARY KEY, count INTEGER NOT NULL DEFAULT 0," +
                    " rev INTEGER NOT NULL DEFAULT 0, updated INTEGER NOT NULL DEFAULT 0)"
            )
            db.execSQL(
                "CREATE TABLE outbox(op_id TEXT PRIMARY KEY, username TEXT NOT NULL," +
                    " delta INTEGER NOT NULL, ts INTEGER NOT NULL)"
            )
            db.execSQL("CREATE INDEX idx_outbox_user ON outbox(username, ts)")
        }

        override fun onUpgrade(db: SQLiteDatabase, oldVersion: Int, newVersion: Int) = Unit
    }

    private fun newOpId(): String {
        val raw = ByteArray(9)
        random.nextBytes(raw)
        return Base64.encodeToString(raw, Base64.NO_WRAP or Base64.URL_SAFE or Base64.NO_PADDING)
    }

    private fun ensureUser(db: SQLiteDatabase, user: String) {
        db.execSQL(
            "INSERT OR IGNORE INTO state(username, count, rev, updated) VALUES(?,0,0,0)",
            arrayOf(user)
        )
    }

    private fun countLocked(db: SQLiteDatabase, user: String): Long {
        db.rawQuery("SELECT \"count\" FROM state WHERE username=?", arrayOf(user)).use { c ->
            return if (c.moveToFirst()) c.getLong(0) else 0L
        }
    }

    fun count(user: String): Long = synchronized(lock) {
        val db = helper.readableDatabase
        ensureUser(db, user)
        countLocked(db, user)
    }

    fun bump(user: String): Long = synchronized(lock) {
        val db = helper.writableDatabase
        var before = 0L
        db.beginTransaction()
        try {
            ensureUser(db, user)
            before = countLocked(db, user)
            val ts = System.currentTimeMillis()
            db.execSQL(
                "INSERT INTO outbox(op_id, username, delta, ts) VALUES(?,?,1,?)",
                arrayOf(newOpId(), user, ts)
            )
            // 列名加引号：count 和 SQLite 内置函数同名，明确告诉解析器这是列
            db.execSQL(
                "UPDATE state SET \"count\"=\"count\"+1, updated=? WHERE username=?",
                arrayOf(ts, user)
            )
            db.setTransactionSuccessful()
        } finally {
            db.endTransaction()
        }
        val after = countLocked(db, user)
        // 写不进去就要立刻喊出来，别让界面安安静静地不变
        check(after > before) { "本地计数没有递增（$before -> $after）" }
        after
    }

    // 单批上限 32 条：一次请求的 body 控制在 2KB 以内，
    // 免得在某些 IPv6 链路上撞 PMTU 黑洞（小包能过、大包直接丢）。
    fun pending(user: String, limit: Int = 32): List<Op> = synchronized(lock) {
        val out = ArrayList<Op>()
        helper.readableDatabase.rawQuery(
            "SELECT op_id, delta, ts FROM outbox WHERE username=? ORDER BY ts ASC LIMIT ?",
            arrayOf(user, limit.toString())
        ).use { c ->
            while (c.moveToNext()) out.add(Op(c.getString(0), c.getInt(1), c.getLong(2)))
        }
        out
    }

    fun pendingCount(user: String): Int = synchronized(lock) {
        helper.readableDatabase.rawQuery(
            "SELECT COUNT(*) FROM outbox WHERE username=?", arrayOf(user)
        ).use { if (it.moveToFirst()) it.getInt(0) else 0 }
    }

    fun ack(user: String, ids: Collection<String>) = synchronized(lock) {
        if (ids.isEmpty()) return@synchronized
        val db = helper.writableDatabase
        db.beginTransaction()
        try {
            val placeholders = ids.joinToString(",") { "?" }
            db.execSQL(
                "DELETE FROM outbox WHERE username=? AND op_id IN ($placeholders)",
                arrayOf(user, *ids.toTypedArray())
            )
            db.setTransactionSuccessful()
        } finally {
            db.endTransaction()
        }
    }

    fun rev(user: String): Long = synchronized(lock) {
        helper.readableDatabase.rawQuery(
            "SELECT rev FROM state WHERE username=?", arrayOf(user)
        ).use { if (it.moveToFirst()) it.getLong(0) else 0L }
    }

    /** 服务端结果落地：显示值 = 服务端计数 + 本地还没传上去的增量。 */
    fun applyServer(user: String, serverCount: Long, serverRev: Long): Long = synchronized(lock) {
        val db = helper.writableDatabase
        db.beginTransaction()
        try {
            ensureUser(db, user)
            val pending = db.rawQuery(
                "SELECT COALESCE(SUM(delta),0) FROM outbox WHERE username=?", arrayOf(user)
            ).use { if (it.moveToFirst()) it.getLong(0) else 0L }
            val local = countLocked(db, user)
            var target = serverCount + pending
            // 只要本地还有没确认的增量，服务端就不该比「本地 - 增量」更小。
            // 真比它小只有两种可能：服务端被 CLI 归零过，或者这是迟到的旧响应。
            // 两种情况都别在 pending 没清空时把界面数字往下拽。
            if (pending > 0 && target < local) target = local
            if (target < 0) target = 0
            val values = ContentValues()
            values.put("count", target)
            values.put("rev", serverRev)
            values.put("updated", System.currentTimeMillis())
            db.update("state", values, "username=?", arrayOf(user))
            db.setTransactionSuccessful()
        } finally {
            db.endTransaction()
        }
        countLocked(db, user)
    }

    /**
     * 把「不登录 · 只在本机敲」攒下的功德并入某个账号。
     *
     * 本地模式的计数挂在 `LocalUser.NAME` 名下，登录后界面读的是账号名，
     * 两份数据互不相干 —— 不合并的话本地敲的永远上不了云。
     *
     * 做法：把 local 的待传 op 全部改挂到目标账号（op_id 不变，服务端按 op_id 幂等），
     * 若计数与 op 总额对不上（例如 op 曾被 ack 但计数还在）就补一条差额 op，
     * 最后把 local 的计数清零。返回并入的次数。
     */
    fun mergeLocalInto(account: String): Long = synchronized(lock) {
        if (account.isEmpty() || account == LocalUser.NAME) return 0L
        val db = helper.writableDatabase
        var moved = 0L
        db.beginTransaction()
        try {
            ensureUser(db, LocalUser.NAME)
            ensureUser(db, account)
            val localCount = countLocked(db, LocalUser.NAME)
            if (localCount <= 0) {
                db.setTransactionSuccessful()
                return 0L
            }
            val outboxLocal = db.rawQuery(
                "SELECT COALESCE(SUM(delta),0) FROM outbox WHERE username=?",
                arrayOf(LocalUser.NAME)
            ).use { if (it.moveToFirst()) it.getLong(0) else 0L }
            db.execSQL("UPDATE outbox SET username=? WHERE username=?",
                arrayOf(account, LocalUser.NAME))
            // 计数比队列多出来的部分补一条 op，保证云端能拿到全部次数
            val gap = localCount - outboxLocal
            if (gap > 0) {
                db.execSQL(
                    "INSERT INTO outbox(op_id, username, delta, ts) VALUES(?,?,?,?)",
                    arrayOf(newOpId(), account, gap.coerceAtMost(Int.MAX_VALUE.toLong()).toInt(),
                        System.currentTimeMillis())
                )
            }
            db.execSQL("UPDATE state SET \"count\"=\"count\"+? WHERE username=?",
                arrayOf(localCount, account))
            db.execSQL("UPDATE state SET \"count\"=0 WHERE username=?", arrayOf(LocalUser.NAME))
            moved = localCount
            db.setTransactionSuccessful()
        } finally {
            db.endTransaction()
        }
        moved
    }

    fun clearOps(user: String) = synchronized(lock) {
        helper.writableDatabase.delete("outbox", "username=?", arrayOf(user))
    }

    fun forceZero(user: String, rev: Long) = synchronized(lock) {
        val db = helper.writableDatabase
        val values = ContentValues()
        values.put("count", 0)
        values.put("rev", rev)
        values.put("updated", System.currentTimeMillis())
        db.update("state", values, "username=?", arrayOf(user))
    }
}
