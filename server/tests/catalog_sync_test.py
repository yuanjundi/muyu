#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""2.1.0 跨端一致性自测：服务端商品目录 ↔ 客户端映射表。

为什么要单独测：
  * 客户端 ShopKit.kt 里维护了一份同构的映射（房间事件只带 itemId，
    客户端必须自己知道每个皮肤的调色板和纹样）。
  * 两边漏改就会出现「商店里是熊猫，房间里变回原木」这种怪事，
    而且往往只在真机多人房间里才暴露，测试阶段根本看不到。
  * 音色索引还必须落在 SoundBank 的音频资源表范围内，超了就是静音或崩溃。
"""

from __future__ import annotations

import io
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from shop import CATALOG  # noqa: E402

ANDROID = os.path.join(ROOT, "..", "android", "app", "src", "main", "java",
                       "com", "muyu", "woodfish")
SHOP_KIT = os.path.join(ANDROID, "core", "ShopKit.kt")
SOUND_BANK = os.path.join(ANDROID, "core", "SoundBank.kt")
SKIN_ART = os.path.join(ROOT, "..", "android", "app", "src", "main", "java",
                        "com", "muyu", "woodfish", "ui", "SkinArt.kt")

PASS = FAIL = 0


def check(name, ok, detail=""):
    global PASS, FAIL
    if ok:
        PASS += 1
        print("  [32m✓[0m " + name)
    else:
        FAIL += 1
        print("  [31m✗[0m " + name + "  " + str(detail)[:200])


def ids_in(src, table):
    """从 ShopKit.kt 的 `private val XXX = mapOf(...)` 里抠出 "id" to 形式的键。"""
    m = re.search(r"private val " + table + r" = mapOf\((.*?)\n    \)", src, re.S)
    if not m:
        return None
    return set(re.findall(r'"([a-z]+_[a-z0-9_]+)"\s+to', m.group(1)))


def main():
    global PASS, FAIL
    if not os.path.exists(SHOP_KIT):
        print("找不到客户端 ShopKit.kt：%s" % SHOP_KIT)
        return 1

    src = io.open(SHOP_KIT, encoding="utf-8").read()
    tables = {"skin": "SKINS", "sound": "SOUND", "bless": "BLESS",
              "font": "STYLE", "entry": "ENTRY"}
    for cat, table in tables.items():
        kit_ids = ids_in(src, table)
        if kit_ids is None:
            check("客户端 %s 映射表可解析" % table, False)
            continue
        srv_ids = {i["id"] for i in CATALOG if i["cat"] == cat}
        check("%s id 两边一致（%d 件）" % (cat, len(srv_ids)), kit_ids == srv_ids,
              "仅服务端:%s 仅客户端:%s" % (sorted(srv_ids - kit_ids),
                                        sorted(kit_ids - srv_ids)))

    # 音色索引必须落在 SoundBank 的资源表范围内
    if os.path.exists(SOUND_BANK):
        bank = io.open(SOUND_BANK, encoding="utf-8").read()
        n_raw = len(re.findall(r"R\.raw\.", bank))
        max_idx = max(int(i.get("index", 0)) for i in CATALOG if i["cat"] == "sound")
        check("音色索引在音频资源表范围内（%d 段资源）" % n_raw, max_idx < n_raw,
              "最大索引 %d" % max_idx)
        # SoundBank 里的 raw 文件必须都真实存在
        raw_dir = os.path.join(ROOT, "..", "android", "app", "src", "main", "res", "raw")
        names = re.findall(r"R\.raw\.(\w+)", bank)
        missing = [n for n in names
                   if not os.path.exists(os.path.join(raw_dir, n + ".wav"))]
        check("SoundBank 引用的音频文件都存在", not missing, missing)
    else:
        check("SoundBank.kt 存在", False, SOUND_BANK)

    # 皮肤的 motif / 入场的 effect 必须在 SkinArt 里有对应实现
    if os.path.exists(SKIN_ART):
        art = io.open(SKIN_ART, encoding="utf-8").read()
        motifs = {i.get("motif") for i in CATALOG if i["cat"] == "skin"} - {""}
        effects = {i.get("effect") for i in CATALOG if i["cat"] == "entry"} - {""}
        miss_m = sorted(m for m in motifs if ('"%s" ->' % m) not in art)
        miss_e = sorted(e for e in effects if ('"%s" ->' % e) not in art)
        check("皮肤纹样都在 SkinArt 里实现", not miss_m, miss_m)
        check("入场特效都在 SkinArt 里实现", not miss_e, miss_e)
    else:
        check("SkinArt.kt 存在", False, SKIN_ART)

    # 祝福主题索引必须落在客户端 Blessings.sets 的范围内
    blessings_path = os.path.join(ANDROID, "ui", "Blessings.kt")
    if os.path.exists(blessings_path):
        bsrc = io.open(blessings_path, encoding="utf-8").read()
        sets_block = re.search(r"val sets = listOf\((.*?)\n    \)", bsrc, re.S)
        n_sets = len(re.findall(r'Set\(', sets_block.group(1))) if sets_block else 0
        max_set = max(int(i.get("set", 0)) for i in CATALOG if i["cat"] == "bless")
        check("祝福主题索引在客户端主题表范围内（%d 个主题）" % n_sets, max_set < n_sets,
              "最大索引 %d" % max_set)
    else:
        check("Blessings.kt 存在", False, blessings_path)

    # 字体样式索引必须落在客户端 Styles.all 的范围内
    styles_path = os.path.join(ANDROID, "ui", "Blessings.kt")
    if os.path.exists(styles_path):
        ssrc = io.open(styles_path, encoding="utf-8").read()
        styles_block = re.search(r"val all = listOf\((.*?)\n    \)", ssrc, re.S)
        n_styles = len(re.findall(r"BlessStyle\(", styles_block.group(1))) if styles_block else 0
        max_style = max(int(i.get("style", 0)) for i in CATALOG if i["cat"] == "font")
        check("字体样式索引在客户端样式表范围内（%d 种样式）" % n_styles,
              max_style < n_styles, "最大索引 %d" % max_style)

    # 每个分类至少 6 件，商店才逛得起来
    for cat in ("skin", "sound", "bless", "font", "entry"):
        n = len([i for i in CATALOG if i["cat"] == cat])
        check("%s 分类至少 6 件" % cat, n >= 6, n)

    print("结果：%d 通过 / %d 失败" % (PASS, FAIL))
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
