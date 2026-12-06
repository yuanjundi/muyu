"""2.0.0 装扮商店：金币账本、商品目录、购买/装备、房间展示事件流。

经济规则：
  * 每敲 1 次功德 = 1 "功德点"，累计 100 点 = 1 金币（store.apply_ops 里累计 taps）。
  * 归零只清当前计数，不清累计 taps —— 攒金币的努力不会因为 reset 白费。
  * 购买扣 spent（金币），不扣功德本金；装备免费，随时切换。
  * internal 账号（mama / WorkBuddy）自动拥有全部商品，仍可正常「装备」。

房间事件流：
  * PK / 合奏房间内的入场动效与敲击事件由服务端中继，其他端轮询播放。
  * 事件 10 分钟后自动清理，避免长跑库膨胀。
"""

from __future__ import annotations

import json
import time

# 分类：skin 木鱼皮肤 / sound 音色 / bless 祝福 / font 字体 / entry 入场动效
# price 单位金币 = 100 功德。最便宜 8 金币（800 次），最贵 55 金币（5500 次）——
# 单件几小时可拿到，全收集要肝很久，但不至于永远拿不到。
CATALOG = [
    # ---------------- 木鱼皮肤（卡通形象 + 年份特征） ----------------
    {"id": "skin_default", "cat": "skin", "name": "经典檀木", "price": 0,
     "desc": "原木色木鱼，最耐看的老朋友", "palette": ["#A86B36", "#7E4A22", "#532C13", "#261305"],
     "accent": "#F0C98A", "motif": ""},
    {"id": "skin_panda", "cat": "skin", "name": "熊猫团团", "price": 12,
     "desc": "黑白团子 + 竹叶，敲一下就想rua", "palette": ["#FAF7EF", "#D7D2C6", "#3A3A3A", "#171717"],
     "accent": "#7FBF6A", "motif": "panda"},
    {"id": "skin_horse", "cat": "skin", "name": "丙午赤兔", "price": 25,
     "desc": "2026 马年限定：火鬃金蹄，一击千里",
     "palette": ["#F0924B", "#D45234", "#932716", "#4A1006"],
     "accent": "#FFD183", "motif": "horse"},
    {"id": "skin_frog", "cat": "skin", "name": "青蛙旺财", "price": 18,
     "desc": "绿皮大眼，敲一下呱呱发财", "palette": ["#A3D96B", "#5FAE48", "#2E7A39", "#154522"],
     "accent": "#F6E56C", "motif": "frog"},
    {"id": "skin_star", "cat": "skin", "name": "星河萌宠", "price": 32,
     "desc": "深空蓝 + 小星星，尾巴会发光", "palette": ["#7FA6F5", "#495FC4", "#2B337E", "#12144A"],
     "accent": "#FFF1A8", "motif": "star"},
    {"id": "skin_dragon", "cat": "skin", "name": "云龙出海", "price": 38,
     "desc": "青金龙鳞，龙须一抖就下雨", "palette": ["#6FD6C2", "#2D9DA4", "#145C7A", "#082A4A"],
     "accent": "#F2D99B", "motif": "dragon"},
    {"id": "skin_gold", "cat": "skin", "name": "金蟾送福", "price": 45,
     "desc": "满身金元宝，财运敲出来", "palette": ["#FFE28A", "#E8B94A", "#B77A21", "#6E430D"],
     "accent": "#FFF6C8", "motif": "gold"},
    # 2.1.0 新增皮肤
    {"id": "skin_cat", "cat": "skin", "name": "招财猫", "price": 12,
     "desc": "三角耳 + 金铃铛，敲一下就有猫来财",
     "palette": ["#F7C173", "#D99246", "#A85F27", "#5C2F0E"],
     "accent": "#FFE07A", "motif": "cat"},
    {"id": "skin_celadon", "cat": "skin", "name": "青瓷冰裂", "price": 16,
     "desc": "雨过天青云破处，瓷面一道冰裂纹",
     "palette": ["#D9EFE4", "#9EC9B8", "#5E9A88", "#274E45"],
     "accent": "#EAF7F0", "motif": "celadon"},
    {"id": "skin_cream", "cat": "skin", "name": "奶油泡芙", "price": 14,
     "desc": "顶上一坨奶油 + 一颗草莓，甜到敲不动",
     "palette": ["#FCEFD8", "#E7C79C", "#B98F5C", "#6A4A26"],
     "accent": "#FF8FA3", "motif": "cream"},
    {"id": "skin_bamboo", "cat": "skin", "name": "竹影清风", "price": 18,
     "desc": "竹节竖纹，落叶有声，敲起来干脆",
     "palette": ["#CBE58C", "#8FBC53", "#558C31", "#245016"],
     "accent": "#EAF7C4", "motif": "bamboo"},
    {"id": "skin_koi", "cat": "skin", "name": "锦鲤小福", "price": 22,
     "desc": "朱红锦鲤，甩尾带出好运水花",
     "palette": ["#F6B08A", "#DE6A43", "#9E2F1E", "#4E100A"],
     "accent": "#FFF0D8", "motif": "koi"},
    {"id": "skin_cyber", "cat": "skin", "name": "赛博红警", "price": 26,
     "desc": "霓虹灯管 + 电路纹，赛博功德机",
     "palette": ["#5A6BE0", "#3B45A8", "#222A6B", "#0C1030"],
     "accent": "#48E8FF", "motif": "cyber"},
    {"id": "skin_aurora", "cat": "skin", "name": "极光雪狐", "price": 30,
     "desc": "绿紫极光披身，尾巴落雪",
     "palette": ["#B6E6D6", "#6FC3A9", "#3E8A7C", "#16403C"],
     "accent": "#C7A6FF", "motif": "aurora"},
    {"id": "skin_gilded", "cat": "skin", "name": "鎏金神佛", "price": 42,
     "desc": "头光加持，满身金纹，敲一下更虔诚",
     "palette": ["#F2D89A", "#C79A45", "#8A5A18", "#3E2708"],
     "accent": "#FFF3CE", "motif": "gilded"},

    # ---------------- 音色 ----------------
    {"id": "sound_default", "cat": "sound", "name": "老檀木", "price": 0,
     "desc": "温润原声，木鱼该有的样子", "index": 0, "rate": 1.0},
    {"id": "sound_bamboo", "cat": "sound", "name": "竹板清音", "price": 8,
     "desc": "竹板脆响，适合快敲", "index": 1, "rate": 1.0},
    {"id": "sound_bell", "cat": "sound", "name": "铜磬悠远", "price": 16,
     "desc": "铜磬余韵，禅意拉满", "index": 2, "rate": 1.0},
    {"id": "sound_electro", "cat": "sound", "name": "电子木鱼", "price": 24,
     "desc": "赛博功德，敲击自带电音味", "index": 3, "rate": 0.94},
    {"id": "sound_horsebell", "cat": "sound", "name": "马年铃鼓", "price": 30,
     "desc": "2026 限定：马蹄铃响，清脆上头", "index": 2, "rate": 1.26},
    # 2.1.0 新增音色（新增 wav 资源，索引 4 起）
    {"id": "sound_glass", "cat": "sound", "name": "玻璃清音", "price": 12,
     "desc": "薄玻璃敲一下，叮的一声透亮", "index": 4, "rate": 1.0},
    {"id": "sound_zhujian", "cat": "sound", "name": "竹简脆响", "price": 16,
     "desc": "竹片相击，短促有力", "index": 5, "rate": 1.0},
    {"id": "sound_taiko", "cat": "sound", "name": "太鼓重音", "price": 22,
     "desc": "闷头一记，震得地板嗡嗡响", "index": 6, "rate": 1.0},
    {"id": "sound_marimba", "cat": "sound", "name": "马林巴", "price": 20,
     "desc": "软木槌敲琴键，温柔有颗粒", "index": 7, "rate": 1.0},
    {"id": "sound_block", "cat": "sound", "name": "方块积木", "price": 14,
     "desc": "塑料方块的闷响，Q弹可爱", "index": 8, "rate": 1.0},
    {"id": "sound_horse_gallop", "cat": "sound", "name": "万马奔腾", "price": 34,
     "desc": "2026 限定：马蹄连环，声音一层叠一层", "index": 6, "rate": 1.38},

    # ---------------- 祝福 ----------------
    {"id": "bless_default", "cat": "bless", "name": "平安", "price": 0,
     "desc": "平安喜乐，岁岁平安", "set": 0},
    {"id": "bless_horse", "cat": "bless", "name": "马到成功", "price": 10,
     "desc": "2026 限定：一马当先，诸事顺遂", "set": 5},
    {"id": "bless_wealth", "cat": "bless", "name": "财源广进", "price": 18,
     "desc": "日进斗金，盆满钵满", "set": 1},
    {"id": "bless_exam", "cat": "bless", "name": "金榜题名", "price": 26,
     "desc": "逢考必过，前程似锦", "set": 2},
    {"id": "bless_zen", "cat": "bless", "name": "禅心", "price": 14,
     "desc": "放下即自在，心静自然凉", "set": 3},
    # 2.1.0 新增祝福（对应 Blessings.sets 的主题索引）
    {"id": "bless_love", "cat": "bless", "name": "甜蜜爱情", "price": 12,
     "desc": "愿有情人终成眷属", "set": 6},
    {"id": "bless_family", "cat": "bless", "name": "阖家安康", "price": 15,
     "desc": "一家人都平平安安", "set": 7},
    {"id": "bless_health", "cat": "bless", "name": "身体健康", "price": 13,
     "desc": "无病无灾，吃嘛嘛香", "set": 8},
    {"id": "bless_travel", "cat": "bless", "name": "一路顺风", "price": 11,
     "desc": "出门在外，平安到达", "set": 9},
    {"id": "bless_friend", "cat": "bless", "name": "友谊长存", "price": 17,
     "desc": "老朋友常聚，新朋友不断", "set": 10},
    {"id": "bless_dream", "cat": "bless", "name": "梦想成真", "price": 21,
     "desc": "念念不忘的事都有回音", "set": 11},
    {"id": "bless_catyear", "cat": "bless", "name": "喵星护体", "price": 9,
     "desc": "被猫主子选中，运气翻倍", "set": 12},

    # ---------------- 字体 ----------------
    {"id": "font_default", "cat": "font", "name": "鎏金", "price": 0,
     "desc": "经典衬线金字", "style": 0},
    {"id": "font_kai", "cat": "font", "name": "楷韵", "price": 8,
     "desc": "端正楷书，字字有筋骨", "style": 1},
    {"id": "font_round", "cat": "font", "name": "卡通圆圆", "price": 15,
     "desc": "圆头圆脑，配卡通皮肤刚好", "style": 5},
    {"id": "font_seal", "cat": "font", "name": "古篆", "price": 24,
     "desc": "金石味，印章感", "style": 4},
    # 2.1.0 新增字体（对应 Styles.all 的样式索引）
    {"id": "font_neon", "cat": "font", "name": "赛博霓虹", "price": 20,
     "desc": "荧光字，敲一下屏幕都亮", "style": 3},
    {"id": "font_red", "cat": "font", "name": "朱砂手札", "price": 13,
     "desc": "红纸黑字，年底味十足", "style": 1},
    {"id": "font_ink", "cat": "font", "name": "水墨留白", "price": 16,
     "desc": "墨色淡雅，留白处见禅意", "style": 2},
    {"id": "font_white", "cat": "font", "name": "素白极简", "price": 11,
     "desc": "干干净净，不加修饰", "style": 5},
    {"id": "font_round2", "cat": "font", "name": "圆体软糖", "price": 15,
     "desc": "圆头圆脑，跟卡通皮肤绝配", "style": 6},
    {"id": "font_pen", "cat": "font", "name": "手写钢笔", "price": 22,
     "desc": "像写在贺卡上的字", "style": 7},

    # ---------------- 房间入场动效 ----------------
    # ---- 天幕（2.4.2）：入场时铺满全屏的动态背景，双方/全房都看得到 ----
    {"id": "scene_none", "cat": "scene", "name": "夜色", "price": 0,
     "desc": "默认的半透明黑场", "scene": "none"},
    {"id": "scene_stars", "cat": "scene", "name": "星河", "price": 52,
     "desc": "缓缓漂移的星带", "scene": "stars"},
    {"id": "scene_aurora", "cat": "scene", "name": "极光", "price": 46,
     "desc": "绿紫色的极光帘", "scene": "aurora"},
    {"id": "scene_sakura", "cat": "scene", "name": "落樱", "price": 26,
     "desc": "花瓣随风飘落", "scene": "sakura"},
    {"id": "scene_ocean", "cat": "scene", "name": "深海", "price": 32,
     "desc": "下沉的光斑与波纹", "scene": "ocean"},
    {"id": "scene_snow", "cat": "scene", "name": "雪夜", "price": 20,
     "desc": "安静落雪", "scene": "snow"},
    {"id": "scene_fire", "cat": "scene", "name": "流火", "price": 38,
     "desc": "向上飘的火星", "scene": "fire"},

    {"id": "entry_none", "cat": "entry", "name": "朴素入场", "price": 0,
     "desc": "安安静静坐下来", "effect": ""},
    {"id": "entry_petal", "cat": "entry", "name": "花瓣雨", "price": 12,
     "desc": "入场时飘一场粉色花瓣", "effect": "petal"},
    {"id": "entry_seal", "cat": "entry", "name": "福印降临", "price": 20,
     "desc": "朱红福印啪一声盖下来", "effect": "seal"},
    {"id": "entry_horse", "cat": "entry", "name": "马踏飞燕", "price": 30,
     "desc": "2026 限定：金蹄踏火，踏燕而来", "effect": "horse"},
    {"id": "entry_gold", "cat": "entry", "name": "金光万道", "price": 42,
     "desc": "金光从天而降，全场侧目", "effect": "gold"},
    {"id": "entry_firework", "cat": "entry", "name": "满堂烟火", "price": 55,
     "desc": "双色烟花炸满房间，最耀眼的仔", "effect": "firework"},
    # 2.1.0 新增入场动效
    {"id": "entry_lantern", "cat": "entry", "name": "红灯笼", "price": 18,
     "desc": "两盏大红灯笼从房梁落下，喜气冲天", "effect": "lantern"},
    {"id": "entry_sakura", "cat": "entry", "name": "樱花飘落", "price": 16,
     "desc": "粉白花瓣纷纷扬扬，春天就来了", "effect": "sakura"},
    {"id": "entry_ribbon", "cat": "entry", "name": "彩带礼花", "price": 22,
     "desc": "五彩纸屑炸开，像在剪彩", "effect": "ribbon"},
    {"id": "entry_snow", "cat": "entry", "name": "初雪轻落", "price": 14,
     "desc": "细雪无声落下，安静得刚好", "effect": "snow"},
    {"id": "entry_rainbow", "cat": "entry", "name": "彩虹拱门", "price": 26,
     "desc": "一道彩虹横跨房间，登场自带BGM", "effect": "rainbow"},
    {"id": "entry_dragon", "cat": "entry", "name": "祥龙腾云", "price": 48,
     "desc": "金龙穿云而过，年味与威严齐活", "effect": "dragoncloud"},
]

BY_ID = {i["id"]: i for i in CATALOG}
CATS = ["skin", "sound", "bless", "font", "entry"]
DEFAULT_EQUIPPED = {
    "skin": "skin_default", "sound": "sound_default", "bless": "bless_default",
    "font": "font_default", "entry": "entry_none", "scene": "scene_none",
}


class ShopError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class ShopStoreMixin:
    """挂到 Store 上，所有方法用 store._conn() 的线程局部连接。"""

    def _shop_row(self, uid: int):
        conn = self._conn()
        row = conn.execute("SELECT * FROM shop_wallets WHERE user_id=?", (int(uid),)).fetchone()
        if row is None:
            # 首次建账：把当前功德折成金币作为启动资金（1 金币 = 100 功德）。
            # 之后 apply_ops 只增 taps，归零不会把已经攒下的金币抹掉。
            u = conn.execute("SELECT count FROM users WHERE id=?", (int(uid),)).fetchone()
            seed = max(0, int(u["count"])) if u else 0
            conn.execute(
                "INSERT INTO shop_wallets(user_id,taps,spent,equipped_json,created_at) "
                "VALUES(?,?,0,?,?)",
                (int(uid), seed, json.dumps(DEFAULT_EQUIPPED), int(time.time())))
            conn.commit()
            row = conn.execute("SELECT * FROM shop_wallets WHERE user_id=?", (int(uid),)).fetchone()
        return row

    def shop_earn(self, uid: int, n: int) -> None:
        """每接受一次敲击 = 1 点功德 = 1/100 金币（存在 taps 里，整数无精度问题）。"""
        if n <= 0:
            return
        conn = self._conn()
        conn.execute(
            "INSERT INTO shop_wallets(user_id,taps,spent,equipped_json,created_at) "
            "VALUES(?,?,0,?,?) ON CONFLICT(user_id) DO UPDATE SET taps=taps+excluded.taps",
            (int(uid), int(n), json.dumps(DEFAULT_EQUIPPED), int(time.time())))
        conn.commit()

    def shop_account(self, uid: int) -> dict:
        row = self._shop_row(uid)
        taps = int(row["taps"])
        spent = int(row["spent"])
        bonus = int(row["bonus"]) if "bonus" in row.keys() else 0
        return {"taps": taps, "spent": spent, "bonus": bonus,
                "coins": taps // 100 - spent + bonus,
                "progress": taps % 100}

    def admin_adjust_merit(self, uid: int, delta: int) -> dict:
        """
        后台用的「加减功德」：功德与金币同向等额变动。

        语义上等价于「这个账号凭空多敲 / 少敲了 delta 下」：
            users.count      += delta           （界面上的功德）
            shop_wallets.taps += delta          （金币 = taps // 100 - spent + bonus）
        所以 100 功德 = 1 金币 的兑换比例保持不变，也不会出现
        「功德加了几千但金币没动」的错位。

        两边都夹在 0 以上。减少时要保证金币不为负：taps 最低只降到让金币刚好归零
        （已花掉的 spent 与后台送的 bonus 都算在内），因此实际变动量可能小于请求量，
        返回值里如实给出。
        """
        uid = int(uid)
        delta = int(delta)
        conn = self._conn()
        row = self._shop_row(uid)          # 顺带保证这个账号已经有金币账本
        taps = int(row["taps"])
        spent = int(row["spent"])
        bonus = int(row["bonus"]) if "bonus" in row.keys() else 0
        u = conn.execute("SELECT count FROM users WHERE id=?", (uid,)).fetchone()
        merit = max(0, int(u["count"])) if u else 0

        taps_new = taps + delta
        # 金币归零对应的最低 taps：floor 之后 - spent + bonus == 0
        floor_taps = max(0, (spent - bonus)) * 100
        if taps_new < floor_taps:
            taps_new = floor_taps
        if taps_new < 0:
            taps_new = 0
        merit_new = max(0, merit + delta)

        conn.execute("UPDATE users SET count=?, rev=rev+1 WHERE id=?", (merit_new, uid))
        conn.execute("UPDATE shop_wallets SET taps=? WHERE user_id=?", (taps_new, uid))
        conn.commit()

        return {
            "merit": merit_new, "meritDelta": merit_new - merit,
            "coins": taps_new // 100 - spent + bonus,
            "coinDelta": (taps_new // 100 - spent + bonus) - (taps // 100 - spent + bonus),
            "taps": taps_new, "spent": spent, "bonus": bonus,
            "progress": taps_new % 100,
        }

    def admin_adjust_coins(self, uid: int, delta: int) -> dict:
        """
        后台用的「只加减金币」：功德、已花额度都不动。

        金币 = taps // 100 - spent + bonus，这里只调 bonus：
          - 加金币 → bonus += delta（不占功德换算的额度，想送多少送多少）
          - 减金币 → 先扣 bonus，扣完再回收 spent（不能把余额扣成负数）
        这样「后台单独加金币」和「按功德换算」两套来源互不干扰，
        用户之后继续敲木鱼，金币照旧按 100 功德 = 1 枚往上长。
        """
        uid = int(uid)
        delta = int(delta)
        conn = self._conn()
        row = self._shop_row(uid)
        taps = int(row["taps"])
        spent = int(row["spent"])
        bonus = int(row["bonus"]) if "bonus" in row.keys() else 0
        earned = taps // 100            # 功德换出来的金币总额（未扣已花）
        coins = earned - spent + bonus

        want = coins + delta
        if want < 0:
            want = 0
        if want >= earned - spent:
            bonus_new = want - (earned - spent)
            spent_new = spent
        else:
            bonus_new = 0
            spent_new = earned - want          # want >= 0 时不会为负
        if bonus_new < 0:
            bonus_new = 0

        conn.execute("UPDATE shop_wallets SET bonus=?, spent=? WHERE user_id=?",
                     (bonus_new, spent_new, uid))
        conn.commit()
        u = conn.execute("SELECT count FROM users WHERE id=?", (uid,)).fetchone()
        merit = max(0, int(u["count"])) if u else 0
        coins_new = earned - spent_new + bonus_new
        return {
            "merit": merit, "meritDelta": 0,
            "coins": coins_new, "coinDelta": coins_new - coins,
            "taps": taps, "spent": spent_new, "bonus": bonus_new,
            "progress": taps % 100,
        }

    def _owned(self, uid: int) -> set[str]:
        return {str(r["item_id"]) for r in self._conn().execute(
            "SELECT item_id FROM shop_inventory WHERE user_id=?", (int(uid),))}

    def shop_catalog(self, uid: int, internal: bool = False) -> dict:
        row = self._shop_row(uid)
        owned = self._owned(uid)
        try:
            equipped = json.loads(row["equipped_json"] or "{}")
        except Exception:
            equipped = {}
        equipped = {k: equipped.get(k, DEFAULT_EQUIPPED[k]) for k in DEFAULT_EQUIPPED}
        items = []
        for it in CATALOG:
            items.append({
                "id": it["id"], "cat": it["cat"], "name": it["name"],
                "price": int(it["price"]), "desc": it["desc"],
                "palette": it.get("palette", []), "accent": it.get("accent", ""),
                "scene": it.get("scene", ""),
                "motif": it.get("motif", ""), "effect": it.get("effect", ""),
                # 2.1.0：预览与实装所需的下发字段。
                # 客户端拿这些字段直接渲染缩略图 / 试听 / 预览，不再靠本地猜测。
                "soundIndex": int(it.get("index", 0)),
                "soundRate": float(it.get("rate", 1.0)),
                "blessSet": int(it.get("set", 0)),
                "fontStyle": int(it.get("style", 0)),
                "owned": internal or int(it["price"]) == 0 or it["id"] in owned,
            })
        acc = self.shop_account(uid)
        acc.update(equipped=equipped, items=items, internal=bool(internal))
        return acc

    def shop_buy(self, uid: int, item_id: str, internal: bool = False) -> dict:
        item = BY_ID.get(str(item_id))
        if item is None:
            raise ShopError(404, "NO_ITEM", "没有这件商品")
        row = self._shop_row(uid)
        if internal or int(item["price"]) == 0 or item_id in self._owned(uid):
            return self.shop_catalog(uid, internal)
        acc = self.shop_account(uid)
        if acc["coins"] < int(item["price"]):
            raise ShopError(402, "NOT_ENOUGH",
                            "金币不够：还差 %d 金币（%d 功德）" % (
                                int(item["price"]) - acc["coins"],
                                (int(item["price"]) - acc["coins"]) * 100))
        conn = self._conn()
        with conn:
            conn.execute("INSERT OR IGNORE INTO shop_inventory(user_id,item_id,bought_at) "
                         "VALUES(?,?,?)", (int(uid), item_id, int(time.time())))
            conn.execute("UPDATE shop_wallets SET spent=spent+? WHERE user_id=?",
                         (int(item["price"]), int(uid)))
        return self.shop_catalog(uid, internal)

    def shop_equip(self, uid: int, slot: str, item_id: str,
                   internal: bool = False) -> dict:
        if slot not in DEFAULT_EQUIPPED:
            raise ShopError(400, "BAD_SLOT", "装扮槽位不正确")
        item = BY_ID.get(str(item_id))
        if item is None or item["cat"] != slot:
            raise ShopError(400, "BAD_ITEM", "商品和槽位不匹配")
        row = self._shop_row(uid)
        if not (internal or int(item["price"]) == 0 or item_id in self._owned(uid)):
            raise ShopError(403, "NOT_OWNED", "还没有兑换这件物品")
        try:
            equipped = json.loads(row["equipped_json"] or "{}")
        except Exception:
            equipped = {}
        equipped[slot] = item_id
        self._conn().execute("UPDATE shop_wallets SET equipped_json=? WHERE user_id=?",
                             (json.dumps(equipped, ensure_ascii=False), int(uid)))
        self._conn().commit()
        acc = self.shop_catalog(uid, internal)
        acc["equippedItem"] = item
        return acc

    def shop_cosmetics(self, uid: int) -> dict:
        """给房间展示用：只回当前装备的皮肤与入场动效，避免把金币等私有数据发给别人。"""
        try:
            row = self._conn().execute(
                "SELECT equipped_json FROM shop_wallets WHERE user_id=?", (int(uid),)).fetchone()
            eq = json.loads(row["equipped_json"] or "{}") if row else {}
        except Exception:
            eq = {}
        skin = BY_ID.get(eq.get("skin", "skin_default"), BY_ID["skin_default"])
        entry = BY_ID.get(eq.get("entry", "entry_none"), BY_ID["entry_none"])
        scene = BY_ID.get(eq.get("scene", "scene_none"), BY_ID["scene_none"])
        return {"skin": skin["id"], "palette": skin.get("palette", []),
                "accent": skin.get("accent", ""), "motif": skin.get("motif", ""),
                "entry": entry.get("effect", ""),
                "scene": scene["id"], "sceneKind": scene.get("scene", "none")}

    # ---- 房间事件流 ----

    def room_post(self, kind: str, room_id: int, uid: int, typ: str,
                  skin: str = "", effect: str = "", name: str = "",
                  extra: str = "") -> int:
        conn = self._conn()
        cur = conn.execute(
            "INSERT INTO room_events(kind,room_id,uid,type,skin,effect,name,extra,ts) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (str(kind)[:8], int(room_id), int(uid), str(typ)[:16], str(skin)[:40],
             str(effect)[:24], str(name)[:32], str(extra)[:120], int(time.time() * 1000)))
        conn.commit()
        # 顺手清掉 10 分钟前的事件（每条敲击一行，不能无限攒）
        conn.execute("DELETE FROM room_events WHERE ts<?",
                     (int(time.time() * 1000) - 600_000,))
        conn.commit()
        return int(cur.lastrowid)

    def room_events(self, kind: str, room_id: int, after: int = 0,
                    limit: int = 60) -> tuple[list, int]:
        rows = self._conn().execute(
            "SELECT * FROM room_events WHERE kind=? AND room_id=? AND seq>? "
            "ORDER BY seq LIMIT ?", (str(kind)[:8], int(room_id), int(after), int(limit))
        ).fetchall()
        out = [{
            "seq": int(r["seq"]), "uid": int(r["uid"]), "type": r["type"],
            "skin": r["skin"], "effect": r["effect"], "name": r["name"],
            "extra": r["extra"], "ts": int(r["ts"]),
        } for r in rows]
        last = out[-1]["seq"] if out else int(after)
        return out, last

    def room_taps(self, kind: str, room_id: int, uid: int,
                  taps: list, cosmetics: dict | None = None) -> int:
        """合奏的批量敲击上报（每分钟几击 × 7 人，逐条发请求太重）。"""
        c = cosmetics or self.shop_cosmetics(uid)
        skin = str(c.get("skin") or "skin_default")
        seq = 0
        for t in taps[:64]:
            try:
                ts = int(t)
            except (TypeError, ValueError):
                continue
            if ts <= 0:
                continue
            seq = self.room_post(kind, room_id, uid, "tap", skin=skin, extra=str(ts))
        return seq
