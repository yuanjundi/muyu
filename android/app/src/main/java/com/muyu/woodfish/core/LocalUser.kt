package com.muyu.woodfish.core

/**
 * 本地模式用的虚拟账号。
 *
 * 只是 SQLite 里 state / outbox 表的一个 username，不会发到任何服务器；
 * 用固定字符串是为了复用同一套 Repo 逻辑，不用为本地模式单开一条代码路径。
 */
object LocalUser {
    const val NAME = "local"
}
