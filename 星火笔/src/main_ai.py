# -*- coding: utf-8 -*-
"""主AI：出场决断 / 综合校验与伏笔管理 / 写作 / 审查 / 战后更新 / 卷末衔接 / 卷规划 / 角色生成。"""
import re

import config
import llm
import prompts
from models import CharacterCard, InfoLibrary


def _deai_nearby_n():
    """去AI味/写后校对·前后章节参考数（v1.07 配置 deai_nearby_chapters，0=不看）。

    注意：0 是合法值（关闭 nearby），不能用 `get(...) or 2` 兜底（0 会被 falsy 吞掉变 2）。
    """
    try:
        val = config.load_config().get("deai_nearby_chapters")
        if val is None:
            return 2
        return max(0, int(val))
    except Exception:
        return 2


def _nearby_context(store, chapter, n):
    """前后各 n 章参考文本（标题+梗概+正文节选），供去AI味/校对核对剧情衔接：

    人物状态/地点/时间线/已发生事件须与前后文一致——只作衔接参考，不模仿其文风。
    返回空串表示无需注入（n=0、无前后章或读取失败）。
    """
    if not n or store is None:
        return ""
    idx = getattr(chapter, "index", None)
    if idx is None:
        return ""
    try:
        indices = sorted(store.list_chapter_indices())
    except Exception:
        return ""
    before = [i for i in indices if i < idx][-n:]
    after = [i for i in indices if i > idx][:n]
    if not before and not after:
        return ""
    lines = ["【前后章节参考（核对剧情衔接用：本章人物状态/地点/时间线/已发生事件"
             "必须与前后文一致，不得偏移；仅作衔接核对，不模仿其文风）】"]
    for i in before:
        ch = store.load_chapter(i)
        if ch and (ch.content or "").strip():
            lines.append("·前文·第%d章《%s》%s：%s"
                         % (i, ch.title or "", (ch.brief or "").strip() or "",
                            (ch.content or "").strip().replace("\n", " ")))
    for i in after:
        ch = store.load_chapter(i)
        if ch and (ch.content or "").strip():
            lines.append("·后文·第%d章《%s》%s：%s"
                         % (i, ch.title or "", (ch.brief or "").strip() or "",
                            (ch.content or "").strip().replace("\n", " ")))
    return "\n".join(lines)


def _main_nearby_n():
    """主AI判断（出场决断/综合校验/审查）可读前几章正文数（v1.86 配置 main_recent_chapters，0=不看）。

    注意：0 是合法值（关闭），不能用 `get(...) or n` 兜底（0 会被 falsy 吞掉）。
    """
    try:
        val = config.load_config().get("main_recent_chapters")
        if val is None:
            return 2
        return max(0, int(val))
    except Exception:
        return 2


def _main_prev_context(store, chapter_no, n):
    """主AI判断用·前 N 章回顾（v1.86）：直接给完整正文（v1.106 用户：正文/主AI 就那几章
    直接看全文，不要截断限制——v1.105 前只有最近一章给全文、更早章给结尾800字也一并放开）；
    仅异常超长章（>20000 字）省略中间段防爆。返回空串表示无需注入。"""
    try:
        n = int(n or 0)
    except (TypeError, ValueError):
        n = 0
    if n <= 0 or store is None:
        return ""
    try:
        done = sorted(store.list_chapter_indices())
    except Exception:
        return ""
    tail = [i for i in done if i < int(chapter_no)][-n:]
    if not tail:
        return ""
    lines = []
    for i, idx in enumerate(tail):
        ch = store.load_chapter(idx)
        if ch is None or ch.status != "approved":
            continue
        brief = (ch.brief or "").strip()
        body = (ch.content or "").strip()
        # v1.161 用户铁律：需要读正文的地方一律全文，不再按 >20000 字省略中间段
        excerpt = body
        lines.append("第%d章《%s》：%s%s"
                     % (ch.index, ch.title or "",
                        ("梗概：%s；" % brief) if brief else "",
                        ("正文：\n%s" % excerpt) if excerpt else "（无正文）"))
    if not lines:
        return ""
    return ("\n\n【前 %d 章回顾（主AI判断依据：上一章的结尾状态/悬念钩子/已写下的关键细节"
            "必须延续，人物与物的状态不得凭空丢失或冲突）】\n%s"
            % (len(lines), "\n\n".join(lines)))


def decide_characters(project, store, chapter_no, vol_no, vol_rank, user_directive="",
                      extra_context=""):
    sys, user = prompts.decide_characters(project, store, chapter_no, vol_no, vol_rank)
    if user_directive:
        user = user + "\n【你的临场指示】%s" % user_directive
    if extra_context:
        user = user + "\n【补充的角色档案（你点名召回的名册角色，读完后再决断）】\n%s" % extra_context
    # v1.86 主AI可读前 N 章：决断前先回顾上一章结尾/细节，避免丢钩子与状态
    _prev = _main_prev_context(store, chapter_no, _main_nearby_n())
    if _prev:
        user = user + _prev
    data = llm.chat_json(sys, user, tag="decide_characters", role="main_plot")
    if not isinstance(data, dict):
        data = {}
    cast = []
    _pres = {"onstage", "offscreen", "memory", "mentioned"}
    for c in data.get("characters", []) or []:
        if not isinstance(c, dict):
            continue
        cid = c.get("id", "")
        if cid:
            presence = str(c.get("presence") or "onstage").strip().lower()
            if presence not in _pres:
                presence = "onstage"
            cast.append({"id": cid, "presence": presence,
                         "role_in_scene": c.get("role_in_scene", ""),
                         "notes": c.get("notes", "")})
    data["characters"] = cast
    # v1.228：本章锚点（人物/物件/线索/地点/动作）统一成列表，供引擎做覆盖校验
    anchors = data.get("chapter_anchors") or []
    if isinstance(anchors, dict):
        anchors = [anchors]
    if isinstance(anchors, str):
        anchors = [{"type": "线索", "name": anchors, "carry": "onstage"}]
    norm_anchors = []
    if isinstance(anchors, list):
        for a in anchors[:5]:
            if isinstance(a, dict):
                nm = str(a.get("name") or "").strip()
                if nm:
                    norm_anchors.append({
                        "type": str(a.get("type") or "").strip(),
                        "name": nm,
                        "carry": str(a.get("carry") or "onstage").strip().lower(),
                    })
            elif str(a or "").strip():
                norm_anchors.append({"type": "", "name": str(a).strip(),
                                     "carry": "onstage"})
    data["chapter_anchors"] = norm_anchors
    return data


def consolidate(project, store, chapter_no, scene_focus, inferences,
                new_char_pool_hint="", extra_context="", search_enabled=False,
                kb_prompt=""):
    sys, user = prompts.consolidate(project, store, chapter_no, scene_focus,
                                    inferences, new_char_pool_hint,
                                    extra_context=extra_context,
                                    search_enabled=search_enabled,
                                    kb_prompt=kb_prompt)
    if extra_context:
        user = user + "\n【补充上下文（主AI回顾章节/联网搜索结果）】\n%s" % extra_context
    # v1.86 主AI可读前 N 章：校验主线前先看上一章结尾/细节，防止设定与状态脱节
    _prev = _main_prev_context(store, chapter_no, _main_nearby_n())
    if _prev:
        user = user + _prev
    data = llm.chat_json(sys, user, tag="consolidate", role="main_plot")
    return data if isinstance(data, dict) else {}


def compress_knowledge(project):
    """v1.133 整理主AI知识库（重写压缩，供故事档案页手动触发）。"""
    sys, user = prompts.knowledge_compress_ai(project)
    text = llm.chat_text(sys, user, tag="kb_compress", role="main_note",
                         max_tokens=4000).strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("text"):
            text = text[4:]
    return text.strip()


def compress_note_index(project, store):
    """v1.136 整理主AI笔记库索引（去重、合并、删已完结，供生成页手动触发）。"""
    from models import normalize_note_index
    sys, user = prompts.note_index_ai(project, store)
    data = llm.chat_json(sys, user, tag="note_index", role="main_note", max_tokens=6000)
    items = data.get("items") if isinstance(data, dict) else None
    return normalize_note_index(items or [])


def compress_summary(project, store, recent=8):
    """主AI管理笔记 + 角色归档建议。

    返回 dict：{"note": 管理笔记正文, "archive": [{"id","reason"}, ...]}
    """
    sys, user = prompts.compress_summary(project, store, recent)
    data = llm.chat_json(sys, user, tag="compress_summary", role="main_note")
    return data if isinstance(data, dict) else {}


def write_chapter(project, store, chapter_no, scene_focus, direction, inferences,
                  foreshadow_lines, target_chars, user_feedback="", recent_chapters=3,
                  max_tokens=None, draft="", beats=None, planning_note=None,
                  cliche_watch=None, scene_cards=None, min_chars=None, max_chars=None,
                  arc_note="", ref_samples=None, character_notes=None, revise_base=""):
    sys, user = prompts.write_chapter(project, store, chapter_no, scene_focus,
                                      direction, inferences, foreshadow_lines,
                                      target_chars, recent_chapters=recent_chapters,
                                      draft=draft, beats=beats,
                                      planning_note=planning_note,
                                      cliche_watch=cliche_watch,
                                      scene_cards=scene_cards,
                                      min_chars=min_chars, max_chars=max_chars,
                                      ref_samples=ref_samples,
                                      character_notes=character_notes,
                                      revise_base=revise_base)
    # v1.123 临时细纲（活大纲）注入：覆盖本章的细纲并入正文提示词，
    # 正文AI必须按细纲推进（engine 调用侧已通过 prompts.match_arc_note 计算）
    if arc_note and str(arc_note).strip():
        user = user + "\n\n" + str(arc_note).strip()
    if user_feedback:
        # 审稿/用户明确意见必须能压过主AI原方向里的冲突细节：否则例如主AI写「原件」、
        # 审稿要求改「复印件」时，正文AI会以“遵循上述要求”为由继续保留错误。
        user = user + ("\n【最高优先级修改意见（审稿/用户明确要求；与上述主AI要求冲突时，"
                       "以本意见为准，先逐条落实；未被本意见否定的部分继续遵守上文要求）】\n%s"
                       % user_feedback)
    text = llm.chat_text(sys, user, tag="write_chapter", role="write",
                         max_tokens=max_tokens)
    if not (text or "").strip():
        # 空输出（网关偶发）：给占位标题与提示，交由上层审查/用户处理，不产生空章归档
        return "第%d章" % chapter_no, "（本章内容为空，请凭意见重新生成。）"
    parts = text.split("\n", 1)
    title = parts[0].strip().lstrip("#* ").strip()  # 去 markdown 标题符（## 第N章 → 第N章）
    content = parts[1].strip() if len(parts) > 1 else text.strip()
    if not title or len(title) < 3 or "章" not in title:
        title = "第%d章" % chapter_no
        content = text.strip()
    return title, content


def repair_chapter_must_fix(project, chapter, must_fix=None, feedback="",
                            max_tokens=8000):
    """v1.222：对 must_fix 做定点修复，返回 {"mode","edits","reason"}；失败返回 {}。"""
    try:
        sys, user = prompts.repair_chapter_must_fix(
            project, chapter, must_fix=must_fix, feedback=feedback)
        data = llm.chat_json(sys, user, tag="repair_must_fix", role="write",
                             max_tokens=max_tokens)
        return data if isinstance(data, dict) else {}
    except llm.StopRequested:
        raise
    except Exception:
        return {}


def fix_opening(project, store, chapter, max_tokens=4000, hint=""):
    """v1.156 只修本章开头衔接：返回 {"opening","resume_anchor"}；无上章/失败返回 {}。

    v1.157：hint=主AI审查意见（改哪里、改多少由正文AI判断）。
    """
    try:
        idx = sorted(store.list_chapter_indices())
    except Exception:
        return {}
    before = [i for i in idx if int(i) < int(getattr(chapter, "index", 0) or 0)]
    if not before:
        return {}
    pc = store.load_chapter(before[-1])
    if not pc or not (pc.content or "").strip():
        return {}
    prev_tail = (pc.content or "").strip()[-900:]
    sys, user = prompts.fix_opening(project, chapter, prev_tail,
                                    prev_title=pc.title or "", prev_index=pc.index,
                                    hint=hint)
    data = llm.chat_json(sys, user, tag="fix_opening", role="write",
                         max_tokens=max_tokens)
    return data if isinstance(data, dict) else {}


def extend_chapter(project, chapter_no, content, target_chars, need_chars,
                   direction="", beats=None, max_tokens=None):
    """v1.156 字数不足时续写补足：返回新增正文（不含已有内容）；失败返回 ""。"""
    sys, user = prompts.extend_chapter(project, chapter_no, content, target_chars,
                                       need_chars, direction=direction, beats=beats)
    text = llm.chat_text(sys, user, tag="extend_chapter", role="write",
                         max_tokens=max_tokens or (int(need_chars) * 2 + 2000))
    return (text or "").strip()


def condense_chapter(project, chapter_no, content, low_chars, high_chars,
                     max_tokens=None):
    """v1.156 字数超限时压缩重写：返回压缩后的完整正文；失败返回 ""。"""
    sys, user = prompts.condense_chapter(project, chapter_no, content,
                                        low_chars, high_chars)
    text = llm.chat_text(sys, user, tag="condense_chapter", role="write",
                         max_tokens=max_tokens or (int(high_chars) * 2 + 2000))
    text = (text or "").strip()
    if not text:
        return ""
    # 模型偶尔带出「第N章 标题」行：剥掉，避免标题混进正文
    first, sep, rest = text.partition("\n")
    if sep and len(first) <= 40 and first.strip().startswith(("第", "卷", "#")):
        text = rest.strip()
    return text


def writer_feedback(project, store, chapter, beats=None, arc_note=""):
    """v1.130 正文AI写完后自评本章事件是否写充分，向主AI提后续剧情诉求。

    返回 dict：{event, sufficiency, missing[], requests[], note}；失败返回 {}（不阻断写作）。
    """
    sys, user = prompts.writer_feedback_ai(project, store, chapter, beats=beats,
                                           arc_note=arc_note)
    data = llm.chat_json(sys, user, tag="writer_feedback", role="write")
    return data if isinstance(data, dict) else {}


def review_chapter(project, store, chapter, target_desc, beats=None,
                   direction="", planning_note="", character_notes=None):
    sys, user = prompts.review_chapter(project, store, chapter, target_desc,
                                       beats=beats, direction=direction,
                                       planning_note=planning_note,
                                       character_notes=character_notes)
    # v1.86 主AI可读前 N 章：审查时对照上一章结尾/细节，报前后衔接冲突
    _prev = _main_prev_context(store, chapter.index, _main_nearby_n())
    if _prev:
        user = user + _prev
    try:
        data = llm.chat_json(sys, user, tag="review_chapter", role="review",
                             retries=3)  # 审查单独限制内容重试，失败后走原文回退重写
    except llm.StopRequested:
        raise
    except llm.LLMError as e:
        # 审查 JSON 解析失败不能终止整章/整本：把模型原始审查文本作为
        # 重写意见交回正文AI，由 generate_draft 的审查循环继续处理。
        if "未返回有效 JSON" not in str(e):
            raise
        raw = str(getattr(e, "last_text", "") or "").strip()
        if raw:
            feedback = ("上一轮审查输出不是合法 JSON。以下是模型原始审查内容，"
                        "请逐条核对并修改本章；不要改变已确定的主线方向：\n%s"
                        % raw[:4000])
        else:
            feedback = ("上一轮审查输出格式异常、没有可解析内容。请重写本章："
                        "核对角色年龄/设定锚点、前后动作一致性和未清理的外文残留，"
                        "保持既有主线方向不变。")
        return {
            "approved": False,
            "issues": ["审查输出不是合法 JSON，已按原始审查内容回退重写"],
            "rewrite_feedback": feedback,
            "review_parse_error": str(e)[:300],
        }
    return data if isinstance(data, dict) else {}


def editor_review_chapter(project, store, chapter):
    """AI 编辑审稿：以资深编辑视角通读整章，给全面修改意见（不替代主AI过章审查）。"""
    sys, user = prompts.editor_review(project, store, chapter)
    data = llm.chat_json(sys, user, tag="editor_review", role="review")
    return data if isinstance(data, dict) else {}


def extract_style_points(project, store):
    """从文风样本 + 前几章正文归纳可执行风格要点（用户点「AI 提炼」时调用）。

    返回 3-6 条要点（每条 ≤30 字）；失败返回空列表。
    """
    sys, user = prompts.extract_style_points(project, store)
    data = llm.chat_json(sys, user, tag="extract_style", role="write")
    if not isinstance(data, dict):
        return []
    pts = data.get("points") or []
    out = [str(x).strip()[:30] for x in pts if str(x).strip()]
    return out[:6]


def update_world(project, store, chapter):
    open_fs = store.load_foreshadows()
    # 逾期伏笔在 ID 后附标注（如 abc123⚠逾期18章），让战后更新知道哪些该优先安排回收
    open_ids = []
    for f in open_fs:
        if f.status == "open":
            mark = prompts._overdue_mark(f, project.written_chapters())
            open_ids.append(f.id + ("　" + mark if mark else ""))
    # v1.101 本章主AI安排的伏笔指令文本（正文反扫核对用：正文AI/作者加戏新埋的钩子要登记回来）
    planned = []
    cons = (chapter.reasoning or {}).get("consolidation", {}) or {}
    for f in cons.get("foreshadows", []) or []:
        if isinstance(f, dict) and f.get("f_type") == "plant" \
                and str(f.get("text", "") or "").strip():
            planned.append(str(f["text"]).strip())
    sys, user = prompts.update_after_chapter(project, store, chapter, open_ids,
                                             planned_plants=planned)
    data = llm.chat_json(sys, user, tag="update_world", role="main_note")
    return data if isinstance(data, dict) else {}


def volume_closing(project, store, vol):
    """卷末总结与承接下一卷。返回 {"summary":..., "next":...}（v1.96 结构化，便于后续处理）。"""
    sys, user = prompts.volume_closing(project, store, vol)
    try:
        data = llm.chat_json(sys, user, tag="volume_closing", role="main_note")
        if isinstance(data, dict) and (data.get("summary") or data.get("next")):
            return {"summary": str(data.get("summary") or "").strip(),
                    "next": str(data.get("next") or "").strip()}
    except llm.StopRequested:
        raise
    except llm.LLMError:
        pass
    except Exception:
        pass
    # 兜底：模型没给 JSON 时退回原始文本，engine 按字符串处理
    return llm.chat_text(sys, user, tag="volume_closing", role="main_note")


def plan_story_ai(opening, notes, constraint="", targets=("story", "world", "rules"),
                  main_prompt="", allow_partial=False, style_note="",
                  writer_prompt="", style_context="", on_chunk=None):
    """AI 按用户想法起草故事设定（三块可勾选：story/world/rules）。

    main_prompt（v1.119）：用户的主AI全局提示词（一键成书面板），立项时一并注入，
    保证起草的设定与用户对主AI的总要求一致。
    v1.221：style_note / writer_prompt / style_context 同时注入，立项阶段就与用户的
    文风要点、正文AI风格限定、拆书设计风格保持一致。

    返回 dict：{"story":..., "world":..., "rules":...}（仅含勾选部分；值为草稿文字）。
    """
    sys, user = prompts.plan_story_ai(opening, notes, constraint, targets,
                                      main_prompt=main_prompt,
                                      allow_partial=allow_partial,
                                      style_note=style_note,
                                      writer_prompt=writer_prompt,
                                      style_context=style_context)
    data = llm.chat_json(sys, user, tag="plan_story", role="main_plot",
                         on_chunk=on_chunk)
    if not isinstance(data, dict):
        data = {}
    return data


def _blueprint_check(text, total_chapters=0):
    """v1.228：检查蓝图阶段范围是否完整（存在、顺序、不重叠、覆盖全书）。"""
    rows = []
    for m in re.finditer(r"第\s*(\d+)\s*[—–\-~～至到]\s*(\d+)\s*章", text or ""):
        try:
            a, b = int(m.group(1)), int(m.group(2))
        except ValueError:
            continue
        rows.append((a, b))
    if not rows:
        return False, ["没有任何「第X—Y章」阶段范围"]
    problems = []
    for a, b in rows:
        if a > b:
            problems.append("阶段范围倒置（第%d—%d章）" % (a, b))
    ordered = sorted(rows, key=lambda x: x[0])
    for i in range(1, len(ordered)):
        if ordered[i][0] <= ordered[i - 1][1]:
            problems.append("阶段范围重叠（第%d—%d章 与 第%d—%d章）"
                            % (ordered[i - 1][0], ordered[i - 1][1],
                               ordered[i][0], ordered[i][1]))
    try:
        total = int(total_chapters or 0)
    except (TypeError, ValueError):
        total = 0
    if total > 0:
        if ordered[0][0] > 1:
            problems.append("阶段没有从第1章开始")
        if ordered[-1][1] < total:
            problems.append("阶段只覆盖到第%d章，未覆盖总章数%d章" % (ordered[-1][1], total))
    return (len(problems) == 0), problems


def plan_book_blueprint(project, total_chapters=0):
    """v1.221：立项后生成全书执行蓝图（自然语言），失败返回空串不阻断。"""
    try:
        sys, user = prompts.book_blueprint_ai(project, total_chapters=total_chapters)
        text = (llm.chat_text(sys, user, tag="plan_blueprint", role="main_plot",
                              max_tokens=5000, retries=3) or "").strip()
        # v1.226/1.228：无阶段范围/范围重叠/倒置/未覆盖总章时，带具体问题重写一次
        ok, _problems = _blueprint_check(text, total_chapters)
        if text and not ok:
            try:
                text2 = (llm.chat_text(
                    sys,
                    user + "\n\n【修正要求】上一版蓝图层级有问题：%s。"
                           "请保留原有内容要点重写一版：每个阶段单独一行，用「第X—Y章」"
                           "（阿拉伯数字，如「第16—40章」）标范围，阶段从第1章开始、依次衔接、"
                           "不重叠不倒退，并覆盖到全书第 %s 章；阶段内写清 2-4 个里程碑先后顺序。"
                           % ("；".join(_problems[:4]), total_chapters or "末"),
                    tag="plan_blueprint_fix", role="main_plot",
                    max_tokens=5000, retries=2) or "").strip()
                if text2 and _blueprint_check(text2, total_chapters)[0]:
                    text = text2
                elif text2 and not _blueprint_check(text, total_chapters)[0]:
                    text = text2
            except llm.StopRequested:
                raise
            except Exception:
                pass
        return text
    except llm.StopRequested:
        raise
    except Exception:
        return ""


def revise_story(project, store, targets, user_req, current, constraint="",
                 from_chapter=1):
    """v1.98 故事设定页「AI 辅助·按我的要求修改」：在现有三栏（current dict）基础上，
    按用户要求修改剧情/世界观/特殊规则，输出完整修订版 dict（仅含勾选栏）。

    v1.124 from_chapter>1：只调整/补充第 N 章**之后**的设定（后续剧情发展/世界观补充/
    规则补充），N 之前的已有走向与结构**保持不动**；修改时参考主AI现有记录信息
    （管理笔记/角色档案/后续灵感/项目知识库），保证后续章节规划与已写内容自洽。

    直接受主AI全局提示词（story_main_prompt）+ 拆书风格参考影响（revise_story_ai 用
    main_system(project) 注入）；结果**不落盘**，由 UI 展示供用户截取替换。
    """
    sys, user = prompts.revise_story_ai(project, store, targets, user_req, current,
                                        constraint, from_chapter=from_chapter)
    data = llm.chat_json(sys, user, tag="revise_story", role="main_plot")
    if not isinstance(data, dict):
        data = {}
    return data


def plan_arc_ai(project, store, start, end, user_hint="", existing_arcs=None,
                mode="new"):
    """v1.123 临时细纲（活大纲）：主AI生成/调整第 start~end 章的详细规划。

    - mode="new"：编写新区间细纲（用户提示词可为空：按主线自然推进）；
    - mode="adjust"：按用户提示词调整/重写该区间已有细纲（algo 见 prompts.arc_plan_ai，
      综合固定大纲/笔记/角色/伏笔等现有记录信息决定后续章节内容）。
    返回纯文本细纲（可按区间手动编辑）；失败抛 LLMError，由调用方提示。
    结果不落盘，由 UI 保存进 project.story_arcs。
    """
    sys, user = prompts.arc_plan_ai(project, store, start, end,
                                    user_hint=user_hint,
                                    existing_arcs=existing_arcs, mode=mode)
    text = llm.chat_text(sys, user, tag="plan_arc", role="main_plot",
                         max_tokens=3000)
    return (text or "").strip()


def generate_scene_card(type_name, detail=None):
    """v1.17 AI 一键写作某类型的情景规则卡内容（武打/文斗/见父母装傻充愣等）。

    v1.19 起走「用途分工·情景提示词制作」配置（role=scene_card；未单独指定时跟随通用）。
    v1.23 新增 detail 细节方向（可选，如「偏兵刃近身、狠辣致命」）——注入生成提示词让
    该卡按用户指定的方向设计，留空与原行为完全一致。
    返回纯文本规则（可编辑后入库）；失败抛 LLMError，由调用方提示。
    """
    sys, user = prompts.generate_scene_card_ai(type_name, detail=detail)
    text = llm.chat_text(sys, user, tag="gen_scene_card", role="scene_card",
                         max_tokens=1500)
    return (text or "").strip()


def extract_scene_card(type_name, sample_text):
    """v1.19 根据用户提供的文本，提取某类型情景的规则卡内容。

    与 generate_scene_card 同结构（核心定位+分节+自检清单，字数不限），但规则从参考文本
    的实际写法提炼（不照抄原文）；走「用途分工·情景提示词制作」配置（role=scene_card）。
    v1.20 提取提示词可自定义：config["extract_scene_card_prompt"] 有值用之，None 用内置初始。
    返回纯文本规则（可编辑后入库）；失败抛 LLMError，由调用方提示。
    """
    import config as _cfg120
    prompt = (_cfg120.load_config().get("extract_scene_card_prompt") or "").strip() or None
    sys, user = prompts.extract_scene_card_ai(type_name, sample_text, prompt=prompt)
    text = llm.chat_text(sys, user, tag="extract_scene_card", role="scene_card",
                         max_tokens=2500)
    return (text or "").strip()


def adapt_project_scene_cards(project, cards):
    """v1.42 主AI按本项目正文AI基础文风（story_writer_prompt）适配项目库情景卡。

    保持每张卡的情景内核/卡名/分类不变，只把写法表述调整到契合本项目正文AI基础文风；
    只改项目库、不动总库。返回 {"adapted": [{"name","content"}, ...]}；
    失败抛 LLMError，由调用方提示。
    """
    sys, user = prompts.adapt_project_scene_card_ai(project, cards)
    data = llm.chat_json(sys, user, tag="adapt_scene_cards", role="scene_card")
    return data if isinstance(data, dict) else {}


def plan_title(idea, on_chunk=None):
    """一键成书（v0.54）：AI 为这个故事起一个书名。

    返回书名（去掉引号/多余空白）；没起成返回空串，由调用方生成临时名并提示。
    v1.97 修复「AI 新书」谜案：LLM 失败不再在此处静默吞掉——直接上抛给调用方
    打印真实原因；另外模型常把书名连同解释一起输出（超过 12 字被判空），
    这里先尝试从《》或首个片段里提取书名，再不行才判空。
    """
    idea = (idea or "").strip()
    # v1.221：不预设网文/文学；先判断作品气质，再选对应取名方法，不把标签直给当唯一标准。
    sys = (
        "你是小说书名设计师。先判断这本书的气质类型，再选择匹配的取名方法："
        "面向平台的类型小说（网文向）重钩子与辨识度；文学/严肃/情感/悬疑向重意象、余味与人物命运。"
        "用户想法里明确点名要的风格/关键词最高优先。\n"
        "【可选方法（按作品类型选，不强行混用）】\n"
        "1. 类型/卖点向：让读者一眼看出题材或核心冲突，但必须落在本书独有组合上；"
        "可用「标签：具体钩子」结构；\n"
        "2. 核心梗/反差向：浓缩全书最抓人的冲突、处境或身份反差（如《我不是戏神》"
        "《都重生了才告诉我全家是反派》）；\n"
        "3. 人物/命运向：用具体身份、处境或人物称谓立住故事（如《许三观卖血记》《活着》），"
        "不要只做姓名拆字拼接，也不要写成空泛的《XX传》；\n"
        "4. 意象/寓意向：用具体意象或场景承载主题（如《梅雨夜的钢琴声》《天渊》），"
        "字少、有记忆点、留白，但不等于只用抽象大词；\n"
        "5. 能力/结果承诺：升级流/系统流可用「能力+结果」句式，必须具体，不夸大正文兑现不了的东西。\n"
        "【取名底线】\n"
        "1. 禁止把题材标签本身当书名：不得只叫《高武》《都市》《修仙》《系统》《重生》"
        "《穿越》《赘婿》这类品类词，也不得用「标签+世界/时代/之X」的空壳；\n"
        "2. 禁止万能模板词作为书名唯一核心：穷小子/少年/悟道/崛起/逆袭/无敌/至尊/战神/大佬等；\n"
        "3. 可替换性检验：把书名套到另一本同题材同类型作品上是否同样成立？成立就淘汰，"
        "内部先列 8 个候选逐一检验，再选唯一最佳；\n"
        "4. 书名必须和故事/正文对得上，不夸大承诺；篇幅随作品气质："
        "网文向尽量 12 字以内，文学/悬疑向可 2~10 字，不硬套同一长度。\n"
        "【输出格式】直接给 **5 个候选书名**，每行一个、按推荐顺序排列"
        "（第一行是你最推荐的），不要编号、不要引号、不要解释；每个候选都必须通过上面的"
        "可替换性检验。程序会淘汰品类词/万能模板后取第一个合格的，所以别浪费行数写"
        "《高武》《穷小子悟道》这类不合格项。\n"
    )
    user = "【小说想法】%s" % (idea or "（未提供，请按想法判断作品气质后起一个有记忆点的书名）")
    # v1.151 单候选靠提示词压不住品类词（商汤实测仍只回《高武》）：
    # 让模型给 5 个候选，本地硬校验淘汰品类词/万能模板/过短，再取第一个合格；
    # 全不合格时带反馈重取一次。
    import re as _re
    _BANNED_EXACT = {
        "高武", "都市", "修仙", "系统", "重生", "穿越", "赘婿", "战神", "大佬",
        "高武世界", "现代高武", "都市高武", "都市之高武", "高武时代",
        "穷小子悟道", "少年崛起", "逆袭之路", "无敌之路", "战神归来", "至尊归来",
        "高手在都市", "都市之巅",
    }
    _BANNED_RE = _re.compile(
        r"^(?:高武|都市|修仙|重生|穿越|赘婿|系统|战神|少年|穷小子|无敌|至尊)"
        r"(?:世界|时代|之[^，。！？]{0,6})?$")

    def _clean_title(x):
        x = str(x or "").strip().strip('"\'“”《》').strip()
        # 只剥行首编号（1. / 一、 / - / ·），别把书名开头的「一」当编号剥掉
        x = _re.sub(r"^\s*(?:\d{1,2}[.、)）]|[一二三四五六七八九十]{1,2}、|[-*·])\s*", "", x)
        x = _re.sub(r"^书名\s*[:：]\s*", "", x).strip()
        m = _re.search(r"[《]([^《》]{2,30})[》]", x)
        if m:
            x = m.group(1).strip()
        return x

    def _valid_title(x):
        if not x or len(x) < 2 or len(x) > 16:
            return False
        if x in _BANNED_EXACT or _BANNED_RE.match(x):
            return False
        _rest = x
        for w in ("高武", "都市", "修仙", "系统", "重生", "穿越", "赘婿", "穷小子", "少年",
                  "悟道", "崛起", "逆袭", "无敌", "至尊", "战神", "大佬", "世界", "时代", "之路"):
            _rest = _rest.replace(w, "")
        _rest = _re.sub(r"[\s的之：:，。！？·\-]+", "", _rest)
        return len(_rest) >= 2

    def _candidates(text):
        out = []
        for ln in str(text or "").splitlines():
            if not ln.strip():
                continue
            t = _clean_title(ln)
            if t and t not in out:
                out.append(t)
        return out

    title = ""
    raw = ""
    feedback = ""
    for _try in range(2):
        _user = user if not feedback else (
            user + "\n\n【上一次的候选全部不合格】%s\n它们只是题材标签或万能模板，不是这本书的书名。"
                   "请重新给 5 个候选，每个都要含本书独有的钩子/处境/矛盾，且能通过可替换性检验。"
                   % feedback)
        raw = llm.chat_text(sys, _user, tag="plan_title", role="main_plot",
                            on_chunk=on_chunk)
        cands = _candidates(raw)
        for c in cands:
            if _valid_title(c):
                return c
        feedback = "、".join("《%s》" % c for c in cands[:5]) or "（无有效候选）"
    # 两次都不合格：宁可返回原候选第一个，也不返回空（由调用方决定是否改）
    cands = _candidates(raw)
    return cands[0] if cands else ""


def retitle_one(project, old_title, content, used_titles, profile=None):
    """v1.155 章节标题查重：与已有章节重复时，按本章内容重起一个不重复的。

    返回新标题；失败/仍重复返回空串（调用方兜底）。只输出标题本身。
    """
    import re as _re
    used = [str(x).strip() for x in (used_titles or []) if str(x).strip()]
    sys = (
        "你是小说章节标题编辑。给指定的一章重新起标题，要求：\n"
        "1. 必须贴合这一章实际发生的事（冲突/转折/动作/悬念），不写空泛主题词；\n"
        "2. **不得与已有章节标题重复**（含同义换字、只差标点）；\n"
        "3. 一般 2~10 字；只输出 5 个候选，每行一个，不要编号/引号/解释，最推荐的放第一行。"
    )
    user = ("【已有章节标题（不得重复）】%s\n\n【原标题（已重复，不要再用）】%s\n\n"
            "【本章正文】%s"
            % ("、".join(used[-60:]) or "（无）", old_title or "",
               (content or "")))
    raw = llm.chat_text(sys, user, tag="retitle_one", role="main_plot", profile=profile)
    for ln in str(raw or "").splitlines():
        t = str(ln).strip().strip('"\'“”《》').strip()
        t = _re.sub(r"^\s*(?:\d{1,2}[.、)）]|[一二三四五六七八九十]{1,2}、|[-*·])\s*", "", t)
        t = _re.sub(r"^第\s*\d+\s*章\s*", "", t).strip()
        if not t or len(t) > 16:
            continue
        if t in used or t == old_title:
            continue
        return t
    return ""


def _fallback_title(idea):
    """v1.97 起名失败时的临时名：从想法里抽几个关键词（民国/黑道/重生…），
    不再产出「AI 新书」这种莫名其妙的占位名。"""
    import re as _re
    seg = _re.sub(r"[^\u4e00-\u9fffA-Za-z0-9]", "", idea or "")
    if len(seg) >= 2:
        return seg[:8]
    return "未命名小说"


def extract_chapter_hint(text):
    """从想法/要求文本里提取用户明确写出的章数要求（如「不低于120章」「约80章」）。

    返回 (n, label)：n 为数字（当全书下限用），label 为原话片段（进提示词让 AI 严格遵循）；
    没找到返回 (None, "")。只认阿拉伯数字 + 限定词，避免把「每章3000字」「第5章」
    这类无关数字误判成章数要求。
    """
    if not text:
        return None, ""
    t = re.sub(r"\s+", "", str(text))
    pats = [
        (r"(?:不低于|至少|最少|不少于|不能低于|不得少于)(\d{1,4})章", "min"),
        (r"(?:共|总|全书|计划|目标|打算|准备|想|要|约|大概|大约)(?:写|出|更)?(\d{1,4})章", "min"),
        (r"(\d{1,4})章(?:左右|上下|起步|以上|出头)", "min"),
    ]
    for pat, _kind in pats:
        m = re.search(pat, t)
        if m:
            return int(m.group(1)), m.group(0)
    return None, ""


def plan_chapters(idea, story="", world="", rules="", author_constraint="",
                  default=30, lo=1, hi=3000):
    """v1.73 一键成书「AI 自动判断章节数」：AI 按想法+设定判断全书合理总章数。

    返回 clamp 后的 int；AI 调用失败返回 default（不阻塞成书流程）。
    story/world/rules：plan_story_ai 已起草的三栏设定（草案，AI 据此判断篇幅）；
    author_constraint：用户想法/约束里已给数字时优先遵循（提示词层处理）。
    v1.80 加固：
    · 想法/约束里写了明确章数（如「不低于120章」）→ 提示词里作为硬性要求注入，
      并且该数字是全书章数的底线（AI 判断只可上浮、不可低于——用户明说过的数要兑现）；
    · AI 判断失败时回退到「想法里写的数字」，而不是面板默认值（此前失败就按默认小数值
      走，用户看到的全是没考虑他想法的结果）。
    """
    hint_n, hint_label = extract_chapter_hint(idea)
    if hint_n is None:
        hint_n, hint_label = extract_chapter_hint(author_constraint)
    # v1.221：面板给定 total 时，player constraint 会带上“本书共 N 章”；
    # extract_chapter_hint 找不到时也把面板数字当默认底线（见调用方）。


    def _clamp(n):
        return max(lo, min(hi, int(n)))

    try:
        import config as _cfg173
        _cfg173.load_config()  # 保持与其它环节一致的现读配置习惯
        req = hint_label or (author_constraint or "").strip()
        sys, user = prompts.plan_chapters_ai(
            idea, story=story, world=world, rules=rules,
            author_constraint=req)
        data = llm.chat_json(sys, user, tag="plan_chapters", role="main_plot")
        if isinstance(data, dict):
            try:
                n = int(data.get("chapters") or 0)
            except (TypeError, ValueError):
                n = 0
            if n > 0:
                n = _clamp(n)
                if hint_n is not None and n < hint_n:
                    n = _clamp(hint_n)  # 用户明说「不低于 N 章」→ 只可上浮
                return n
    except llm.StopRequested:
        raise  # v1.71 停止红线：用户停止必须优先传播，不能被 LLMError 兜底吞掉
    except llm.LLMError:
        pass
    except Exception:
        pass
    if hint_n is not None:
        return _clamp(hint_n)  # AI 判断失败：用户想法里写的数优先于默认值
    return int(default)


def generate_character_ai(description, project, store, simple=False):
    sys, user = prompts.generate_character_ai(description, project, store, simple=simple)
    data = llm.chat_json(sys, user, tag="gen_character", role="main_char")
    return data if isinstance(data, dict) else {}


def rewrite_section_text(field_label, full_text, feedback,
                         context="", main_prompt="", on_chunk=None):
    """v1.207：整栏流式重写（纯文本，不走 JSON/不循环解析重试）。"""
    sys, user = prompts.rewrite_section_plan(
        field_label, full_text, feedback, context=context, main_prompt=main_prompt)
    out = llm.chat_text(sys, user, tag="plan_section_rewrite",
                        role="main_plot", on_chunk=on_chunk, retries=3)
    text = str(out or "").strip()
    if text.startswith("```") and text.endswith("```"):
        text = text.strip("`").strip()
    if not text:
        raise llm.LLMError("整栏重写返回空内容。")
    return text


def rewrite_selected_text(field_label, full_text, selected_text, feedback,
                          context="", main_prompt="", on_chunk=None):
    """v1.204：只改写选中的一段文字（流式），返回替换片段。"""
    sys, user = prompts.rewrite_selected_plan(
        field_label, full_text, selected_text, feedback,
        context=context, main_prompt=main_prompt)
    out = llm.chat_text(sys, user, tag="plan_selection_rewrite",
                        role="main_plot", on_chunk=on_chunk, retries=3)
    text = str(out or "").strip()
    if text.startswith("```") and text.endswith("```"):
        text = text.strip("`").strip()
    if not text:
        raise llm.LLMError("选中片段改写返回空内容。")
    return text


def plan_cast_list(description, project, store):
    """v1.201：先出轻量角色清单；完整卡由调用方逐个生成并立即落库。"""
    sys, user = prompts.plan_cast_list(description, project, store)
    data = llm.chat_json(sys, user, tag="plan_cast", role="main_char")
    chars = data.get("characters") if isinstance(data, dict) else data
    out = []
    seen = set()
    for c in (chars or []):
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or "").strip()
        if not name:
            continue
        key = name.replace(" ", "")
        if key in seen:
            continue
        seen.add(key)
        out.append({"name": name,
                    "role": str(c.get("role") or "").strip(),
                    "hint": str(c.get("hint") or "").strip()})
    return out[:8]


def generate_batch_roles(description, project, store):
    """AI 按自然语言需求批量生成角色卡，返回 [角色dict, ...]（只立形象）。

    v1.99 修「B 缺失 + A 重复」：不再静默丢弃缺 name 的条目——模型给出缺姓名的角色
    视为不合格，抛 ValueError 让调用方显式提示重试；防重由落库入口
    save_generated_character（同名查重/复用）统一负责。
    """
    sys, user = prompts.generate_batch_roles(description, project, store)
    data = llm.chat_json(sys, user, tag="gen_batch_roles", role="main_char")
    if isinstance(data, list):
        chars = data
    elif isinstance(data, dict):
        chars = data.get("characters") or []
    else:
        chars = []
    out = []
    dropped = 0
    for c in chars:
        if isinstance(c, dict) and (str(c.get("name") or "")).strip():
            out.append(c)
        else:
            dropped += 1  # 缺姓名/格式异常：不再静默吞，交给调用方提示
    if dropped:
        raise ValueError("批量拆解出 %d 条缺少姓名的角色（模型可能没给全），"
                         "已丢弃请重试，或把要生成的角色列得更明确。" % dropped)
    return out


def deai_audit(project, store, chapter, rules=""):
    """去AI味·整体审查：先通读整章找出所有 AI 味问题位置，再交给 deai_chapter 处理。

    返回问题清单 [{"quote","problem","suggest"},...]；解析失败时返回 []（降级为不审查直接处理）。
    前后章节参考（v1.07 配置 deai_nearby_chapters）：同注入，审查时报出与前后文衔接冲突处。
    """
    nearby = _nearby_context(store, chapter, _deai_nearby_n())
    sys, user = prompts.deai_audit(project, chapter, rules, nearby_text=nearby)
    try:
        data = llm.chat_json(sys, user, tag="deai_audit", role="deai")
    except llm.StopRequested:
        raise
    except llm.LLMError:
        return []
    issues = []
    if isinstance(data, dict):
        items = data.get("issues")
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict) and str(it.get("quote") or "").strip():
                    issues.append(it)
    return issues


def deai_chapter(project, store, chapter, mode="clean", rules="", selected_text="", directive="",
                 audit_issues=None, style_ref="", revise_note=""):
    """对已生成章节做去AI味润色（不改剧情）。

    mode: clean（按规则清洗）/ replace（句式词形替换）/ rewrite（整章或局部重写）。
    audit_issues：可选，整体审查发现的问题清单（main_ai.deai_audit 产出），注入处理提示词，
    让清洗/替换/重写优先覆盖审查命中的位置。
    style_ref：v1.02 参考文风样本（可选，全局「去AI味」配置）——v1.07 起支持多段不同情景笔调
    （打斗/文斗/日常/情绪酝酿等），去AI味时按原文所处情景取对应笔调模仿其语感句式，不抄内容。
    revise_note：v1.04 自动去AI味上一轮验收未达标的反馈（可选）——本轮重写必须修正的点，注入提示词。
    返回润色后的整章完整正文。模型取自「用途分工·去AI味」（未指定则用通用/当前）。
    """
    nearby = _nearby_context(store, chapter, _deai_nearby_n())
    sys, user = prompts.deai_chapter(project, chapter, mode, rules, selected_text, directive,
                                     audit_issues=audit_issues, style_ref=style_ref,
                                     revise_note=revise_note, nearby_text=nearby)
    # 去AI味输出约等于整章长度，给足 16000（仍受用户设置收敛），避免超大 max_tokens 烧限流配额
    return llm.chat_text(sys, user, tag="deai_%s" % mode, role="deai",
                         max_tokens=16000).strip()


def _deai_verify(project, store, chapter, original, polished, rules, style_ref):
    """去AI味·自动验收（chat_json）：返回 {"style_score":0-100|None,"style_issues":str,
    "plot_same":bool|None,"plot_issue":str}。LLM 验收失败时相关字段为 None，由判定方降级处理
    （不因验收调用失败卡死工作流；StopRequested 照常传播不吞）。
    前后章节参考（v1.07）：验收另核润色稿与前后文衔接一致（人物状态/地点/时间线不偏移）。"""
    nearby = _nearby_context(store, chapter, _deai_nearby_n())
    sys, user = prompts.deai_verify(project, chapter, original, polished, rules, style_ref,
                                    nearby_text=nearby)
    try:
        data = llm.chat_json(sys, user, tag="deai_verify", role="deai", think_role="deai")
    except llm.StopRequested:
        raise
    except llm.LLMError:
        return {"style_score": None, "style_issues": "", "plot_same": None, "plot_issue": ""}
    out = {"style_score": None, "style_issues": "", "plot_same": None, "plot_issue": ""}
    if isinstance(data, dict):
        try:
            out["style_score"] = max(0.0, min(100.0, float(data.get("style_score"))))
        except Exception:
            pass
        out["style_issues"] = str(data.get("style_issues") or "").strip()
        ps = data.get("plot_same")
        out["plot_same"] = bool(ps) if isinstance(ps, bool) else None
        out["plot_issue"] = str(data.get("plot_issue") or "").strip()
    return out


def _deai_metrics(original, polished, style_ref, verify, evaluator):
    """自动去AI味验收合成：文风得分（有参考样本=0.4×TFIDF(稿,样本)+0.6×LLM 契合度，
    与文风校对 v0.64 同一套混合权重；无参考样本=LLM 去AI味完成度）、字数差（字）、剧情一致性。

    返回 (final, tfidf, diff_chars, plot_ok, verify_ok)：
    final=合成文风得分；tfidf=字符 bigram TFIDF 相似度(有样本时有效)；
    diff_chars=字数差（|润色稿-原文| 字符数，v1.05 起按字判容差，与正文写作 ±500 标准一致）；
    plot_ok=剧情是否一致（验收未返回判定时视为通过，不误伤）；verify_ok=验收调用是否有效。"""
    ln_o = len(original or "")
    ln_p = len(polished or "")
    diff_chars = abs(ln_p - ln_o)
    style_score = verify.get("style_score")
    tfidf = 0.0
    ref = (style_ref or "").strip()
    if ref:
        tfidf = evaluator.tfidf_cosine((polished or ""), ref) * 100.0
        final = 0.4 * tfidf + 0.6 * (style_score if style_score is not None else 50.0)
    else:
        final = style_score if style_score is not None else 50.0
    verify_ok = style_score is not None
    plot_ok = True if verify.get("plot_same") is None else bool(verify.get("plot_same"))
    return round(final, 1), round(tfidf, 1), diff_chars, plot_ok, verify_ok


def deai_auto_workflow(project, store, chapters, rules="", style_ref="",
                       threshold=80.0, max_rounds=3, length_tol=500,
                       stop_check=None, log=None):
    """v1.04 一键自动去AI味（v1.05 修订）：结合文风校对的「评分→优化→达标自动通过」验收循环。

    逐章执行：整体审查 → 改写（rewrite，带审查问题/参考样本/上轮反馈）→ 自动验收
    （文风契合度 + 剧情一致性 + 字数容差[字，默认±500 与正文写作一致]）；
    **每章从已跑轮次中选评分最高的一轮作为成果**：它三项全过（达标）→ 自动用该轮稿合并回原文
    （旧稿自动备份草稿箱可恢复）——**不是直接用最后一轮**；若最高分轮仍不达标 → 保留原文不合并，
    结束报告给"最高 X 分（第 N 轮）"；未达标则把验收反馈注入下一轮重写，直到达标或达到最大轮次。

    yield (kind, data)：
      ("chapter_start", {"chapter","title","total"})
      ("round_done", {"chapter","round","score","tfidf","diff(字)","plot_ok","length_ok",
                      "verify_ok","passed","style_issues","plot_issue"})
      ("chapter_done", {"chapter","rounds","score","best_round"})   # 达标并已用最高分达标轮自动合并
      ("chapter_fail", {"chapter","rounds","score","best_round","reason"})
    """
    from style_extract import SimilarityEvaluator
    evaluator = SimilarityEvaluator()
    for i, idx in enumerate(chapters, 1):
        ch = store.load_chapter(idx)
        if ch is None:
            yield ("chapter_fail", {"chapter": idx, "rounds": 0, "score": 0.0,
                                    "best_round": 0, "reason": "章节缺失"})
            continue
        original = (ch.content or "").strip()
        if not original:
            yield ("chapter_fail", {"chapter": idx, "rounds": 0, "score": 0.0,
                                    "best_round": 0, "reason": "章节正文为空"})
            continue
        yield ("chapter_start", {"chapter": idx, "title": ch.title or "",
                                 "total": len(chapters)})
        if stop_check and stop_check():
            raise llm.StopRequested("已停止")
        # ① 整体审查定位 AI 味问题位置（失败静默降级为不审查）
        issues = []
        try:
            issues = deai_audit(project, store, ch, rules) or []
        except llm.StopRequested:
            raise
        except Exception:
            issues = []
        best = {"score": 0.0, "rounds": 0}
        rounds_log = []      # 每轮 {"score","polished","passed"}，章节结束时取最高分轮
        revise_note = ""
        for r in range(1, max(1, int(max_rounds)) + 1):
            if stop_check and stop_check():
                raise llm.StopRequested("已停止")
            # ② 改写（第一轮无反馈；后续轮带上一轮验收反馈）
            try:
                polished = deai_chapter(project, store, ch, mode="rewrite", rules=rules,
                                        audit_issues=issues, style_ref=style_ref,
                                        revise_note=revise_note)
            except llm.StopRequested:
                raise
            except Exception as e:
                best = {"score": 0.0, "rounds": r, "reason": "改写失败：%s" % e}
                break
            if not (polished or "").strip():
                best = {"score": 0.0, "rounds": r, "reason": "模型未返回有效内容"}
                break
            # ③ 自动验收（文风契合度 + 剧情一致性 + 字数容差）
            verify = _deai_verify(project, store, ch, original, polished, rules, style_ref)
            final, tfidf, diff_chars, plot_ok, verify_ok = _deai_metrics(
                original, polished, style_ref, verify, evaluator)
            length_ok = diff_chars <= float(length_tol)
            passed = final >= float(threshold) and plot_ok and length_ok
            yield ("round_done", {"chapter": idx, "round": r, "score": final,
                                  "tfidf": tfidf, "diff": diff_chars, "plot_ok": plot_ok,
                                  "length_ok": length_ok, "verify_ok": verify_ok,
                                  "passed": passed,
                                  "style_issues": verify.get("style_issues", ""),
                                  "plot_issue": verify.get("plot_issue", "")})
            rounds_log.append({"score": final, "polished": polished, "passed": passed,
                               "round": r})
            best = {"score": final, "rounds": r, "passed": False}
            if passed:
                best = {"score": final, "rounds": r, "passed": True}
                break
            # ④ 未达标：组验收反馈注入下一轮重写
            parts = ["上一轮去AI味未达标（阈值 %s，得分 %s）。本轮必须修正以下问题："
                     % (threshold, final)]
            if not verify_ok:
                parts.append("- 自动验收调用失败/未返回有效评分，请严格按照【任务】要求做整章去AI味重写。")
            if not plot_ok:
                parts.append("- 剧情一致性不通过：%s（把改动的剧情/对话含义/人物行为/"
                             "事实信息/结局逐字改回原文，只保留文字润色）"
                             % (verify.get("plot_issue") or "有剧情变动"))
            if not length_ok:
                parts.append("- 字数差 %d 字超出容差 %d 字（当前原文 %d 字）：把篇幅改回接近原文"
                             % (diff_chars, length_tol, len(original)))
            if (style_ref or "").strip():
                parts.append("- 文风契合度不足（TFIDF %.0f）：往【参考文风样本】的语感/句式/节奏上再靠近"
                             % tfidf)
            si = (verify.get("style_issues") or "").strip()
            if si:
                parts.append("- 文风问题：%s" % si)
            revise_note = "\n".join(parts)
        if best.get("reason"):
            yield ("chapter_fail", {"chapter": idx, "rounds": best.get("rounds", 0),
                                    "score": best.get("score", 0.0),
                                    "best_round": best.get("rounds", 0),
                                    "reason": best["reason"]})
            continue
        # ⑤ 从已跑轮次中选评分最高者作为该章成果（达标轮里取最高分；不达标轮里也取最高分供报告）
        best_item = max(rounds_log, key=lambda x: x["score"]) if rounds_log else None
        if best_item is None:
            yield ("chapter_fail", {"chapter": idx, "rounds": best["rounds"], "score": 0.0,
                                    "best_round": 0, "reason": "无有效轮次结果"})
            continue
        best_passed = max((it for it in rounds_log if it["passed"]),
                          key=lambda x: x["score"], default=None)
        if best_passed is not None:
            # ⑥ 达标 → 用**评分最高的达标轮**自动合并回原文（不是最后一轮；写回前自动备份草稿箱）
            try:
                import engine as _engine_mod
                eng = _engine_mod.NovelEngine(store, log or (lambda _k, _m: None))
                ok = eng.apply_deai(project, idx, best_passed["polished"])
            except llm.StopRequested:
                raise
            except Exception:
                ok = False
            if ok:
                yield ("chapter_done", {"chapter": idx, "rounds": best["rounds"],
                                        "score": best_passed["score"],
                                        "best_round": best_passed["round"]})
            else:
                yield ("chapter_fail", {"chapter": idx, "rounds": best["rounds"],
                                        "score": best_passed["score"],
                                        "best_round": best_passed["round"],
                                        "reason": "自动合并回原文失败"})
        else:
            yield ("chapter_fail", {"chapter": idx, "rounds": best["rounds"],
                                    "score": best_item["score"],
                                    "best_round": best_item["round"],
                                    "reason": "轮次耗尽仍未达标"})


def retitle_chapters(project, store, start, end, with_content=True):
    """批量重新设计第 start~end 章标题（v1.01；v1.82 默认读**完整正文**）：
    勾选「让 AI 阅读章节正文后命名」= 每章附完整正文给 AI 依据全章内容取题
    （异常超长章给开头+结尾）；with_content=False = 只按梗概/原标题取题（省 token）。
    返回 (成功数, 失败数)。
    """
    sys, user = prompts.retitle_chapters(project, store, start, end,
                                         with_content=with_content)
    data = llm.chat_json(sys, user, tag="retitle_chapters", role="write",
                         think_role="write", timeout=180)
    if not isinstance(data, dict):
        data = {}
    titles = {}
    for t in (data.get("titles") or []):
        try:
            titles[int(t.get("chapter"))] = str(t.get("title") or "").strip()
        except Exception:
            continue
    ok = fail = 0
    for i in range(int(start), int(end) + 1):
        ch = store.load_chapter(i)
        if ch is None:
            continue
        nt = titles.get(i)
        if nt:
            ch.title = nt
            store.save_chapter(ch)
            ok += 1
        else:
            fail += 1
    return ok, fail


def _parse_proofread_text(raw):
    """v1.226：解析纯文本校对结果（弱模型友好，避免整章正文塞进 JSON 转义）。
    兼容旧 JSON 输出；标记缺失/内容为空返回 {}。"""
    raw = (raw or "").strip()
    if not raw:
        return {}
    if raw.startswith("```"):
        raw = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", raw)
        raw = re.sub(r"\s*```\s*$", "", raw)
    # 兼容模型仍输出旧 JSON 的情况
    if raw.lstrip().startswith("{") or '"content"' in raw[:3000]:
        try:
            data = llm.extract_json(raw)
        except Exception:
            data = None
        if isinstance(data, dict):
            content = str(data.get("content") or "").strip()
            if content:
                notes = data.get("notes") or []
                if not isinstance(notes, list):
                    notes = [str(notes)] if str(notes).strip() else []
                return {"content": content,
                        "notes": [str(n) for n in notes if str(n).strip()],
                        "ai_grade": data.get("ai_grade"),
                        "ai_hits": data.get("ai_hits")}
    # v1.228：优先解析不易与正文冲突的标记；兼容旧版【】标记
    m = re.search(
        r"<<<XH_BODY>>>\s*\n?(.*?)(?=\n\s*(?:<<<XH_NOTES>>>|<<<XH_GRADE>>>|<<<XH_HITS>>>)|\Z)",
        raw, re.S)
    if not m:
        m = re.search(
            r"【修正后正文】\s*\n?(.*?)(?=\n\s*【(?:修改说明|校对说明|AI八股分级|AI八股命中)】|\Z)",
            raw, re.S)
    if not m:
        return {}
    content = m.group(1).strip()
    if content.startswith("```"):
        content = re.sub(r"^```[a-zA-Z0-9_-]*\s*\n?", "", content)
        content = re.sub(r"\n?```\s*$", "", content).strip()
    if not content:
        return {}
    notes = []
    mn = re.search(r"<<<XH_NOTES>>>\s*\n?(.*?)(?=\n\s*(?:<<<XH_GRADE>>>|<<<XH_HITS>>>)|\Z)", raw, re.S)
    if not mn:
        mn = re.search(r"【(?:修改说明|校对说明)】\s*\n?(.*?)(?=\n\s*【AI八股|\Z)", raw, re.S)
    if mn:
        for line in mn.group(1).splitlines():
            line = line.strip()
            if not line or line in ("无", "无。"):
                continue
            line = re.sub(r"^(?:[0-9]+[.、)]|[-*·])\s*", "", line).strip()
            if line and line not in ("无", "无。"):
                notes.append(line)
    grade = None
    mh = re.search(r"(?:<<<XH_GRADE>>>\s*|【AI八股分级】\s*)([轻中重无])", raw)
    if mh:
        grade = mh.group(1)
    hits = None
    mi = re.search(r"(?:<<<XH_HITS>>>\s*|【AI八股命中】\s*)(\d+)", raw)
    if mi:
        try:
            hits = int(mi.group(1))
        except ValueError:
            hits = None
    return {"content": content, "notes": notes,
            "ai_grade": grade, "ai_hits": hits}


def proofread_chapter(project, store, chapter, rules="", max_tokens=None):
    """写后校对：正文AI完稿后、主AI审查前，由校对AI只改文本（描写/用词/语句/修辞），不改剧情。

    前后章节参考（v1.07 配置 deai_nearby_chapters）：校对时核对本章与前后文衔接
    （人物状态/地点/时间线/事件连续性），防剧情偏移。
    返回 {"content": 修正后完整正文, "notes": [修改说明...]}；解析失败或内容为空时返回 {}，
    由调用方兜底保留原文（校对环节失败不阻断生成）。
    """
    nearby = _nearby_context(store, chapter, _deai_nearby_n())
    sys, user = prompts.proofread_chapter(project, store, chapter, rules, nearby_text=nearby)
    # v1.104 内层 URL 级重试交回外层（engine 写后校对循环按设置页 retry_times 控制），
    # 避免嵌套重试平方，且让设置对「总重试次数」真正生效
    # v1.226：改为纯文本输出（【修正后正文】/【修改说明】），不再把整章塞进 JSON 字符串
    raw = llm.chat_text(sys, user, tag="proofread", role="write",
                        max_tokens=max_tokens, retries=1)
    return _parse_proofread_text(raw)


def polish_paragraph(project, text, mode="polish", style_ref="", directive="",
                     store=None, ctx_style=None, ctx_notes=None, ctx_rp=None):
    """AI 段落工具（v0.53 双端）：对选中文本就地润色。

    mode: polish（文笔润色）/ expand（扩写）/ shorten（精简）/ deai（去AI味）。
    style_ref：v1.02 参考文风样本（可选，全局「去AI味」配置）——处理时模仿其语感句式，不抄内容。
    directive：v1.67 用户附加要求（可选）——优先级最高，必须在结果中落实（如"缩写成一半"）。
    store：v1.68 传当前项目 store 时启用「涉及人物读取推理」（读角色卡按人设写）。
    ctx_style/ctx_notes/ctx_rp：v1.68 上下文开关（None=现读 config 的 tool_ctx_* 键，
          默认全开；需要省 token 时设置页可关）。
    返回处理后的段落文本；模型失败抛 LLMError，由调用方提示。
    """
    import config as _cfg168
    _cfg = _cfg168.load_config()
    if ctx_style is None:
        ctx_style = bool(_cfg.get("tool_ctx_style", True))
    if ctx_notes is None:
        ctx_notes = bool(_cfg.get("tool_ctx_notes", True))
    if ctx_rp is None:
        ctx_rp = bool(_cfg.get("tool_ctx_rp", True))
    sys, user = prompts.polish_paragraph(
        project, text, mode, style_ref=style_ref, directive=directive,
        ctx_style=ctx_style, ctx_notes=ctx_notes, ctx_rp=ctx_rp, store=store)
    # v1.68 后半程：设置页「码字AI（续写/段落工具）」指定了 API 配置就用它（未指定跟随正文写作）
    tool_prof = str((_cfg.get("role_profiles") or {}).get("write_tool") or "").strip() or None
    return llm.chat_text(sys, user, tag="polish_%s" % mode, role="write",
                         profile=tool_prof, max_tokens=4000).strip()


def classify_characters(project, store):
    """AI 自动给全部角色分类（主要角色/配角/NPC/反派…）。

    返回 {角色名: 分类名} 映射（只含 AI 明确判定的角色）。由调用方写回各角色卡 category。
    """
    sys, user = prompts.classify_characters(project, store)
    data = llm.chat_json(sys, user, tag="classify_characters", role="main_char")
    roles = {}
    if isinstance(data, dict):
        m = data.get("roles")
        if isinstance(m, dict):
            for k, v in m.items():
                name = str(k).strip()
                cat = str(v or "").strip()
                if name and cat:
                    roles[name] = cat
    return roles


def character_from_data(data, created_by="ai"):
    card = CharacterCard()
    card.name = str(data.get("name", "") or "").strip()
    card.role = str(data.get("role", "") or "")
    card.age = str(data.get("age", "") or "")
    card.gender = str(data.get("gender", "") or "")
    card.personality = str(data.get("personality", "") or "")
    card.traits = [str(t) for t in (data.get("traits") or []) if str(t).strip()]
    card.values = str(data.get("values", "") or "")
    card.goals = str(data.get("goals", "") or "")
    card.fears = str(data.get("fears", "") or "")
    card.speech_style = str(data.get("speech_style", "") or "")
    card.backstory = str(data.get("backstory", "") or "")
    card.relationships = str(data.get("relationships", "") or "")
    card.appearance = str(data.get("appearance", "") or "")
    card.description = str(data.get("description", "") or "")
    card.scenario = str(data.get("scenario", "") or "")
    card.plot_arc = str(data.get("plot_arc", "") or "")   # v1.177 建卡时人物伏笔不能丢
    card.first_mes = str(data.get("first_mes", "") or "")
    card.mes_example = str(data.get("mes_example", "") or "")
    card.system_prompt = str(data.get("system_prompt", "") or "")
    card.post_history_instructions = str(data.get("post_history_instructions", "") or "")
    card.creator_notes = str(data.get("creator_notes", "") or "")
    raw_tags = data.get("tags") or []
    if isinstance(raw_tags, str):
        raw_tags = re.split(r"[，,、;；\s]+", str(raw_tags))
    card.tags = [str(t).strip() for t in raw_tags if str(t).strip()]
    card.character_version = str(data.get("character_version", "") or "")
    card.created_by = created_by
    if not card.name:
        raise ValueError("角色名缺失，无法创建角色卡")
    return card


def _match_existing_char(store, name):
    """在现有角色池里按名字找「同名角色」，避免 AI 重复建卡（v0.98）。

    匹配规则：全名精确 → 去除空白后的精确 → 双向包含（唯一命中的才复用，防误并）。
    返回 (cid, card, lib)；未命中返回 None。含已归档（卡库）角色——重复建档时优先复用旧卡。
    """
    name = (name or "").strip()
    if not name:
        return None
    pool = []
    for cid, nm, _st in store.list_characters():
        pool.append((cid, str(nm or "").strip()))
    exact = [x for x in pool if x[1] == name]
    if len(exact) == 1:
        cid = exact[0][0]
        card, lib = store.load_character(cid)
        return (cid, card, lib) if card else None
    name_n = re.sub(r"\s+", "", name)
    norm = [(cid, re.sub(r"\s+", "", nm)) for cid, nm in pool]
    n_exact = [x for x in norm if x[1] == name_n]
    if len(n_exact) == 1:
        cid = n_exact[0][0]
        card, lib = store.load_character(cid)
        return (cid, card, lib) if card else None
    # 双向包含（去空格后）：如「阿梨」vs「客栈老板娘阿梨」；必须唯一命中，否则不并
    hits = []
    for cid, nm in norm:
        if nm and (name_n in nm or nm in name_n) and len(name_n) >= 2:
            hits.append(cid)
    if len(hits) == 1:
        card, lib = store.load_character(hits[0])
        return (hits[0], card, lib) if card else None
    return None


def save_generated_character(store, data, hint=""):
    """AI 生成角色卡的保存入口（v0.98 防重复）：先按名字查重，同名则**复用旧卡**
    （补齐旧卡空缺的 description/personality/scenario，不新建）；
    无同名才新建。返回 (card, lib, created)；valueError/脏数据抛给调用方。
    """
    card = character_from_data(data, created_by="ai")
    hit = _match_existing_char(store, card.name)
    if hit is not None:
        cid, old, lib = hit
        # 只补齐旧卡空缺字段，保留旧信息（信息库已有内容不覆盖）
        changed = False
        for k in ("description", "personality", "first_mes", "mes_example",
                  "scenario", "appearance", "speech_style"):
            v = str(getattr(card, k) or "").strip()
            if v and not str(getattr(old, k) or "").strip():
                setattr(old, k, v)
                changed = True
        new_sc = str(data.get("scenario") or "").strip()
        if new_sc and not str(lib.scenario or "").strip():
            lib.scenario = new_sc
            changed = True
        if old.status in ("archived", "discarded"):
            # 主AI重新把该角色引入剧情 → 自动解除归档/废弃（与「点名召回」语义一致）
            old.status = "active"
            changed = True
        if changed:
            old.version += 1
            store.save_character(old, lib)
        return old, lib, False
    lib = InfoLibrary(card.id)
    if (data.get("scenario") or "").strip():
        lib.scenario = str(data.get("scenario", "")).strip()
    store.save_character(card, lib)
    return card, lib, True