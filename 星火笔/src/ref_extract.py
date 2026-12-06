# -*- coding: utf-8 -*-
"""v1.139 事件范例库·AI 智能划分。

整本小说按「完整事件」切分：把段落编号后交给主AI判界，返回段落区间，
再用原文精确切片（不重写、不丢字）。

v1.139 改动（用户反馈）：
- 块大小不再写死 5000 字：按所连模型的上下文长度的一半切（字符数换算）；
  拉不到上下文时回退 102400 字——原来一块 5000 字，跨章节的事件总被腰斩，
  拆出来全是碎渣。
- 切块优先在「第N章」标题处断开，不把章节劈成两半；普通边界带 2 段重叠，
  跨边界事件由下一块重新看到（重叠事件按原文去重）。
- 支持断点续划：start_para=已处理到的段落号，返回 consumed=可安全续划的位置；
  用户暂停时已划出来的结果照常返回，下次从 consumed 继续，不用重头再来。
- 太碎的相邻同类事件自动收拢成一条（同一场冲突的多回合不再拆成好几条）。
"""
import hashlib
import re

import llm
import ref_taxonomy

_EVENT_TYPES = ref_taxonomy.all_event_names()

_HEAD_RE = re.compile(
    r"^\s*(?:第\s*[零一二三四五六七八九十百千万两0-9]+\s*[章节回]"
    r"|卷\s*[零一二三四五六七八九十0-9]+|Chapter\s+\d+)", re.IGNORECASE)

# 拉不到模型上下文时的回退块大小（字符）。用户指定：102400。
DEFAULT_CHUNK_CHARS = 102400
_OVERLAP_PARAS = 2
_MIN_EVENT_CHARS = 400          # 太短的相邻同类事件收拢
_MIN_MERGE_CHARS = 260

_SYS = (
    "你在为小说写作整理「事件范例库」。你的任务：把给到的段落按**完整事件**切开。\n"
    "什么叫完整事件：一件事从起因/动机落地开始，到这件事有了结果为止——"
    "打斗从双方动手/被拦写到分胜负或收手；突破从准备与风险写到成败与代价；"
    "谈判从落座试探写到底牌交锋与成交/谈崩；追逐从追逃开始写到脱身或被截住。\n"
    "切分铁律：\n"
    "1. 不要按章节/自然段机械切；章节标题只是范围提示，事件可以跨章节，"
    "不要以「一章=一条事件」为单位拆；\n"
    "2. 同一场冲突的多个回合、同一场谈判的几轮交锋、同一次突破的多个阶段，"
    "要合成**一条**完整事件，不要逐回合拆碎；\n"
    "3. 一条完整事件原则上不少于 400 字（或 5 个编号段落）；"
    "确实很短的过场不要单独成条；\n"
    "4. 只输出在给定段落范围内**完整闭合**的事件；开头或结尾还差一截的不要输出；\n"
    "5. 事件区间不得重叠，按顺序排列；宁可少输出几条完整事件，也不要把一件事拆碎；\n"
    "6. 每条事件补一个 **≤100 字的简介**：谁对谁、做了什么、结果如何；"
    "写人话，不要写成主题词或评价（如「剑客在长街以断枪反杀枪客」）。\n"
    "事件类型只能从这些里选：%s。\n"
    "只输出 JSON：{\"events\":[{\"start\":起始段号,\"end\":结束段号,"
    "\"event\":\"事件类型\",\"title\":\"一句话概括(≤18字)\","
    "\"summary\":\"≤100字简介\"}]}"
    % "/".join(_EVENT_TYPES)
)


def _paragraphs(text):
    raw = (text or "").replace("\r\n", "\n").strip()
    parts = [p.strip() for p in re.split(r"\n+", raw) if p.strip()]
    return parts


def _blocks(paras, max_chars):
    """按字符数切块（不切断段落），尽量在章节标题前断开。

    返回 [(start_idx, end_idx_exclusive), ...]；普通边界留 2 段重叠给下一块，
    章节边界不重叠（避免整章重复）。
    """
    n = len(paras)
    out = []
    i = 0
    while i < n:
        size, j = 0, i
        while j < n:
            L = len(paras[j])
            if j > i and size + L > max_chars:
                break
            size += L
            j += 1
        if j < n:
            # 在最后 25% 范围里找最近的章节标题，把边界推到它前面
            floor = max(i + 1, int(i + (j - i) * 0.75))
            k = None
            for x in range(j - 1, floor - 1, -1):
                if _HEAD_RE.match(paras[x]):
                    k = x
                    break
            if k is not None and k > i:
                out.append((i, k))
                i = k
                continue
            out.append((i, j))
            i = max(j - _OVERLAP_PARAS, i + 1)
            continue
        out.append((i, n))
        break
    return out


def _merge_short(items):
    """把相邻、同事件类型的过短条目并进上一条，减少「拆太碎」。"""
    out = []
    for it in items:
        if out and it.get("event") == out[-1].get("event") \
                and len(it.get("text") or "") < _MIN_MERGE_CHARS:
            out[-1]["text"] = (out[-1]["text"].rstrip() + "\n" + it["text"].lstrip())
            if not out[-1].get("note") and it.get("note"):
                out[-1]["note"] = it["note"]
            if not out[-1].get("summary") and it.get("summary"):
                out[-1]["summary"] = it["summary"]
            continue
        if out and len(out[-1].get("text") or "") < _MIN_EVENT_CHARS \
                and it.get("event") == out[-1].get("event"):
            out[-1]["text"] = (out[-1]["text"].rstrip() + "\n" + it["text"].lstrip())
            if not out[-1].get("summary") and it.get("summary"):
                out[-1]["summary"] = it["summary"]
            continue
        out.append(it)
    return out


def _slice_events(paras, events):
    """把模型给的区间切片；收拢重叠/越界，返回 [{text,event,note}]。"""
    out = []
    items = []
    for e in events or []:
        if not isinstance(e, dict):
            continue
        try:
            s = int(e.get("start"))
            t = int(e.get("end"))
        except (TypeError, ValueError):
            continue
        if s < 1 or t < s or s > len(paras):
            continue
        t = min(t, len(paras))
        items.append((s, t, str(e.get("event") or "其他").strip(),
                      str(e.get("title") or "").strip(),
                      str(e.get("summary") or "").strip()[:120]))
    items.sort(key=lambda x: (x[0], x[1]))
    prev_end = 0
    for s, t, ev, title, summary in items:
        s = max(s, prev_end + 1)
        if t - s + 1 < 2:
            continue
        text = "\n".join(paras[s - 1:t]).strip()
        if len(text) < 150:
            continue
        if ev not in set(ref_taxonomy.all_event_names()):
            _code = ref_taxonomy.code_for_event(ev)
            ev = ref_taxonomy.event_for_code(_code) or "其他事件"
        out.append({"text": text, "event": ev, "note": title,
                    "summary": summary})
        prev_end = t
    return _merge_short(out)


def chunk_plan(profile=None):
    """返回 (块字符数, 模型上下文字符数|None)：上下文一半，拉不到就用 102400。"""
    ctx = None
    try:
        ctx = llm.context_chars(profile)
    except Exception:
        ctx = None
    if ctx and ctx > 0:
        size = int(ctx / 2)
        size = max(4000, min(200000, size))
        return size, ctx
    return DEFAULT_CHUNK_CHARS, None


def extract_events(text, progress=None, should_stop=None, profile=None,
                   start_para=0, chunk_chars=None, on_batch=None):
    """按完整事件切分整本/多章小说。

    progress(done, total, msg)：进度回调；should_stop() 返回 True 时中止（已划出的保留）；
    profile：指定 API 配置名（None=按用途跟随设置）；
    start_para：从第几段开始（断点续划）；
    chunk_chars：显式指定块大小（字符）；None = 按模型上下文一半自动定；
    on_batch(items)：每划完一块就回调新划出的事件（界面实时显示用）。
    返回 {"items":[{text,event,note,chars}], "consumed":int, "total":int,
          "chunk_chars":int, "ctx_chars":int|None, "error":str}。
    单块失败不丢弃前面已划出的结果：error 非空、consumed 停在失败块开头，可再次调用续划。
    """
    paras = _paragraphs(text)
    total_paras = len(paras)
    if chunk_chars is None:
        chunk_chars, ctx_chars = chunk_plan(profile)
    else:
        ctx_chars = None
    if total_paras < 2:
        return {"items": [], "consumed": total_paras, "total": total_paras,
                "chunk_chars": chunk_chars, "ctx_chars": ctx_chars, "error": ""}
    blocks = _blocks(paras, chunk_chars)
    start_para = max(0, min(int(start_para or 0), total_paras))
    results = []
    seen = set()
    consumed = start_para
    total = len(blocks)
    error = ""
    for bi, (bs, be) in enumerate(blocks, 1):
        if be <= start_para:
            consumed = be
            continue
        if should_stop and should_stop():
            consumed = bs if bs >= start_para else start_para
            break
        block = paras[bs:be]
        if progress:
            progress(bi - 1, total, "第 %d/%d 块（%d 字，%d 段）…"
                     % (bi, total, sum(len(p) for p in block), len(block)))
        numbered = "\n".join("[%d] %s" % (i + 1, p) for i, p in enumerate(block))
        user = ("【小说段落（已编号，共 %d 段）】\n%s\n\n"
                "请按完整事件切分，输出 JSON（只要在这个范围内完整闭合的事件）。"
                % (len(block), numbered))
        budget = min(32000, max(6000, int(sum(len(p) for p in block) * 0.16)))
        try:
            data = llm.chat_json(_SYS, user, tag="ref_extract", role="ref",
                                 profile=profile, max_tokens=budget)
        except llm.StopRequested:
            # 用户点暂停：当前块作废，断点记在这一块开头，下次从这儿继续
            consumed = bs
            break
        except Exception as e:      # noqa: BLE001
            # 单块 API 失败：保留前面所有已划结果，断点停在这一块开头
            error = "第 %d/%d 块划分失败：%s" % (bi, total, str(e) or e.__class__.__name__)
            consumed = bs
            if progress:
                progress(bi - 1, total, error)
            break
        events = (data or {}).get("events") if isinstance(data, dict) else None
        got = _slice_events(block, events or [])
        fresh = []
        for g in got:
            key = hashlib.md5(g["text"].encode("utf-8", "ignore")).hexdigest()
            if key in seen:
                continue
            seen.add(key)
            g["chars"] = len(g["text"])
            results.append(g)
            fresh.append(g)
        if fresh and on_batch:
            try:
                on_batch(fresh)
            except Exception:
                pass
        # 记下一块的起点（边界重叠段不会被重复划）；最后一块则到全文末尾
        consumed = blocks[bi][0] if bi < total else total_paras
    if progress:
        progress(total, total, error or "完成")
    return {"items": results, "consumed": min(max(consumed, 0), total_paras),
            "total": total_paras, "chunk_chars": chunk_chars, "ctx_chars": ctx_chars,
            "error": error}
