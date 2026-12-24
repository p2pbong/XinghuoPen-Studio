# -*- coding: utf-8 -*-
"""v1.134 事件范例库·AI 分类整理。

对范例句库做批量体检：判定每条属于哪类事件、是否是一个**完整事件**（开头有起因/
结尾有结果），给一句话标题；碎片只做标记（flag=fragment），不自动删除，
由用户在界面上决定留删。
"""
import llm
import ref_taxonomy as tax

EVENT_TYPES = tax.all_event_names()

_SYS = (
    "你是小说素材库的分类员，按一套**三级图书分类规则**给范例上架，保证同一类事件永远落在同一个架位。\n"
    "【类目表（必须严格使用，不得自造类目）】\n%s\n"
    "对每一条范例做四件事：\n"
    "1. 归类：选一个**三级分类号** code（如 A1a/A2c/B1b…）与其叶子事件名 event；"
    "三级都不贴切时才用该二级下的 z 档（如 A1z）；\n"
    "2. 判断完整性：这条范例是不是一个**有始有终的完整事件**——开头能看到起因/由头，"
    "中间有推进或交锋，结尾有明确结果或收束；明显从中间截断、只有打斗中段、事情没讲完、"
    "开头没来由或结尾悬空的判为 fragment；\n"
    "3. 起标题：≤18 字，概括这起事件（如「长街断枪」「茶凉之前」），不要写成主题词；\n"
    "4. 一句话判断依据（≤20 字）。\n"
    "只输出 JSON：{\"items\":[{\"id\":\"给定id\",\"code\":\"A1a\",\"event\":\"剑对剑\","
    "\"title\":\"一句话标题\",\"quality\":\"complete|fragment\",\"reason\":\"≤20字\"}]}\n"
    "每条都要输出，id 原样返回，不得漏条、不得改 id。"
)


def _base_sys():
    return _SYS % tax.catalog_text()


def _budget_chars(profile=None):
    """单批可塞的全文总字符数：模型上下文约 1/4（拿不到按 102400 字兜底）。"""
    ctx = None
    try:
        ctx = llm.context_chars(profile)
    except Exception:
        ctx = None
    return max(12000, int((ctx or 102400) * 0.25))


def _batch_items(items, budget):
    """按全文长度打包成批；单条超预算时独占一批（由调用方首尾+标注）。"""
    out, cur, used = [], [], 0
    for x in items:
        t = len(x.get("text") or "")
        if cur and used + t > budget:
            out.append(cur)
            cur, used = [], 0
        cur.append(x)
        used += t
    if cur:
        out.append(cur)
    return out


def _trim(text, head, tail):
    t = (text or "").strip()
    if len(t) <= head + tail:
        return t
    return t[:head] + "\n……（中间省略）……\n" + t[-tail:]


def classify_items(items, profile=None, progress=None, should_stop=None):
    """批量判定事件类型/标题/完整性，返回 [{id,event,title,quality,reason}]。

    should_stop() 返回 True 时在批次之间停止（已判完的照常返回，用于暂停）。
    """
    items = [x for x in (items or []) if isinstance(x, dict) and (x.get("text") or "").strip()]
    out = []
    _names = set(tax.all_event_names())
    # v1.142 用户自定义分类要求（范例库页保存，全局生效）
    _sys = _base_sys()
    try:
        import ref_store
        _rules = str((ref_store.load() or {}).get("rules") or "").strip()
        if _rules:
            _sys = ("【用户自定义分类要求（优先遵守；不得违反下面的输出 JSON 格式）】\n"
                    + _rules + "\n\n" + _base_sys())
    except Exception:
        pass
    # v1.161 用户铁律：分类也读全文（不再用简介/首尾 700+260 采样）；
    # 按模型上下文约 1/4 的总字符量打包，单条超预算才首尾+标注。
    _budget = _budget_chars(profile)
    batches = _batch_items(items, _budget)
    total = len(batches)
    _offset = 0
    for bi, chunk in enumerate(batches):
        if should_stop and should_stop():
            break
        if progress:
            progress(min(_offset + len(chunk), len(items)), len(items),
                     "第 %d/%d 批（%d 条）…" % (bi + 1, total, len(chunk)))
        lines = []
        for x in chunk:
            text = (x.get("text") or "").strip()
            if len(text) > _budget:
                text = _trim(text, int(_budget * 0.65), int(_budget * 0.35))
            head = ("【id=%s｜%s｜%d字】"
                    % (x.get("id") or "", x.get("event") or "未分类",
                       len(x.get("text") or "")))
            lines.append(head + "\n" + text)
        user = ("【待整理的范例】\n" + "\n\n".join(lines) +
                "\n\n请逐条输出分类/标题/完整性判断的 JSON。")
        try:
            data = llm.chat_json(_sys, user, tag="ref_classify", role="ref",
                                 profile=profile,
                                 max_tokens=min(8000, max(4000, len(chunk) * 120)))
        except llm.StopRequested:
            break
        rows = (data or {}).get("items") if isinstance(data, dict) else None
        by_id = {str(r.get("id")): r for r in (rows or []) if isinstance(r, dict)}
        for x in chunk:
            r = by_id.get(str(x.get("id"))) or {}
            code = str(r.get("code") or "").strip().upper()
            ev = tax.event_for_code(code)
            if not ev:
                ev = str(r.get("event") or "").strip()
                if ev not in _names:
                    ev = x.get("event") if x.get("event") in _names else "其他"
                code = tax.code_for_event(ev)
            q = str(r.get("quality") or "").strip().lower()
            out.append({"id": str(x.get("id") or ""), "event": ev, "code": code,
                        "title": str(r.get("title") or "").strip()[:18],
                        "quality": "fragment" if q == "fragment" else "complete",
                        "reason": str(r.get("reason") or "").strip()[:20]})
        _offset += len(chunk)
    if progress:
        progress(len(items), len(items), "完成")
    return out
