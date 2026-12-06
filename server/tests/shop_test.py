#!/usr/bin/env python3
"""2.0.0 装扮商店与房间事件流自测（存储层，不需要起 HTTPS 实例）。"""

from __future__ import annotations

import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

from store import Store  # noqa: E402
from shop import CATALOG, BY_ID, ShopError, DEFAULT_EQUIPPED  # noqa: E402

PASS = FAIL = 0


def check(name, ok, detail=""):
    global PASS, FAIL
    if ok:
        PASS += 1
        print("  \033[32m✓\033[0m " + name)
    else:
        FAIL += 1
        print("  \033[31m✗\033[0m " + name + "  " + str(detail)[:160])


def main():
    global PASS, FAIL
    tmp = tempfile.mkdtemp(prefix="muyu-shop-")
    s = Store(os.path.join(tmp, "test.db"))
    u1 = s.create_user("shopper", "pub1")
    u2 = s.create_user("insider", "pub2", internal=1)

    print("[1] 商品目录与价格")
    check("6 个分类齐全（含天幕）", {i["cat"] for i in CATALOG} ==
          {"skin", "sound", "bless", "font", "entry", "scene"})
    check("默认商品全部 0 金币", all(BY_ID[v]["price"] == 0 for v in DEFAULT_EQUIPPED.values()))
    check("价格合理（8..55）", all(0 <= i["price"] <= 55 for i in CATALOG))
    check("马年限定存在", any(i.get("motif") == "horse" or i.get("effect") == "horse" for i in CATALOG))
    check("商品 id 不重复", len({i["id"] for i in CATALOG}) == len(CATALOG),
          [i["id"] for i in CATALOG if sum(1 for j in CATALOG if j["id"] == i["id"]) > 1])

    print("[2] 金币累计：100 功德 = 1 金币")
    s.apply_ops(u1, [{"id": "op-%08d" % i, "delta": 1, "ts": int(time.time())}
                     for i in range(100)])
    acc = s.shop_account(u1)
    check("100 功德 = 1 金币", acc["coins"] == 1, acc)
    _, rev = s.get_count(u1)
    check("归零不清金币", s.reset_count(u1, rev) is not None and
          s.shop_account(u1)["coins"] == 1)

    print("[3] 购买与装备")
    try:
        s.shop_buy(u1, "skin_panda")
        check("金币不足应拒绝", False)
    except ShopError as e:
        check("金币不足应拒绝", e.code == "NOT_ENOUGH", e.code)
    s.apply_ops(u1, [{"id": "op2-%06d" % i, "delta": 1, "ts": int(time.time())}
                     for i in range(1200)])
    cat = s.shop_buy(u1, "skin_panda")
    check("购买熊猫皮肤成功", cat["coins"] == 1 and
          any(i["id"] == "skin_panda" and i["owned"] for i in cat["items"]), cat.get("coins"))
    eq = s.shop_equip(u1, "skin", "skin_panda")
    check("装备熊猫皮肤", eq["equipped"]["skin"] == "skin_panda")
    try:
        s.shop_equip(u1, "skin", "skin_horse")
        check("未拥有不能装备", False)
    except ShopError as e:
        check("未拥有不能装备", e.code == "NOT_OWNED")
    try:
        s.shop_equip(u1, "sound", "skin_panda")
        check("槽位不匹配应拒绝", False)
    except ShopError as e:
        check("槽位不匹配应拒绝", e.code == "BAD_ITEM")

    print("[4] 内部账号全拥有")
    cat2 = s.shop_catalog(u2, internal=True)
    check("internal 全拥有", cat2["internal"] and all(i["owned"] for i in cat2["items"]))
    s.shop_equip(u2, "entry", "entry_firework", internal=True)
    cos2 = s.shop_cosmetics(u2)
    check("internal 可装备任意入场动效", cos2["entry"] == "firework", cos2)

    print("[4b] 后台加减功德（金币等额跟随）")
    u3 = s.create_user("adjustee", "pub3")
    base = s.shop_account(u3)
    rev0 = s.get_count(u3, touch=False)[1]
    r = s.admin_adjust_merit(u3, 5000)
    check("加 5000 功德 → 功德 5000", r["merit"] == 5000, r)
    check("加 5000 功德 → 金币 +50", r["coinDelta"] == 50 and r["coins"] == base["coins"] + 50, r)
    check("rev 递增（客户端下次拉取会采纳新的功德值）",
          s.get_count(u3, touch=False)[1] > rev0, s.get_count(u3, touch=False)[1])
    check("服务端功德与账本同源", s.get_count(u3, touch=False)[0] == 5000)
    r2 = s.admin_adjust_merit(u3, -2000)
    check("减 2000 功德 → 功德 3000", r2["merit"] == 3000, r2)
    check("减 2000 功德 → 金币 -20", r2["coinDelta"] == -20, r2)

    # 花掉一部分金币后再猛减：金币不许变成负数
    s.shop_earn(u3, 300)
    s.shop_buy(u3, "skin_panda")
    before = s.shop_account(u3)
    r3 = s.admin_adjust_merit(u3, -999999)
    after = s.shop_account(u3)
    check("减少到底时功德不为负", r3["merit"] == 0, r3)
    check("减少到底时金币不为负", after["coins"] >= 0, after)
    check("金币刚好被扣到 0（不再往下扣）", after["coins"] == 0, after)
    check("花掉的金币不会被倒找回来", after["spent"] == before["spent"], after)

    # 小幅调整（不足 100）只影响功德进度条，不产生金币
    u4 = s.create_user("smallstep", "pub4")
    c0 = s.shop_account(u4)
    r4 = s.admin_adjust_merit(u4, 60)
    c1 = s.shop_account(u4)
    check("+60 功德不影响金币", r4["merit"] == 60 and c1["coins"] == c0["coins"], r4)
    check("进度条累计到 60", c1["progress"] == c1["taps"] % 100, c1)

    print("[4c] 后台单独加减金币（功德不动）")
    u5 = s.create_user("coinonly", "pub5")
    s.apply_ops(u5, [{"id": "c5-%08d" % i, "delta": 1, "ts": int(time.time())}
                     for i in range(500)])          # 500 功德 = 5 金币
    merit0, _ = s.get_count(u5, touch=False)
    c_start = s.shop_account(u5)
    check("初始 500 功德 = 5 金币", c_start["coins"] == 5, c_start)
    r5 = s.admin_adjust_coins(u5, 100)
    check("送 100 金币 → 余额 105", r5["coins"] == 105 and r5["coinDelta"] == 100, r5)
    check("送金币不动功德", s.get_count(u5, touch=False)[0] == merit0, s.get_count(u5, touch=False)[0])
    check("送的金币不受功德额度限制", r5["bonus"] == 100, r5)
    # 花掉一部分，再继续敲：bonus 与「功德换算」两套来源互不干扰
    s.shop_buy(u5, "entry_petal")                  # -12
    c_after_buy = s.shop_account(u5)
    check("购买正常扣金币", c_after_buy["coins"] == 93, c_after_buy)
    s.apply_ops(u5, [{"id": "c5b-%08d" % i, "delta": 1, "ts": int(time.time())}
                     for i in range(100)])          # 再攒 1 金币
    check("送的金币不影响正常累计", s.shop_account(u5)["coins"] == 94, s.shop_account(u5))
    # 扣金币：先扣 bonus，余额不会负
    merit_before_cut = s.get_count(u5, touch=False)[0]
    r6 = s.admin_adjust_coins(u5, -1000)
    check("猛扣金币 → 归零不为负", r6["coins"] == 0 and r6["coinDelta"] == -94, r6)
    check("扣完金币功德依然不变", s.get_count(u5, touch=False)[0] == merit_before_cut,
          s.get_count(u5, touch=False)[0])
    r7 = s.admin_adjust_coins(u5, 7)
    check("再送 7 金币", r7["coins"] == 7 and r7["coinDelta"] == 7, r7)

    print("[5] 房间事件流")
    s.room_post("pk", 1, u1, "enter", skin="skin_panda", effect="petal", name="shopper")
    seq = s.room_post("pk", 1, u1, "tap", skin="skin_panda", extra=str(int(time.time() * 1000)))
    events, last = s.room_events("pk", 1, 0)
    check("入场 + 敲击事件都拿到", len(events) == 2 and events[0]["type"] == "enter", events)
    check("皮肤随事件下发", events[1]["skin"] == "skin_panda")
    after, last2 = s.room_events("pk", 1, seq - 1)
    check("增量只取新事件", len(after) == 1 and last2 == seq, after)
    s.room_taps("jam", 2, u2, [111, 222, 333])
    ev, _ = s.room_events("jam", 2, 0)
    check("合奏批量敲击 3 条", len(ev) == 3, len(ev))

    print("\n结果：%d 通过 / %d 失败" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
