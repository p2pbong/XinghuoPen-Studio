# -*- coding: utf-8 -*-
"""v1.139 事件范例简介批量生成。

每条范例配一个 ≤100 字简介（谁对谁、做了什么、结果如何），
用途：① 分类整理时只看简介，不必把每条全文都塞给模型（快、省 token）；
② 主AI/引擎找参考范例时用简介快速判断相关性。
"""
import llm

_SYS = (
    "你在给小说事件范例写一句话简介，供以后快速检索。\n"
    "要求：\n"
    "1. 每条 ≤100 字，写清楚「谁—对谁—做了什么—结果/变化」；\n"
    "2. 写人话、客观叙述，不要写成主题词、评价或「本段讲述…」；\n"
    "3. 不要编造原文没有的人物、招式、结果；原文没交代结果就写到已知处；\n"
    "4. 只输出 JSON：{\"items\":[{\"id\":\"给定id\",\"summary\":\"≤100字简介\"}]}。\n"
    "每条都要输出，id 原样返回，不得漏条、不得改 id。"
)


def _budget_chars(profile=None):
    """单批可塞的全文总字符数：模型上下文约 1/3（拿不到按 102400 字兜底）。"""
    ctx = None
    try:
        ctx = llm.context_chars(profile)
    except Exception:
        ctx = None
    return max(12000, int((ctx or 102400) * 0.33))


def _batch_items(items, budget):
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


def summarize_items(items, profile=None, progress=None, should_stop=None):
    """批量生成简介，返回 [{id, summary}]。缺简介的旧案例才调用。

    should_stop() 返回 True 时在批次之间停止（已生成的照常返回）。
    """
    items = [x for x in (items or [])
             if isinstance(x, dict) and (x.get("text") or "").strip()
             and not (x.get("summary") or "").strip()]
    out = []
    # v1.161 用户铁律：写简介也读全文（不再首尾 1400+360 采样）；
    # 按模型上下文约 1/3 的总字符量打包，单条超预算才首尾+标注。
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
            lines.append("【id=%s｜%s｜%d字】\n%s"
                         % (x.get("id") or "", x.get("event") or "未分类",
                            len(x.get("text") or ""), text))
        user = ("【待写简介的范例】\n" + "\n\n".join(lines) +
                "\n\n请逐条输出简介 JSON。")
        try:
            data = llm.chat_json(_SYS, user, tag="ref_summary", role="ref",
                                 profile=profile,
                                 max_tokens=min(6000, max(3000, len(chunk) * 200)))
        except llm.StopRequested:
            break
        rows = (data or {}).get("items") if isinstance(data, dict) else None
        for r in rows or []:
            if not isinstance(r, dict):
                continue
            sid = str(r.get("id") or "").strip()
            sm = str(r.get("summary") or "").strip()
            if sid and sm:
                out.append({"id": sid, "summary": sm[:140]})
        _offset += len(chunk)
    if progress:
        progress(len(items), len(items), "完成")
    return out
