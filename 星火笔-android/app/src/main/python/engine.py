# -*- coding: utf-8 -*-
"""总调度引擎：串联「出场决断 → 角色推理 → 主AI校验 → 写作 → 审查 → 战后更新」全流程。"""
import difflib
import os
import re

import char_ai
import config
import git_tool
import llm
import main_ai
import ref_taxonomy
import web_search
from models import (CHAPTER_STATUS_APPROVED, CHAPTER_STATUS_DRAFT,
                    CHAR_STATUS_ACTIVE,
                    CHAR_STATUS_ARCHIVED, CHAR_STATUS_DISCARDED, Chapter,
                    Foreshadow, InfoLibrary)
from prompts import fmt_card, fmt_library
import prompts  # 剧情点/章节标题规则

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAX_CONSOLIDATE_ROUNDS = 2
MAX_AUTO_REWRITES = 2   # 主AI审查不通过时，最多请正文AI按意见重写的轮数
# v1.116 单章失败自动重试次数=设置页「请求失败重试次数」（用户实测：专门配了重试
# 次数/间隔想挂着让 API 自己恢复，v1.103 的"失败即停"把他停掉了，挂半天只生成了几章——
# 尊重用户设置：>0 就挂着自动重试本章、0 才失败即停）。见 auto_run 内动态读取。
LENGTH_RETRY_MAX = 6    # v1.17 字数不达标循环重写上限（每轮带警示直到达标；防死循环）


def _clean_chapter_title(title, fallback=""):
    """v1.107 章节标题落库前清洗：剥掉「第N章/卷N·第N章」这类前缀与书摘号引号——
    起名模型偶发把“第1章”也写进标题（实例实测：《第1章 三百引》），落库应为纯标题。"""
    t = (title or "").strip().strip("《》\"'“”「」").strip()
    t = re.sub(r"^(卷[0-9一二三四五六七八九十百千零]+[·\-]?)?第[0-9一二三四五六七八九十百千零]+章[\s:：]*", "", t)
    t = t.strip(" :：-–—·.").strip()
    return t or (fallback or (title or "").strip())


def _as_text_list(value):
    """把模型可能返回的字符串/字典/列表统一成非空字符串列表。"""
    if isinstance(value, list):
        out = []
        for x in value:
            if isinstance(x, dict):
                s = str(x.get("detail") or x.get("issue") or x.get("message") or "").strip()
            else:
                s = str(x).strip()
            if s:
                out.append(s)
        return out
    if isinstance(value, dict):
        s = str(value.get("detail") or value.get("issue") or value.get("message") or "").strip()
        return [s] if s else []
    if isinstance(value, str):
        return [x.strip() for x in re.split(r"[\n;；]+", value) if x.strip()]
    return []


_REVIEW_PLACEHOLDERS = {"无", "无。", "没有", "none", "null", "[]", "-", "—"}


def _review_items(value):
    """审查条目规整并过滤『无』等占位值，避免把『无』当成必须修改项。"""
    out = []
    for x in _as_text_list(value):
        s = str(x).strip()
        if not s or s.lower() in _REVIEW_PLACEHOLDERS:
            continue
        out.append(s)
    return out


def _review_must_fix(review):
    if not isinstance(review, dict):
        return []
    return _review_items(review.get("must_fix"))


def _review_blockers(review):
    """审查硬伤：新数据只看 must_fix；旧数据无该字段时未通过才回退 issues。"""
    if not isinstance(review, dict):
        return []
    if "must_fix" in review:
        return _review_must_fix(review)
    if str(review.get("approved")).strip().lower() != "true":
        return _review_items(review.get("issues"))
    return []


def _review_approved(review):
    """新审查格式：没有 must_fix 即不阻塞；普通 issues 即使 approved=false 也不触发重写。"""
    if not isinstance(review, dict) or not review:
        return False
    if _review_blockers(review):
        return False
    _ap = str(review.get("approved")).strip().lower()
    if "must_fix" in review:
        return _ap in ("true", "false")
    return _ap == "true"


def _review_feedback_text(review):
    if not isinstance(review, dict):
        return ""
    fb = str(review.get("rewrite_feedback") or "").strip()
    if fb:
        return fb
    return "；".join(_review_blockers(review))


def _review_must_fix_feedback(review):
    """只给 must_fix 相关的修改意见；没有单独字段时退回 must_fix 条目本身。"""
    if not isinstance(review, dict):
        return ""
    fb = str(review.get("must_fix_feedback") or "").strip()
    if fb:
        return fb
    return "；".join(_review_must_fix(review))


def _norm_thread_title(title):
    """线程标题归一：去空白/标点/常见虚词，避免『一分钟的来历』与『一分钟来历』分裂。"""
    s = str(title or "").strip().lower()
    s = re.sub(r"[\s\u3000·•\-—–_/\\,，。.!！?？:：;；'\"“”‘’()（）\[\]【】《》<>]+", "", s)
    s = re.sub(r"[的之]", "", s)
    return s


def _locate_patch_span(content, old):
    """在正文里定位一段要替换的原文；返回 (start, end) 或 None。
    先精确匹配；再尝试首尾去空白；最后允许空白差异（换行/缩进）。必须唯一才返回。
    """
    content = content or ""
    old = str(old or "")
    if not old.strip():
        return None
    n = content.count(old)
    if n == 1:
        i = content.find(old)
        return i, i + len(old)
    if n > 1:
        return None
    old_s = old.strip()
    if old_s and old_s != old:
        n2 = content.count(old_s)
        if n2 == 1:
            i = content.find(old_s)
            return i, i + len(old_s)
        if n2 > 1:
            return None
    parts = [re.escape(x) for x in re.split(r"\s+", old) if x]
    if len(parts) >= 2:
        try:
            ms = list(re.finditer(r"\s+".join(parts), content))
        except re.error:
            ms = []
        if len(ms) == 1:
            return ms[0].start(), ms[0].end()
    return None


def _dup_sentences(text):
    """返回文本中重复出现的句子（去空白后长度≥10），用于校验微调是否引入新重复。"""
    counts = {}
    for p in re.split(r"(?<=[。！？!?])|\n+", text or ""):
        s = re.sub(r"\s+", "", p or "").strip("“”\"'‘’")
        if len(s) >= 10:
            counts[s] = counts.get(s, 0) + 1
    return {s for s, c in counts.items() if c > 1}


def _apply_patch_edits(content, edits, max_ratio=0.5):
    """应用定点修复 edits=[{old,new}]；返回 (新正文, 已应用数, 失败说明)。
    只在 old 唯一可定位、互不重叠且改动范围不接近整章时应用；失败时回退整章重写。
    """
    content0 = content or ""
    if not isinstance(edits, list):
        return content0, 0, "edits 不是列表"
    spans = []
    for idx, ed in enumerate(edits):
        if not isinstance(ed, dict):
            continue
        old = str(ed.get("old") or "")
        new = str(ed.get("new") or "")
        if not old.strip():
            continue
        loc = _locate_patch_span(content0, old)
        if not loc:
            return content0, 0, "第%d处原文无法唯一定位" % (idx + 1)
        spans.append((loc[0], loc[1], new, idx))
    if not spans:
        return content0, 0, "没有可用编辑"
    spans.sort(key=lambda x: x[0])
    for i in range(1, len(spans)):
        if spans[i][0] < spans[i - 1][1]:
            return content0, 0, "编辑范围重叠"
    _span_total = sum(end - start for start, end, _new, _i in spans)
    if len(content0) >= 200 and _span_total > max(600, int(len(content0) * max_ratio)):
        return content0, 0, "编辑范围过大（接近整章重写）"
    out = content0
    for start, end, new, _idx in sorted(spans, key=lambda x: x[0], reverse=True):
        out = out[:start] + new + out[end:]
    return out, len(spans), ""


def _clean_writer_notes(raw, valid_names=None):
    """规整主AI给正文AI的角色行为要点；过滤没有角色卡/不在场的名字。"""
    if not raw:
        return [], []
    items = raw
    if isinstance(items, str):
        items = [{"name": "", "note": items}]
    elif isinstance(items, dict):
        if "name" in items or "note" in items:
            items = [items]
        else:
            items = [{"name": k, "note": v} for k, v in items.items()]
    kept, dropped = [], []

    def _norm_name(s):
        return re.sub(r"[\s·•.\-—()（）【】\[\]「」“”\"']", "", str(s or "")).lower()

    valid_map = {}
    for x in (valid_names or []):
        s = str(x).strip()
        if s:
            valid_map[_norm_name(s)] = s
    for it in (items or []):
        if isinstance(it, dict):
            nm = str(it.get("name") or "").strip()
            nt = str(it.get("note") or "").strip()
        else:
            nm, nt = "", str(it or "").strip()
        if not nt:
            continue
        if nm and valid_map:
            key = _norm_name(nm)
            if key not in valid_map:
                cand = [v for k, v in valid_map.items() if key and (key in k or k in key)]
                if cand:
                    nm = cand[0]
                else:
                    dropped.append(nm)
                    continue
            else:
                nm = valid_map[key]
        kept.append({"name": nm, "note": nt})
    return kept, dropped


def _rank_in_volume(project):
    """本卷内章节序号：优先 volume_target（单卷连续），其次旧版 volumes。"""
    next_ch = int(project.state.get("next_chapter", 1))
    if int(project.volume_target or 0) > 0 or not project.volumes:
        return next_ch, None
    vol = project.current_volume()
    start = sum(v.total_chapters for v in project.volumes[:project.state.get("volume", 1) - 1])
    return next_ch - start, vol


def _clean_beats(raw):
    """清洗主AI规划的本章剧情点：仅保留 1-4 条非空字符串、每条截断 40 字。"""
    if isinstance(raw, str):
        raw = re.split(r"[\n;；]+", raw)
    elif isinstance(raw, dict):
        raw = [raw.get("beat") or raw.get("text") or raw.get("detail") or ""]
    if not isinstance(raw, list):
        return []
    out = []
    for b in raw:
        s = str(b or "").strip()
        if s:
            out.append(s[:40])
        if len(out) >= 4:
            break
    return out


def _strip_repeat_prefix(existing, extra, max_check=300):
    """v1.156 续写补足时去掉模型重贴的已有结尾：若新增段开头与正文末尾重复，剥掉重复部分。"""
    tail = (existing or "")[-800:]
    extra = (extra or "").lstrip()
    for k in range(min(max_check, len(extra)), 5, -1):
        if extra[:k] in tail:
            return extra[k:].lstrip()
    return extra


def _longest_common(a, b):
    """两段文本去掉换行后的最长连续相同片段（用于复读检测/提示模型改写）。"""
    aa = (a or "").replace("\n", "").strip()
    bb = (b or "").replace("\n", "").strip()
    if not aa or not bb:
        return ""
    sm = difflib.SequenceMatcher(None, aa, bb, autojunk=False)
    m = max(sm.get_matching_blocks(), key=lambda x: x.size, default=None)
    if not m or m.size <= 0:
        return ""
    return aa[m.a:m.a + m.size]


def _opening_repeats(prev_tail, content, min_run=16, window=1000):
    """v1.156 检测本章开头是否原样复读了上章结尾；v1.157 改为整段比对。

    比对范围：上章结尾最后 400 字 vs 本章前 1000 字；用最长连续相同片段判断，
    **连续 16 字以上完全相同**才算复读（10 字级常见短语不再误判）。
    只做确定性判断，不调模型：命中后由 engine 局部重写开头，避免整章重写。
    """
    prev = (prev_tail or "").replace("\n", "").strip()
    body = (content or "").replace("\n", "").strip()
    if len(prev) < min_run or not body:
        return False
    return len(_longest_common(prev[-400:], body[:max(200, int(window))])) >= min_run


def _continuity_only(review):
    """v1.156 审查不通过是否只因为“开头衔接”（而不是人设/主线/剧情等硬伤）。"""
    if not isinstance(review, dict):
        return False
    blob = "；".join(str(x) for x in (review.get("issues") or []))
    blob += "；" + str(review.get("rewrite_feedback") or "")
    if not blob.strip("； \t\n"):
        return False
    if not any(k in blob for k in ("开头", "衔接", "起笔", "复读", "重复", "上章",
                                   "上一章", "接续", "场景瞬移", "时间跳跃")):
        return False
    hard = ("OOC", "人设", "主线", "剧情点", "剧情不", "节奏", "设定", "套路",
            "巧合", "降智", "对话", "伏笔", "逻辑")
    return not any(k in blob for k in hard)


def _pace_advice(scores):
    """v2.62 自适应节奏：依据上一章量化评分生成本章写作引导（闭环智能化）。

    v2.63 软化：低分项给出**方向提示与参考手段**，把具体取舍交由 AI 结合故事框架自主决定
    （不再硬性规定「必须保证情绪高点」这类条款）；新增 natural 维度。
    评分低项给出对应引导；无评分或全部合格返回空串。
    """
    if not isinstance(scores, dict):
        return ""
    tips = []
    try:
        r = int(scores.get("rhythm") or 0)
        if r and r <= 5:
            tips.append("上章节奏偏平（%d分）：本章结合故事框架自主调整推进结构"
                        "（参考：压缩铺垫、加快事件推进、增强节拍变化，以故事需要为准）" % r)
    except (TypeError, ValueError):
        pass
    try:
        p = int(scores.get("payout") or 0)
        if p and p <= 5:
            tips.append("上章情绪输出弱（%d分）：结合故事框架自主设计本章情绪支点"
                        "（爽点/悬念/情感转折均可，由故事类型决定，不必硬造爽点）" % p)
    except (TypeError, ValueError):
        pass
    try:
        i = int(scores.get("immersion") or 0)
        if i and i <= 5:
            tips.append("上章沉浸感弱（%d分）：避免出戏处与翻译腔，描写贴合本故事语感" % i)
    except (TypeError, ValueError):
        pass
    try:
        c = int(scores.get("character") or 0)
        if c and c <= 5:
            tips.append("上章人设贴合差（%d分）：严格按角色卡言行，防OOC" % c)
    except (TypeError, ValueError):
        pass
    try:
        n = int(scores.get("natural") or 0)
        if n and n <= 5:
            tips.append("上章情节自然度低（%d分）：本章转折要有因果铺垫，避免巧合堆砌与生硬推进" % n)
    except (TypeError, ValueError):
        pass
    return "；".join(tips)


def merge_knowledge(old, lines, cap=6000):
    """v1.133 把新条目并入主AI知识库：去重 + 总长上限。

    知识库只该放长期稳定的事实/规则/伏笔锚点；以前每章无脑追加，几百章后
    比笔记还长，既占提示词又把主AI注意力带偏。这里做机械去重与上限保护，
    超长时从最旧条目开始丢（并提示用户用「AI 整理」重写压缩）。
    返回 (新文本, 实际新增列表, 被裁掉条数)。
    """
    def norm(s):
        t = re.sub(r"^[-*·•\s]+", "", str(s or "")).strip()
        return re.sub(r"\s+", " ", t)

    existing = [ln.strip() for ln in str(old or "").splitlines() if ln.strip()]
    items = [norm(x) for x in existing]
    added = []
    for ln in lines or []:
        t = norm(ln)
        if len(t) < 4:
            continue
        if t in items:
            continue
        # 已有条目是新的子串（旧条信息更少）→ 用更完整的替换它（升级而非重复）
        upgraded = False
        for i, oldline in enumerate(items):
            if len(oldline) >= 8 and oldline in t and oldline != t:
                items[i] = t
                upgraded = True
                break
        if upgraded:
            added.append("- " + t)
            continue
        if any((len(s) >= 8 and t in s) for s in items):
            continue
        items.append(t)
        added.append("- " + t)
    all_lines = ["- " + x for x in items]
    trimmed = 0
    text = "\n".join(all_lines)
    while len(text) > cap and len(all_lines) > 1:
        all_lines.pop(0)
        trimmed += 1
        text = "\n".join(all_lines)
    return text, added, trimmed


class NovelEngine:
    def __init__(self, store, log_fn=None):
        self.store = store
        self.log = log_fn or (lambda kind, msg: None)

    # ---------- 世界初始化 ----------
    def ensure_world(self, project):
        """角色池为空时，先生成轻量角色清单，再逐个生成角色卡并立即落库。

        v1.201：不再一次性生成 4~8 张完整角色卡（单次约 5w tokens、整批失败整批重试）。
        清单只含姓名/定位/一句话作用，完成一个就保存一个；全部处理完清单即丢弃。
        """
        chars = self.store.list_characters()
        # 旧项目/导入项目可能把文本栏存成 list；统一转成文本，避免 .strip() 崩溃。
        def _as_text(v):
            if isinstance(v, (list, tuple)):
                return "；".join(str(x).strip() for x in v if str(x).strip())
            if isinstance(v, dict):
                return "；".join("%s：%s" % (k, _as_text(x)) for k, x in v.items()
                                 if _as_text(x))
            return str(v or "").strip()
        for _k in ("story_idea", "story_main_prompt", "story_brief", "story_world",
                   "story_rules", "story_style", "story_style_note", "story_style_ref",
                   "story_writer_prompt", "story_break_style", "story_title_rules",
                   "story_summary", "story_knowledge", "opening"):
            if hasattr(project, _k) and not isinstance(getattr(project, _k), str):
                _old = getattr(project, _k)
                setattr(project, _k, _as_text(_old))
                self.log("warn", "项目字段 %s 不是文本，已规范为文本后继续。" % _k)
        if chars:
            return
        self.log("info", "角色池为空，主AI先生成角色清单（姓名/定位/作用），再逐个建卡…")
        _demand = (
            "按本故事的设定与第一卷规划，把**开篇阶段（前 20 章内）会出场或影响剧情的全部重要角色**"
            "列成清单：主角、与主角关系紧密的主要配角、核心反派及其爪牙、关键势力/门派人物、"
            "重要师长或亲人等。数量按剧情实际需要决定——**通常 4~8 个，不得少于 3 个；"
            "宁多勿缺——第一章就要登场/提到的角色都应在列**，不要让正文因缺卡而写不出人物。")
        try:
            items = main_ai.plan_cast_list(_demand, project, self.store)
        except llm.StopRequested:
            raise
        except llm.LLMError as e:
            self.log("warn", "角色清单生成失败（%s），先按故事设定建一张开场主角。" % e)
            items = []
        if not items:
            items = [{"name": "", "role": "主角",
                      "hint": "按故事设定生成一位能支撑第一章的主角"}]
        else:
            self.log("info", "角色清单：%s（共 %d 个，逐个生成）"
                     % ("、".join(str(x.get("name") or "?") for x in items), len(items)))
        made = 0
        failed = []
        for i, item in enumerate(items, 1):
            hint = "；".join(x for x in (
                str(item.get("name") or "").strip(),
                str(item.get("role") or "").strip(),
                str(item.get("hint") or "").strip()) if x)
            if not hint:
                continue
            self.log("info", "角色卡 %d/%d：%s…" % (i, len(items), hint[:80]))
            _ok = False
            _last_err = None
            # v1.225：单张建卡遇 API 偶发坏 JSON / 解析失败时重试 3 次（共 4 次尝试）
            for _attempt in range(1, 5):
                try:
                    data = main_ai.generate_character_ai(hint, project, self.store)
                    # v1.228：清单已确定角色名时，卡内姓名必须归一到清单名，避免同人异名
                    _req_name = str(item.get("name") or "").strip()
                    if _req_name and str((data or {}).get("name") or "").strip() != _req_name:
                        self.log("warn", "角色卡生成名「%s」与清单「%s」不一致，已按清单名归一。"
                                 % (str((data or {}).get("name") or ""), _req_name))
                        data["name"] = _req_name
                    card, _lib, created = main_ai.save_generated_character(self.store, data)
                    made += 1
                    _ok = True
                    if created:
                        self.log("info", "已生成角色：%s（%s）" % (card.name, card.role))
                    else:
                        self.log("info", "角色「%s」已存在，复用旧卡并补齐设定。" % card.name)
                    break
                except llm.StopRequested:
                    raise
                except (llm.LLMError, ValueError) as e:
                    _last_err = e
                    if _attempt <= 3:
                        self.log("warn", "角色「%s」建卡失败（第%d次：%s），重试 %d/3…"
                                 % (str(item.get("name") or "?"), _attempt,
                                    str(e)[:80], _attempt))
            if not _ok:
                failed.append((i, item, _last_err))
                self.log("warn", "角色「%s」重试 3 次仍失败，暂时跳过：%s"
                         % (str(item.get("name") or "?"), str(_last_err)[:100]))

        # v1.225：主角建卡失败/漏建不静默通过——简化卡重试一次；仍失败则按清单信息保底建档
        def _is_protagonist(idx, item):
            blob = "%s %s %s" % (item.get("name") or "", item.get("role") or "",
                                 item.get("hint") or "")
            return idx == 1 or ("主角" in blob) or ("主人公" in blob)

        for _idx, item, _err in list(failed):
            if not _is_protagonist(_idx, item):
                continue
            hint = "；".join(x for x in (
                str(item.get("name") or "").strip(),
                str(item.get("role") or "").strip(),
                str(item.get("hint") or "").strip()) if x) or "故事主角"
            _name = str(item.get("name") or "").strip()
            try:
                data = main_ai.generate_character_ai(hint, project, self.store, simple=True)
                if _name and str((data or {}).get("name") or "").strip() != _name:
                    data["name"] = _name
                card, _lib, created = main_ai.save_generated_character(self.store, data)
                made += 1
                failed = [x for x in failed if x[0] != _idx]
                self.log("warn", "主角「%s」已用简化角色卡补建成功；建议到角色页补全设定。"
                         % (card.name or _name or "主角"))
            except llm.StopRequested:
                raise
            except Exception as e2:
                try:
                    data = {
                        "name": _name or "主角",
                        "role": str(item.get("role") or "主角").strip() or "主角",
                        "personality": "",
                        "description": str(item.get("hint") or "").strip() or "故事主角",
                        "scenario": "",
                    }
                    card, _lib, created = main_ai.save_generated_character(self.store, data)
                    made += 1
                    failed = [x for x in failed if x[0] != _idx]
                    self.log("warn", "主角「%s」简化调用仍失败（%s），已按清单信息保底建档；"
                                     "请到角色页补全设定。"
                             % (card.name or _name or "主角", str(e2)[:80]))
                except Exception as e3:
                    self.log("error", "主角「%s」保底建档也失败：%s"
                             % (_name or "主角", str(e3)[:100]))
        if failed:
            self.log("warn", "以下角色建卡失败已跳过：%s"
                     % "、".join(str(x[1].get("name") or "未命名") for x in failed))
        # 清单只是本次启动的临时数据，不落盘；处理完直接丢弃。
        self.log("info", "角色清单已处理完并清除（成功 %d/%d 张）。" % (made, len(items)))
        if made == 0:
            raise llm.LLMError("角色清单逐个建卡全部失败，请稍后在「角色」页手动生成。")

    # ---------- 章节草稿 ----------
    def generate_draft(self, project, user_directive="", user_feedback="",
                       user_draft="", beats_override=None, beats_confirm=None):
        """阶段缓存的生命周期包在这里：正常返回/故事完结时清掉；抛异常时**保留**，
        供同一章重试复用已成功阶段（v1.155）。不同章再次 begin 会按新上下文重置。
        文风校对等非本章任务自己传 no_cache，不会碰这份缓存。"""
        try:
            _ch_no = int(project.state.get("next_chapter", 1))
            llm.begin_stage_cache((
                self.store.dir_name, _ch_no, user_directive or "", user_draft or "",
                tuple(beats_override or ()), len(self.store.list_chapter_indices()),
                len(project.story_summary or ""), len(project.story_knowledge or "")))
        except Exception:
            pass
        try:
            result = self._generate_draft_impl(
                project, user_directive=user_directive, user_feedback=user_feedback,
                user_draft=user_draft, beats_override=beats_override,
                beats_confirm=beats_confirm)
        except Exception:
            # 不清理：调用方重试同一章时复用已成功阶段；换章时 begin 会重置。
            raise
        try:
            llm.end_stage_cache()
        except Exception:
            pass
        return result

    def _generate_draft_impl(self, project, user_directive="", user_feedback="",
                             user_draft="", beats_override=None, beats_confirm=None):
        """走完整推理管线，产出本章草稿（不入库完成状态）。

        user_directive：本次临场指示；user_draft：用户提供的本章草稿（AI 在草稿基础上
        扩写润色，禁止改变剧情）；章节写作计划（chapter_plans 第 N~M 章生效）自动并入
        user_directive。
        """
        cfg = config.load_config()
        state = project.state
        ch_no = int(state.get("next_chapter", 1))
        rank, vol = _rank_in_volume(project)
        vol_no = int(state.get("volume", 1))

        # 阶段缓存由外层 generate_draft() 统一 begin/finally end，这里不再重复管理。
        if state.get("story_complete"):
            self.log("info", "故事已完结，无法继续生成。")
            return None

        # 章节写作计划：用户预置的第 start~end 章写作指示自动生效，与本次临场指示拼接
        plan_note = self._match_chapter_plan(project, ch_no)
        if plan_note:
            self.log("info", "应用章节写作计划（第 %d 章命中）：%s" % (ch_no, plan_note[:60]))
            user_directive = ("%s\n%s" % (plan_note, user_directive)).strip() \
                if user_directive else plan_note

        # 首次生成时留初始世界快照（供日后从第 1 章重写时回滚）
        if not self.store.list_snapshot_indices() and not self.store.list_chapter_indices():
            self.store.save_world_snapshot(0)

        self.log("info", "═══ 开始生成第 %d 章（本卷第 %d 章）═══" % (ch_no, rank))
        if rank == 1:
            target = project.chapter_target()
            if target:
                title = ("：%s" % vol.title) if (vol and vol.title) else ""
                self.log("info", "本卷目标 %d 章%s" % (target, title))
            else:
                self.log("info", "本卷目标：由主AI把控节奏")

        # ① 出场决断
        self.log("info", "① 主AI决断：判断出场角色与场景焦点…")
        decide = main_ai.decide_characters(project, self.store, ch_no, vol_no,
                                           rank, user_directive)
        # ①.1 名册点名召回：主AI点名的池外角色（久未出场的旧角色回归）→ 补充完整档案后重判
        # （角色池两级视图：候选详单 + 全量名册，见 prompts.char_pool；最多补 2 轮）
        _recalled_names = set()      # v1.226：已召回过的角色，避免模型重复名单→重复调用/缓存空转
        _recalled_blocks = []
        for _recall_round in range(2):
            recall_names = [str(n).strip() for n in (decide.get("recall") or [])
                            if str(n).strip()]
            recall_names = recall_names[:8]
            if not recall_names:
                break
            _new_names = [nm for nm in recall_names if nm not in _recalled_names]
            if not _new_names:
                self.log("info", "主AI重复点名已召回角色：%s（不再重复召回，按当前名单继续）"
                         % "、".join(recall_names))
                break
            name_to_id = {}
            for cid, nm, _st in self.store.list_characters():
                name_to_id[nm] = cid
            found = []
            _got_names = []
            for nm in _new_names:
                cid = name_to_id.get(nm)
                if not cid:
                    # 允许部分匹配（名册里名字带前缀/后缀）
                    for n2, c2 in name_to_id.items():
                        if nm and (nm in n2 or n2 in nm):
                            cid = c2
                            break
                if cid:
                    card, lib = self.store.load_character(cid)
                    if card:
                        found.append("%s\n%s" % (fmt_card(card), fmt_library(lib)))
                        _got_names.append(nm)
            _recalled_names.update(_got_names or _new_names)
            if not found:
                self.log("warn", "主AI点名召回的角色不在名册中：%s（忽略，按当前名单继续）"
                         % "、".join(_new_names))
                break
            _recalled_blocks.extend(found)
            self.log("info", "主AI点名召回角色：%s（补充档案后重新决断…）"
                     % "、".join(_got_names or _new_names))
            decide = main_ai.decide_characters(project, self.store, ch_no, vol_no,
                                               rank, user_directive,
                                               extra_context="\n".join(_recalled_blocks))
        scene_focus = decide.get("scene_focus") or "延续当前主线推进"
        new_hint = (decide.get("new_character_hint") or "").strip()
        cast = [c for c in decide.get("characters", []) if c.get("id")]

        pool_ids = set(self.store.get_character_ids())
        valid_id = lambda cid: cid in pool_ids
        cast = [c for c in cast if valid_id(c["id"])]

        # 主AI点名已归档/已废弃角色出场（剧情需要）→ 自动解除归档恢复在籍
        for c in cast:
            card, lib = self.store.load_character(c["id"])
            if card and card.status in (CHAR_STATUS_ARCHIVED, CHAR_STATUS_DISCARDED):
                was = card.status
                card.status = CHAR_STATUS_ACTIVE
                card.version += 1
                # 带上信息库保存：只传 card 会把该角色的事件/情报/隐秘清空
                self.store.save_character(card, lib)
                self.log("info", "角色 %s 因剧情需要%s，恢复出场。"
                         % (card.name, "解除归档" if was == CHAR_STATUS_ARCHIVED
                            else "解除废弃"))

        # 主AI判断本章需要新角色（如新场景人物/新势力成员/后宫新成员等）
        # → 自动建档并让该角色本章登场，无需用户手动建卡
        if new_hint:
            made = self._introduce_character(project, new_hint)
            if made:
                card, _ = made
                cast.append({"id": card.id, "role_in_scene": "本章新登场",
                             "notes": new_hint})
                self.log("info", "主AI按情节需要引入新角色：%s（%s），本章登场。"
                         % (card.name, card.role))
            new_hint = ""  # 已处理（无论成败），不再作为候选提示传给校验
        if not cast:
            pool = self.store.list_characters()
            if pool:
                cid = next((x[0] for x in pool if x[2] == CHAR_STATUS_ACTIVE), pool[0][0])
                cast = [{"id": cid, "presence": "onstage",
                         "role_in_scene": "本章承接人物", "notes": ""}]
            else:
                raise llm.LLMError("角色池为空，请先在「角色」页创建或自动生成角色。")
        # v1.228：按「本章锚点」校验现场人物覆盖——不强制主角出场，只看模型自己声明的锚点是否落地
        _pres_map = {"现场": "onstage", "场外": "offscreen", "回忆": "memory",
                     "提及": "mentioned", "物件": "object"}
        for c in cast:
            p = str(c.get("presence") or "onstage").strip().lower()
            c["presence"] = _pres_map.get(p, p if p in ("onstage", "offscreen", "memory", "mentioned") else "onstage")
        _anchors = decide.get("chapter_anchors") or []
        _cast_names_now = {self._char_name(c["id"]) for c in cast}
        _name_to_id_anchor = {nm: cid for cid, nm, _st in self.store.list_characters() if nm}
        _added_anchor = []
        for a in _anchors:
            if not isinstance(a, dict):
                continue
            _typ = str(a.get("type") or "")
            _carry = _pres_map.get(str(a.get("carry") or "").strip().lower(),
                                   str(a.get("carry") or "onstage").strip().lower())
            _nm = str(a.get("name") or "").strip()
            if not _nm or ("人物" not in _typ and "角色" not in _typ):
                continue
            if _carry != "onstage":
                continue
            if _nm in _cast_names_now:
                continue
            _cid = _name_to_id_anchor.get(_nm)
            if not _cid:
                for _n2, _c2 in _name_to_id_anchor.items():
                    if _nm in _n2 or _n2 in _nm:
                        _cid = _c2
                        break
            if _cid and _cid not in {c["id"] for c in cast}:
                cast.append({"id": _cid, "presence": "onstage",
                             "role_in_scene": "本章锚点人物", "notes": ""})
                _added_anchor.append(_nm)
            elif not _cid:
                self.log("warn", "本章锚点人物「%s」不在角色池中，未能补入出场名单。" % _nm)
        if _added_anchor:
            self.log("info", "按本章锚点补齐现场人物：%s" % "、".join(_added_anchor))
        if _anchors:
            self.log("info", "本章锚点：%s" % "；".join(
                "%s[%s]" % (str(a.get("name") or ""), str(a.get("carry") or "onstage"))
                for a in _anchors if isinstance(a, dict) and str(a.get("name") or "").strip()))
        self.log("info", "本章出场角色：%s" % ", ".join(
            self._char_name(c["id"]) + ("（%s）" % c.get("role_in_scene") if c.get("role_in_scene") else "")
            for c in cast))

        # ② 角色推理
        mode = cfg.get("reasoning_mode", "sequential")
        workers = int(cfg.get("max_workers", 5))
        self.log("info", "② 角色推理（%s模式）：代入各角色推断行为…"
                 % ("并行" if mode == "parallel" else "串行"))
        inferences = char_ai.run_inference(
            project, self.store, cast, ch_no, scene_focus,
            mode=mode, max_workers=workers,
            on_progress=lambda cid: None)
        for cid, data in inferences.items():
            if data.get("_error"):
                self.log("warn", "角色 %s 推理失败：%s" % (self._char_name(cid), data["_error"]))
            elif data.get("_missing"):
                self.log("warn", "角色 %s 已不存在，忽略其推理。" % self._char_name(cid))
            if not self._has_appeared(cid):
                data["is_first_appearance"] = True

        # ③ 综合校验（最多两轮修正；主AI可按需回顾章节/联网搜索，然后重判）
        self.log("info", "③ 主AI综合校验：核对主线方向与伏笔管理…")
        consolidation = {}
        # new_hint 已在 ① 处理后置空（无论建卡成败都不再向校验环节提示候选新角色，避免重复建卡）
        new_hint = ""
        extra_context = ""
        need_rounds = 0
        search_rounds = 0
        search_on = bool(cfg.get("web_search_enabled", False))
        _tried_adjust = set()
        for rnd in range(MAX_CONSOLIDATE_ROUNDS + 4):
            consolidation = main_ai.consolidate(
                project, self.store, ch_no, scene_focus, inferences, new_hint,
                extra_context, search_enabled=search_on)
            # 主AI觉得前文概要不够 → 按需回顾指定章节全文后再判
            need = [str(n) for n in (consolidation.get("need_chapters") or [])]
            need = [n for n in need if n.isdigit()]
            if need and need_rounds < 2:
                need_rounds += 1
                parts = []
                for n in need[:3]:
                    ch_old = self.store.load_chapter(int(n))
                    if ch_old and ch_old.status == "approved":
                        parts.append("【第%s章】%s\n%s" % (n, ch_old.title, ch_old.content))
                if parts:
                    extra_context = "\n".join(parts)
                    self.log("info", "主AI按需回顾第 %s 章详情后重新校验…"
                             % "、".join(n for n in need[:3]))
                    continue
            # 联网搜索灵感（开关开启时）：主AI不确定走向 → 搜同类剧情参考后重判
            if search_on and search_rounds < 2:
                queries = [str(q) for q in (consolidation.get("search_queries") or [])
                           if str(q).strip()]
                queries = queries[:3]
                if queries:
                    search_rounds += 1
                    refs = []
                    for q in queries:
                        items = web_search.search(q)
                        if items:
                            refs.append("查询：「%s」\n%s" % (q, web_search.format_results(items)))
                    if refs:
                        extra_context = "\n".join(refs)
                        self.log("info", "主AI联网搜索灵感（%d 组查询）后重新校验…" % len(queries))
                        continue
            if consolidation.get("verdict") != "adjust":
                break
            adj = consolidation.get("adjustment") or {}
            if isinstance(adj, list):
                adj = next((x for x in adj if isinstance(x, dict)), {})
            if not isinstance(adj, dict):
                adj = {}
            action = adj.get("action", "none")
            _nc = adj.get("new_character")
            if isinstance(_nc, list):
                _nc = next((x for x in _nc if isinstance(x, dict)), None)
            if action == "add_character" and isinstance(_nc, dict):
                _sig = ("add_character", str(_nc.get("name") or ""),
                        str(_nc.get("role") or ""), str(_nc.get("description") or "")[:80])
                if _sig in _tried_adjust:
                    self.log("warn", "主AI重复给出相同的新角色调整（%s），跳过重复尝试，按当前走向继续。"
                             % (_nc.get("name") or "未命名"))
                    break
                _tried_adjust.add(_sig)
                try:
                    # v0.98 防重复：同名角色已存在则复用旧卡，不重复建档
                    card, lib, created = main_ai.save_generated_character(
                        self.store, _nc)
                    if not created:
                        self.log("info", "角色池已有同名角色「%s」，复用旧卡，不重复建档。"
                                 % card.name)
                    else:
                        self.log("info", "主AI引入新角色：%s（%s），并代为推理…"
                                 % (card.name, card.role))
                    _, data = char_ai.reason_one(project, self.store, card.id, ch_no,
                                                 scene_focus, "新登场角色")
                    data["is_first_appearance"] = True  # 本章首登：first_mes 需注入写作
                    inferences[card.id] = data
                    new_hint = ""
                except Exception as e:
                    # 失败不做无意义重试：保留当前走向继续写，下一章再判断是否需要该角色
                    self.log("warn", "新角色创建失败：%s（保留当前走向继续）" % e)
                    break
            elif action == "new_event" and adj.get("event"):
                self.log("info", "主AI设计新事件修正走向：%s" % adj["event"])
                scene_focus = scene_focus + "；【本章新增事件】" + adj["event"]
                for c in cast:
                    _, data = char_ai.reason_one(project, self.store, c["id"], ch_no,
                                                 scene_focus, c.get("role_in_scene", ""))
                    if not self._has_appeared(c["id"]):
                        data["is_first_appearance"] = True
                    inferences[c["id"]] = data
                new_hint = ""
            else:
                break

        # v1.223：线程/知识库/反馈回应等计划状态延后到本章通过审查并归档时再落库，
        # 避免失败草稿污染后续章节的正式世界状态（仍随 chapter.reasoning 保留到 finalize）。
        self.log("info", "主AI裁定本章走向：%s" % (consolidation.get("approved_direction") or "（沿用场景焦点）"))

        # v2.63 框架驱动规划卡：主AI结合故事框架裁定的本章意图与套路陷阱预警，
        # 作为指导注入写作（非硬性条款），随 consolidation 一并存档。
        _pnote = str(consolidation.get("planning_note") or "").strip()
        _cwatch = [str(x).strip() for x in (consolidation.get("cliche_watch") or [])
                   if str(x).strip()]
        if _pnote:
            self.log("info", "本章意图（框架裁定）：%s" % _pnote)
        if _cwatch:
            self.log("info", "本章套路陷阱预警：%s" % "；".join(_cwatch))

        # 章节剧情点（v2.52）：主AI在校验时规划本章 2-3 个必须完成的剧情点，
        # 作为硬要求注入正文写作、审查时核对完成度、随章节 reasoning 存档。
        # v2.55：用户可在生成页编辑剧情点，beats_override 非空时以用户指定为准（接管控制权）。
        beats = _clean_beats(consolidation.get("chapter_beats"))
        override = _clean_beats(beats_override)
        if override:
            beats = override
            self.log("info", "本章剧情点（用户指定）：%s" % " ① ".join(beats))
        elif beats:
            self.log("info", "本章剧情点：%s" % " ① ".join(beats))
        # 校验主AI转述的角色行为要点：只保留本章实际出场/推理到的角色，过滤无关或没有角色卡的名字
        # v1.226：cast 存的是 {id, role_in_scene}，没有 name 字段；按 id 取角色名，避免误过滤
        _cast_names = [self._char_name(c.get("id") or "")
                       for c in cast if isinstance(c, dict)]
        _cast_names = [x for x in _cast_names if x]
        _inf_names = [str(v.get("_name") or "").strip()
                      for v in inferences.values() if isinstance(v, dict)]
        _inf_names = [x for x in _inf_names if x]
        # v1.228：若主AI方向/剧情点里明确写到了某个有卡角色，即使出场名单漏选，也保留其行为要点
        _dir_text = str(consolidation.get("approved_direction") or "") + " " + " ".join(beats or [])
        try:
            for _cid, _nm, _st in self.store.list_characters():
                if _nm and _nm in _dir_text and _nm not in _cast_names:
                    _cast_names.append(_nm)
        except Exception:
            pass
        _valid_names = [x for x in (_cast_names + _inf_names) if x] or None
        _notes, _dropped = _clean_writer_notes(
            consolidation.get("writer_character_notes"), _valid_names)
        if _dropped:
            self.log("warn", "角色行为要点里提到没有角色卡/未出场的角色，已忽略：%s"
                     % "、".join(_dropped))
        consolidation["writer_character_notes"] = _notes
        # v2.62 生成前剧情点确认关卡：回调存在时暂停管线，把剧情点交给用户确认/修改
        if beats and callable(beats_confirm):
            try:
                res = beats_confirm(
                    list(beats),
                    str(consolidation.get("approved_direction") or scene_focus))
                if isinstance(res, list) and res:
                    beats = _clean_beats(res)
                    self.log("info", "本章剧情点（用户确认后）：%s" % " ① ".join(beats))
                else:
                    self.log("info", "本章剧情点（用户跳过确认，沿用主AI规划）")
            except Exception as e:
                self.log("warn", "剧情点确认环节异常，沿用主AI规划：%s" % e)

        # v2.62 自适应节奏：读取上一章量化评分，低分项生成强化指令并入写作方向
        # v2.63：引导语言已软化（参考性手段，取舍交 AI 结合故事框架自主决定）
        pace_advice = ""
        prev_ch = None
        if ch_no > 1:
            prev_ch = self.store.load_chapter(ch_no - 1)
            if prev_ch:
                pace_advice = _pace_advice(
                    ((prev_ch.reasoning or {}).get("review") or {}).get("scores"))
                if pace_advice:
                    self.log("info", "自适应节奏（读上章评分）：%s" % pace_advice)

        # ④ 写作
        target_chars = int(cfg.get("chapter_target_chars", 2500))
        # v2.63 篇幅自适应（全自动流程优化）：上一章实际字数与目标偏差超过 25% 时，
        # 本章目标微调 ±10%，让篇幅向用户设定目标回归（不硬性压缩单章内容）。
        base_chars = target_chars
        if prev_ch is not None and prev_ch.content:
            prev_len = len(prev_ch.content)
            if prev_len and base_chars:
                diff = (prev_len - base_chars) / float(base_chars)
                if diff > 0.25:
                    target_chars = max(300, int(base_chars * 1.10))
                    self.log("info", "篇幅自适应：上章 %d 字超出目标 %d 字，本章目标调为 %d 字"
                             % (prev_len, base_chars, target_chars))
                elif diff < -0.25:
                    target_chars = max(300, int(base_chars * 0.90))
                    self.log("info", "篇幅自适应：上章 %d 字低于目标 %d 字，本章目标调为 %d 字"
                             % (prev_len, base_chars, target_chars))
        fs_lines = []
        for f in consolidation.get("foreshadows", []) or []:
            if f.get("f_type") == "plant":
                fs_lines.append("埋设伏笔：%s" % f.get("text", ""))
            elif f.get("f_type") == "payoff":
                fs_lines.append("回收伏笔：%s" % f.get("text", ""))
        self.log("info", "④ 主AI写作本章（目标约 %d 字），次数：%s"
                 % (target_chars, ("1" if not user_feedback else "2（含修改意见）")))
        recent_n = int(cfg.get("writer_recent_chapters", 3) or 0)  # 0=不读前文
        # v1.17 正文长度上下限：用户自设（0=自动 target×0.8/×1.15）；自适应目标夹在上下限内
        _min_chars = int(cfg.get("chapter_min_chars") or 0)
        _max_chars = int(cfg.get("chapter_max_chars") or 0)
        if _min_chars > 0 and _max_chars > 0 and _max_chars < _min_chars:
            _min_chars, _max_chars = _max_chars, _min_chars
        if _min_chars > 0:
            target_chars = max(_min_chars, min(target_chars, _max_chars if _max_chars > 0 else target_chars))
        # v1.129 写作范文参考（替代已删除的情景卡）；v1.130 语义=同类事件怎么写具体：
        # 按本章事件（场景焦点/走向/剧情点）从范例库组合 1~4 条（短章少、长章多）。
        _ref_picked = self._pick_ref_samples(
            project, scene_focus, str(consolidation.get("approved_direction") or ""),
            extra=" ".join(str(b) for b in (beats or [])),
            target_chars=target_chars)
        if _ref_picked:
            self.log("info", "已匹配同类事件写法范例 %d 条：%s（参考事件怎么展开/节奏，不套用情节）"
                     % (len(_ref_picked),
                        "、".join(((p.get("event") or "未分类")
                                   + ("《%s》" % p["title"] if p.get("title") else ""))
                                  for p in _ref_picked)))

        def _write_once(feedback="", base_draft=""):
            fb = feedback
            if user_feedback:
                fb = (fb + "\n" if fb else "") + user_feedback
            direction = consolidation.get("approved_direction") or scene_focus
            if pace_advice:
                direction = "%s（自适应节奏要求：%s）" % (direction, pace_advice)
            return main_ai.write_chapter(
                project, self.store, ch_no, scene_focus,
                direction,
                inferences, fs_lines, target_chars, fb,
                recent_chapters=(1 if base_draft else recent_n),
                max_tokens=int(target_chars * 3) + 2000,
                draft=user_draft, beats=beats,
                planning_note=_pnote, cliche_watch=_cwatch,
                min_chars=_min_chars if _min_chars > 0 else None,
                max_chars=_max_chars if _max_chars > 0 else None,
                arc_note="",
                ref_samples=(_ref_picked[:2] if base_draft else _ref_picked),
                character_notes=consolidation.get("writer_character_notes"),
                revise_base=base_draft)

        title, content = _write_once()
        _auto_review_on = bool(cfg.get("auto_rewrite", True)) and not user_feedback
        if _auto_review_on:
            # 自动审查开启时首稿不做字数硬压缩/扩写（字数让位于节奏，交审查判断场景是否写足）
            _cur_len = len((content or "").strip())
            _lo = _min_chars if _min_chars > 0 else max(300, target_chars - 500)
            _hi = _max_chars if _max_chars > 0 else target_chars + 500
            if _cur_len < _lo or _cur_len > _hi:
                self.log("info", "首稿 %d 字，超出常规区间 %d～%d；自动审查开启，本轮不做字数压缩/扩写，交审查判断节奏。"
                         % (_cur_len, _lo, _hi))
        else:
            # 字数硬约束（双向）：前两轮整章重写，之后超长压缩/过短续写，收敛到目标区间
            title, content = self._ensure_chapter_length(
                project, ch_no, target_chars, title, content,
                lambda fb: _write_once(fb),
                direction=(consolidation.get("approved_direction") or scene_focus),
                beats=beats)

        chapter = Chapter(ch_no, vol_no)
        chapter.characters = [c["id"] for c in cast] + [
            cid for cid in inferences if cid not in [c["id"] for c in cast]]
        # v1.107 落库前清洗标题（剥「第N章」前缀），见 _clean_chapter_title
        chapter.title = _clean_chapter_title(title)
        chapter.scene = scene_focus
        chapter.content = content

        # ④.3 写后校对（正文AI完稿后、主AI审查前）：只改文本（描写/用词/语句/修辞），
        # 不改剧情。规则开放给用户在设置页编辑；本环节失败不阻断生成（保留原文继续）。
        proofread_notes = self._proofread_once(
            project, chapter, target_chars,
            direction=(consolidation.get("approved_direction") or scene_focus),
            beats=beats)
        content = chapter.content

        # v1.156 开头复读上章结尾 → 只局部重写开头（不整章重写），审查前先修正
        _opening_fixed = False
        _prev_tail = self._prev_ending(ch_no)
        if _prev_tail and _opening_repeats(_prev_tail, chapter.content):
            self.log("info", "检测到本章开头复读了上章结尾，局部修正开头（不整章重写）…")
            _opening_fixed = self._fix_opening_once(project, chapter)
            content = chapter.content

        # ④.4 正文AI自评：只在人物/剧情出现核心缺口时才在本章补写；普通描写/细节/节奏建议不重写
        _wf_fb = ""
        _wf_used = False
        self.log("info", "④.4 正文AI自评人物与剧情是否立住…")
        _wf_item = self._writer_feedback_once(project, chapter, beats=beats, arc_note="")
        if _wf_item and _wf_item.get("core_gap") and not _wf_item.get("handled"):
            _req = "；".join(_wf_item.get("requests") or []) or "；".join(_wf_item.get("missing") or [])
            _wf_fb = ("正文AI自评本章人物/剧情存在核心缺口（%s）；请在本章按以下诉求补写，而不是留到下一章：%s"
                      % (_wf_item.get("event") or "未填", _req or "补足人物动机/剧情因果/关键过程"))

        # ④.5 主AI审查：不满意时自动请正文AI按意见重写（最多 MAX_AUTO_REWRITES 轮）。
        # 只有首次生成（无用户修改意见）时才自动审查；用户手动带意见重写时直接交给用户。
        review = {}
        if cfg.get("auto_rewrite", True) and not user_feedback:
            self.log("info", "④.5 主AI审查本章：核对人设OOC/主线推进/节奏/完整性…")
            for rnd in range(MAX_AUTO_REWRITES + 1):
                if ch_no <= 1:
                    target = "开篇第 1 章，立足开局推进主线"
                else:
                    target = "第 %d 章，延续第 %d 章结尾推进主线" % (ch_no, ch_no - 1)
                review = main_ai.review_chapter(
                    project, self.store, chapter, target,
                    beats=beats,
                    direction=(consolidation.get("approved_direction") or scene_focus),
                    planning_note=_pnote,
                    character_notes=consolidation.get("writer_character_notes"))
                # v1.223：统一以 must_fix 为硬闸门；approved=false 但无 must_fix 只当普通建议
                approved = _review_approved(review)
                if (approved and "must_fix" in review
                        and str(review.get("approved")).strip().lower() != "true"):
                    self.log("warn", "主AI审查未通过但无 must_fix 硬伤，普通 issues 不触发重写，按通过处理。")
                if approved and _wf_fb and not _wf_used and rnd < MAX_AUTO_REWRITES:
                    approved = False
                    feedback = _wf_fb
                    _wf_used = True
                    self.log("info", "正文AI自评本章写得不充分，先按自评诉求补写一轮，再复审…")
                elif approved or rnd >= MAX_AUTO_REWRITES:
                    break
                else:
                    feedback = _review_feedback_text(review)
                # v1.156 审查只指出开头衔接问题 → 局部修正后重新审查，不整章重写
                # v1.157 把审查给出的具体改法传给改写（改多少由正文AI判断）
                if _continuity_only(review) and not _opening_fixed:
                    if self._fix_opening_once(project, chapter, hint=feedback):
                        _opening_fixed = True
                        content = chapter.content
                        self.log("info", "审查只指出开头衔接问题，已局部修正；重新审查（不整章重写）…")
                        continue
                # v1.222：must_fix 先尝试定点编辑（最小替换），修掉局部硬伤；不合适的才回退整章重写
                # v1.223：只把 must_fix 对应意见交给定点修复，不夹带普通 issues
                _mf_now = _review_must_fix(review)
                if _mf_now:
                    self.log("info", "主AI审查指出必须修改项（%d条），先尝试定点修复（保留已成立段落）…"
                             % len(_mf_now))
                    _mf_feedback = _review_must_fix_feedback(review)
                    _patch = main_ai.repair_chapter_must_fix(
                        project, chapter, must_fix=_mf_now, feedback=_mf_feedback)
                    _mode = str(_patch.get("mode") or "").strip().lower()
                    _edits = _patch.get("edits") if isinstance(_patch.get("edits"), list) else []
                    if _mode != "rewrite" and _edits:
                        _newc, _applied, _why = _apply_patch_edits(chapter.content, _edits)
                        if _applied > 0:
                            chapter.content = _newc
                            content = _newc
                            chapter.status = CHAPTER_STATUS_DRAFT
                            self.log("info", "定点修复已应用 %d 处，其余正文保持不动；重新交主AI审查…"
                                     % _applied)
                            continue
                        self.log("warn", "定点修复未应用（%s），回退整章重写。" % (_why or "无可用编辑"))
                    elif _mode == "rewrite":
                        self.log("info", "主AI判断此问题需整章调整，转整章重写。")
                    elif not _edits:
                        self.log("info", "未返回可用的定点编辑，回退整章重写。")
                self.log("info", "主AI审查未通过（第%d轮），请正文AI按意见重写：%s"
                         % (rnd + 1, (feedback[:80] or "（无具体意见）")))
                title, content = _write_once(feedback, base_draft=chapter.content)
                # 审查打回重写：节奏/情景优先，本轮不再跑字数硬约束（避免把刚扩开的场景压回去）
                _cur_len = len((content or "").strip())
                _lo = _min_chars if _min_chars > 0 else max(300, target_chars - 500)
                _hi = _max_chars if _max_chars > 0 else target_chars + 500
                if _cur_len < _lo or _cur_len > _hi:
                    self.log("info", "审查重写稿 %d 字，超出常规区间 %d～%d，本轮按节奏优先不做压缩/扩写。"
                             % (_cur_len, _lo, _hi))
                chapter.title = _clean_chapter_title(title)   # v1.107 剥「第N章」前缀
                chapter.content = content
                chapter.status = CHAPTER_STATUS_DRAFT
                _opening_fixed = False    # 新正文允许再做一次开头局部修正
                # 重写后的文本未经写后校对，补一次（只改文本不改剧情，失败不阻断）
                proofread_notes += self._proofread_once(
                    project, chapter, target_chars,
                    direction=(consolidation.get("approved_direction") or scene_focus),
                    beats=beats)
                content = chapter.content
            if _review_approved(review):
                if (str(review.get("approved")).strip().lower() != "true"
                        and "must_fix" in review):
                    self.log("info", "主AI审查无 must_fix 硬伤，按通过处理（普通 issues 仅记录）。")
                else:
                    self.log("info", "主AI审查通过。")
                # v1.225：审查给出的一句话可修局部轻微问题，逐条定点替换（不重写全章）
                # v1.229：逐条应用并做“是否引入新重复句”校验；同时同步 issues 处理状态
                _issues_now = _review_items(review.get("issues")) if isinstance(review, dict) else []
                _actions_raw = review.get("issue_actions") if isinstance(review, dict) else None
                _statuses = []
                for _i in range(len(_issues_now)):
                    _a = str(_actions_raw[_i] if isinstance(_actions_raw, list)
                             and _i < len(_actions_raw) else "").strip().lower()
                    if _a in ("note", "提示", "仅提示"):
                        _statuses.append("note")
                    elif _a in ("accepted", "accept", "接受", "可接受"):
                        _statuses.append("accepted")
                    else:
                        _statuses.append("open")
                _qf_raw = review.get("quick_fixes") if isinstance(review, dict) else None
                _qapplied = 0
                _qskipped = 0
                if isinstance(_qf_raw, list) and _qf_raw:
                    _dup_before = _dup_sentences(chapter.content)
                    for _it in _qf_raw[:5]:
                        if not (isinstance(_it, dict) and str(_it.get("old") or "").strip()):
                            continue
                        _oldq = str(_it.get("old") or "")
                        _newq = str(_it.get("new") or "")
                        if _oldq == _newq:
                            _qskipped += 1
                            continue
                        try:
                            _ino = int(_it.get("issue_no") or 0)
                        except (TypeError, ValueError):
                            _ino = 0
                        _cand, _qn, _qwhy = _apply_patch_edits(
                            chapter.content, [{"old": _oldq, "new": _newq}], max_ratio=0.3)
                        if _qn <= 0:
                            self.log("warn", "审查局部微调未应用：%s（已保留原正文）。"
                                     % (_qwhy or "无法唯一定位"))
                            _qskipped += 1
                            continue
                        _new_dups = _dup_sentences(_cand) - _dup_before
                        if _new_dups:
                            _dup_sample = next(iter(_new_dups))
                            self.log("warn", "局部微调会引入新的重复句，已拒绝并保留原文：%s"
                                     % _dup_sample[:40])
                            _qskipped += 1
                            continue
                        chapter.content = _cand
                        content = _cand
                        _dup_before = _dup_sentences(_cand)
                        _qapplied += 1
                        if _ino and 1 <= _ino <= len(_statuses):
                            _statuses[_ino - 1] = "fixed"
                    self.log("info", "按审查局部微调应用 %d 处、拒绝/跳过 %d 处（不重写全章）。"
                             % (_qapplied, _qskipped))
                if _statuses:
                    review["issue_status"] = _statuses
                    _cnt = {"fixed": 0, "note": 0, "accepted": 0, "open": 0}
                    for _s in _statuses:
                        _cnt[_s if _s in _cnt else "open"] += 1
                    self.log("info", "本章 issues 处理：已修 %d / 仅提示 %d / 可接受 %d / 待处理 %d。"
                             % (_cnt["fixed"], _cnt["note"], _cnt["accepted"], _cnt["open"]))
                # v1.226：标题与正文事实不符时，应用审查给出的更准确标题
                _tfix = (str(review.get("title_fix") or "").strip()
                         if isinstance(review, dict) else "")
                if _tfix:
                    _tfix = _clean_chapter_title(_tfix)
                    if _tfix and _tfix != chapter.title:
                        self.log("info", "审查指出标题与正文不符，改为：《%s》。" % _tfix)
                        chapter.title = _tfix
                        title = _tfix
            else:
                _blk = _review_blockers(review)
                self.log("info", "主AI审查未通过：%s"
                         % ("；".join(_blk)[:120] or "详见弹窗"))
        else:
            self.log("info", "（用户手动重写模式，跳过自动审查，交用户把关）" if user_feedback else
                     "（自动审查已关闭，直接交用户把关）")

        # 自评核心缺口已在当前章触发补写：先只改内存条目，finalize 通过后再随项目落库
        if _wf_item and _wf_used:
            _wf_item["handled"] = 1
            _wf_item["reply"] = "已在当前章按核心缺口补写"

        # v1.155 章节标题查重：不和已有章节重名（重名时让 AI 按本章内容重起）
        chapter.title = self._dedup_title(project, ch_no, chapter.title, chapter.content)

        # v2.57：保留 ④.3 校对阶段写入的 AI八股报告（reasoning 整体重建时不丢）
        _deai = dict(chapter.reasoning["deai_report"]) if \
            isinstance(chapter.reasoning, dict) and chapter.reasoning.get("deai_report") else None
        chapter.reasoning = {
            "decide": decide,
            "inferences": {k: {kk: vv for kk, vv in v.items() if not kk.startswith("_")}
                           for k, v in inferences.items()},
            "consolidation": {k: v for k, v in consolidation.items()},
        }
        if _wf_item:
            chapter.reasoning["writer_feedback_item"] = dict(_wf_item)
        if _deai:
            chapter.reasoning["deai_report"] = _deai
        if beats:
            chapter.reasoning["beats"] = beats
        if review and review.get("scores"):
            _sc = review["scores"]
            self.log("info", "本章评分：沉浸%s / 节奏%s / 爽点%s / 人设%s / 自然%s"
                     % (_sc.get("immersion", "—"), _sc.get("rhythm", "—"),
                        _sc.get("payout", "—"), _sc.get("character", "—"),
                        _sc.get("natural", "—")))
        if review:
            chapter.reasoning["review"] = {k: v for k, v in review.items()}
        if proofread_notes:
            chapter.reasoning["proofread"] = {"notes": list(proofread_notes)}
        # v1.132 记录本章实际注入的范例，便于回看「这章参考了什么」
        # v1.139 补标题/摘要/正文开头：阅读章节元信息时能看到套用了哪条范例库
        if _ref_picked:
            chapter.reasoning["ref_samples"] = [
                {"event": str(p.get("event") or ""),
                 "title": str(p.get("title") or ""),
                 "note": str(p.get("note") or ""),
                 "scope": str(p.get("scope") or ""),
                 "raw": bool(p.get("raw")),
                 "chars": len(str(p.get("text") or "")),
                 "excerpt": str(p.get("text") or "")[:200]}
                for p in _ref_picked]
        if user_feedback:
            chapter.reasoning["user_feedback"] = user_feedback
        chapter.foreshadows = list(consolidation.get("foreshadows", []) or [])
        self.store.save_chapter(chapter)
        self.log("info", "第 %d 章草稿完成：《%s》（%d 字）" % (ch_no, title, len(content)))
        # 正文AI写作反馈已在审查前调用（④.4），写不充分时会先在本章补写一轮，此处不再重复调用。
        # v1.136 取用范例后若库杂乱，顺手按图书分类规则整理一批（每 ≥8 章最多一次，失败不打断）
        self._maybe_tidy_refs(project, ch_no)
        return chapter

    # ---------- 战后更新与完成 ----------
    def finalize_chapter(self, project, chapter, review_data=None):
        """战后更新：信息库/角色卡/状态/伏笔，推进进度（逐章审查模式在用户通过后调用）。"""
        ch_no = chapter.index
        # 生成阶段（generate_draft ④.5）若已做过主AI审查，自动取用其结果（含 brief/存档建议）
        if review_data is None:
            review_data = chapter.reasoning.get("review") or None
        self.log("info", "⑤ 战后更新：更新角色信息库与角色卡…")
        world = {}
        try:
            world = main_ai.update_world(project, self.store, chapter)
        except llm.StopRequested:
            raise   # 用户停止：本章不归档，立即终止
        except llm.LLMError as e:
            self.log("warn", "战后更新调用失败：%s（本章仍将归档，角色卡暂不更新）" % e)

        self._apply_world_updates(project, chapter, world)

        # v1.223：计划状态（线程账本/知识库/反馈处理/自评条目）只在章节通过审查并归档时落库
        _cons = {}
        if isinstance(getattr(chapter, "reasoning", None), dict):
            _cons = chapter.reasoning.get("consolidation") or {}
        if isinstance(_cons, dict) and _cons:
            self._apply_writer_feedback_replies(project, _cons)
            self._apply_thread_updates(project, _cons, ch_no)
        _wf_item = ((chapter.reasoning or {}).get("writer_feedback_item")
                    if isinstance(getattr(chapter, "reasoning", None), dict) else None)
        if isinstance(_wf_item, dict):
            _fb = [dict(f) for f in (getattr(project, "writer_feedback", None) or [])
                   if isinstance(f, dict)]
            if not any(str(f.get("id") or "") == str(_wf_item.get("id") or "")
                       for f in _fb):
                _fb.append(dict(_wf_item))
            project.writer_feedback = _fb[-60:]
        _kb_items = [str(x).strip() for x in (_cons.get("kb_update") or [])
                     if str(x).strip()] if isinstance(_cons, dict) else []
        if _kb_items:
            project.story_knowledge, _added, _trimmed = merge_knowledge(
                project.story_knowledge, _kb_items)
            if _added:
                self.log("info", "主AI知识库新增 %d 条（去重后；仅主AI读）。" % len(_added))
            if _trimmed:
                self.log("warn", "知识库超过长度上限，已裁掉最早的 %d 条；"
                                  "建议到「故事档案·主AI知识库」点「AI 整理」重写压缩。" % _trimmed)

        # v1.224：kb_update / writer_feedback_item 等延后状态可能没有触发上面的保存，
        # 这里统一写盘一次，避免只有知识库或自评变化时丢状态。
        self.store.save_project(project)

        if review_data:
            chapter.reasoning["review"] = {k: v for k, v in review_data.items()}

        # 章节摘要：优先用主AI审查时的 brief，否则取正文首段
        brief = ""
        if review_data and review_data.get("brief"):
            brief = str(review_data["brief"]).strip()
        if not brief:
            first_para = next((p.strip() for p in (chapter.content or "").split("\n")
                               if p.strip()), "")
            brief = first_para[:120]
        chapter.brief = brief
        # v1.100 传入战后更新结果：正文实际已回收的伏笔（foreshadow_resolved）一并落账
        self._apply_foreshadows(project, chapter, world)

        chapter.status = CHAPTER_STATUS_APPROVED
        self.store.save_chapter(chapter)

        state = project.state
        state["next_chapter"] = ch_no + 1

        # 写作计划自动清理：区间写完（next_chapter 越过 end）自动移除，避免旧计划残留
        next_no = int(state.get("next_chapter", 1))
        expired = [p for p in (project.chapter_plans or [])
                   if isinstance(p, dict)
                   and int(p.get("end", 0) or 0) < next_no]
        if expired:
            project.chapter_plans = [p for p in (project.chapter_plans or [])
                                     if p not in expired]
            self.store.save_project(project)
            for p in expired:
                self.log("info", "写作计划已写完（第 %d~%d 章），自动移除：%s"
                         % (int(p.get("start", 0) or 0), int(p.get("end", 0) or 0),
                            str(p.get("note") or "")[:40]))

        # 卷信息压缩：每 N 章（设置页可配，默认 5）或卷末，主AI压缩管理笔记 + 评估角色池 + 知识库维护
        cfg = config.load_config()
        compress_n = max(1, int(cfg.get("compress_interval", 5) or 5))
        if ch_no % compress_n == 0 or project.volume_done():
            self.log("info", "⑥ 主AI压缩卷信息（每 %d 章；管理笔记更新 + 角色池整理 + 知识库维护）…" % compress_n)
            try:
                summary_data = main_ai.compress_summary(project, self.store)
                note = str(summary_data.get("note") or "").strip()
                if note:
                    project.story_summary = note
                # 主AI笔记·重要角色档案与后续剧情灵感（结构化保存，供 story_context / 决断候选池使用）
                kcs = summary_data.get("key_characters") or []
                if isinstance(kcs, list):
                    cleaned = []
                    for x in kcs:
                        if not isinstance(x, dict):
                            continue
                        nm = str(x.get("name", "") or "").strip()
                        if not nm:
                            continue
                        cleaned.append({"name": nm,
                                        "info": str(x.get("info", "") or "").strip()})
                    project.story_characters = cleaned
                    # v1.100 人物剧情线 arc → 回写角色卡 plot_arc（人物伏笔详录在角色卡）
                    arc_written = self._apply_key_characters_arc(project, kcs, ch_no)
                    if arc_written:
                        self.log("info", "角色档案 arc 回写 %d 张角色卡。" % arc_written)
                ideas = summary_data.get("ideas") or []
                if isinstance(ideas, list):
                    project.story_ideas = [str(x).strip() for x in ideas if str(x).strip()]
                # v1.136 主AI笔记库索引（整份重写；已完结/过时的会被删掉）
                _ni = summary_data.get("note_index")
                if isinstance(_ni, list) and _ni:
                    from models import normalize_note_index
                    _old_n = len([e for e in (getattr(project, "story_note_index", None) or [])
                                  if isinstance(e, dict)])
                    project.story_note_index = normalize_note_index(_ni)
                    self.log("info", "主AI笔记库索引已整理：%d 条 → %d 条（删掉已完结/过时条目）。"
                             % (_old_n, len(project.story_note_index)))
                knowledge = str(summary_data.get("knowledge") or "").strip()
                if knowledge:
                    # v1.133 压缩环节返回的是「整理后的整份知识库」，整体替换而不是再追加
                    old_len = len((project.story_knowledge or "").strip())
                    project.story_knowledge = knowledge
                    self.log("info", "主AI知识库已整理：%d 字 → %d 字（去重合并，只留长期设定/伏笔锚点）。"
                             % (old_len, len(knowledge)))
                self._apply_archive_suggestions(summary_data.get("archive") or [])
                self.log("info", "主AI管理笔记已更新（含 %d 个重要角色档案、%d 条后续灵感）。"
                         % (len(project.story_characters), len(project.story_ideas)))
            except llm.StopRequested:
                raise
            except llm.LLMError as e:
                self.log("warn", "卷信息压缩失败：%s（沿用旧笔记）" % e)

        # 卷末处理
        if project.volume_done():
            vol = project.current_volume()
            target = project.chapter_target()
            self.log("info", "★ 本卷目标（%d 章）达成！生成卷末衔接…" % target)
            try:
                closing = main_ai.volume_closing(project, self.store, vol)
                if isinstance(closing, dict):
                    # v1.96 卷末衔接规范化：{"summary","next"}，兼容旧版文本（dict 外原样记录）
                    closing = "卷末总结：%s\n承接下一卷：%s" % (
                        closing.get("summary", ""), closing.get("next", ""))
                self.store.append_log("【本卷卷末】\n%s" % closing)
            except llm.StopRequested:
                raise
            except llm.LLMError as e:
                self.log("warn", "卷末总结失败：%s" % e)
            if len(project.volumes) > int(state.get("volume", 1)):
                state["volume"] = int(state.get("volume", 1)) + 1
                self.log("info", "已进入第 %d 卷（沿用旧版结构化规划）。" % state["volume"])
            elif int(project.volume_target or 0) > 0:
                # v1.80 全自动连写按「你设置的章节数」自动停：目标达成即全书完成、直接停下，
                # 不再清空目标继续「主AI自由续写」（那是当初设计，用户明确不要）。
                # 想继续写：项目页把目标改大保存，或一键成书点「继续写」，都会自动解除完结。
                state["story_complete"] = True
                self.store.append_log("【全书完】已按你设置的全书目标（%d 章）自动停止。如需继续写："
                                      "在「项目」页把目标章数改大后保存即可重新开放。"
                                      % int(project.volume_target or 0))
                self.log("info", "★ 全书完成（达到你设置的 %d 章目标）！自动停止连写。"
                         % int(project.volume_target or 0))
            else:
                state["story_complete"] = True
                self.store.append_log("【全书完】%s 已全部完成。" % project.title)
                self.log("info", "★ 全书完成！")

        self.store.save_project(project)
        self.store.append_log("第%d章《%s》完成并归档。" % (ch_no, chapter.title))
        # 存档世界状态快照（供日后章节重写时回滚角色卡/信息库/伏笔/管理笔记）
        self.store.save_world_snapshot(ch_no)
        git_tool.commit(_ROOT, "第%d章《%s》完成" % (ch_no, chapter.title), self.log)
        return chapter

    # ---------- 章节重写（世界状态回滚） ----------
    def _rollback_world_to(self, chapter_no):
        """世界状态回滚到第 chapter_no 章开始前：删该章及之后章节/旧快照、回退进度。

        返回是否成功。供「重写此章」与「删除本章及之后」共用。
        """
        ch_no = int(chapter_no)
        snap = self.store.load_world_snapshot(ch_no - 1)
        if snap is None:
            # v0.54 小说导入成项目：导入的项目没有逐章世界快照——
            # 改按「角色分章状态轨迹」回退角色卡/信息库/伏笔（每章完成后才留快照的老项目同样兜底）
            self.log("info", "第 %d 章之前无逐章世界快照，按角色分章状态轨迹回退…" % ch_no)
            self.store.rebuild_world_after_delete(ch_no - 1)
            self.store.delete_chapters_from(ch_no)
            for n in self.store.list_snapshot_indices():
                if n >= ch_no:
                    path = self.store.snapshot_path(n)
                    if os.path.exists(path):
                        try:
                            os.remove(path)
                        except OSError:
                            pass
            project = self.store.load_project()
            if project is None:
                return False
            state = project.state
            state["next_chapter"] = ch_no
            state["story_complete"] = False
            self.store.save_project(project)
            return True
        self.store.rollback_world(snap)
        self.store.delete_chapters_from(ch_no)
        # 清理该章及之后的旧快照（重新生成后会覆盖）
        for n in self.store.list_snapshot_indices():
            if n >= ch_no:
                path = self.store.snapshot_path(n)
                if os.path.exists(path):
                    try:
                        os.remove(path)
                    except OSError:
                        pass
        # 重新载入项目（rollback 已把回滚后的 story_summary 落盘），再回退进度
        project = self.store.load_project()
        state = project.state
        state["next_chapter"] = ch_no
        state["story_complete"] = False
        self.store.save_project(project)
        return True

    def _backup_chapters_from(self, ch_no, tag):
        """重写/删除前把第 ch_no 章及之后的章节备份进草稿箱，防止内容丢失。"""
        for i in self.store.list_chapter_indices():
            if i >= int(ch_no):
                ch = self.store.load_chapter(i)
                if ch:
                    self.store.backup_chapter_draft(ch, tag)

    def rewrite_from(self, project, chapter_no):
        """从第 chapter_no 章开始重写。

        将世界状态（角色卡/信息库/伏笔/管理笔记）回滚到该章开始前，
        删除该章及之后全部章节，进度回退到该章。返回是否成功。
        """
        ch_no = int(chapter_no)
        self._backup_chapters_from(ch_no, "rewrite")   # 先留旧版草稿，改崩可找回
        if not self._rollback_world_to(ch_no):
            return False
        self.store.append_log("【重写】从第 %d 章起重写：世界状态已回滚到该章之前，其后章节已删除。"
                              % ch_no)
        git_tool.commit(_ROOT, "重写：从第%d章重新开始" % ch_no, self.log)
        self.log("info", "已回滚世界状态并删除第 %d 章及之后章节，可从第 %d 章重新生成。"
                 % (ch_no, ch_no))
        return True

    def rollback_delete_from(self, project, chapter_no):
        """删除第 chapter_no 章及之后所有章节（世界状态回滚到该章开始前），不重新生成。

        返回是否成功；成功后进度回退到该章，可直接继续生成补写。
        """
        ch_no = int(chapter_no)
        self._backup_chapters_from(ch_no, "delete")    # 先留旧版草稿
        if not self._rollback_world_to(ch_no):
            return False
        self.store.append_log("【删除】已删除第 %d 章及之后章节，世界状态回滚到第 %d 章开始前。"
                              % (ch_no, ch_no))
        git_tool.commit(_ROOT, "删除章节：从第%d章起" % ch_no, self.log)
        self.log("info", "已删除第 %d 章及之后章节（世界状态已回滚），可从第 %d 章继续生成。"
                 % (ch_no, ch_no))
        return True

    def delete_chapter_only(self, project, chapter_no):
        """仅删除单个章节：保留其后章节，角色卡按剩余最后章节回退（v0.54）。

        删除的是最后一章时进度回退到该章（可直接重新生成补写）；
        删除中间章节时进度不变，后续章节编号保持不变。
        """
        ch_no = int(chapter_no)
        indices = self.store.list_chapter_indices()
        max_idx = max(indices) if indices else 0
        ch = self.store.load_chapter(ch_no)
        if ch:
            self.store.backup_chapter_draft(ch, "delete")   # 先留旧版草稿
        self.store.delete_chapter(ch_no)
        snap = self.store.snapshot_path(ch_no)
        if os.path.exists(snap):
            try:
                os.remove(snap)
            except OSError:
                pass
        if ch_no >= max_idx:
            state = project.state
            state["next_chapter"] = ch_no
            state["story_complete"] = False
            self.store.save_project(project)
        # v0.54 删除后重建角色卡：按分章状态轨迹回退到剩余最后章节
        remain = self.store.list_chapter_indices()
        self.store.rebuild_world_after_delete(max(remain) if remain else 0)
        self.store.append_log("【删除】已删除第 %d 章及其世界快照，角色卡已回退到剩余最后章节；%s"
                              % (ch_no, "进度回退，可继续生成补写。" if ch_no >= max_idx
                                 else "其后章节保留，编号不变。"))
        git_tool.commit(_ROOT, "删除第%d章" % ch_no, self.log)
        self.log("info", "已删除第 %d 章。%s" % (ch_no, "进度已回退到该章。" if ch_no >= max_idx
                                              else "其后章节保留。"))
        return True

    def edit_chapter(self, chapter):
        """就地编辑已归档章节（标题/正文），编辑前自动备份磁盘上的旧版到草稿箱，并 git 存档。"""
        old = self.store.load_chapter(chapter.index)
        if old:
            self.store.backup_chapter_draft(old, "edit")
        self.store.save_chapter(chapter)
        self.store.append_log("编辑第%d章《%s》。" % (chapter.index, chapter.title))
        git_tool.commit(_ROOT, "第%d章《%s》编辑修改" % (chapter.index, chapter.title), self.log)

    def swap_chapters(self, a, b):
        """交换两章叙事内容（排序），旧版自动备份草稿箱，并 git 存档。返回是否成功。"""
        if not self.store.swap_chapters(a, b):
            return False
        self.store.append_log("【交换】第 %d 章与第 %d 章内容互换（旧版已备份草稿箱）。" % (a, b))
        git_tool.commit(_ROOT, "章节交换：第%d章<->第%d章" % (a, b), self.log)
        return True

    def _match_chapter_plan(self, project, ch_no):
        """返回覆盖第 ch_no 章的写作计划内容；多条重叠时取 start 最大者；无则空串。"""
        plans = [p for p in (project.chapter_plans or [])
                 if isinstance(p, dict)
                 and int(p.get("start", 0) or 0) <= int(ch_no)
                 <= int(p.get("end", 0) or 0)]
        if not plans:
            return ""
        best = max(plans, key=lambda p: int(p.get("start", 0) or 0))
        return str(best.get("note") or "").strip()

    def _apply_writer_feedback_replies(self, project, consolidation):
        """v1.130 应用主AI对正文AI写作反馈的回应（标已处理 + 记后续安排）。返回处理条数。"""
        replies = [r for r in (consolidation.get("feedback_reply") or [])
                   if isinstance(r, dict) and str(r.get("id") or "").strip()]
        if not replies:
            return 0
        fb = [dict(f) for f in (getattr(project, "writer_feedback", None) or [])
              if isinstance(f, dict)]
        by_id = {str(f.get("id") or ""): f for f in fb}
        _act_cn = {"adopt": "采纳", "partial": "部分采纳", "decline": "不采纳"}
        n = 0
        for r in replies:
            f = by_id.get(str(r.get("id") or "").strip())
            if not f:
                continue
            act = str(r.get("action") or "").strip().lower()
            act_cn = _act_cn.get(act, act or "已回应")
            how = str(r.get("how") or "").strip()
            f["handled"] = 1
            new_reply = act_cn + (("：" + how) if how else "")
            if str(f.get("reply") or "") != new_reply:
                f["reply"] = new_reply
            n += 1
            self.log("info", "正文AI反馈（第%s章·%s）→ 主AI%s%s"
                     % (f.get("chapter"), f.get("event") or "—", act_cn,
                        ("：" + how) if how else ""))
        if n:
            project.writer_feedback = fb
            try:
                self.store.save_project(project)
            except Exception:
                pass
        return n

    def _apply_thread_updates(self, project, consolidation, ch_no):
        """v1.221 活跃线程账本：把主AI本章新增/推进/关闭的主线/支线/未解问题写入笔记库索引。"""
        raw = consolidation.get("thread_updates") or []
        if isinstance(raw, dict):
            raw = [raw]
        if not isinstance(raw, list):
            return 0
        idx = [dict(e) for e in (getattr(project, "story_note_index", None) or [])
               if isinstance(e, dict)]

        def _find_by_norm(title, cat=""):
            """按归一标题找现有线程：优先同分类，其次忽略分类；避免标题差一个『的』就另起一条。"""
            nt = _norm_thread_title(title)
            if not nt:
                return None
            for e in idx:
                if _norm_thread_title(e.get("title")) == nt \
                        and str(e.get("cat") or "其他") == cat:
                    return e
            for e in idx:
                if _norm_thread_title(e.get("title")) == nt:
                    return e
            return None

        import time as _time
        import uuid as _uuid
        n = 0
        valid_cats = ("主线", "支线", "未解问题", "其他")
        for u in raw:
            if not isinstance(u, dict):
                continue
            title = str(u.get("title") or "").strip()[:24]
            if not title:
                continue
            cat = str(u.get("cat") or "其他").strip()
            if cat not in valid_cats:
                cat = "其他"
            summary = str(u.get("summary") or "").strip()[:180]
            status_raw = str(u.get("status") or "open").strip().lower()
            status = "done" if status_raw in ("done", "closed", "resolved", "已结", "完成", "关闭") else "open"
            e = _find_by_norm(title, cat)
            if not e:
                e = {"id": _uuid.uuid4().hex[:8], "cat": cat, "title": title,
                     "summary": "", "detail": "", "chapters": [], "status": status,
                     "pinned": 0, "updated": ""}
                idx.append(e)
            elif cat and not e.get("cat"):
                e["cat"] = cat
            if summary:
                e["summary"] = summary
            e["status"] = status
            chs = [int(c) for c in (e.get("chapters") or [])
                   if str(c).lstrip("-").isdigit()]
            if int(ch_no) not in chs:
                chs.append(int(ch_no))
            e["chapters"] = chs[-12:]
            e["updated"] = _time.strftime("%Y-%m-%d %H:%M")
            n += 1
        if n:
            # 顺手合并历史遗留的同名线程（同归一标题只保留最新状态那条）
            merged, seen = [], {}
            for e in idx:
                key = _norm_thread_title(e.get("title")) or ("__id__" + str(e.get("id")))
                old = seen.get(key)
                if old is None:
                    seen[key] = e
                    merged.append(e)
                    continue
                # 同一线程：章节并集；摘要/状态取章节更新更晚（或 updated 更晚）的那条，
                # 这样旧 done 不会压住后来重新打开的 open 线程。
                chs_old = {int(x) for x in (old.get("chapters") or [])
                           if str(x).lstrip("-").isdigit()}
                chs_e = {int(x) for x in (e.get("chapters") or [])
                         if str(x).lstrip("-").isdigit()}
                old_last = max(chs_old) if chs_old else 0
                e_last = max(chs_e) if chs_e else 0
                _e_newer = (e_last > old_last) or (
                    e_last == old_last
                    and str(e.get("updated") or "") >= str(old.get("updated") or ""))
                old["chapters"] = sorted(chs_old | chs_e)[-12:]
                if _e_newer:
                    if e.get("summary"):
                        old["summary"] = e.get("summary")
                    if e.get("cat"):
                        old["cat"] = e.get("cat")
                    if e.get("title"):
                        old["title"] = e.get("title")
                    if e.get("status"):
                        old["status"] = e.get("status")
                    old["updated"] = e.get("updated") or old.get("updated")
            idx = merged
            project.story_note_index = idx[-500:]
            try:
                self.store.save_project(project)
            except Exception:
                pass
            self.log("info", "活跃线程账本更新 %d 条（新增/推进/关闭主线·支线·未解问题）。" % n)
        return n

    def _writer_feedback_once(self, project, chapter, beats=None, arc_note=""):
        """v1.130 正文AI写完后自评：本章事件是否写充分、后续要补什么（失败不阻断）。"""
        try:
            data = main_ai.writer_feedback(project, self.store, chapter,
                                           beats=beats, arc_note=arc_note)
        except llm.StopRequested:
            raise   # 用户停止信号不能被吞
        except llm.LLMError as e:
            self.log("warn", "正文AI写作反馈生成失败（不影响本章）：%s" % e)
            return None
        except Exception as e:
            self.log("warn", "正文AI写作反馈生成失败（不影响本章）：%s" % e)
            return None
        if not data:
            return None
        sufficiency = str(data.get("sufficiency") or "").strip() or "未评"
        _cg = data.get("core_gap")
        if isinstance(_cg, str):
            core_gap = _cg.strip().lower() in ("true", "1", "yes", "是", "有")
        else:
            core_gap = bool(_cg)
        event = str(data.get("event") or "").strip()
        missing = [str(x).strip() for x in (data.get("missing") or []) if str(x).strip()][:3]
        requests = [str(x).strip() for x in (data.get("requests") or []) if str(x).strip()][:3]
        note = str(data.get("note") or "").strip()
        if not (event or missing or requests or note):
            return None
        import uuid as _uuid
        item = {"id": _uuid.uuid4().hex[:8], "chapter": int(chapter.index),
                "event": event, "sufficiency": sufficiency, "core_gap": core_gap,
                "missing": missing, "requests": requests, "note": note,
                "reply": "", "handled": 0 if core_gap else 1}
        # v1.223：自评条目先挂在章节 reasoning 上，finalize 通过后再写入 project.writer_feedback；
        # 失败草稿的反馈不应污染下一章。
        if item["handled"]:
            self.log("info", "正文AI写作反馈：本章事件（%s）判定「%s」，无人物/剧情核心缺口，"
                              "普通建议不进入主AI规划。"
                     % (event or "未填", sufficiency))
        else:
            self.log("info", "正文AI写作反馈：本章事件（%s）判定「%s」——诉求：%s"
                     % (event or "未填", sufficiency,
                        "；".join(requests) or "；".join(missing) or "（无具体条目）"))
        return item

    def _pick_ref_samples(self, project, scene_focus="", direction="", extra="", limit=4,
                          target_chars=3000):
        """从「全局范例库 + 本项目范例库」按本章事件匹配 1~2 段（替代情景卡）。

        v1.130 语义：匹配的是**同类事件**（兵刃对决/突破渡劫/谈判对峙/追逐…），
        注入正文AI的是「这个事件怎么写具体」的内容填充范例（不是文风）。
        v1.139：全局库（data/ref_library.json）跨项目共享——一键成书/新项目不用先导入；
        本项目库仍独立，两者一起参与匹配。
        打分 = 事件类型命中（标签整串命中 +12，标签字命中 ×3）+ 实词单字命中
        + 二字词命中×2（滤掉高频虚字，避免"的/了"误命中）；分数>0 即按分数+used 排序取前 N。
        """
        import ref_store
        proj_samples = [s for s in (getattr(project, "story_ref_samples", None) or [])
                        if isinstance(s, dict) and str(s.get("text") or "").strip()]
        try:
            glob_samples = [s for s in (ref_store.load().get("samples") or [])
                            if isinstance(s, dict) and str(s.get("text") or "").strip()]
        except Exception:
            glob_samples = []
        proj_ids = {id(s) for s in proj_samples}
        scope_of = {id(s): "project" for s in proj_samples}
        scope_of.update({id(s): "global" for s in glob_samples})
        samples = proj_samples + glob_samples
        _had_samples = bool(samples)
        # v1.134 优先完整事件：有完整条目时不注入被标记为碎片的条目
        _full = [s for s in samples if s.get("flag") != "fragment"]
        if _full:
            samples = _full
        query = ((scene_focus or "") + " " + (direction or "") + " "
                 + (extra or "")).strip()
        if not query:
            return []
        _stop = set("的了在有他我你她它们这那就不是和与也都还又很把被让给向从对为以于及而并且但"
                    "着过地说要到写里上下中一个些也没都会可能将要过于其之此者所有如果因然后"
                    "章节本书主角内容要求此段该条进行发生表现")
        words = {c for c in query if c not in _stop and "\u4e00" <= c <= "\u9fff"}
        grams = {query[i:i + 2] for i in range(max(1, len(query) - 1))
                 if query[i:i + 2].strip()}

        def _keys(s):
            _code = str(s.get("code") or "").strip() or ref_taxonomy.code_for_event(
                s.get("event"))
            _l1, _l2, _leaf = ref_taxonomy.path_for_code(_code)
            return _code, _l1, _l2, _leaf

        def score(s):
            """v1.142 修「老拿同一条」：不再用 used 加权、不再拿全文当关键词。

            只用 事件名/二级类/一级类 + 简介/标题 打分；正文只在没有简介时兜底。
            这样 3000 条里不会因为某条正文碰巧含几个常用字就一直被选中。
            """
            code, l1, l2, leaf = _keys(s)
            ev = str(s.get("event") or "").strip()
            q = query
            sc = 0
            if ev and ev in q:
                sc += 60
            elif ev and len(ev) >= 2 and ev[:2] in q:
                # 主AI常写简称（「表白」对「表白定情」），按前缀给分，避免漏配
                sc += 34 if len(ev) <= 4 else 24
            elif l2 and l2 in q:
                sc += 28
            elif l1 and l1 in q:
                sc += 10
            head = "%s %s" % (s.get("summary") or "", s.get("title") or "")
            hl = head.lower()
            hg = {hl[i:i + 2] for i in range(max(1, len(hl) - 1)) if hl[i:i + 2].strip()}
            sc += min(len(grams & hg), 10) * 4
            sc += min(len(words & set(hl)), 10)
            ev_chars = {c for c in leaf if c not in _stop and "\u4e00" <= c <= "\u9fff"}
            if len(ev_chars & set(q)) >= 2:
                sc += 8
            if not head.strip():
                tl = str(s.get("text") or "").lower()
                tg = {tl[i:i + 2] for i in range(max(1, len(tl) - 1)) if tl[i:i + 2].strip()}
                sc += min(len(grams & tg), 6)
            if code:
                sc += 1          # 有分类号略优先于未分类
            if code in ("H9z", "H9", "E9"):
                sc -= 8          # “其他事件”降权：别让不贴切的兜底条目抢走参考位
            return sc

        _score = {id(s): score(s) for s in samples}
        # 同分时：本项目 +4，用的次数少的优先；绝不让 used 越高越容易被选。
        ranked = sorted(
            samples,
            key=lambda s: (_score.get(id(s), 0) + (4 if id(s) in proj_ids else 0),
                           -int(s.get("used", 0) or 0)),
            reverse=True)
        # v1.141 按章节实际需要组合多条：短章 2 条 / 中章 3 条 / 长章 4 条；
        # 同一叶子事件先各取一条（一个章节有多个事件段时分别看对应范例），
        # 再按分数补同类型；总字数设预算，避免把正文AI的上下文塞爆。
        try:
            _tc = int(target_chars or 3000)
        except (TypeError, ValueError):
            _tc = 3000
        if _tc <= 1800:
            limit, budget = min(limit, 2), 3000
        elif _tc <= 3500:
            limit, budget = min(limit, 3), 4800
        else:
            limit, budget = min(limit, 4), 6500
        picked, used_ids, used_codes, used_chars = [], set(), set(), 0

        def _try_add(s):
            nonlocal used_chars
            if id(s) in used_ids:
                return False
            _code, _l1, _l2, _leaf = _keys(s)
            # v1.155 没有事件类型命中的条目必须靠简介/标题拿到更高的分。
            # v1.223：『其他XX』兜底分类必须实际命中事件名/二级类才注入，避免安静场景被
            # 『其他情感爆发』之类泛分类范例带偏。
            _ev_name = str(s.get("event") or "").strip()
            _ev_hit = ((_ev_name and (_ev_name in query or (
                len(_ev_name) >= 2 and _ev_name[:2] in query)))
                or (_l2 and _l2 in query))
            if _leaf.startswith("其他") and not _ev_hit:
                return False
            _min = 6 if (_ev_hit or (_l1 and _l1 in query)) else 12
            if _score.get(id(s), 0) < _min:
                return False
            _n = len(str(s.get("text") or ""))
            if picked and used_chars + _n > budget:
                return False
            picked.append(s)
            used_ids.add(id(s))
            used_codes.add(_code)
            used_chars += _n
            return True

        for s in ranked:          # 第一轮：每个叶子事件取一条
            _code = _keys(s)[0]
            if _code in used_codes:
                continue
            if _try_add(s) and len(picked) >= limit:
                break
        if len(picked) < limit:   # 第二轮：同类型再补，示例同一事件的不同讲法
            for s in ranked:
                if _try_add(s) and len(picked) >= limit:
                    break
        for s in picked:
            s["used"] = int(s.get("used", 0) or 0) + 1
        if picked:
            try:
                project.story_ref_samples = [s for s in proj_samples if id(s) in proj_ids]
                self.store.save_project(project)
            except Exception:
                pass
            if any(id(s) not in proj_ids for s in picked):
                try:
                    ref_store.save(samples=glob_samples)
                except Exception:
                    pass
        if not picked:
            raws = list(getattr(project, "story_ref_raw", None) or [])
            try:
                raws += list(ref_store.load().get("raw") or [])
            except Exception:
                pass
            picked = self._pick_raw_material(project, query, limit=1, raws=raws)
            if picked:
                self.log("info", "已整理案例没有匹配，改从『整本素材（未整理）』取相关段落参考"
                                  "（可能不完整，仅借动作/细节）。")
        if not picked and not _had_samples:
            # v1.137 案例库为空且素材也没有可用段落 → 管理AI主动联网检索
            picked = self._web_case(project, samples, query)

        def _scope(s):
            if s.get("raw"):
                return "联网" if str(s.get("event") or "") == "联网检索" else "素材"
            return scope_of.get(id(s), "")

        return [{"text": str(s.get("text") or ""), "note": str(s.get("note") or ""),
                 "event": str(s.get("event") or ""), "title": str(s.get("title") or ""),
                 "raw": bool(s.get("raw")), "scope": _scope(s)}
                for s in picked]

    def _pick_raw_material(self, project, query, limit=1, raws=None):
        """v1.136 已整理案例无匹配时，从整本素材里找相关段落（不落库、不标 used）。

        v1.139 raws 可传入「本项目 + 全局」合并后的素材列表。
        """
        if raws is None:
            raws = list(getattr(project, "story_ref_raw", None) or [])
            try:
                import ref_store
                raws += list(ref_store.load().get("raw") or [])
            except Exception:
                pass
        raws = [r for r in raws
                if isinstance(r, dict) and len(str(r.get("text") or "")) > 200]
        if not raws or not (query or "").strip():
            return []
        _stop = set("的了在有他我你她它们这那就不是和与也都还又很把被让给向从对为以于及而并且但"
                    "着过地说要到写里上下中一个些也没都会可能将要过于其之此者所有如果因然后")
        words = {c for c in query if c not in _stop and "\u4e00" <= c <= "\u9fff"}
        grams = {query[i:i + 2] for i in range(max(1, len(query) - 1))}
        best, best_score = None, 0
        for r in raws:
            t = str(r.get("text") or "")
            score = sum(1 for c in words if c in t) + 2 * sum(1 for g in grams if g in t)
            if score > best_score:
                best, best_score = r, score
        if not best:
            return []
        t = str(best.get("text") or "")
        # 以关键词命中处为中心截一段（约 1800 字），避免整本注入
        pos = 0
        for c in words:
            p = t.find(c)
            if p >= 0:
                pos = p
                break
        start = max(0, pos - 300)
        end = min(len(t), start + 1800)
        excerpt = t[start:end].strip()
        if len(excerpt) < 150:
            return []
        return [{"text": excerpt, "event": "未整理素材",
                 "title": "%s（未整理素材·可能不完整）" % (best.get("title") or "素材"),
                 "note": "从整本素材截取的相关段落，仅借动作与细节", "raw": True, "used": 0}]

    def _web_case(self, project, samples, query):
        """v1.137 案例库为空且素材无可用段落时，管理AI主动联网检索真实小说片段。

        搜索摘要往往只有几十字且是站点首页，这里进一步抓取结果页正文，按关键词截取
        一段（约 1400 字）作为「未核对」素材；绝不改写或编造；抓不到就返回空。
        """
        try:
            import web_search
        except Exception:
            return []
        q = ((query[:30] or "小说 打斗") + " 小说 片段 原文 描写 摘抄")
        try:
            results = web_search.search(q, max_results=8)
        except Exception as e:      # noqa: BLE001
            self.log("warn", "联网找范例失败（不影响写作）：%s" % e)
            return []
        _bad = ("小说网", "官网", "大全", "排行榜", "最新章节", "免费阅读", "首页")
        _bad_hosts = ("baike.baidu.com", "wikipedia.org", "hanyuguoxue.com",
                      "zhidao.baidu.com", "sohu.com/a/", "baijiahao.baidu.com")
        words = [w for w in re.split(r"[\s，。；、,]+", query) if len(w) >= 2][:8]
        tried = 0
        have = {str(s.get("text") or "").strip() for s in samples}
        import uuid
        for r in (results or []):
            title = str(r.get("title") or "").strip()
            url = str(r.get("url") or "").strip()
            if not url or any(b in title for b in _bad):
                continue
            if any(h in url for h in _bad_hosts):
                continue
            if tried >= 3:
                break
            tried += 1
            excerpt = self._fetch_excerpt(url, words)
            if not excerpt or excerpt in have:
                continue
            item = {"id": uuid.uuid4().hex[:8], "text": excerpt,
                    "event": "联网检索", "code": "E9",
                    "title": (title[:18] or "联网检索片段"),
                    "note": "来源：%s %s（联网抓取，未核对）" % (title, url),
                    "flag": "fragment", "used": 0}
            samples.append(item)
            self.log("info", "案例库没有可用案例：管理AI联网抓到「%s」的正文段落，"
                             "存为碎片待核对，本章先参考（可能不完整）。" % (title or "片段"))
            return [dict(item, raw=True)]
        self.log("info", "案例库没有可用案例，联网检索也没有抓到合适段落，本章不注入范例。")
        return []

    def _fetch_excerpt(self, url, words):
        """抓取网页正文并按关键词截取一段（失败返回空串）。"""
        try:
            import html as _html

            import requests
        except Exception:
            return ""
        try:
            resp = requests.get(url, timeout=(6, 15), headers={
                "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                               "AppleWebKit/537.36 (KHTML, like Gecko) "
                               "Chrome/120 Safari/537.36")})
            resp.encoding = resp.apparent_encoding or "utf-8"
            text = resp.text or ""
        except Exception:
            return ""
        text = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", text)
        text = re.sub(r"(?s)<[^>]+>", " ", text)
        text = _html.unescape(text)
        text = re.sub(r"\s+", " ", text).strip()
        if len(text) < 500:
            return ""
        # 网页清洗后常常前半段全是导航/菜单：按「中文密度 + 句读」挑最像正文的窗口
        nav_words = ("首页", "登录", "注册", "版权", "导航", "搜索", "广告", "下载",
                     "客户端", "关于我们", "热门", "推荐", "评论", "分享")
        best, best_score = "", 0
        step = 300
        for i in range(0, max(1, len(text) - 400), step):
            win = text[i:i + 1200]
            cn = sum(1 for c in win if "\u4e00" <= c <= "\u9fff")
            punct = win.count("。") + win.count("，") + win.count("“") + win.count("”")
            nav = sum(win.count(w) for w in nav_words)
            score = cn + punct * 25 - nav * 40
            if score > best_score:
                best, best_score = win, score
        if best_score < 480:
            return ""
        best = best.strip()
        # 小说站的目录/菜单也能骗过中文密度：要求像叙事正文（句读足够、目录特征少）
        sentences = best.count("。") + best.count("！") + best.count("？")
        chap_hits = len(re.findall(r"第\s*\d+\s*章", best))
        menu_hits = sum(best.count(w) for w in
                        ("分类", "排行", "免费", "APP", "目录", "作者", "阅读",
                         "最新章节", "小说网", "推荐"))
        if sentences < 8 or chap_hits > 2 or menu_hits > 5:
            return ""
        if (best.count("“") + best.count("”")) < 1:
            return ""
        return best

    def _maybe_tidy_refs(self, project, ch_no):
        """v1.136 主AI取用范例时若库里杂乱（未分类/无标题/碎片多），顺手整理一批。"""
        samples = [dict(s) for s in (getattr(project, "story_ref_samples", None) or [])
                   if isinstance(s, dict)]
        messy = [s for s in samples
                 if not (s.get("event") or "").strip() or (s.get("event") or "") == "其他"
                 or not (s.get("title") or "").strip() or s.get("flag") == "fragment"]
        if len(messy) < 4:
            return 0
        state = project.state if isinstance(project.state, dict) else {}
        last = int(state.get("ref_tidy_ch", 0) or 0)
        if ch_no - last < 8:
            return 0
        try:
            import ref_classify
            got = ref_classify.classify_items(messy[:12])
        except llm.StopRequested:
            raise
        except Exception as e:      # noqa: BLE001
            self.log("warn", "范例库顺手整理失败（不影响本章）：%s" % e)
            return 0
        by_id = {str(r.get("id")): r for r in (got or []) if isinstance(r, dict)}
        changed = 0
        for i, s in enumerate(samples):
            r = by_id.get(str(s.get("id") or ""))
            if not r:
                continue
            s["event"] = r.get("event") or s.get("event") or "其他"
            s["code"] = r.get("code") or s.get("code") or ""
            if r.get("title"):
                s["title"] = r["title"]
            s["flag"] = "fragment" if r.get("quality") == "fragment" else ""
            samples[i] = s
            changed += 1
        if changed:
            project.story_ref_samples = samples
            project.state["ref_tidy_ch"] = int(ch_no)
            try:
                self.store.save_project(project)
            except Exception:
                pass
            self.log("info", "顺手整理了范例库 %d 条（按图书分类规则归类/起标题/标碎片）。" % changed)
        return changed

    def _collect_scene_cards(self, project, consolidation):
        """v1.21 解析主AI综合校验返回的情景规则卡选择/自做结果，返回注入正文AI的卡列表。

        - consolidation.scene_cards：选中的**已有卡名**——优先从项目可用库
          project.scene_cards 取内容（名字在项目库缺失时降级查全局总库兜底）；
        - consolidation.new_scene_cards：主AI按需**自做的新卡**（[{name, content}]）——
          只存入本项目库（source="ai"），同名已存在则跳过（保留已有卡），新卡一并注入本章。

        v1.34 兼容带「〔分类〕」前缀的卡名：主AI可能把清单里的显示格式（如
        「〔氛围酝酿〕环境奇观渲染描写」）整串填进 scene_cards——匹配时先剥离
        「〔…〕」前缀再查库，避免明明选了卡却因名字带前缀匹配不上而白选（2026-10-19
        全链路实测抓出：reasoning 显示选中 2 张卡、日志却落"未选用"）。
        """

        def _strip_cat(nm):
            s = str(nm or "").strip()
            if s.startswith("〔") and "〕" in s:
                s = s[s.index("〕") + 1:].strip()
            return s

        def _c2nc(c):
            """v1.40 卡 dict → {content, category}：分类优先取 category 字段，
            否则回退解析 content 首行【分类】XXX（拆书卡/导入卡常见格式）。"""
            ct = str(c.get("content") or "").strip()
            cat = str(c.get("category") or "").strip()
            if not cat and ct:
                first = ct.splitlines()[0].strip() if ct else ""
                if first.startswith("【分类】"):
                    cat = first[len("【分类】"):].strip()
            return {"content": ct, "category": cat}

        scene_cards = []
        project_cards = []
        try:
            project_cards = [c for c in (getattr(project, "scene_cards", None) or [])
                             if isinstance(c, dict)]
        except Exception:
            project_cards = []
        try:
            _proj_by_name = {str(c.get("name") or "").strip():
                             _c2nc(c) for c in project_cards}
            _names = [str(x).strip() for x in (consolidation.get("scene_cards") or [])
                      if str(x).strip()]
            if _names:
                _cfg_lib = config.load_config().get("writer_scene_cards") or []
                _lib_by_name = {str(c.get("name") or "").strip():
                                _c2nc(c) for c in _cfg_lib if isinstance(c, dict)}
                for _nm in _names:
                    _base = _strip_cat(_nm)
                    _nc = _proj_by_name.get(_nm) or _proj_by_name.get(_base) or {}
                    if not _nc:
                        _nc = _lib_by_name.get(_nm) or _lib_by_name.get(_base) or {}
                    _ct = _nc.get("content") or ""
                    if _ct:
                        scene_cards.append({"name": _base or _nm, "content": _ct,
                                            "category": _nc.get("category") or ""})
            # 主AI自做的新卡：只进本项目库（source="ai"），同名跳过；新卡一并注入本章
            _new = [x for x in (consolidation.get("new_scene_cards") or [])
                    if isinstance(x, dict)
                    and str(x.get("name") or "").strip()
                    and str(x.get("content") or "").strip()]
            _cur_names = {str(c.get("name") or "").strip() for c in project_cards}
            _added = []
            for _x in _new[:2]:
                _nm = str(_x.get("name") or "").strip()
                _ct = str(_x.get("content") or "").strip()
                if _nm in _cur_names:
                    self.log("info", "主AI自做情景卡「%s」与项目库已有卡重名，跳过（保留已有）。"
                             % _nm)
                    continue
                project.scene_cards.append({"name": _nm, "content": _ct, "source": "ai"})
                _cur_names.add(_nm)
                _added.append(_nm)
                scene_cards.append({"name": _nm, "content": _ct,
                                    "category": str(_x.get("category") or "").strip()})
            if _added:
                try:
                    self.store.save_project(project)
                except Exception:
                    pass
                self.log("info", "主AI自做情景规则卡并存入本项目库（AI 制作）：%s"
                         % "、".join(_added))
        except Exception:
            scene_cards = scene_cards or []
        return scene_cards

    def adapt_project_scene_cards(self, project, cards=None):
        """v1.42 主AI按本项目正文AI基础文风（story_writer_prompt）适配项目库情景卡。

        一次把项目库卡全部交给主AI逐张改写（保持卡名/分类/情景内核不变、只调整写法表述
        契合本项目正文AI基础文风），写回 project.scene_cards 的 content——**只改项目库、
        不动全局总库**。cards=None 时用项目库全部卡（name+content 非空）。
        返回 {"ok": n, "failed": [卡名...]}；失败不阻断，逐卡记录。
        """
        if cards is None:
            cards = [c for c in (getattr(project, "scene_cards", None) or [])
                     if isinstance(c, dict) and str(c.get("name") or "").strip()
                     and str(c.get("content") or "").strip()]
        if not cards:
            self.log("warn", "项目库没有情景卡可适配（先到「情景提示词」页把卡加入本项目）。")
            return {"ok": 0, "failed": []}
        base_style = (getattr(project, "story_writer_prompt", None) or "").strip()
        if not base_style:
            self.log("warn", "尚未设置正文AI角色提示词（文风参考②）——适配以它为基准，先设置再适配。")
            return {"ok": 0, "failed": [str(c.get("name") or "") for c in cards]}
        self.log("info", "主AI按本项目正文文风适配 %d 张项目库情景卡（只改项目库、不动总库）…"
                 % len(cards))
        data = main_ai.adapt_project_scene_cards(project, cards)
        by_name = {}
        for item in (data.get("adapted") or []) if isinstance(data, dict) else []:
            if not isinstance(item, dict):
                continue
            nm = str(item.get("name") or "").strip()
            ct = str(item.get("content") or "").strip()
            if nm and ct:
                by_name[nm] = ct
        ok_n, failed = 0, []
        for c in cards:
            nm = str(c.get("name") or "").strip()
            new_ct = by_name.get(nm)
            if new_ct:
                c["content"] = new_ct
                ok_n += 1
            else:
                failed.append(nm)
        try:
            self.store.save_project(project)
        except Exception:
            pass
        if ok_n:
            self.log("info", "已按项目正文文风适配 %d 张情景卡（只改项目库、总库未动）。" % ok_n)
        if failed:
            self.log("warn", "以下 %d 张卡适配无效（主AI未返回）：%s"
                     % (len(failed), "、".join(failed)))
        return {"ok": ok_n, "failed": failed}

    def _chapter_length_bounds(self, target_chars):
        """正文字数上下限：设置页 chapter_min_chars/chapter_max_chars 优先；
        上限未设时只保下限 target×0.8（v1.109）。"""
        cfg = config.load_config()
        _min_c = int(cfg.get("chapter_min_chars") or 0)
        _max_c = int(cfg.get("chapter_max_chars") or 0)
        if _min_c > 0 and _max_c > 0 and _max_c < _min_c:
            _min_c, _max_c = _max_c, _min_c
        hard_limit = _max_c if _max_c > 0 else 0
        low_limit = max(300, _min_c) if _min_c > 0 else max(300, int(target_chars * 0.8))
        return low_limit, hard_limit

    def _ensure_chapter_length(self, project, ch_no, target_chars, title, content,
                               writer, direction="", beats=None):
        """字数硬约束（双向）：前两轮整章重写；之后按方向做**有针对性的收敛**——
        超长 → 压缩重写（保留全部剧情与对话含义，只删冗余描写）；
        过短 → 接着末尾续写补足（不重写已有内容）。每轮记录最接近目标区间的一版，
        达到 LENGTH_RETRY_MAX 轮仍不达标时返回最接近的版本（不会越改越差）。

        上下限优先用设置页自设的 chapter_min_chars/chapter_max_chars（>0 生效）；
        v1.109 起上限默认不设死（chapter_max_chars=0 时只保下限 target×0.8）。
        """
        low_limit, hard_limit = self._chapter_length_bounds(target_chars)

        def _dist(txt):
            n = len(txt or "")
            if n < low_limit:
                return low_limit - n
            if hard_limit > 0 and n > hard_limit:
                return n - hard_limit
            return 0

        ntitle, ncontent = title, content
        if _dist(ncontent) == 0:
            return ntitle, ncontent
        # 记录全程最接近目标区间的一版：某轮改坏了也不会比最初更差
        _best = (_dist(ncontent), ntitle, ncontent)
        for _rnd in range(1, LENGTH_RETRY_MAX + 1):
            n = len(ncontent or "")
            over = hard_limit > 0 and n > hard_limit
            if over:
                self.log("warn", "本章 %d 字超出上限（%d），第 %d/%d 次自动修正…"
                         % (n, hard_limit, _rnd, LENGTH_RETRY_MAX))
                _fb = ("上版本文字数不符合目标（当前 %d 字 > 上限 %d 字），本次必须控制在 "
                       "%d～%d 字内完成全部剧情：全章按 4-6 个场景组织、每幕约 %d 字，"
                       "写完全章自查总字数，不注水不拖沓；仍超出上限会继续判定失败重写。"
                       % (n, hard_limit, low_limit, hard_limit, int(target_chars / 5)))
            else:
                self.log("warn", "本章 %d 字低于下限（%d），第 %d/%d 次自动修正（补到 %d 字以上）…"
                         % (n, low_limit, _rnd, LENGTH_RETRY_MAX, low_limit))
                _fb = ("上版本文字数不符合目标（当前 %d 字 < 下限 %d 字），本次必须写到 "
                       "%d 字以上完成全部剧情%s：全章按 4-6 个场景组织、每幕约 %d 字，"
                       "写完全章自查总字数，不注水不拖沓；仍低于下限会继续判定失败重写。"
                       % (n, low_limit, low_limit,
                          "" if hard_limit <= 0 else "、且不超过 %d 字" % hard_limit,
                          int(target_chars / 5)))
            if _rnd <= 2:
                # 前两轮：按意见整章重写（模型最能按反馈重排）
                try:
                    ntitle, ncontent = writer(_fb)
                except TypeError:
                    ntitle, ncontent = writer()
            elif over:
                # 超长：压缩重写（保留每个剧情点与对话核心意思，只删冗余描写）
                _new = ""
                try:
                    _new = main_ai.condense_chapter(
                        project, ch_no, ncontent, low_limit, hard_limit)
                except llm.StopRequested:
                    raise
                except Exception as _e:
                    self.log("warn", "压缩重写失败（%s），改为整章重写。" % _e)
                if _new and _dist(_new) < _dist(ncontent):
                    ncontent = _new
                else:
                    try:
                        ntitle, ncontent = writer(_fb)
                    except TypeError:
                        ntitle, ncontent = writer()
            else:
                # 过短：接着最后一句往下续写补足（不重写已有内容）
                _need = low_limit - n
                _extra = ""
                try:
                    _extra = main_ai.extend_chapter(
                        project, ch_no, ncontent, target_chars, _need + 200,
                        direction=direction, beats=beats)
                except llm.StopRequested:
                    raise
                except Exception as _e:
                    self.log("warn", "续写补足失败（%s），改为整章重写。" % _e)
                if _extra:
                    _extra = _strip_repeat_prefix(ncontent, _extra)
                    # 模型若把整章重发/复述开头，视为无效，退回整章重写
                    if (not _extra or len(_extra) > _need * 4 + 2000
                            or _extra[:60] in (ncontent or "")[:600]):
                        _extra = ""
                if _extra:
                    ncontent = (ncontent or "").rstrip() + "\n\n" + _extra.lstrip()
                else:
                    try:
                        ntitle, ncontent = writer(_fb)
                    except TypeError:
                        ntitle, ncontent = writer()
            if _dist(ncontent) < _best[0]:
                _best = (_dist(ncontent), ntitle, ncontent)
            if _dist(ncontent) == 0:
                return ntitle, ncontent
        if hard_limit > 0:
            req = "%d～%d 字" % (low_limit, hard_limit)
        else:
            req = "%d 字以上" % low_limit
        _bn = len(_best[2] or "")
        self.log("warn", "自动修正 %d 轮后本章仍 %d 字（要求 %s），保留最接近目标的一版，"
                 "可在审查环节人工把关。" % (LENGTH_RETRY_MAX, _bn, req))
        return _best[1], _best[2]

    def _rebalance_after_proofread(self, project, chapter, target_chars,
                                   direction="", beats=None):
        """写后校对会删减文字，必须在它之后再核一次字数。

        只做一次针对性收敛：低于下限→接着末尾续写；高于上限→压缩重写。
        不整章重写，避免把刚校对好的文风推倒重来。
        """
        low, hard = self._chapter_length_bounds(target_chars)
        text = chapter.content or ""
        n = len(text)
        if n >= low and (hard <= 0 or n <= hard):
            return
        if n < low:
            need = low - n
            self.log("warn", "写后校对后本章 %d 字低于下限（%d），续写补足…"
                     % (n, low))
            try:
                extra = main_ai.extend_chapter(
                    project, chapter.index, text, target_chars, need + 200,
                    direction=direction, beats=beats)
            except llm.StopRequested:
                raise
            except Exception as e:
                self.log("warn", "写后校对后续写补足失败（%s），保留当前正文。" % e)
                return
            extra = _strip_repeat_prefix(text, extra)
            if extra and len(extra) <= need * 4 + 2000:
                chapter.content = text.rstrip() + "\n\n" + extra.lstrip()
            elif not extra:
                self.log("warn", "写后校对后续写没有返回有效内容，保留当前正文。")
        elif hard > 0 and n > hard:
            self.log("warn", "写后校对后本章 %d 字超出上限（%d），压缩重写…"
                     % (n, hard))
            try:
                new_text = main_ai.condense_chapter(
                    project, chapter.index, text, low, hard)
            except llm.StopRequested:
                raise
            except Exception as e:
                self.log("warn", "写后校对后压缩失败（%s），保留当前正文。" % e)
                return
            if new_text and len(new_text) < n:
                chapter.content = new_text

        n2 = len(chapter.content or "")
        if n2 < low or (hard > 0 and n2 > hard):
            self.log("warn", "写后校对后字数仍未回到 %d～%s：当前 %d 字，保留给审查把关。"
                     % (low, (str(hard) if hard > 0 else "不限"), n2))
        else:
            self.log("info", "写后校对后字数已回到区间：%d 字（下限 %d%s）。"
                     % (n2, low, ("，上限 %d" % hard) if hard > 0 else ""))

    def _proofread_once(self, project, chapter, target_chars, direction="", beats=None):
        """④.3 写后校对：正文AI完稿后/主AI审查重写后调用（只改文本，不改剧情）。

        规则开放给用户在设置页编辑；返回本次修改说明 notes 列表；有改动时已更新
        chapter.content；环节失败/返回异常不阻断生成（保留原文继续）。
        """
        cfg = config.load_config()
        if not cfg.get("proofread_enabled", True):
            return []
        self.log("info", "④.3 写后校对：细读本章检查描写逻辑与字词修辞…")
        try:
            # v0.82 意外中断自动重试；v1.104 次数跟随设置页（此前写死 3 次）。
            # 内层 proofread 请求已显式 retries=1，把重试控制权交给这里，避免嵌套平方。
            pr = None
            _last_err = None
            _ptry = max(1, int(cfg.get("retry_times", 3) or 3))
            for _attempt in range(_ptry):
                try:
                    pr = main_ai.proofread_chapter(
                        project, self.store, chapter,
                        rules=(cfg.get("proofread_rules") or "").strip(),
                        max_tokens=int(target_chars * 4) + 3000)
                    break
                except llm.StopRequested:
                    raise
                except Exception as _e:
                    _last_err = _e
                    if _attempt < _ptry - 1:
                        self.log("warn", "写后校对调用失败（%s），自动重试第 %d 次…"
                                 % (_e, _attempt + 1))
                        llm._abort_sleep(2.0)
            if pr is None:
                self.log("warn", "写后校对失败（已自动重试 %d 次仍失败，保留原文继续）：%s"
                         % (_ptry, _last_err))
                return []
            pr_content = (pr.get("content") or "").strip() if pr else ""
            if pr_content and len(pr_content) > len(chapter.content or "") * 0.3:
                notes = list(pr.get("notes") or [])
                if notes or pr_content != (chapter.content or ""):
                    chapter.content = pr_content
                    # 校对会删减文字：校完立刻复核下限/上限，避免「校完变短」直接落库
                    self._rebalance_after_proofread(
                        project, chapter, target_chars, direction=direction, beats=beats)
                    # v2.57：AI八股分级报告（命中处数/等级）入库与日志，供阅读时展示
                    hits = pr.get("ai_hits")
                    grade = pr.get("ai_grade")
                    if hits is not None or grade:
                        try:
                            report = {"grade": str(grade or "")[:4],
                                      "hits": int(hits or 0)}
                            chapter.reasoning["deai_report"] = report
                        except (TypeError, ValueError):
                            pass
                    extra = ""
                    if hits is not None or grade:
                        extra = "；AI八股命中 %s 处（%s）" % (
                            hits if hits is not None else "?",
                            "等级：" + str(grade) if grade else "—")
                    self.log("info", "写后校对完成：修改 %d 处%s（%s）"
                             % (len(notes), extra,
                                "；".join(str(x)[:50] for x in notes[:2])
                                if notes else "文本有改动"))
                    return notes
                self.log("info", "写后校对完成：未发现需要修改处。")
            else:
                self.log("warn", "写后校对返回异常（内容为空或过短），保留原文继续。")
        except llm.StopRequested:
            raise   # v0.87 用户停止必须立即传播：StopRequested 是 LLMError 子类，会被
                    # 下面 except Exception 吞掉导致「校准阶段点停止无效、本章照常归档」
        except Exception as e:
            self.log("warn", "写后校对失败（保留原文继续）：%s" % e)
        return []

    def apply_deai(self, project, chapter_no, polished):
        """把去AI味润色稿写回为正式章节正文（标题/角色/卷号不变）。

        写回前自动备份旧版到草稿箱（可恢复），并 git 存档。返回是否成功。
        """
        content = (polished or "").strip()
        if not content:
            return False
        ch = self.store.load_chapter(int(chapter_no))
        if ch is None:
            return False
        old = self.store.load_chapter(int(chapter_no))
        if old:
            self.store.backup_chapter_draft(old, "deai")
        ch.content = content
        self.store.save_chapter(ch)
        self.store.append_log("【去AI味】第%d章《%s》已应用润色稿（原稿备份在草稿箱）。"
                              % (ch.index, ch.title))
        git_tool.commit(_ROOT, "第%d章《%s》去AI味润色" % (ch.index, ch.title), self.log)
        self.log("info", "第 %d 章润色稿已写回（原稿见草稿箱，可恢复）。" % ch.index)
        return True

    def import_chapters(self, project, chapters):
        """把外部正文导入为项目正式章节（从当前进度 next_chapter 开始连续编号），并 git 存档。

        chapters: [{title, content}]；标题为空时自动补"第N章"。
        """
        chapters = [c for c in chapters if (c or {}).get("content", "").strip()]
        if not chapters:
            return 0
        nxt = int(project.state.get("next_chapter", 1))
        vol = int(project.state.get("volume", 1))
        for i, cd in enumerate(chapters):
            ch = Chapter(nxt + i, vol)
            ch.title = str(cd.get("title") or "").strip().lstrip("#* ").strip() \
                or "第%d章" % (nxt + i)
            ch.content = str(cd.get("content") or "").strip()
            ch.status = CHAPTER_STATUS_APPROVED
            self.store.save_chapter(ch)
        project.state["next_chapter"] = nxt + len(chapters)
        project.state["story_complete"] = False
        self.store.save_project(project)
        self.store.append_log("【导入】导入外部正文 %d 章（第 %d-%d 章）。"
                              % (len(chapters), nxt, nxt + len(chapters) - 1))
        git_tool.commit(_ROOT, "导入正文%d章" % len(chapters), self.log)
        self.log("info", "已导入 %d 章（第 %d-%d 章）。" % (len(chapters), nxt, nxt + len(chapters) - 1))
        return len(chapters)

    def delete_chapters_bulk(self, project, indices):
        """批量删除章节（删除前逐章备份到草稿箱，v0.54 起删除后角色卡按剩余最后章节回退）。

        删除后进度 = 现存最大章号 + 1（无现存章节则回到 1），并解除完结态。
        返回实际删除数量。
        """
        idxs = sorted({int(i) for i in indices if int(i) > 0})
        if not idxs:
            return 0
        for i in idxs:
            ch = self.store.load_chapter(i)
            if ch:
                self.store.backup_chapter_draft(ch, "delete")
            self.store.delete_chapter(i)
            snap = self.store.snapshot_path(i)
            if os.path.exists(snap):
                try:
                    os.remove(snap)
                except OSError:
                    pass
        remain = self.store.list_chapter_indices()
        nxt = max(remain) + 1 if remain else 1
        state = project.state
        state["next_chapter"] = nxt
        state["story_complete"] = False
        self.store.save_project(project)
        # v0.54 删除后重建角色卡：按分章状态轨迹回退到剩余最后章节
        self.store.rebuild_world_after_delete(max(remain) if remain else 0)
        self.store.append_log("【删除】批量删除章节：第 %s 章（进度回退到第 %d 章，角色卡已回退）。"
                              % ("、".join(str(i) for i in idxs), nxt))
        git_tool.commit(_ROOT, "批量删除%d章" % len(idxs), self.log)
        self.log("info", "已批量删除 %d 章，进度回退到第 %d 章。" % (len(idxs), nxt))
        return len(idxs)

    # ---------- 全自动模式 ----------
    def auto_run(self, project, stop_check=None, beats_confirm=None,
                 stop_at_chapter=0):
        """全自动连写：主AI审查通过后自动继续，直至卷目标完成或用户停止。

        v0.63：beats_confirm 参数——生成前剧情点确认关卡回调（生成页开关勾选后，全自动
        连写每章同样弹确认，与「生成下一章」一致；不传则不弹）。
        v1.116：单章遇 API 报错（限流/超时/网络）按设置页「请求失败重试次数」自动重试本章
        （>0 挂着自动试，直到成功/次数用尽/用户停止；0=失败即停），间隔按「重试间隔」。
        v1.126：stop_at_chapter 参数——写到第 M 章后自动停（配合临时细纲章节范围）；
        0 = 一直往后写（原行为）。每写完一章检查：本章 >= stop_at_chapter 即停。
        """
        consec_fail = 0
        while not project.state.get("story_complete"):
            if stop_check and stop_check():
                self.log("info", "已收到停止指令，暂停自动生成。")
                break
            # v1.126 连写章节控制：写完达到「写到第 M 章」即停（细纲规划章节写完就收，
            # 不会进入完全自动跑偏）
            if stop_at_chapter and int(stop_at_chapter) > 0:
                done = project.written_chapters()
                if done >= int(stop_at_chapter):
                    self.log("info", "已写到第 %d 章（达到设置的连写终点 %d 章），自动停顿。"
                             "如需继续：把「写到第M章」调大或清空（=一直往后写）再点启动。"
                             % (done, int(stop_at_chapter)))
                    break
            try:
                chapter = self.generate_draft(project, beats_confirm=beats_confirm)
            except llm.StopRequested:
                self.log("info", "已收到停止指令，立即中断生成。")
                break
            except llm.LLMError as e:
                self.log("error", "生成失败：%s" % e)
                consec_fail += 1
                # v1.116 重试次数/间隔按用户设置动态读取（挂着时可以改设置即时生效）
                cfg_now = config.load_config()
                auto_retry = max(0, int(cfg_now.get("retry_times") or 3))
                wait_s = max(0.5, float(cfg_now.get("retry_interval", 3) or 3))
                if auto_retry <= 0 or consec_fail >= auto_retry:
                    # 0=不重试（失败即停）；或次数用尽
                    self.log(
                        "error",
                        "API 按你的设置已自动重试本章 %d 次仍失败，停止自动连写。"
                        "可检查 API/限流后点「继续」从本章重新生成；"
                        "想让它一直挂着重试，把设置页「请求失败重试次数」调大即可"
                        "（当前重试次数=%d，间隔=%.0f 秒）。"
                        % (consec_fail, auto_retry, wait_s))
                    break
                self.log("info", "API 失败，按设置自动重试本章（第 %d/%d 次，间隔 %.0f 秒；"
                         "可随时点停止）…" % (consec_fail, auto_retry, wait_s))
                llm._abort_sleep(wait_s)
                continue
            if chapter is None:
                self.log("warn", "本章未生成成功（草稿为空/已完结），自动停止。")
                break
            consec_fail = 0
            # generate_draft 内部已做主AI审查+自动重写（见 ④.5），这里直接取结果；
            # 手动重写/关闭自动审查时无 review，补一次参考审查（不影响归档）。
            review = chapter.reasoning.get("review") or {}
            if not review:
                try:
                    if chapter.index <= 1:
                        target = "开篇第 1 章，立足开局推进主线"
                    else:
                        target = "第 %d 章，延续第 %d 章结尾推进主线" % (
                            chapter.index, chapter.index - 1)
                    _cons = (chapter.reasoning or {}).get("consolidation") or {}
                    review = main_ai.review_chapter(
                        project, self.store, chapter, target,
                        beats=chapter.reasoning.get("beats") or [],
                        direction=_cons.get("approved_direction") or "",
                        planning_note=_cons.get("planning_note") or "",
                        character_notes=_cons.get("writer_character_notes"))
                except llm.StopRequested:
                    raise
                except llm.LLMError:
                    review = {}
            approved = _review_approved(review)
            _auto_review_on = bool(config.load_config().get("auto_rewrite", True))
            if _auto_review_on and (not review or not approved):
                chapter.status = CHAPTER_STATUS_DRAFT
                try:
                    self.store.save_chapter(chapter)
                except Exception:
                    pass
                if not review:
                    self.log("error", "审查未返回有效结果（接口失败/无审查数据），本章保留为草稿、不归档，自动连写停止。")
                else:
                    self.log("error", "审查未通过（必须修改：%s），本章保留为草稿、不归档，自动连写停止。"
                             % ("；".join(_review_blockers(review))[:120] or "详见审查结果"))
                break
            self.log("info", "审查结论：%s；节奏评价：%s"
                     % ("通过" if approved else ("通过（有保留）"),
                        review.get("pacing", "—")))
            if review and not str(review.get("next_direction") or "").strip():
                self.log("warn", "审查未给出下一章推进建议（next_direction 为空），下一章缺少审查侧的承接提示。")
            self.finalize_chapter(project, chapter, review)
            # 盖章：已写章节数统计
            self.log("progress", "%d/%d" % (self.written_count(project),
                                            self.total_planned(project)))
        self.log("info", "自动生成结束。")

    # ---------- 工具 ----------
    def _dedup_title(self, project, ch_no, title, content):
        """v1.155 章节标题查重：与已有章节重名时重起；仍不行加章号后缀兜底。"""
        used = []
        for i in sorted(self.store.list_chapter_indices()):
            if int(i) == int(ch_no):
                continue
            ch = self.store.load_chapter(i)
            if ch and (ch.title or "").strip():
                used.append(ch.title.strip())
        if title not in used:
            return title
        try:
            new = main_ai.retitle_one(project, title, content, used)
        except llm.StopRequested:
            raise
        except Exception as e:      # noqa: BLE001
            self.log("warn", "章节标题查重失败（沿用原名并加章号）：%s" % e)
            new = ""
        if new and new not in used:
            self.log("info", "章节标题与已有章节重复，已改为：《%s》" % new)
            return new
        fallback = "%s（%d）" % (title, ch_no)
        self.log("warn", "章节标题仍重复，兜底改为：《%s》" % fallback)
        return fallback

    def _prev_ending(self, ch_no, n=900):
        """上一章结尾（用于开头衔接检测）；无上章返回空串。"""
        try:
            idx = [i for i in sorted(self.store.list_chapter_indices())
                   if int(i) < int(ch_no)]
        except Exception:
            return ""
        if not idx:
            return ""
        ch = self.store.load_chapter(idx[-1])
        if not ch or not (ch.content or "").strip():
            return ""
        return (ch.content or "").strip()[-max(100, int(n)):]

    def _fix_opening_once(self, project, chapter, hint=""):
        """v1.156 局部修正本章开头衔接（只改开头，不整章重写）。成功返回 True。

        v1.157：允许改 300~1000 字（由正文AI按主AI意见判断改多少）；
        判断/拼接只覆盖本章前 1000 字，锚点最多到 1600 字处。
        改写后仍复述上章（连续 16 字以上相同）时，带重复片段再要求重写一版。
        """
        prev_tail = self._prev_ending(getattr(chapter, "index", 0) or 0, 400)
        data = {}
        opening = ""
        anchor = ""
        for _try in range(2):
            try:
                data = main_ai.fix_opening(project, self.store, chapter, hint=hint)
            except llm.StopRequested:
                raise
            except Exception as e:      # noqa: BLE001
                self.log("warn", "开头衔接局部修正失败（保留原文）：%s" % e)
                return False
            opening = str((data or {}).get("opening") or "").strip()
            anchor = str((data or {}).get("resume_anchor") or "").strip().strip("“”\"'「」")
            if not opening or not anchor:
                return False
            if len(opening) < 200 or len(opening) > 1400:
                self.log("warn", "开头衔接局部修正无效（返回长度异常），保留原文。")
                return False
            frag = _longest_common(prev_tail, opening) if prev_tail else ""
            if len(frag) < 16:
                break
            self.log("warn", "开头局部修正第 %d 版仍复述上章（连续 %d 字：%s…），要求再改一版…"
                     % (_try + 1, len(frag), frag[:18]))
            hint = ((hint + "\n") if hint else "") + (
                "上一版开头仍复述了上章已经写过的内容（重复片段：%s）。必须换一种写法，"
                "只写这段之后的下一拍，不要再重述上章已发生的动作、金额与信息。" % frag[:60])
        else:
            self.log("warn", "开头局部修正两版仍在复述上章，保留原文交由整章重写。")
            return False
        content = chapter.content or ""
        # 新开头若只是把原文开头换个说法，拼接会造成重复：直接放弃
        if opening[:60] and opening[:60] in content[:1600]:
            self.log("warn", "开头衔接局部修正无效（新开头与原文重复），保留原文。")
            return False
        pos = content.find(anchor)
        if pos < 0 and len(anchor) >= 12:
            pos = content.find(anchor[:12])
        if pos <= 0 or pos > 1600:
            self.log("warn", "开头衔接局部修正无效（找不到续接锚点），保留原文。")
            return False
        _op = opening.rstrip()
        if anchor and _op.endswith(anchor.strip()):
            _op = _op[:-len(anchor.strip())].rstrip()
        new = _op + "\n\n" + content[pos:].lstrip()
        if len(new) < len(content) * 0.6:
            self.log("warn", "开头衔接局部修正后正文骤短，放弃改动。")
            return False
        chapter.content = new
        self.log("info", "已局部修正本章开头衔接（只改开头，未整章重写）。")
        return True

    def _char_name(self, cid):
        card, _ = self.store.load_character(cid)
        return card.name if card else cid

    def _introduce_character(self, project, hint):
        """主AI按情节需要自动建档新角色（只立形象，不预设身世）。

        返回 (card, lib)；LLM 调用失败时记 warn 并返回 None，不阻塞本章。
        v0.98 防重复：先按名字查重，同名角色已存在则复用旧卡（补齐空缺字段），不新建。
        """
        try:
            data = main_ai.generate_character_ai(hint, project, self.store)
            card, lib, created = main_ai.save_generated_character(self.store, data)
            if not created:
                self.log("info", "角色池已有同名角色「%s」（%s），复用旧卡并补齐空缺设定，不重复建档。"
                         % (card.name, card.role))
            return card, lib
        except llm.StopRequested:
            raise
        except (llm.LLMError, ValueError) as e:
            self.log("warn", "按情节需要创建新角色失败：%s（本章继续用现有角色）" % e)
            return None

    def _apply_archive_suggestions(self, archive):
        """主AI建议归档的角色标记为 archived（软归档：不删文件、可恢复、不再默认出场）。"""
        for item in archive or []:
            cid = str((item or {}).get("id") or "").strip()
            if not cid:
                continue
            card, lib = self.store.load_character(cid)
            if card and card.status != CHAR_STATUS_ARCHIVED:
                card.status = CHAR_STATUS_ARCHIVED
                card.version += 1
                self.store.save_character(card, lib)
                self.log("info", "角色 %s 已归档（%s）"
                         % (card.name, (item.get("reason") or "剧情价值已收尾")))

    @staticmethod
    def written_count(project):
        return int(project.state.get("next_chapter", 1)) - 1

    @staticmethod
    def total_planned(project):
        return project.chapter_target() or 0

    def _has_appeared(self, cid):
        for i in self.store.list_chapter_indices():
            ch = self.store.load_chapter(i)
            if ch and ch.status == "approved" and cid in ch.characters:
                return True
        return False

    def _apply_world_updates(self, project, chapter, world):
        for item in (world.get("characters", []) or []):
            cid = item.get("id", "")
            card, lib = self.store.load_character(cid)
            if not card:
                continue
            updates = item.get("card_updates") or {}
            changed = False
            for key, val in updates.items():
                if not hasattr(card, key) or val is None:
                    continue
                # traits 是列表字段：模型可能返回 ["冷酷","缜密"]，逐项转字符串，避免被 str() 整成列表字面量
                if key == "traits":
                    if isinstance(val, list):
                        new_traits = [str(t).strip() for t in val if str(t).strip()]
                        if new_traits != card.traits:
                            card.traits = new_traits
                            changed = True
                    elif str(val).strip():
                        card.traits = [str(val).strip()]
                        changed = True
                elif str(val).strip():
                    setattr(card, key, str(val).strip())
                    changed = True
            status = item.get("status", "unchanged")
            if status in ("dead", "traveling") and card.status != status:
                card.status = status
                changed = True
                self.log("info", "角色 %s 状态变化：%s —— %s"
                         % (card.name, {"dead": "阵亡", "traveling": "外出游历"}.get(status, status),
                            item.get("status_reason", "") or "主AI判定"))
            if changed:
                card.version += 1
                card.updated_chapter = chapter.index
            lib_updates = item.get("library") or {}
            if lib_updates.get("scenario"):
                lib.scenario = str(lib_updates.get("scenario", "")).strip()
            new_events = [e for e in lib_updates.get("events", [])
                          if str(e.get("event", "")).strip()]
            for e in new_events:
                lib.events.append({"chapter": chapter.index,
                                   "event": str(e.get("event", "")),
                                   "impact": str(e.get("impact", "") or "")})
            new_know = [k for k in lib_updates.get("knowledge", [])
                        if str(k.get("info", "")).strip()]
            for k in new_know:
                lib.knowledge.append({"chapter": chapter.index,
                                      "info": str(k.get("info", ""))})
            for s in lib_updates.get("secrets", []) or []:
                s = str(s).strip()
                if s and s not in lib.secrets:
                    lib.secrets.append(s)
            if lib_updates.get("notes"):
                lib.notes = str(lib_updates.get("notes", "")).strip()
            lib.events = lib.events[-80:]
            lib.knowledge = lib.knowledge[-80:]
            # v0.54 分章状态轨迹：战后更新写入「本章完成后」的角色状态，
            # 供删除章节时按轨迹把角色卡回退到对应章节（小说导入成项目的回滚机制通用化：
            # 正常生成的流程同样写入，删除章节后角色卡也会随剩余章节回退/清理）
            if changed or lib_updates.get("scenario") or new_events or new_know:
                card.chapter_states.append({"ch": chapter.index,
                                            "scenario": lib.scenario or "",
                                            "status": card.status})
                card.chapter_states = card.chapter_states[-500:]
            self.store.save_character(card, lib)

    def _apply_foreshadows(self, project, chapter, world=None):
        """伏笔账本落账（v1.100 双账本 + v1.101 正文反扫）：

        埋设：consolidation 的 plant 落账（含 f_category/storyline/related_chars/planted_note）；
              人物性质伏笔额外追加进该角色卡 plot_arc（人物伏笔详录在角色卡）；
        正文反扫（v1.101）：world.new_foreshadows——正文AI/作者加戏新冒出的伏笔登记回账本
              （与已有记录模糊去重），world.missed_plants——本章安排的伏笔正文未写实则记运行日志提醒；
        推进：consolidation 的 progress_update 按伏笔 id/线名匹配开放事件线，追加推进轨迹与下一步；
        回收：consolidation 的 payoff（文本/线名匹配） + 战后更新检测到的正文实际回收
              （foreshadow_resolved，v1.100 修复此前该结果从未落账的洞）。
        """
        fs = self.store.load_foreshadows()
        ch_no = chapter.index
        cons = chapter.reasoning.get("consolidation", {}) or {}
        existing_texts = {x.text for x in fs}
        # 埋设：主AI consolidate 安排的 plant（精确去重：同文本不重复埋）
        for f in cons.get("foreshadows", []) or []:
            if isinstance(f, dict) and f.get("f_type") == "plant":
                nf = self._record_plant(project, ch_no, f, existing_texts)
                if nf:
                    fs.append(nf)
        # 正文反扫：正文AI/作者加戏新埋的伏笔登记回账本（v1.101，模糊去重防重复登记）
        if world:
            for f in world.get("new_foreshadows") or []:
                if isinstance(f, dict):
                    nf = self._record_plant(project, ch_no, f, existing_texts, fuzzy=True)
                    if nf:
                        fs.append(nf)
                        self.log("info", "正文反扫登记新伏笔：%s（%s）" % (
                            nf.text[:40],
                            {"event": "事件", "character": "人物"}.get(nf.f_category, "未分类")))
            missed = [str(x).strip() for x in (world.get("missed_plants") or [])
                      if str(x).strip()]
            if missed:
                self.log("warn", "本章安排的伏笔正文未写实：%s"
                         % "、".join(m[:40] for m in missed[:5]))
        # 事件线推进：consolidation 的 progress_update 落账（按伏笔 id 或线名匹配）
        for pu in cons.get("progress_update", []) or []:
            if not isinstance(pu, dict):
                continue
            step = str(pu.get("step", "") or "").strip()
            if not step:
                continue
            key = str(pu.get("key", "") or "").strip()
            for f in fs:
                if f.status != "open":
                    continue
                hit = bool(key) and (key == f.id or key == (f.storyline or ""))
                if not hit:
                    continue
                tag = "第%d章：%s" % (ch_no, step)
                if f.progress and f.progress[-1] == tag:
                    continue   # 同章同步不重复追加
                f.progress.append(tag)
                f.progress = f.progress[-6:]
                nxt = str(pu.get("next", "") or "").strip()
                if nxt:
                    f.next_target = nxt
        # 回收：
        # a) consolidation 的 payoff（按文本，或按事件线名整线回收）
        payoffs = [str(f.get("text", "")).strip()
                   for f in (cons.get("foreshadows", []) or [])
                   if isinstance(f, dict) and f.get("f_type") == "payoff"
                   and str(f.get("text", "") or "").strip()]
        # b) 战后更新检测到的本章正文实际回收（v1.100 修复：此前该结果从未落账）
        resolved_ids = []
        if world:
            rid = world.get("foreshadow_resolved") or []
            resolved_ids = [str(x).strip() for x in rid if str(x).strip()]
        for f in fs:
            if f.status != "open":
                continue
            if f.id in resolved_ids:
                f.status = "resolved"
                f.resolved_chapter = ch_no
                continue
            for pt in payoffs:
                if not pt:
                    continue
                hit = ((f.text in pt or pt in f.text)
                       and (len(f.text) >= 4 or len(pt) >= 4))
                if not hit and f.storyline and (
                        pt == f.storyline or f.storyline in pt or pt in f.storyline):
                    hit = True
                if hit:
                    f.status = "resolved"
                    f.resolved_chapter = ch_no
                    break
        self.store.save_foreshadows(fs)

    def _apply_key_characters_arc(self, project, kcs, ch_no):
        """v1.102 把压缩器 key_characters 的 arc（人物线）回写进角色卡 plot_arc。

        空 arc=无未了之事/模型未给：保守不清空旧记录（避免模型偷懒清掉真线）。
        返回回写张数。码字后台链与 finalize 共用同一条落账逻辑。
        """
        arc_written = 0
        name_to_cid = {}
        try:
            for cid, nm, _st in self.store.list_characters():
                if nm and nm not in name_to_cid:
                    name_to_cid[nm] = cid
        except Exception:
            return 0
        for x in kcs:
            if not isinstance(x, dict):
                continue
            arc = str(x.get("arc", "") or "").strip()
            if not arc:
                continue   # 空串不清空旧记录，防误删
            nm = str(x.get("name", "") or "").strip()
            if not nm:
                continue
            cid = name_to_cid.get(nm)
            if not cid:
                for n2, c2 in name_to_cid.items():
                    if nm and (nm in n2 or n2 in nm):
                        cid = c2
                        break
            if not cid:
                continue
            try:
                card, lib = self.store.load_character(cid)
                if card and (arc != (card.plot_arc or "").strip()):
                    # v1.162 用户铁律：人物线全文保存，不再截 200 字
                    card.plot_arc = arc
                    card.version += 1
                    card.updated_chapter = ch_no
                    self.store.save_character(card, lib)
                    arc_written += 1
            except Exception:
                continue
        return arc_written

    def _record_plant(self, project, ch_no, f, existing_texts, fuzzy=False):
        """按双账本规则登记一条新伏笔（v1.101 与 consolidation plant / 正文反扫共用）。

        - 去重：fuzzy=False（主AI安排）同文本不重复埋（沿用旧约定）；
                 fuzzy=True（正文反扫）与已有记录文本互相包含（≥4字）视为重复，不登记；
        - 双账本：f_category 未标明时按「有依托角色且无线名」自动推断为人物伏笔；
        - 人物性质伏笔同步追加进该角色卡 plot_arc；
        - 登记成功后把文本并入 existing_texts（增量去重）。返回新 Foreshadow 或 None。
        """
        text = str(f.get("text", "") or "").strip()
        if not text:
            return None
        for t in existing_texts:
            if not t:
                continue
            dup = (t == text)
            if (not dup) and fuzzy and len(t) >= 4 and len(text) >= 4 \
                    and (t in text or text in t):
                dup = True
            if dup:
                return None
        nf = Foreshadow(text, "plant", str(f.get("target_character", "") or ""))
        nf.planted_chapter = ch_no
        nf.f_category = str(f.get("f_category", "") or "").strip()
        nf.storyline = str(f.get("storyline", "") or "").strip()
        if nf.f_category not in ("event", "character"):
            # 未标明时按依托角色 + 是否给线名推断：有人物且无线名 → 人物伏笔，否则事件
            nf.f_category = ("character"
                             if (nf.target_char and not nf.storyline) else "event")
        rel = f.get("related_chars") or []
        if isinstance(rel, str):
            rel = re.split(r"[，,、;；\s]+", rel)
        nf.related_chars = [str(x).strip() for x in rel if str(x).strip()]
        nf.planted_note = str(f.get("planted_note", "") or "").strip()
        existing_texts.add(text)
        # 人物性质伏笔 → 同步进该角色卡 plot_arc（人物伏笔详录在角色卡）
        if nf.f_category == "character" and nf.target_char:
            self._append_plot_arc_by_name(project, nf.target_char,
                                          "%s（第%d章埋设）" % (text, ch_no))
        return nf

    def _append_plot_arc_by_name(self, project, name, entry):
        """把一条人物伏笔追加进指定角色的 plot_arc（不重复追加；v1.162 起全文保存不截断）。"""
        try:
            for cid, nm, _st in self.store.list_characters():
                if not (nm and name and (nm == name or name in nm or nm in name)):
                    continue
                card, lib = self.store.load_character(cid)
                if not card:
                    continue
                old = (card.plot_arc or "").strip()
                if entry in old:
                    return
                card.plot_arc = ("%s；%s" % (old, entry) if old else entry)
                self.store.save_character(card, lib)
                return
        except Exception:
            pass