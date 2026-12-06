# -*- coding: utf-8 -*-
"""v1.139 事件范例库·三级图书分类规则（分类号 + 类目树）。

像图书馆一样给每条范例一个分类号：一级（A 战斗冲突）→ 二级（A1 兵刃对决）
→ 三级（A1a 剑对剑）。二级只到「兵刃对决」太粗，几百条案例会挤在一起，
所以叶子全部落到三级；旧版二级号（A1/B1…）仍可读，显示为「未细分」并归在原架位下。

所有分类号/事件名都由本文件驱动：AI 分类、划分结果归一、界面分组、写章匹配
的 event 文本都从这里取，避免各处各写一套越走越乱。
"""
import json
import os

import config

CATEGORIES = [
    ("A", "战斗冲突", [
        ("A1", "兵刃对决", [
            ("A1a", "剑对剑", "双方以剑/轻兵正面对决：起手—试探—变招—胜负"),
            ("A1b", "剑对枪/长兵", "短兵对长兵：距离控制、贴身与借力"),
            ("A1c", "刀盾/重兵器", "重兵器/盾牌对拼：架势、破防、体力消耗"),
            ("A1d", "匕首/短兵近身", "极近距离的短兵/徒手夺刃"),
            ("A1z", "其他兵刃对决", "兵刃对决但不属于以上细分"),
        ]),
        ("A2", "群战围攻", [
            ("A2a", "以少敌多", "少数人对抗多人：站位、分批击破"),
            ("A2b", "混战突围", "乱战中打开缺口、掩护撤退"),
            ("A2c", "守门/守城", "依托地形死守：攻防转换、援兵"),
            ("A2d", "军阵对冲", "成建制队伍/阵法的正面碰撞"),
            ("A2z", "其他群战", "群战但不属于以上细分"),
        ]),
        ("A3", "追逐逃杀", [
            ("A3a", "街巷追逐", "城巷/屋顶/集市中的追逃"),
            ("A3b", "荒野逃亡", "山林/雪原/沙漠中的长途逃亡"),
            ("A3c", "追捕潜入", "追踪、搜捕、潜入后被发现"),
            ("A3d", "车马/飞行追逐", "车马、舟船、飞行坐骑的追逐"),
            ("A3z", "其他追逐", "追逐逃杀但不属于以上细分"),
        ]),
        ("A4", "伏击刺杀", [
            ("A4a", "埋伏突袭", "设伏、偷袭、第一击的突然性"),
            ("A4b", "刺杀斩首", "针对关键人物的近身刺杀"),
            ("A4c", "反杀设局", "识破伏击后的将计就计与反杀"),
            ("A4z", "其他伏击", "伏击/刺杀但不属于以上细分"),
        ]),
    ]),
    ("B", "言语交锋", [
        ("B1", "谈判对峙", [
            ("B1a", "利益交换", "筹码互换、条件拉扯、成交或崩"),
            ("B1b", "威胁施压", "以势压人、最后通牒、底线试探"),
            ("B1c", "身份揭穿", "谈判中识破/揭穿对方身份与底牌"),
            ("B1z", "其他谈判", "谈判对峙但不属于以上细分"),
        ]),
        ("B2", "宴席试探", [
            ("B2a", "酒桌暗话", "敬酒、夹枪带棒的暗话与试探"),
            ("B2b", "集会发难", "众人场合突然发难、逼表态"),
            ("B2c", "送礼试探", "以礼物/人情试探立场与底线"),
            ("B2z", "其他宴席", "宴席试探但不属于以上细分"),
        ]),
        ("B3", "审讯逼供", [
            ("B3a", "公堂审讯", "公开审问、对质、证据攻防"),
            ("B3b", "私刑逼问", "私下用刑/威逼套话"),
            ("B3c", "心理攻防", "不用刑，靠话术与心理压迫撬开嘴"),
            ("B3z", "其他审讯", "审讯逼供但不属于以上细分"),
        ]),
    ]),
    ("C", "成长突破", [
        ("C1", "突破渡劫", [
            ("C1a", "功法突破", "修炼瓶颈—冲击—成功/失败与代价"),
            ("C1b", "天劫雷罚", "引动天劫、硬扛雷罚、劫后余波"),
            ("C1c", "血脉/体质觉醒", "血脉/体质觉醒带来的力量与失控"),
            ("C1z", "其他突破", "突破渡劫但不属于以上细分"),
        ]),
        ("C2", "学习传承", [
            ("C2a", "拜师学艺", "拜师、受训、考核与出师"),
            ("C2b", "领悟秘籍", "参悟功法/秘典、顿悟与走火风险"),
            ("C2c", "传承试炼", "接受传承/试炼、资格与代价"),
            ("C2z", "其他学习", "学习传承但不属于以上细分"),
        ]),
        ("C3", "锻造炼丹", [
            ("C3a", "铸器/炼器", "选材—锻造—开炉—成器/炸炉"),
            ("C3b", "炼丹/配药", "配药、控火、成丹/毒丹"),
            ("C3c", "布阵/制符", "布阵、画符、激活与反噬"),
            ("C3z", "其他技艺", "技艺类事件但不属于以上细分"),
        ]),
    ]),
    ("D", "情感关系", [
        ("D1", "情感爆发", [
            ("D1a", "表白定情", "试探—表白—回应/拒绝"),
            ("D1b", "决裂分手", "矛盾激化—摊牌—决裂"),
            ("D1c", "误会和解", "误会—冷战—解释—和解"),
            ("D1d", "生离死别", "离别、牺牲、临终托付"),
            ("D1z", "其他情感爆发", "情感爆发但不属于以上细分"),
        ]),
        ("D2", "日常羁绊", [
            ("D2a", "相处升温", "日常相处中的靠近与心动"),
            ("D2b", "争风吃醋", "三角/误会引发的吃醋与冲突"),
            ("D2c", "照顾守护", "病中/受伤/危难时的照顾与守护"),
            ("D2z", "其他日常", "日常羁绊但不属于以上细分"),
        ]),
        ("D3", "亲情友情", [
            ("D3a", "亲族冲突", "家族/亲族间的责任、偏心与冲突"),
            ("D3b", "朋友义气", "朋友间的托付、挡刀、背锅"),
            ("D3c", "师徒情分", "师徒间的教导、护短、决裂或传承"),
            ("D3z", "其他情谊", "亲情友情但不属于以上细分"),
        ]),
    ]),
    ("E", "悬疑探秘", [
        ("E1", "调查追凶", [
            ("E1a", "现场勘查", "案发现场的痕迹、证物与推断"),
            ("E1b", "追踪线索", "顺着线索追人/追物、被误导"),
            ("E1c", "审问证人", "问话、对质、套出关键信息"),
            ("E1z", "其他调查", "调查追凶但不属于以上细分"),
        ]),
        ("E2", "解谜破局", [
            ("E2a", "机关谜题", "机关/密室/谜题的设计与破解"),
            ("E2b", "身份之谜", "追查某人真实身份与目的"),
            ("E2c", "反转揭底", "关键反转、真凶/真相揭晓"),
            ("E2z", "其他解谜", "解谜破局但不属于以上细分"),
        ]),
        ("E3", "潜入窃取", [
            ("E3a", "夜探潜入", "踩点—潜入—被发现/全身而退"),
            ("E3b", "盗取宝物", "目标物、机关、得手与追捕"),
            ("E3c", "卧底周旋", "伪装身份、取得信任、临场圆谎"),
            ("E3z", "其他潜入", "潜入窃取但不属于以上细分"),
        ]),
    ]),
    ("F", "势力权谋", [
        ("F1", "议事决策", [
            ("F1a", "朝堂廷议", "朝会/御前议事：站队、进言、定夺"),
            ("F1b", "宗门议事", "长老会/宗门大会的争执与表决"),
            ("F1c", "家族会议", "家族内部的利益分配与压制"),
            ("F1z", "其他议事", "议事决策但不属于以上细分"),
        ]),
        ("F2", "站队背叛", [
            ("F2a", "拉拢结盟", "试探、交换条件、结盟或拒绝"),
            ("F2b", "倒戈背叛", "临阵倒戈、出卖、背刺"),
            ("F2c", "清洗夺权", "借机清洗、夺权、立威"),
            ("F2z", "其他权斗", "站队背叛但不属于以上细分"),
        ]),
        ("F3", "布局反杀", [
            ("F3a", "设局陷害", "做局、栽赃、引君入瓮"),
            ("F3b", "将计就计", "识破后顺着对方布局反用"),
            ("F3c", "底牌反杀", "最后关头亮底牌翻盘"),
            ("F3z", "其他布局", "布局反杀但不属于以上细分"),
        ]),
    ]),
    ("G", "生存冒险", [
        ("G1", "荒野求生", [
            ("G1a", "迷失求生", "迷路、找水找路、搭庇护所"),
            ("G1b", "兽潮/天灾", "野兽/天灾逼近下的逃与守"),
            ("G1c", "缺粮断水", "资源耗尽下的抉择与坚持"),
            ("G1z", "其他求生", "荒野求生但不属于以上细分"),
        ]),
        ("G2", "秘境探索", [
            ("G2a", "遗迹探宝", "遗迹/古墓的探索、机关与收获"),
            ("G2b", "险地闯关", "险地/禁地的关卡与代价"),
            ("G2c", "异界/幻境", "异界/幻境/梦境的规则与脱出"),
            ("G2z", "其他探索", "秘境探索但不属于以上细分"),
        ]),
        ("G3", "灾难逃生", [
            ("G3a", "火灾/塌方", "火场/坍塌中的逃生与救人"),
            ("G3b", "洪水/风暴", "洪水、风暴、海难中的求生"),
            ("G3c", "瘟疫/毒雾", "瘟疫/毒雾下的隔离、救治与突围"),
            ("G3z", "其他灾难", "灾难逃生但不属于以上细分"),
        ]),
    ]),
    ("H", "其他", [
        ("H9", "其他事件", [
            ("H9z", "其他事件", "以上都不贴切时归到这里，备注里写清是什么事件"),
        ]),
    ]),
]

# 旧版二级分类号 → (一级, 二级, 展示名)。旧数据不重写，界面归在原架位下显示「未细分」。
LEGACY_CODES = {
    "A1": ("A", "A1", "兵刃对决（未细分）"),
    "A2": ("A", "A2", "群战围攻（未细分）"),
    "A3": ("A", "A3", "追逐逃杀（未细分）"),
    "B1": ("B", "B1", "谈判对峙（未细分）"),
    "B2": ("B", "B2", "宴席试探（未细分）"),
    "C1": ("C", "C1", "突破渡劫（未细分）"),
    "D1": ("D", "D1", "情感爆发（未细分）"),
    "E9": ("H", "H9", "其他事件"),
}
# 旧版宽泛事件名 → 新版默认叶子（z = 该二级下的「其他」）
_LEGACY_EVENTS = {
    "兵刃对决": "A1z", "群战围攻": "A2z", "追逐逃杀": "A3z",
    "谈判对峙": "B1z", "宴席试探": "B2z", "突破渡劫": "C1z",
    "情感爆发": "D1z", "其他": "H9z", "其他事件": "H9z",
}

CODE_TO_EVENT = {}
EVENT_TO_CODE = {}
CODE_TO_PATH = {}
PATH_BY_L2 = {}
L1_NAMES = {c: cname for c, cname, _ in CATEGORIES}
for _c, _cname, _subs in CATEGORIES:
    for _l2, _l2name, _leaves in _subs:
        PATH_BY_L2[_l2] = (_c, _cname, _l2, _l2name)
        for _code, _ev, _desc in _leaves:
            CODE_TO_EVENT[_code] = _ev
            EVENT_TO_CODE[_ev] = _code
            CODE_TO_PATH[_code] = (_cname, _l2name, _ev)
for _code, (_c, _l2, _label) in LEGACY_CODES.items():
    CODE_TO_EVENT[_code] = _label
    CODE_TO_PATH[_code] = (L1_NAMES[_c], PATH_BY_L2[_l2][3], _label)


# ---------------- v1.142 用户自定义类别 ----------------
# 存在 data/ref_custom_taxonomy.json：[{code,l1,l2,event,desc}]。
# 分类 AI、界面分组、写章匹配都共用这份；不覆盖内置三级表，只追加。
_custom = []
_custom_sig = None


def _custom_path():
    return os.path.join(config.DATA_DIR, "ref_custom_taxonomy.json")


def _ensure_custom():
    global _custom, _custom_sig
    p = _custom_path()
    try:
        sig = (p, os.path.getmtime(p) if os.path.exists(p) else 0)
    except Exception:
        sig = (p, 0)
    if sig == _custom_sig:
        return
    rows = []
    try:
        if sig[1]:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
            rows = [x for x in (data.get("items") if isinstance(data, dict) else data) or []
                    if isinstance(x, dict) and str(x.get("event") or "").strip()]
    except Exception:
        rows = []
    _custom = rows
    _custom_sig = sig
    for x in rows:
        code = str(x.get("code") or "").strip()
        ev = str(x.get("event") or "").strip()
        if not code or not ev:
            continue
        CODE_TO_EVENT[code] = ev
        EVENT_TO_CODE[ev] = code
        CODE_TO_PATH[code] = (str(x.get("l1") or "自定义"), str(x.get("l2") or "自定义"),
                             ev)


def custom_items():
    _ensure_custom()
    return [dict(x) for x in _custom]


def add_custom(l1, l2, event, desc=""):
    """追加一个自定义叶子类别；返回 {"code","event",...}。"""
    _ensure_custom()
    l1 = "自定义·" + ((l1 or "").strip() or "新类别")
    l2 = (l2 or "").strip() or "新类别"
    ev = (event or "").strip()
    if not ev:
        raise ValueError("三级类别名不能为空")
    n = 1
    while ("Z%d" % n) in CODE_TO_EVENT:
        n += 1
    row = {"code": "Z%d" % n, "l1": l1, "l2": l2, "event": ev,
           "desc": (desc or "").strip()}
    rows = [dict(x) for x in _custom] + [row]
    p = _custom_path()
    os.makedirs(config.DATA_DIR, exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"items": rows}, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)
    _ensure_custom()
    return dict(row)


def all_event_names():
    """新叶子事件名（给划分/分类的合法 event 列表）。"""
    _ensure_custom()
    return list(EVENT_TO_CODE.keys())


def code_for_event(event):
    """事件名 → 分类号；认旧版宽泛名，未知归 H9z。"""
    _ensure_custom()
    ev = (event or "").strip()
    if ev in EVENT_TO_CODE:
        return EVENT_TO_CODE[ev]
    if ev in _LEGACY_EVENTS:
        return _LEGACY_EVENTS[ev]
    return "H9z"


def event_for_code(code):
    """分类号 → 事件名；旧二级号返回「（未细分）」展示名。"""
    _ensure_custom()
    return CODE_TO_EVENT.get((code or "").strip(), "")


def path_for_code(code):
    """分类号 → (一级名, 二级名, 叶子展示名)；未知归 H 其他/H9。"""
    _ensure_custom()
    return CODE_TO_PATH.get((code or "").strip(), ("其他", "其他事件", "其他事件"))


def catalog_text():
    """给 AI 的分类规则正文（三级类目树 + 自定义类别 + 判定口径）。"""
    _ensure_custom()
    lines = []
    for c, cname, subs in CATEGORIES:
        lines.append("%s %s" % (c, cname))
        for l2, l2name, leaves in subs:
            lines.append("  %s %s" % (l2, l2name))
            for code, ev, desc in leaves:
                lines.append("    %s %s：%s" % (code, ev, desc))
    if _custom:
        lines.append("【用户自定义类别（优先使用）】")
        for x in _custom:
            code = str(x.get("code") or "")
            if code and str(x.get("event") or "").strip():
                lines.append("  %s %s / %s / %s：%s"
                             % (code, x.get("l1") or "自定义",
                                x.get("l2") or "自定义", x.get("event"),
                                x.get("desc") or ""))
    return "\n".join(lines)


def groups():
    """[(一级名, [(二级名, [(code, 事件名), ...]), ...]), ...]"""
    _ensure_custom()
    out = []
    for _c, cname, subs in CATEGORIES:
        l2s = []
        for _l2, l2name, leaves in subs:
            l2s.append((l2name, [(code, ev) for code, ev, _ in leaves]))
        out.append((cname, l2s))
    return out
