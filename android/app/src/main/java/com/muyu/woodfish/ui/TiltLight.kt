package com.muyu.woodfish.ui

import android.content.Context
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import kotlin.math.abs

/**
 * 姿态光源：天幕的「实时光影」由手机怎么拿决定。
 *
 * 用 **旋转矢量传感器（陀螺仪 + 加速度融合）** 而不是裸陀螺仪：
 * 裸陀螺仪会漂，几分钟后背景就歪到一边；旋转矢量给的是绝对姿态，稳定。
 * 只取 roll（左右倾斜）和 pitch（前后仰），**不取 yaw（罗盘朝向）** ——
 * 否则用户原地转个身，天幕会跟着疯狂平移。
 *
 * 进入房间时记一次基线，之后用相对倾斜量（±0.38 弧度 ≈ ±22°）映射到 [-1, 1]，
 * 再做低通滤波，手抖不会让光斑乱跳。
 */
object TiltLight : SensorEventListener {

    @Volatile var x = 0f
        private set
    @Volatile var y = 0f
        private set

    private var sm: SensorManager? = null
    private var sensor: Sensor? = null
    private var running = false

    private var baseRoll = Float.NaN
    private var basePitch = Float.NaN
    private var lastX = 0f
    private var lastY = 0f

    fun start(ctx: Context) {
        if (running) return
        val mgr = ctx.applicationContext.getSystemService(Context.SENSOR_SERVICE)
            as? SensorManager ?: return
        val s = mgr.getDefaultSensor(Sensor.TYPE_ROTATION_VECTOR)
            ?: mgr.getDefaultSensor(Sensor.TYPE_GAME_ROTATION_VECTOR)
            ?: return
        sm = mgr
        sensor = s
        baseRoll = Float.NaN
        basePitch = Float.NaN
        lastX = 0f
        lastY = 0f
        x = 0f
        y = 0f
        running = mgr.registerListener(this, s, SensorManager.SENSOR_DELAY_GAME)
    }

    fun stop() {
        sm?.unregisterListener(this)
        running = false
    }

    override fun onSensorChanged(event: SensorEvent) {
        if (event.sensor.type != Sensor.TYPE_ROTATION_VECTOR &&
            event.sensor.type != Sensor.TYPE_GAME_ROTATION_VECTOR) return
        val rm = FloatArray(9)
        SensorManager.getRotationMatrixFromVector(rm, event.values)
        val orient = FloatArray(3)
        SensorManager.getOrientation(rm, orient)
        val roll = orient[2]
        val pitch = orient[1]
        if (baseRoll.isNaN()) {
            baseRoll = roll
            basePitch = pitch
            return
        }
        // ±0.38 弧度内线性映射（原 0.45）：同样的倾斜量位移更明显，光感更「活」
        val tx = ((roll - baseRoll) / 0.38f).coerceIn(-1f, 1f)
        val ty = ((pitch - basePitch) / 0.38f).coerceIn(-1f, 1f)
        // 低通：0.21（原 0.18）跟手一点，仍能压住手抖
        lastX += (tx - lastX) * 0.21f
        lastY += (ty - lastY) * 0.21f
        x = if (abs(lastX) < 0.006f) 0f else lastX
        y = if (abs(lastY) < 0.006f) 0f else lastY
    }

    override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) = Unit
}
