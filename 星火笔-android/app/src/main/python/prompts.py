# -*- coding: utf-8 -*-
"""提示词模板：主AI决断 / 角色推理 / 综合校验 / 写作 / 审查 / 战后更新 / 卷规划 / 角色生成。
所有提示词均要求无状态调用：上下文在每次调用时完整组装。"""
import json
import re

MAIN_SYSTEM = (
    "你是一位小说主笔兼剧情架构师。只使用用户提供的设定与要求，不自行添加设定之外的内容。"
)

# v1.91 内置默认·章节标题命名规则（取自网文/文学标题命名经验：标题=章节钩子不是内容复述，
# 忌空泛词，具体动作+物件/身份关系/反差/数字优于抽象与修饰；xx与xx 可用但须真并列对照要素；
# 长度随本书气质）。用户可在重命名按钮旁/文风参考③.8 编辑，重置按钮可恢复本默认。
DEFAULT_TITLE_RULES = ("标题要浓缩本章发生的事，写成『章节钩子』而不是内容复述：亮出冲突、悬念或"
                       "情绪缺口，不把结果写进标题（剧透）；忌用『真相/秘密/震惊/意外来袭/惊天/大战』"
                       "这类空泛词；优先用具体动作+物件、身份+关系、反差对撞、具体数字"
                       "（如『保险柜里的照片有七个人，四个已经死了』）；『xx与xx』式可以用，"
                       "但两项须是本章真正并列/对照的要素，不硬凑、不连续多章同一句式；"
                       "长度随本书气质：网文向短句有钩子（约10~18字），文学向含蓄对仗（约2~8字，"
                       "如『梅雨夜的钢琴声』）；相邻章节句式要有变化。")

WRITER_SYSTEM = (
    "你是一位小说正文作者。按用户的要求与提供的设定写作，不自行添加设定之外的内容。"
)


def main_system(project=None):
    """主AI系统提示词：基础 MAIN_SYSTEM + 用户自定义的主AI全局提示词（story_main_prompt）
    + v0.55 拆书风格参考（project.story_break_style 指向的拆书「设计技法学习文本」）。"""
    sys = MAIN_SYSTEM
    extra = ""
    if project is not None:
        extra = (project.story_main_prompt or "").strip()
    if extra:
        sys += "\n【用户对主AI的全局要求（最高优先，必须遵守）】\n%s" % extra
    # v0.55 拆书风格：主AI学习其剧情推动/伏笔设计技法（不抄情节）
    # v1.12 学习维度细化：事件长度（铺垫/发展/引爆/收尾各占多少章）、影响层级、伏笔与冲突安排
    if project is not None and (project.story_break_style or "").strip():
        try:
            import book_break
            learn = book_break.learning_text(project.story_break_style)
            if learn:
                sys += ("\n【拆书风格参考（你正在学习一部高分小说的剧情设计技法）。"
                        "下面的「设计技法学习文本」是拆书提炼的**可迁移方法**——请把它内化成"
                        "你自己的剧情设计能力，**设计剧情时必须主动运用**：\n"
                        "①**事件长度与节奏**：一个事件用多少章铺垫（起因）、多少章推进（经过）、"
                        "多少章引爆（高潮）、多少章收尾（结尾）——长短事件怎么交替，避免每一事件"
                        "篇幅雷同或拖沓；\n"
                        "②**事件影响层级**：这个事件影响多大范围（单章小事件/推动几章的中事件/"
                        "改变整卷格局的大事件）、影响哪些人物与关系、在主线/支线上留下什么后果"
                        "——事件结束后要点出它对后续剧情的连锁影响；\n"
                        "③**冲突与误导**：高潮冲突是怎么一步步产生的、中间埋了哪些误导/假象/"
                        "干扰，关键抉择落在哪一章；\n"
                        "④**伏笔与回收**：怎么埋设（借载体/日常）、隔多少章回收、用什么方式回收"
                        "（无意呼应/刻意回收/反转揭示）；\n"
                        "⑤**钩子与情绪节拍**：每一章结尾落什么钩子、情绪怎么起伏。\n"
                        "**只学这些技法，绝不照抄情节、人名或对话。**】\n%s" % learn)
        except Exception:
            pass
    return sys


def writer_system(project=None):
    """正文AI系统提示词：基础 WRITER_SYSTEM + 用户自定义的正文AI角色提示词（story_writer_prompt）。"""
    sys = WRITER_SYSTEM
    extra = ""
    if project is not None:
        extra = (project.story_writer_prompt or "").strip()
    if extra:
        sys += "\n【用户对正文AI的角色设定/风格要求（最高优先，必须遵守）】\n%s" % extra
    return sys


# ---------- 上下文格式化 ----------
def fmt_card(card, include_plot_arc=True):
    """酒馆（SillyTavern）风格角色卡：description 为综合主描述，缺失时回退拼接。

    include_plot_arc=False 用于角色推理：人物剧情线是作者/主AI的未来安排，
    角色本人不应提前知道。"""
    lines = [
        "【角色卡】%s（%s，%s岁，%s）" % (card.name, card.role or "身份未知", card.age or "?", card.gender or "?"),
        "状态：%s" % {"active": "在世", "dead": "已阵亡", "traveling": "外出游历"}.get(card.status, card.status),
    ]
    desc = (card.description or "").strip()
    if desc:
        lines.append("【综合描述】%s" % desc)
    else:
        if card.appearance:
            lines.append("外貌：%s" % card.appearance)
        lines.append("性格：%s" % (card.personality or "（未设定）"))
        if card.backstory:
            lines.append("背景故事：%s" % card.backstory)
    if card.traits:
        lines.append("特质标签：%s" % "、".join(card.traits))
    if card.values:
        lines.append("价值观/底线：%s" % card.values)
    if card.goals:
        lines.append("目标/欲望：%s" % card.goals)
    if card.fears:
        lines.append("恐惧/弱点：%s" % card.fears)
    if card.speech_style:
        lines.append("说话风格：%s" % card.speech_style)
    if card.mes_example:
        lines.append("示例对话（模仿其语气）：\n%s" % card.mes_example)
    if card.relationships:
        lines.append("人际关系：%s" % card.relationships)
    if include_plot_arc and (card.plot_arc or "").strip():
        # v1.102 人物剧情线：角色卡标准视图统一带出，推理/盘点/审查都能看到未了之事
        lines.append("人物剧情线：%s" % card.plot_arc)
    return "\n".join(lines)


def fmt_public_world(project):
    """角色推理用：只给角色可感知的公开世界/规则，不含剧情大纲、未来灵感与作者文风。"""
    lines = []
    world = (getattr(project, "story_world", "") or "").strip()
    if world:
        lines.append("【世界公开设定（角色可感知的背景/势力/地理/力量体系；不含后续剧情）】")
        lines.append(world)
    rules = (getattr(project, "story_rules", "") or "").strip()
    if rules:
        lines.append("【世界公开规则（角色可感知/应遵守的客观规则；不含后续剧情）】")
        lines.append(rules)
    return "\n".join(lines)


def fmt_library(lib):
    lines = ["【信息库】该角色实际知道/经历的内容："]
    if (lib.scenario or "").strip():
        lines.append("当前场景/处境：%s" % lib.scenario)
    if lib.events:
        lines.append("经历的事件：")
        for e in lib.events:
            lines.append("- 第%s章：%s（影响：%s）" % (e.get("chapter", "?"), e.get("event", ""), e.get("impact", "无")))
    if lib.knowledge:
        lines.append("已知信息：")
        for k in lib.knowledge:
            lines.append("- 第%s章：%s" % (k.get("chapter", "?"), k.get("info", "")))
    if lib.secrets:
        lines.append("掌握的隐秘：%s" % "；".join(lib.secrets))
    if lib.notes:
        lines.append("备注：%s" % lib.notes)
    if not (lib.events or lib.knowledge or lib.secrets or lib.notes):
        lines.append("（暂无记录）")
    return "\n".join(lines)


def fmt_story(project, include_blueprint=True):
    """故事设定（剧情 + 世界观 + 特殊规则，分栏给主AI）+ 本卷进度。

    故事描述只管剧情发展；世界观单独成栏（背景/势力/地理/力量体系）；
    特殊规则是用户的其他硬约束。三者都必须严格遵守。
    include_blueprint=False 用于正文AI：不让正文提前看到后续阶段的详细蓝图。
    """
    lines = ["【故事设定（用户提供给总AI的主线依据，必须严格遵守）】"]
    brief = (project.story_brief or "").strip()
    if brief:
        lines.append("【剧情发展】%s" % brief)
        _bp = (getattr(project, "story_blueprint", "") or "").strip()
        if _bp and include_blueprint:
            lines.append("【全书执行蓝图（长期阶段骨架：分卷/阶段、人物弧线、关键事件因果、"
                         "伏笔埋收与详略取舍；作为长期参考，当前章仍按已写剧情和本章规划自然推进，"
                         "不为赶蓝图跳阶段、硬塞事件或提前揭示后续）】\n%s" % _bp)
    else:
        # 旧版兼容：opening + 结构化卷规划拼接
        if (project.opening or "").strip():
            lines.append("开局设定：%s" % project.opening)
        for v in project.volumes:
            lines.append("第%d卷（目标%d章）：%s" % (v.index, v.total_chapters, v.title or "无题"))
            for i, ev in enumerate(v.main_events, 1):
                lines.append("  %d. %s" % (i, ev))
            if v.ending:
                lines.append("  本卷结尾目标：%s" % v.ending)
            if v.next_hook:
                lines.append("  承接下一卷：%s" % v.next_hook)
            if v.notes:
                lines.append("  补充约束：%s" % v.notes)
    world = (project.story_world or "").strip()
    if world:
        lines.append("【世界观（世界的背景/势力格局/地理/力量体系/大概念，剧情必须服从）】")
        lines.append(world)
    rules = (project.story_rules or "").strip()
    if rules:
        lines.append("【特殊规则/其他设定（用户的硬性要求，写作时不得违反）】")
        lines.append(rules)
    style = (project.story_style or "").strip()
    if style:
        lines.append("【主AI风格设定（用户指定的文风/基调/视角/节奏等，写作与决断时必须体现）】")
        lines.append(style)
    target = project.chapter_target()
    written = project.written_chapters()
    if target > 0:
        lines.append("【本卷进度】目标 %d 章，已写 %d 章（当前第 %d/%d 章）。"
                     "必须推进剧情并完成目标章数。" % (target, written, min(written + 1, target), target))
    else:
        lines.append("【本卷进度】已写 %d 章，无固定章数上限（由你把控剧情节奏，"
                     "可适当设计分支剧情以丰富人物形象）。" % written)
    return "\n".join(lines)


def _brief_content(content, limit=90):
    content = (content or "").strip().replace("\n", " ")
    return content[:limit] + ("…" if len(content) > limit else "")


def blueprint_phase_block(project, chapter_no):
    """v1.225：按当前章号从全书执行蓝图中取当前阶段（取覆盖本章的最细范围），
    并标出后续阶段的关键里程碑——主AI/审查据此控制节奏，避免提前完成后面阶段的剧情。"""
    bp = (getattr(project, "story_blueprint", "") or "").strip()
    try:
        ch = int(chapter_no)
    except (TypeError, ValueError):
        return ""
    if not bp:
        return ""
    rows = []
    for line in bp.splitlines():
        m = re.search(r"第\s*(\d+)\s*[—–\-~～至到]\s*(\d+)\s*章", line)
        if not m:
            continue
        try:
            a, b = int(m.group(1)), int(m.group(2))
        except ValueError:
            continue
        if a > b:
            a, b = b, a
        txt = line.strip().strip("#").strip()
        if txt:
            rows.append((a, b, txt))
    if not rows:
        return ""
    cur_cands = [r for r in rows if r[0] <= ch <= r[1]]
    if not cur_cands:
        return ""
    cur = min(cur_cands, key=lambda r: (r[1] - r[0], r[0]))
    out = ["【蓝图当前阶段定位（当前第 %d 章）】" % ch,
           "当前阶段：%s" % cur[2]]
    later = sorted([r for r in rows if r[0] > cur[1]],
                   key=lambda r: (r[0], r[1] - r[0]))
    seen = {cur[2]}
    shown = 0
    for r in later:
        if r[2] in seen:
            continue
        seen.add(r[2])
        out.append("后续阶段（尚未到，关键里程碑留到对应阶段）：%s" % r[2])
        shown += 1
        if shown >= 2:
            break
    out.append("【节奏约束】本章只完成当前阶段的人物/剧情任务；后续阶段的关键里程碑（如修好关键物、"
               "完成能力验证、正式接活/入局等）留到对应阶段。若已写剧情自然走到相关线索，"
               "可以写前置发现、准备、悬念或小困难，不完成后续阶段的结果。")
    return "\n".join(out)


def _recent_scan(project, store, n=6):
    """构建「设定锚点」关键词匹配用的近期剧情文本：最近章节标题/梗概/正文片段
    + 开放伏笔 + 主AI管理笔记。中文关键词直接做子串匹配（不按词边界切分）。"""
    parts = []
    try:
        for i in sorted(store.list_chapter_indices())[-n:]:
            ch = store.load_chapter(i)
            if ch:
                parts.append("%s %s %s" % (ch.title or "", ch.brief or "",
                                           (ch.content or "")))
        for f in store.load_foreshadows():
            parts.append(str(f.text or ""))
    except Exception:
        pass
    parts.append((getattr(project, "story_summary", "") or ""))
    return "\n".join(parts)


def fmt_lore(project, scan_text="", limit=10):
    """【项目设定锚点】注入段：常驻条目（always）每章必带，关键词条目仅在剧情文本
    命中其任一关键词时注入（中文子串匹配，不区分大小写）。返回空串表示无锚点。

    limit：最多注入条数；传 0/None 表示不截断（设定修订需要全部硬性锚点）。
    与故事设定同级硬约束：写作/决断/校验/审查/战后更新都会注入并遵守，
    避免长篇小说中重要设定被压缩笔记遗忘或模型自由发挥改掉。
    """
    entries = getattr(project, "lore_entries", None) or []
    if not entries:
        return ""
    scan = (scan_text or "").lower()
    active, matched = [], []
    for e in entries:
        if not isinstance(e, dict):
            continue
        if e.get("always"):
            active.append(e)
            continue
        keys = [str(k).strip().lower() for k in (e.get("keys") or []) if str(k).strip()]
        if not keys:
            continue
        if scan and any(k and k in scan for k in keys):
            matched.append(e)
    selected = active + matched
    if limit:
        selected = selected[:int(limit)]
    if not selected:
        return ""
    lines = ["【项目设定锚点（用户维护的硬性设定，与故事设定同级；"
             "写作/决断/审查都必须遵守，正文不得与锚点冲突）】"]
    for e in selected:
        title = str(e.get("title") or "").strip()
        content = str(e.get("content") or "").strip()
        if not content:
            continue
        if title:
            lines.append("■ %s：%s" % (title, content))
        else:
            lines.append("■ %s" % content)
    return "\n".join(lines)


def story_context(project, store, recent=6):
    """全书宏观上下文：主AI管理笔记（压缩卷）+ 进度 + 最近章节摘要。"""
    out = ["【故事整体进度】"]
    target = project.chapter_target()
    if target > 0:
        out.append("- 本卷目标 %d 章，已写 %d 章" % (target, project.written_chapters()))
    else:
        out.append("- 已写 %d 章（无硬性章数目标，主AI把控节奏）" % project.written_chapters())
    if project.volumes:
        for v in project.volumes:
            out.append("- 第%d卷：%s（目标%d章）" % (v.index, v.title or "无题", v.total_chapters))
    if (project.story_summary or "").strip():
        out.append("【主AI管理笔记（剧情压缩卷，勿与章节正文重复消耗上下文）】")
        out.append(project.story_summary)
    kcs = getattr(project, "story_characters", None) or []
    if kcs:
        out.append("【重要角色动向（主AI笔记；决断出场时优先考虑这些人）】")
        for kc in kcs[:15]:
            nm = str(kc.get("name", "") or "").strip()
            info = str(kc.get("info", "") or "").strip()
            if nm:
                out.append("- %s：%s" % (nm, info or "（无备注）"))
    ideas = getattr(project, "story_ideas", None) or []
    if ideas:
        out.append("【后续剧情灵感（主AI笔记；可择机展开的方向）】")
        for idea in ideas[:10]:
            out.append("- %s" % idea)
    _kb = (project.story_knowledge or "").strip()
    if _kb:
        out.append("【主AI知识库（长期设定/规则/未回收伏笔锚点；历史过程在管理笔记里，"
                   "正文AI看不到这一段）】")
        out.append(_kb)
    if (project.opening or "").strip() and not (project.story_brief or "").strip():
        out.append("【开局设定】%s" % project.opening)
    _idx = sorted([e for e in (getattr(project, "story_note_index", None) or [])
                   if isinstance(e, dict)],
                  key=lambda e: (-int(e.get("pinned", 0) or 0),
                                 0 if (e.get("status") or "open") == "open" else 1))
    _open = [e for e in _idx if (e.get("status") or "open") != "done"]
    _done = [e for e in _idx if (e.get("status") or "open") == "done"]
    if _open:
        out.append("【活跃线程账本（未闭合的主线/支线/势力/地点/物品/规则/未解问题；"
                   "仅作登记参考：本章只选与当前人物/剧情直接相关的线自然推进或回收，"
                   "其余保持记录，不要为了清账把多条线硬塞进一章或提前收束）】")
        for e in _open[:40]:
            _ch = ",".join(str(c) for c in (e.get("chapters") or [])[:6])
            out.append("- [%s] %s：%s%s" % (
                e.get("cat") or "其他", e.get("title") or "",
                e.get("summary") or "",
                ("（涉及第%s章）" % _ch) if _ch else ""))
    if _done:
        out.append("【已解决线索（只作背景，避免重复解释或反复翻旧账）】")
        for e in _done[:15]:
            _ch = ",".join(str(c) for c in (e.get("chapters") or [])[:6])
            out.append("- [%s] %s：%s%s" % (
                e.get("cat") or "其他", e.get("title") or "",
                e.get("summary") or "",
                ("（已结于第%s章）" % _ch) if _ch else ""))
    indices = store.list_chapter_indices()
    done = sorted(indices)
    if done:
        out.append("【全书已写章节】%s" % ("、".join("第%d章" % i for i in done)))
        out.append("【最近章节概要】")
        for i in done[-recent:]:
            ch = store.load_chapter(i)
            if ch:
                brief = (ch.brief or "").strip() or _brief_content(ch.content, limit=150)
                out.append("- 第%d章：%s — %s" % (ch.index, ch.title or "无题", brief))
    else:
        out.append("（尚无已写章节）")
    return "\n".join(out)


def char_pool(project, store, recent_chapters=10):
    """角色池两级视图（用于出场决断与写作约束）：

    1. 候选角色详单：近期出场 + 主要分类 + 管理笔记点名的角色，带一句话定位（主AI优先从中选）；
    2. 全量名册：所有角色一行（名字+状态），保证主AI永远「知道存在谁」——
       需要名册中但不在详单的角色出场时，在决断的 recall 字段点名，引擎会补充其完整档案再重判
       （长篇小说角色池庞大时，避免把几百张卡全塞进上下文导致注意力稀释/选择质量下降）。
    """
    items = store.list_characters()
    if not items:
        return "（暂无角色，可在「角色」页创建或自动生成）"
    # 近期出场（最近 N 章已归档章节的出场角色）
    recent_ids = set()
    try:
        for i in store.list_chapter_indices()[-recent_chapters:]:
            ch = store.load_chapter(i)
            if ch and ch.status == "approved":
                recent_ids.update(ch.characters or [])
    except Exception:
        pass
    # 管理笔记点名的重要角色（主AI笔记 story_characters 与 story_summary 中提及）
    note_names = set()
    for kc in getattr(project, "story_characters", None) or []:
        if isinstance(kc, dict) and kc.get("name"):
            note_names.add(str(kc["name"]))
    note_text = (getattr(project, "story_summary", "") or "")
    KEY_CAT = ("主要", "主角")
    detail, roster = [], []
    for cid, name, status in items:
        card, _ = store.load_character(cid)
        if not card:
            roster.append("- [%s] %s" % (cid, name))
            continue
        st = {"active": "在世", "dead": "已阵亡", "traveling": "游历中",
              "archived": "已归档(剧情价值已收,非必要不选)",
              "discarded": "已废弃(因删除章节移出,非必要不选)"}.get(status, status)
        line = "- [%s] %s（%s，%s）" % (cid, name, card.role or "?", st)
        roster.append(line)
        is_main = any(k in (card.category or "") for k in KEY_CAT)
        if cid in recent_ids or is_main or name in note_names or (name and name in note_text):
            desc = (card.description or card.personality or "").strip()
            one_liner = desc[:60] + ("…" if len(desc) > 60 else "")
            detail.append("%s\n　↳ %s" % (line, one_liner or "（无描述，可在名册中点名后补充档案）"))
    parts = ["【候选角色详单（优先考虑这些角色出场，每人一行定位）】"]
    parts.append("\n".join(detail) if detail else "（暂无活跃候选；可从下方名册点名或描述新角色）")
    parts.append("【全量名册（全部角色一览。若需名册中但不在详单的角色出场，"
                 "在输出 JSON 的 recall 字段点名其名字，系统会补充档案后请你重新决断）】")
    parts.append("\n".join(roster))
    return "\n".join(parts)


FORESHADOW_OVERDUE_CHAPTERS = 15  # 伏笔埋设后超过该章数未回收 → 标记「逾期」并强提醒主AI（设置页可配）


def _foreshadow_overdue_chapters():
    """伏笔逾期阈值（章）：读取设置页配置（config["foreshadow_overdue_chapters"]），默认 15。"""
    try:
        import config
        return max(1, int(config.load_config().get("foreshadow_overdue_chapters", 15) or 15))
    except Exception:
        return FORESHADOW_OVERDUE_CHAPTERS


def _overdue_mark(f, current_no, overdue_chapters=None):
    """伏笔逾期标记：open 且埋设章存在、距当前章超过阈值 → "⚠逾期N章"。否则空串。"""
    if overdue_chapters is None:
        overdue_chapters = _foreshadow_overdue_chapters()
    if f.status != "open":
        return ""
    planted = int(f.planted_chapter or 0)
    if planted <= 0:
        return ""
    gap = max(0, int(current_no or 0) - planted)
    if gap > overdue_chapters:
        return "⚠逾期%d章" % gap
    return ""


def open_foreshadows_text(fs_list, current_no=0, overdue_chapters=None):
    """开放伏笔清单（v1.100 双账本：事件线分组 + 人物/散笔；含逾期标注）。

    事件性质伏笔按 storyline 分组列出：线名 + 干系人 + 推进轨迹（最近2条）+
    下一步展开目标；人物性质伏笔与未归类伏笔列在散笔区。
    逾期伏笔是长篇写作的"欠账"——主AI决断/校验/压缩时应留意，但只在剧情时机自然合适时回收，不为回收硬插戏。
    """
    if overdue_chapters is None:
        overdue_chapters = _foreshadow_overdue_chapters()
    opens = [f for f in fs_list if f.status == "open"]
    if not opens:
        return "（当前无开放伏笔）"
    lines = ["【开放伏笔清单（事件伏笔=跨章故事线，需持续展开；人物伏笔详情在对应角色卡 plot_arc）】"]
    by_line, singles = {}, []
    for f in opens:
        sl = (f.storyline or "").strip()
        if sl:
            by_line.setdefault(sl, []).append(f)
        else:
            singles.append(f)
    for sl, group in sorted(by_line.items()):
        mark = ""
        for f in group:
            m = _overdue_mark(f, current_no, overdue_chapters)
            if m:
                mark = m
                break
        rel = []
        for f in group:
            for c in (f.related_chars or []):
                if c and c not in rel:
                    rel.append(c)
        head = group[0]
        more = "（本条线共%d笔）" % len(group) if len(group) > 1 else ""
        line = "■ 事件线「%s」%s%s：%s（埋于第%s章%s）" % (
            sl, ("　" + mark) if mark else "", more, head.text,
            head.planted_chapter,
            ("；埋设要点：%s" % (head.planted_note or "").strip()) if (head.planted_note or "").strip() else "")
        if rel:
            line += "\n　↳ 干系人：%s" % "、".join(rel)
        else:
            line += "\n　↳ 干系人：%s" % (head.target_char or "无")
        prog = head.progress or []
        if prog:
            line += "\n　↳ 已推进：%s" % "；".join(prog[-2:])
        if (head.next_target or "").strip():
            line += "\n　↳ 下一步：%s" % head.next_target.strip()
        lines.append(line)
    for f in singles:
        mark = _overdue_mark(f, current_no, overdue_chapters)
        cat = {"character": "人物伏笔", "event": "事件伏笔"}.get(f.f_category or "", "伏笔")
        _note = (f.planted_note or "").strip()
        rel = "、".join(f.related_chars or []) or f.target_char or "无"
        lines.append("- [%s·%s] %s%s（干系人：%s；埋于第%s章%s）" %
                     (cat, f.f_type, f.text, ("　" + mark) if mark else "",
                      rel, f.planted_chapter,
                      ("；埋设要点：%s" % _note) if _note else ""))
    return "\n".join(lines)


def _foreshadow_related_cards(project, store, limit=5):
    """v1.100 与开放伏笔/剧情线相关的角色档案（人物伏笔详录所在地）。

    从开放伏笔的干系人/依托角色 + 主AI笔记点名的角色中匹配名册，
    注入其人物剧情线（plot_arc）/关系/当前处境——供主AI"先看笔记、再看相关角色卡"。
    """
    try:
        fs = store.load_foreshadows()
    except Exception:
        fs = []
    names = []
    for f in fs:
        if f.status != "open":
            continue
        for c in (f.related_chars or []):
            if c and c not in names:
                names.append(c)
        tc = (f.target_char or "").strip()
        if tc and tc not in names:
            names.append(tc)
    for kc in getattr(project, "story_characters", None) or []:
        nm = str(kc.get("name", "") or "").strip()
        if nm and nm not in names:
            names.append(nm)
    if not names:
        return ""
    name_to_id = {}
    for cid, nm, _st in store.list_characters():
        if nm and nm not in name_to_id:
            name_to_id[nm] = cid
    out = []
    for nm in names:
        cid = name_to_id.get(nm)
        if not cid:
            for n2, c2 in name_to_id.items():
                if nm and (nm in n2 or n2 in nm):
                    cid = c2
                    break
        if not cid:
            continue
        card, lib = store.load_character(cid)
        if not card:
            continue
        arc = (card.plot_arc or "").strip()
        rel = (card.relationships or "").strip()
        scen = (lib.scenario if lib else "") or ""
        parts = ["- %s（%s）：" % (card.name, card.role or "?")]
        if scen:
            parts.append("此刻%s。" % scen)
        if rel:
            parts.append("关系：%s。" % rel)
        if arc:
            parts.append("人物线：%s。" % arc)
        if len(parts) == 1:
            parts.append("（档案无特别备注）")
        out.append("".join(parts))
        if len(out) >= limit:
            break
    if not out:
        return ""
    return ("【与开放伏笔/剧情线相关的角色档案（先读完笔记，再看这些角色卡，"
            "然后定本章剧情）】\n" + "\n".join(out))


def _cast_cards_text(store, inferences):
    """v1.100 本章出场角色档案摘要（consolidate 校验人设/人物伏笔的依据）。"""
    out = []
    for cid in list(inferences.keys())[:7]:
        if not cid or cid.startswith("_"):
            continue
        card, lib = store.load_character(cid)
        if not card:
            continue
        desc = (card.description or card.personality or "").strip()
        rel = (card.relationships or "").strip()
        arc = (card.plot_arc or "").strip()
        line = "- %s（%s，%s）：%s" % (
            card.name, card.role or "?", card.status,
            desc if desc else "（无人设描述）")
        if rel:
            line += "；关系：%s" % rel
        if arc:
            line += "；人物线：%s" % arc
        out.append(line)
    if not out:
        return ""
    return ("【本章出场角色档案（主AI校验人设/人物伏笔依据；正文AI写作时不注入此块）】\n"
            + "\n".join(out))


def _inf_text(value):
    """把角色推理字段（字符串/列表/小对象）整理成可直接给主AI/正文AI读的一行。"""
    if isinstance(value, dict):
        return "；".join("%s：%s" % (k, _inf_text(v)) for k, v in value.items()
                         if _inf_text(v))
    if isinstance(value, (list, tuple)):
        return "；".join(x for x in (_inf_text(v) for v in value) if x)
    return str(value or "").strip()


def overdue_foreshadow_lines(fs_list, current_no=0, overdue_chapters=None):
    """逾期伏笔提醒段（仅列出已逾期的开放伏笔；无逾期返回空串）。"""
    if overdue_chapters is None:
        overdue_chapters = _foreshadow_overdue_chapters()
    out = []
    for f in fs_list:
        mark = _overdue_mark(f, current_no, overdue_chapters)
        if mark:
            out.append("- %s（埋于第%s章，依托角色：%s）" %
                       (f.text, f.planted_chapter, f.target_char or "无"))
    if not out:
        return ""
    return ("【逾期伏笔提醒（仅作参考：埋设已久仍未回收。不得为了回收硬插解释或打断当前人物剧情；"
            "只有在与本章剧情自然相关且时机合适时才回收，确无合适时机可延后，不必强行列问题）】\n"
            + "\n".join(out))


# ---------- 各环节 ----------
def decide_characters(project, store, chapter_no, vol_no, vol_rank):
    """主AI第一步：判断本章出场角色与场景焦点。"""
    target = project.chapter_target()
    sys = main_system(project) + "\n现在执行第一步：出场角色决断。只做决断，不写作正文。"
    lore = fmt_lore(project, _recent_scan(project, store))
    related = _foreshadow_related_cards(project, store)
    user = "\n\n".join([
        fmt_story(project),
        story_context(project, store),
        related if related else "",
        char_pool(project, store),
        open_foreshadows_text(store.load_foreshadows(), current_no=chapter_no),
        lore,
        (
            "【本章目标】全书第 %d 章，本卷第 %d/%d 章。%s\n"
            "请决断：本章的场景焦点是什么？哪些角色出场、各自在场景中的定位与戏剧功能？\n"
        "**scene_focus 必须写『可执行』的具体内容**：按『地点＋在场关键人物＋本章聚焦推进的事』"
        "写（如『集市暗巷：沈逸与老周核对符纸来路，发现铜钱压过的印痕多了一枚』）；"
        "本章确无单一焦点（纯过渡/铺垫）就写承接上一章结尾的具体推进点；"
        "**禁止『氛围感/张力/升华/细腻刻画』这类不可执行的空洞词**——正文AI要的是动词+对象，"
        "不是形容词气氛，精确大于天。\n"
        "**characters 的 notes（行为要点）同样要『可执行』**：写该角色本章具体要做什么/避免什么"
        "（动词+对象，如『先验物再谈价』），至少 2 条；没有特别要点留空串。\n"
            "**先定本章锚点，再定出场角色**：chapter_anchors 列出本章承接的 1-3 个锚点"
            "（人物/物件/线索/地点/动作，优先来自上一章结尾、当前开放线程或蓝图当前阶段）；"
            "本章视角/出场角色由锚点决定，不要求主角每章都出场；主角不出场时在 considerations 写清"
            "主角此刻在哪、本章由谁承接、结尾如何接回主角线；已故/仅遗物角色如只作回忆或线索，"
            "presence 写 memory/mentioned，不要当现场视角。\n"
            "注意：现场出场角色数量控制在 1-5 人，优先与近期剧情和主线相关；"
            "**优先从【候选角色详单】中选择**（那是近期活跃/主线重要角色）；\n"
            "若需要的角色在【全量名册】中但不在详单（如久未出场的旧角色要回归），"
            "就在 recall 字段点名其名字（可多个），系统会补充其完整档案后请你重新决断；\n"
            "若本章需要**名册中不存在**的全新角色（如新场景人物、新势力成员、敌方爪牙等），"
            "就在 new_character_hint 里给出一句话描述（主AI会自动为其建档并让该角色本章登场），"
            "characters 里照常列出原有角色；没有需要则留空。\n"
            "仅输出 JSON："
            '{"scene_focus":"本章场景事件焦点(40字内)：必须具体可执行——地点+在场关键人物+本章聚焦推进的事(动词+对象)；无单一焦点写承接上一章的推进点；禁空洞词(氛围感/张力/升华等)",'
            '"chapter_anchors":[{"type":"人物|物件|线索|地点|动作","name":"本章承接的锚点名称","carry":"onstage|offscreen|memory|mentioned|object(现场/场外/回忆/被提及/物件关联)"}](1-3条,来自上章结尾/开放线程/蓝图当前阶段),'
            '"characters":[{"id":"角色ID(人物池中的id)","presence":"onstage|offscreen|memory|mentioned(现场/场外/回忆/被提及)","role_in_scene":"本章作用/定位（按锚点写，不要默认写主角视角）","notes":"本章行为要点：至少2条该角色具体要做什么/避免什么(动词+对象)，如『压下铜钱不问来路』『先让老周走、再关门验物』；没有特别要点就留空串"}],'
            '"considerations":"判断依据（主角不在场时写清主角此刻在哪、本章由谁承接、结尾如何接回主角线）",'
            '"recall":["(可选)需点名召回的名册角色名，如\\"老渔夫张三\\""],'
            '"new_character_hint":"(可选)一句话描述需要的新角色，如\\"城主府的年轻文书，表面恭顺暗藏心机\\""}'
        ) % (chapter_no, vol_rank, target or 0,
             ("严格按本卷设定推进，完成目标章数" if target else "卷内容较空，由你把控节奏，可设计分支剧情丰富人物")),
    ])
    return sys, user


def reason_character(card, lib, chapter_no, scene_focus, project, store, role_in_scene="本章视角/作用"):
    """代入单个角色，依据人设与已知信息推断行为。"""
    sys = (
        "你是一个 RP（角色扮演）推理引擎。你现在完全代入角色「%s」，"
        "一切推理只能基于该角色人设与其信息库中实际掌握的信息，"
        "绝不能使用信息库之外的知识（不知道的事就是不知道）。" % card.name
    )
    extra = (card.system_prompt or "").strip()
    if extra:
        sys += "\n该角色的附加扮演规则：\n%s" % extra
    user = "\n\n".join([
        fmt_card(card, include_plot_arc=False),
        fmt_library(lib),
        fmt_public_world(project),
        "【最新局势】%s" % scene_focus,
        "【该角色在本章场景中的定位】%s" % role_in_scene,
        (
            "请以「%s」这个具体的人的身份，先站在这人的立场把当前局势过一遍，再推断：\n"
            "- ta 现在最想要什么、最怕什么、最不愿失去什么；\n"
            "- ta 掌握哪些信息、不知道或误判了什么；\n"
            "- ta 为什么这样行动（价值观、关系、利益、恐惧、底线、性格弱点/防御机制）；\n"
            "- ta 本章会做什么、会怎么说、遇到压力会怎么反应；\n"
            "- ta 对在场每个人的态度（信任/戒备/亲近/敌意/隐藏打算）；\n"
            "- ta 下一步/未来几章想做什么（短期计划与长期目标，可以不一致）；\n"
            "- ta 内心的矛盾、会怀疑什么、可能发生怎样的细微变化。\n"
            "不要只给剧情功能标签，要像这个人自己在想、在权衡、在撒谎或自我保护。\n"
            "仅输出 JSON："
            '{"intent":"本章想达成的目标(一句话)",'
            '"believes":["对当前局势的判断(基于ta已知信息)"],'
            '"knowledge_gaps":["ta不知道或误判的信息(可空)"],'
            '"psychology":"此刻的心理活动/情绪/自我辩解(一到两句)",'
            '"behavior_logic":"为什么这样行动：价值观/关系/利益/恐惧/底线(一到两句)",'
            '"actions":["可能采取的行动(2-4条,按ta的行事逻辑排序)"],'
            '"speech_hints":["可能说出口的话(2-3句,贴合其说话风格)"],'
            '"inner_conflict":"内心的矛盾或顾虑(可空)",'
            '"suspicion_points":["ta会怀疑/留意的点(可空)"],'
            '"relationship_stance":["对在场某人的态度/信任/戒备/隐藏打算(可空)"],'
            '"future_plan":"本章之后/未来几章想做什么：短期计划+长期目标(可空)",'
            '"possible_personality_shift":"(可选)若本章发生重大变故,性格可能的细微变化"}' % card.name
        ),
    ])
    return sys, user


def consolidate(project, store, chapter_no, scene_focus, inferences, new_char_pool_hint="",
                extra_context="", search_enabled=False, kb_prompt=""):
    """主AI第三步：综合各角色推理，校验主线；必要时加入新人物/新事件修正；同时管理伏笔。

    search_enabled=True 时允许主AI在不确定剧情走向时给出 search_queries（engine 会联网搜索后
    把结果作为 extra_context 重新喂回再判一轮）；kb_prompt 为知识库维护说明（默认走通用文案）。
    """
    sys = main_system(project) + "\n现在执行第三步：综合校验与主线把关。"
    # v1.100 先笔记 → 再看相关角色卡 → 定本章剧情：注入与开放伏笔相关的角色档案 + 本章出场角色档案
    related = _foreshadow_related_cards(project, store)
    cast_arch = _cast_cards_text(store, inferences)
    lines = [
        fmt_story(project),
        story_context(project, store),
        blueprint_phase_block(project, chapter_no),
        related if related else "",
        open_foreshadows_text(store.load_foreshadows(), current_no=chapter_no),
        fmt_lore(project, _recent_scan(project, store)),
        "【本章场景焦点】%s" % scene_focus,
        cast_arch if cast_arch else "",
        "【各角色推理结果】",
    ]
    for char_id, data in inferences.items():
        name = data.get("_name", char_id)
        lines.append("■ %s：" % name)
        lines.append("  意图：%s" % data.get("intent", "无"))
        lines.append("  判断：%s" % _inf_text(data.get("believes", [])))
        lines.append("  心理：%s" % (_inf_text(data.get("psychology", "")) or "无"))
        lines.append("  行为逻辑：%s" % (_inf_text(data.get("behavior_logic", "")) or "无"))
        lines.append("  行动倾向：%s" % _inf_text(data.get("actions", [])))
        lines.append("  言语倾向：%s" % _inf_text(data.get("speech_hints", [])))
        conflict = data.get("inner_conflict")
        if conflict:
            lines.append("  内心矛盾：%s" % _inf_text(conflict))
        if data.get("knowledge_gaps"):
            lines.append("  信息盲区：%s" % _inf_text(data.get("knowledge_gaps")))
        if data.get("relationship_stance"):
            lines.append("  对各人态度：%s" % _inf_text(data.get("relationship_stance")))
        if data.get("future_plan"):
            lines.append("  未来计划：%s" % _inf_text(data.get("future_plan")))
        if data.get("suspicion_points"):
            lines.append("  怀疑/留意：%s" % _inf_text(data.get("suspicion_points")))
    # v1.130 正文AI写作反馈：执笔者自评本章事件是否写充分、后续该补什么——主AI据此安排
    _fb_block = writer_feedback_block(project)
    if _fb_block:
        lines.append(_fb_block)
    if new_char_pool_hint:
        lines.append("【新角色候选提示】%s" % new_char_pool_hint)
    # 最近几章审查结论必须接住：多跳携带遗留问题，避免只传一跳就丢
    _rv_chunks = []
    for _ci in (chapter_no - 3, chapter_no - 2, chapter_no - 1):
        if _ci < 1:
            continue
        try:
            _ch = store.load_chapter(_ci)
        except Exception:
            _ch = None
        _rs = getattr(_ch, "reasoning", None) if _ch else None
        _rv = (_rs.get("review") or {}) if isinstance(_rs, dict) else {}
        if not isinstance(_rv, dict) or not _rv:
            continue
        _part = []
        _blockers = []
        _v = _rv.get("must_fix") or []
        if isinstance(_v, str):
            _v = re.split(r"[\n;；]+", _v)
        elif isinstance(_v, dict):
            _v = [_v]
        if isinstance(_v, list):
            for _x in _v:
                _s = str(_x.get("detail") if isinstance(_x, dict) else (_x or "")).strip()
                if _s and _s not in ("无", "无。", "none", "None") and _s not in _blockers:
                    _blockers.append(_s)
        if _blockers:
            _part.append("遗留硬伤（必须承接或修正）：\n"
                         + "\n".join("· %s" % x for x in _blockers[:6]))
        if (str(_rv.get("approved")).strip().lower() != "true"
                and str(_rv.get("rewrite_feedback") or "").strip()):
            _part.append("未通过审查的修改意见：%s"
                         % str(_rv.get("rewrite_feedback")).strip()[:240])
        if _ci == chapter_no - 1:
            _nd = str(_rv.get("next_direction") or "").strip()
            if _nd:
                _part.append("审查给出的下一章推进建议：%s" % _nd[:240])
        if _part:
            _rv_chunks.append("第%d章审查：\n%s" % (_ci, "\n".join(_part)))
    if _rv_chunks:
        lines.append("【最近几章审查硬伤（只承接仍影响本章人物/剧情的 must_fix 硬伤与未通过意见；"
                     "普通 issues / 可优化建议不进入本章规划，避免把轻微建议当成必须完成的任务）】\n"
                     + "\n\n".join(_rv_chunks))
    # v1.129 情景卡功能已删除（用户实测无效：加了卡正文AI也没写出对应效果）：
    # 不再要求主AI选卡/自制卡；写作范文参考由系统按本章剧情关键词自动匹配注入
    # （engine._pick_ref_samples，只学写法、不要求情节相同）。
    # 保留正文AI基础文风注入（用户对正文AI的全局限定，第一优先）。
    _base_style_v142 = (getattr(project, "story_writer_prompt", None) or "").strip()
    _base_note_v142 = (getattr(project, "story_style_note", None) or "").strip()
    if _base_style_v142 or _base_note_v142:
        _stylines_v142 = ["【正文AI基础文风（用户对正文AI的全局限定，第一优先，必须遵守）】"]
        if _base_style_v142:
            _stylines_v142.append("- 正文AI角色/风格限定：%s" % _base_style_v142)
        if _base_note_v142:
            _stylines_v142.append("- 风格要点：%s" % _base_note_v142)
        lines.append("\n".join(_stylines_v142))
    lines.append(
        "【设计本章前必须先做的核对（在内部思考中完成，不要写进输出）】\n"
        "· 先通读【前 N 章回顾】的完整正文，以及【主AI管理笔记/笔记库索引/角色当前处境/开放伏笔】："
        "确认上一章停在哪个现场、哪些动作/对话/物件/情绪/关系还悬着，哪些铺垫已经埋下但还没展开或兑现，"
        "人物此刻各自知道什么、误会什么、手里拿着什么；\n"
        "· 再对照故事大纲决定本章走到哪一步：**大纲必须服从已写正文的实际状态**——前文已经发生的细节、"
        "后果、人物状态要接住；已铺垫但还没到爆发的线不要硬塞进本章。若大纲的下一步与现有剧情密度/节奏不合，"
        "应调整章节安排、顺序或把内容拆到后续章，而不是跳过已有剧情、把多个阶段压进一章；\n"
        "· 明确本章在事件链中的位置（铺垫/推进/转折/高潮前奏/收束），据此决定本章只写多少、哪些留给下一章。\n\n"
        "【你的任务】\n"
        "1. **逐条消化【各角色推理结果】**：先理解每个角色的意图/心理/行为逻辑/未来计划/判断/行动倾向/言语倾向与内心矛盾，"
        "判断这些行为形成的合力是否符合本卷主线与用户约束；"
        "**本章的 chapter_beats、approved_direction 与小事件/细节引导必须以这些推理结果为基础**——"
        "人物在正文中的行为逻辑来自角色推理，主AI负责用事件引导让剧情沿主线走、同时不违背人物行为逻辑；\n"
        "   **正文AI看不到这些角色推理原文，也不会收到意图/心理/行为逻辑等字段；你必须把其中对本章有用的结论"
        "转述进 approved_direction 与 chapter_beats，并同时填入 writer_character_notes（按角色逐条写"
        "本章要表现的具体动作/反应/说话方式/信息差）**——写成正文AI能直接照写的可执行要点，"
        "不要只写抽象心理词，也不要只交代『按角色推理写』；"
        "**writer_character_notes 只写本章实际出场、实际影响剧情的角色（不出场不写），写成精炼的行为参考而非逐项检查表；"
        "确需新角色请走 action=new_character 建卡，不要给没有角色卡的人物写要点**；\n"
        "2. **主动设计剧情走向**：只要情节需要（新场景人物、新势力成员、后宫新成员、"
        "推动主线的关键角色等），就主动用 action=add_character 引入新角色"
        "（附完整 new_character 角色卡，人物设定必须完整丰富：appearance/personality/backstory/"
        "goals/values/fears/speech_style/relationships 分开写清，description 写 500-800 字小传；"
        "人物自身的秘密/旧怨可写，但当前主线尚未发生的未来反转与伏笔留给 plot_arc，不要替主AI写死；"
        "**不要生成 first_mes 开场白**），"
        "主AI会自动建档并让该角色本章登场；需要转折或新矛盾时用 new_event 设计新事件；"
        "两者可同时给出；走向没问题才用 none；\n"
        "3. 裁定本章最终走向 approved_direction（**给正文AI的叙事方向，不是固定格式任务单，v1.221 起改为自然段**）：\n"
        "   · **先做连续性硬核对（必须执行，不写进输出）**：逐项对照【前 N 章回顾】的上一章正文——\n"
        "     a) **物件/证据状态**：原件/复印件、谁拿着、放在哪里、是否已归还/放回/销毁/交给谁。"
        "上一章明确写『原件已放回原位』，本章就不得再写『原件在我手里』；"
        "需要证据可改为照片/复印件/另取并交代来源；\n"
        "     b) **能力/代价/规则**：前文已建立的裂纹数量、出刀代价、转嫁条件必须按前文兑现；"
        "前文没建立的秒杀、无代价反噬、凭空转嫁不得在本章临时新增；\n"
        "     c) **动作/位置/持物**：上一章结尾谁坐着/站着/手里拿着什么、正在做什么，"
        "本章开头必须接同一现场，不得无故换掉；\n"
        "     d) 以上任一项与上一章冲突，先改走向再输出；\n"
        "   · **先把这一章当作人物与剧情的一次变化来想**：谁想要什么/害怕什么、发生什么事、为什么发生、"
        "结束时人物关系或局势变了什么；再决定用场景、对话、动作、心理还是叙述承载（关键过程写清楚，过渡可简写）；"
        "禁止只列事件结果或『先做A再做B』式流水账；\n"
        "   · **自然段写法**：用 2~4 段自然中文写清——①本章接住上一章哪个现场/状态；"
        "②本章核心事件（谁—对谁—用什么方式—做了什么—结果如何，必须具体）；"
        "③人物在事件中的目标/反应/变化以及事件带来的后果；"
        "④节奏与详略（哪些瞬间要停住写、哪些过渡一句带过；落到看得见/听得见的动作、物件、声音、光线）；"
        "⑤结尾停在哪个具体画面，如何自然引向下一章；"
        "需要台词/信息就在叙述里写清谁可能说什么或隐瞒什么，但**不强制每类要素都出现、不强制凑台词**；\n"
        "   · **禁止**用『升华/张力/氛围感/细腻/递进/精彩/震撼/推进/展开』等不可执行的空洞词；"
        "把『渲染温馨气氛』改成『写晚饭热气升起时两人谁都不先开口的沉默』，"
        "把『主角展露实力』改成『沈砚用剑脊磕开韩魁的枪尖，退半步再贴身，一剑点在他握枪的虎口上』；"
        "总体≤260字；\n"
        "4. 伏笔管理（v1.100 双账本：事件伏笔=跨章故事线，人物伏笔=角色的未了之事，两条账分开记）：\n"
        "   - **事件性质伏笔**（f_category=\"event\"，默认）：新埋线必须给 storyline（线名，同线后续伏笔沿用同名）、"
        "related_chars（干系人角色名，事件牵涉谁就写谁）、planted_note（怎么埋的，≤60字）。"
        "**埋线不等于埋完**：若本章让某条已开放事件线取得哪怕一小步进展（发现线索/逼近一步/引出新矛盾），"
        "必须把进展写进 progress_update（step 给本章推进的具体一步，动词+对象；next 给下一步该在哪展开/由谁触发）；"
        "开放线本章完全没碰时，在 issues 里评估该线是否应推进（线不能凭空消失）；\n"
        "   - **人物性质伏笔**（f_category=\"character\"）：挂在特定角色身上的未了之事（渐变的秘密状态、临死留言、"
        "未兑现的承诺等）——target_character 必填，台账只记简账，详细前因后果会同步到该角色卡 plot_arc"
        "（本章若是伏笔新埋/推进/了结的关键章，战后更新会更新角色卡）；\n"
        "   - 回收（payoff）：可按伏笔文本、也可按事件线名回收（如『回收打渔令线』）；"
        "检查开放伏笔是否适合在本章自然推进/回收（逾期仅作参考，不为回收硬插戏）；\n"
        "   - **新埋伏笔必须给 planted_note（埋设要点，≤60字）**：写清这枚伏笔这一幕是**怎么露出来的**"
        "——依托的物件/场景/动作/无意间的一句话（如『主角在当铺翻到一封盖着陈记火漆的信，没敢拆』），"
        "供正文AI把埋设写实、供后续回收时精准呼应；\n"
        "5. 知识库维护（kb_update，**只记长期有效的东西**）：仅当本章出现了下列内容才写入——"
        "世界/力量体系的**新规则或设定确认**、称谓/地名/组织的正式定名、"
        "尚未回收且需要长期跟踪的**伏笔锚点**（只写锚点与后续指向，不写本章经过）、"
        "联网搜到且将来要复用的**可迁移灵感**。\n"
        "   **禁止写入**：本章发生了什么、谁做了什么、人物情绪/关系变化、战斗过程、"
        "已经写进正文的剧情流水、角色档案里已有的信息——这些属于章节内容或角色卡，不属于知识库；\n"
        "   每条 ≤50 字、以「- 」开头、写稳定事实（例：『- 临江盐引需盖三方印，缺一印即私盐』"
        "『- 断水剑剑脊旧裂，硬接重兵器会崩刃』）；本章没有新东西就留空数组 [];\n"
        "   已有知识库里的内容不要重复写（系统会自动去重）。\n"
        "5.1 **活跃线程账本维护（thread_updates）**：本章新增/推进/关闭了主线、支线、未解问题，"
        "就写入 thread_updates（title ≤14字、cat=主线/支线/未解问题/其他、summary 当前状态+下一步 ≤60字、"
        "status=open|done）；未闭合的保持 open，真正解决才标 done；没有变化就空数组。"
        "不必为了减少账本条目强行收束或在一章里清多条线。\n"
        "6. 规划本章的**人物/剧情变化**（chapter_beats）：1-3 条，每条 ≤30 字，写清本章要发生的关键变化或行动"
        "（如「李明发现铜钱被换过」「老周被迫承认当年情」）；**不设主场景、不要求每条都有结果，"
        "更不要求每条扩成完整场景**——铺垫/过渡/试探/埋线可以只是人物关系或局势的一步变化。"
        "禁止只写『推进/展开/加深/铺垫/交锋/关系变化』这类空洞短语。"
        "**事件节奏（v1.37 必须遵守）**：一个完整事件（酝酿→发展→高潮→收尾）通常跨多章推进"
        "（几章到十几章、几十章），**绝不在单章内把一个事件从头到尾讲完**——本章 beats 只是当前"
        "事件链上的**一步**（推进一个环节/一个阶段），不是完整事件；参照【故事整体进度】的目标章数"
        "定节奏：目标章数多（长篇）→ 事件放慢、铺垫充分、高潮前置多章酝酿；目标章数少（短篇/紧凑）"
        "→ 事件密度高但也保留铺垫-发展-高潮-收尾的层次，且写完的章节仍与前后文衔接。"
        "**前后衔接**：beats 必须承接【最近章节概要】中上一章结尾的状态/悬念/现场继续推进；"
        "本章结尾为下一章留衔接（未解决的事件/新悬念/情绪余波），不在章内强行收束大事件；"
        "平淡铺垫章完全可以没有高潮，其作用就是酝酿。除非本章恰好处于事件的收尾位置，"
        "否则不要把『完成整个事件』写成 beat。这些变化是给正文AI的叙事参考，不是逐条打卡清单；"
        "正文AI可按人物/剧情需要取舍与融合，但不能写成流水账复述。\n"
        "7. 生成本章规划卡（v2.63 框架驱动，用于指导写作而非硬性条款）：\n"
        "   - planning_note：结合故事框架（本卷主线/故事简介/当前进度/用户约束）说明本章在整体故事中的"
        "定位与要达成的效果，≤60 字（如「以陈管家之死引主角深挖身世，奠定第一卷阴谋基调」；"
        "效果类型由框架决定——推进主线/悬念/情感/铺垫/转折均可，**不预设爽点**）。\n"
    )
    if _fb_block:
        lines.append(
            "8. **处理正文AI核心缺口反馈**（上面只列出 core_gap=true 的人物/剧情缺口；普通描写/节奏建议"
            "不会进入规划）：只判断是否需要在后续安排里补足人物动机/剧情因果/关键过程；采纳就在"
            "chapter_beats / approved_direction 或后续安排里落实；不采纳在 how 里说明理由。"
            "**不得因反馈改动主线走向、固定设定与已写事实**。\n")
    if search_enabled:
        lines.append(
            "9. **联网搜索灵感（可选）**：若你对本章/后续剧情走向没有把握、或希望参考"
            "同类题材的常见写法来设计剧情，可在 search_queries 里给出 1-3 个搜索查询词"
            "（如\"悬疑推理 密室杀人 经典布局\"、\"废土公路片 团队冲突 情节设计\"），"
            "系统会联网搜索并把结果喂回给你重新决策；不需要则留空数组。\n"
        )
    kb_text = kb_prompt or "知识库维护：追加一句话备忘"
    lines.append(
        "仅输出 JSON："
        '{"verdict":"ok"或"adjust",'
        '"issues":["当前走向的问题(可空)"],'
        '"adjustment":{"action":"add_character|new_event|none",'
        '"new_character":{角色卡JSON: name,role,age,gender,personality,traits,values,goals,fears,speech_style,backstory,relationships,appearance,description,scenario,mes_example,system_prompt},'
        '"event":"(仅new_event时必填)新事件描述——按结构写：事件名（拟占用章数范围）；引发的局面/后果或制造的悬念（30-60字，动词+对象，可执行）"},'
        '"approved_direction":"本章走向的最终裁定——用2~4段自然中文写清人物/剧情变化与叙事方向'
        '（接住上章现场→核心事件与因果→人物目标/反应/变化→节奏详略→结尾落点；不强制固定要素名、'
        '不强制凑台词；总体≤260字；禁空洞词见任务说明）",'
        '"chapter_beats":["本章要发生的人物/剧情变化1(≤30字,当前事件链上的一步,非完整事件)","变化2"(1-3条,不设主场景、不要求每条有结果或扩成场景)],'
        '"planning_note":"本章在整体故事中的定位与要达成的效果(≤60字,基于故事框架裁定,不预设爽点)",'
        '"writer_character_notes":[{"name":"角色名","note":"本章要表现的关键状态/反应/说话方式/信息差(≤60字)"}]'
        '(只写本章实际出场、实际影响剧情的角色；不出场不写；无则空数组[]),'
        '"thread_updates":[{"title":"线程名(≤14字)","cat":"主线|支线|未解问题|其他","summary":"当前状态+下一步(≤60字)","status":"open|done"}](本章有新增/推进/关闭才填,无则空数组),'
        '"scene_cards":["(已废弃,不再使用,固定输出空数组[])"],'
        '"scene_cards_reason":"(已废弃,固定输出\\"无\\")",'
        '"new_scene_cards":[],'
        '"feedback_reply":[{"id":"上面反馈条目的id","action":"adopt|partial|decline","how":"一句话：后续怎么安排/为何不采纳"}](无未处理反馈时固定空数组[]),'
        '"foreshadows":[{"f_type":"plant|payoff","f_category":"event|character(事件=跨章故事线/人物=角色未了之事,缺省event)","text":"伏笔内容","storyline":"(事件伏笔必填)事件线名,同线沿用同名,如『打渔令』","related_chars":["(事件伏笔)干系人角色名"],"target_character":"角色名或空","timing":"本卷|下卷|近几章","planted_note":"(仅plant必填,≤60字)埋设要点：借什么物件/场景/动作/台词怎么露出来的"}],'
        '"progress_update":[{"key":"已有事件线的伏笔id或线名","step":"本章该线推进的具体一步(30字内,动词+对象)","next":"下一步该在哪展开/由谁触发(20字内,可空)"}](开放事件线有推进才填,无则空数组),'
        '"need_chapters":["若前文概要不足以支撑判断,列出需要回顾的章节号,如\\"3\\";否则留空数组"],'
        '"kb_update":["%s(可空数组)"],'
        '"search_queries":["(可选,仅联网搜索开启时)需要搜索的查询词;不需要则空数组"]}'
        % kb_text
    )
    return sys, "\n".join(lines)


def adapt_project_scene_card_ai(project, cards):
    """v1.42 主AI按本项目正文AI基础文风（story_writer_prompt + story_style_note）改写项目库情景卡。

    每张卡只调整写法表述（详略/句式/用词/示例口吻），**保持卡名、分类、核心定位与适用情景
    完全不变**——卡仍然只讲该情景怎么写、不写怎么做，只是让它读起来、执行起来契合本项目
    正文AI的基础文风。只改项目库，无关总库。返回 (sys, user)。
    """
    sys = (
        "你是一位资深小说主笔兼情景写作规则设计师。用户给定了本项目正文AI的**基础文风**"
        "（全文第一优先的全局风格限定）。下面每张情景规则卡都要**保持情景内核与结构完全不变**，"
        "只把写法表述调整到契合该基础文风：该浓的浓、该省的省，句式口吻、详略取舍、示例风格"
        "贴合基础文风，但卡的适用情景、核心定位、自检清单的**语义**一个字都不许丢，也不许新增"
        "剧情/行为指令（卡只讲怎么写）。"
    )
    _lines = ["【正文AI基础文风（第一优先，适配必须契合它）】"]
    _base = (getattr(project, "story_writer_prompt", None) or "").strip()
    if _base:
        _lines.append("- 正文AI角色/风格限定：%s" % _base)
    _note = (getattr(project, "story_style_note", None) or "").strip()
    if _note:
        _lines.append("- 风格要点：%s" % _note)
    if not (_base or _note):
        _lines.append("（项目未设置基础文风——按卡的原写法保持，只做轻度润色）")
    _lines.append("【待适配情景卡（逐张输出 adapted，name 保持原名，content 为适配后的完整卡内容）】")
    for _i, _c in enumerate(cards, 1):
        _nm = str((_c or {}).get("name") or "").strip()
        _ct = str((_c or {}).get("content") or "").strip()
        _lines.append("%d. 卡名：%s\n卡内容：\n%s" % (_i, _nm or "未命名", _ct or "（空）"))
    _lines.append(
        '仅输出 JSON：{"adapted":[{"name":"卡名原样保留","content":"适配后的完整卡内容"},...]}——'
        '每张输入卡对应一条 adapted；卡名保持一致；content 是完整新卡（含核心定位+分节+自检清单），'
        '不得省略结构。')
    return sys, "\n".join(_lines)


def _writer_prior_context(project, store, chapter_no, inferences):
    """v1.92 正文AI「前文脉络」增强：开放伏笔台账（含埋设要点）+ 出场关键角色的
    立场/动机/行事风格——正文AI据此写言行，不再只凭几句裁定干写。返回块文本或空串。"""
    blocks = []
    try:
        fs_block = open_foreshadows_text(store.load_foreshadows(), current_no=chapter_no)
        if fs_block and fs_block != "（当前无开放伏笔）":
            blocks.append("【前文伏笔台账（埋过的线不能断：正文涉及这些伏笔时按「埋设要点」写实，"
                          "该回收时呼应埋设；按当前剧情需要自然推进，不为回收硬插戏）】\n%s"
                          % fs_block)
    except Exception:
        pass
    stance_lines = []
    for char_id, data in list(inferences.items())[:7]:
        card = None
        lib = None
        try:
            card, lib = store.load_character(char_id)
        except Exception:
            card = None
            lib = None
        name = data.get("_name") or (getattr(card, "name", None) if card is not None else None) or char_id
        role = (getattr(card, "role", "") or "").strip() if card is not None else ""
        bits = []
        if card is not None:
            # v1.129 完整人设注入：正文AI写该角色时必须照着人设与随身物品/技能写，
            # 不再只给 60 字的立场摘要（用户："本章涉及人物的相关人设包括物品杂七杂八的"）。
            for label, attr in (
                    ("身份", "role"),
                    ("外貌气质", "appearance"),
                    ("形象", "description"),
                    ("性格", "personality"),
                    ("说话风格", "speech_style"),
                    ("目标", "goals"),
                    ("原则", "values"),
                    ("忌惮", "fears"),
                    ("行事风格", "traits"),
                    ("人物线", "plot_arc")):
                v = getattr(card, attr, "")
                if isinstance(v, (list, tuple)):
                    v = "、".join(str(x) for x in v if str(x).strip())
                v = str(v or "").strip()
                if v:
                    bits.append("%s：%s" % (label, v))
            if (card.mes_example or "").strip():
                bits.append("口头示例：%s" % card.mes_example.strip())
        # 信息库（外在信息）：当前处境 + 知道的情报 + 隐秘/物品/技能等备注
        if lib is not None:
            _sc = str(getattr(lib, "scenario", "") or "").strip()
            if _sc:
                bits.append("当前处境：%s" % _sc)
            _kn = [str(k.get("info") or "").strip() for k in (getattr(lib, "knowledge", None) or [])
                   if isinstance(k, dict) and str(k.get("info") or "").strip()]
            if _kn:
                bits.append("已知情报：%s" % "；".join(_kn))
            _sec = [str(s).strip() for s in (getattr(lib, "secrets", None) or []) if str(s).strip()]
            if _sec:
                bits.append("隐秘/持有物：%s" % "；".join(_sec))
            _notes = str(getattr(lib, "notes", "") or "").strip()
            if _notes:
                bits.append("随身/物品备注：%s" % _notes)
        if not bits:
            continue
        stance_lines.append("■ %s：%s" % (
            (("%s（%s）" % (name, role)) if role else name), "；\n  ".join(bits)))
    if stance_lines:
        blocks.append("【本章出场角色完整档案（人设/外貌/说话风格/物品持有/已知情报/隐秘/人物线）"
                      "——正文AI写这些角色时必须照其形象与随身物品/能力写言行，"
                      "不得凭空另造形象或物品；本章意图决定这一章的动作】\n%s"
                      % "\n".join(stance_lines))
    return "\n\n".join(blocks)


# ---------- v1.123 临时细纲（活大纲）：主AI按 N 章动态生成/调整的详细规划 ----------
def arc_plan_ai(project, store, start, end, user_hint="", existing_arcs=None,
                mode="new"):
    """拼装临时细纲 生成(mode="new")/调整(mode="adjust") 的系统提示与用户消息。

    与固定大纲（story_brief/world/rules）的区别：固定大纲是用户定稿、几乎不改的
    「大方向」约束；临时细纲是主AI自由把控的「下一批章节怎么走」，用户可给提示词
    要求调整、也可直接手动改文本。写第 N 章时把覆盖该章的细纲注入正文AI
    （见 match_arc_note）。

    生成输入：固定大纲/世界观/规则 + 主AI笔记/已写章节/开放伏笔 + 已有细纲
    （防止冲突或重复）+ 用户提示词（可为空："按主线自然推进"）+ 目标区间 N~M 章。
    existing_arcs：已有细纲列表（[{start,end,title,note}]）。返回 (sys, user)。
    """
    sys_txt = (
        "你是小说项目的主AI（剧情总监）。现在要为接下来的章节编写「临时细纲」："
        "在**不偏离固定主线设定**的前提下，把第 %d~%d 章的具体走向规划成可执行的分章细目，"
        "让正文AI直接照着写。\n"
        "【临时细纲的定位】固定大纲定大方向，临时细纲定具体章节怎么走；它可随时调整重写，"
        "但必须与固定大纲、已写章节、开放的伏笔账本保持自洽，不得推翻已有设定。\n"
        "【生成规则】\n"
        "1. 基于固定大纲/世界观/规则与现有记录信息（笔记/角色动向/伏笔）来定内容，"
        "不脱离主线自由发挥；\n"
        "2. 章与章之间要有清晰的推进逻辑（前章结尾承接后章开头），事件、冲突、揭晓有因果链；\n"
        "3. 用具体的人物、地点、事件、对话要点来写，杜绝「推动主线」「加深矛盾」这种空话；\n"
        "4. 每章给出：本章要发生的事、要埋的伏笔/收的线（没有就写无）、章末钩子；\n"
        "5. 总篇幅控制在每章 40~90 字左右（足够指导写作，不写小说正文）。\n"
        "只输出细纲正文，不要输出 JSON、不要解释说明、不要加标题以外的多余内容。"
        % (start, end))

    lines = ["【用户对主AI的全局要求（最高优先）】%s"
             % ((project.story_main_prompt or "").strip() or "（无）"),
             fmt_story(project),   # 固定大纲/世界观/规则/本卷进度
             ]
    # 主AI笔记 + 角色动向 + 伏笔（现有记录信息，决定后续章节内容时必须参考）
    summary = (project.story_summary or "").strip()
    if summary:
        lines.append("【主AI管理笔记（剧情压缩卷）】%s" % summary)
    try:
        done = sorted(store.list_chapter_indices())
        if done:
            rec = [i for i in done if i <= end][-3:]
            parts = ["——第%d章《%s》——%s" % (i, store.load_chapter(i).title or "",
                                             (store.load_chapter(i).brief or (store.load_chapter(i).content or "")))
                     for i in rec if store.load_chapter(i)]
            if parts:
                lines.append("【最近几章剧情摘要（衔接参考）】\n%s" % "\n".join(parts))
    except Exception:
        pass
    try:
        fhs = [f for f in store.load_foreshadows() if not f.is_closed]
        if fhs:
            lines.append("【未回收伏笔（细纲里安排回收或至少保持不矛盾）】%s"
                         % "；".join(str(f.text or "") for f in fhs[:10]))
    except Exception:
        pass
    chars = project.story_characters or []
    if chars:
        lines.append("【重要角色档案（细纲里动用的角色必须符合其定位）】%s"
                     % "；".join("%s：%s" % (c.get("name", ""), str(c.get("info", "")))
                                 for c in chars[:10] if isinstance(c, dict)))

    # 已有细纲参考：离目标区间最近的已有段落（生成新模式时参考衔接）
    arcs = [a for a in (existing_arcs or []) if isinstance(a, dict)]
    if arcs:
        nearby = sorted(arcs, key=lambda a: abs(int(a.get("start", 0) or 0) - start))[:3]
        lines.append("【已有临时细纲（只作衔接参考，避免与历史规划自相矛盾；"
                     "若与本次要求冲突，以本次要求为准并自然衔接前后）】")
        for a in nearby:
            lines.append("- 第%s~%s章《%s》：%s" % (a.get("start"), a.get("end"),
                                                   a.get("title", ""),
                                                   str(a.get("note", ""))))

    # v1.130 正文AI写作反馈：执笔者说「事件没写够/需要补什么」时，细纲要把这些诉求安排进去
    _fb_block = writer_feedback_block(project)
    if _fb_block:
        lines.append(_fb_block)
        lines.append("【安排要求（必须落实）】上面反馈里成立的诉求（如某场对决没写完、突破过程被压缩、"
                     "需要补一轮铺垫或单独一章写突破）要在本区间细纲里安排出具体章节与内容；"
                     "不成立的可以不安排，但不得改动主线与固定设定。")

    # 用户提示词：生成新模式或按提示词调整模式
    hint = (user_hint or "").strip()
    if mode == "adjust":
        lines.append("【你的任务（调整模式）】针对第 %d~%d 章的现有规划（上面「已有临时细纲」"
                     "里对应区间的部分），按用户下面的提示词进行调整/重写——"
                     "保留仍然合适的部分，改动用户要求的部分，并让整段仍前后连贯。"
                     "用户提示词：%s" % (start, end, hint or "（无具体指示，按你的判断结合现有记录优化）"))
    else:
        lines.append("【你的任务】编写第 %d~%d 章（共 %d 章）的临时细纲。"
                     "%s" % (start, end, end - start + 1,
                             ("用户对本区间的提示词：%s" % hint) if hint else
                             "（用户未给提示词：按主线自然推进，合理拆解本区间剧情）"))
    user = "\n".join(lines)
    return sys_txt, user


def match_arc_note(project, ch_no):
    """返回覆盖第 ch_no 章的临时细纲注入块；多条覆盖时取 start 最大者；无则空串。

    与 chapter_plans（用户手写的固定写作计划）并存：细纲是主AI动态维护的活大纲，
    写章时注入正文AI（engine.generate_draft 拼装提示词时调用）。
    """
    arcs = [a for a in (getattr(project, "story_arcs", None) or [])
            if isinstance(a, dict)
            and int(a.get("start", 0) or 0) <= int(ch_no)
            <= int(a.get("end", 0) or 0)]
    if not arcs:
        return ""
    best = max(arcs, key=lambda a: int(a.get("start", 0) or 0))
    title = str(best.get("title", "") or "").strip()
    note = str(best.get("note", "") or "").strip()
    head = "【临时细纲（活大纲：主AI维护的第%d~%d章规划，本章按此推进，但不得与固定大纲冲突）】" \
        % (int(best.get("start", 0) or 0), int(best.get("end", 0) or 0))
    if title:
        head += "\n细纲主题：%s" % title
    if note:
        head += "\n%s" % note
    return head


def write_chapter(project, store, chapter_no, scene_focus, direction, inferences,
                  foreshadow_lines, target_chars, recent_chapters=3, draft="",
                  beats=None, planning_note=None, cliche_watch=None,
                  scene_cards=None, min_chars=None, max_chars=None,
                  ref_samples=None, character_notes=None, revise_base=""):
    """正文AI写作本章正文。

    recent_chapters：注入最近 N 章正文全文（默认3，设置页可配），保证行文衔接；
    剧情压缩卷（story_summary）一并给出；主AI知识库（story_knowledge）不注入正文AI。
    draft：用户提供的本章草稿（可详细可粗略），AI 在草稿情节基础上扩写润色，禁止改变剧情。
    beats：主AI规划的本章人物/剧情变化参考（1-3 条，不是逐条打卡清单）。
    planning_note：v2.63 主AI基于故事框架裁定的本章意图（定位与效果，供定调，非硬条款）。
    cliche_watch：v2.63 主AI判断的本章套路陷阱规避点（负向约束，写作时主动规避）。
    scene_cards：v1.17 主AI按本章正文类型选中的情景规则卡（[{"name","content"}]），逐条注入。
    min_chars/max_chars：v1.17 用户自设的正文长度上下限（None=按 target×0.8/×1.15 自动）。
    ref_samples（v1.129，v1.130 改为「事件写法范例」）：用户范文片段库中按本章事件匹配到的
    片段（[{text, note, event}]）——参考的是**同类事件怎么写具体**（起手/试探/交锋/建立优势/
    胜负落地等展开层次与动作、感官细节的填充方式），不是文风；情节不必相同，
    严禁照抄其中的人名/专名/原文句子。
    """
    lore_text = fmt_lore(project, "\n".join([
        _recent_scan(project, store), scene_focus, direction, draft or ""]))
    lore_bullet = ("- 严格遵循【项目设定锚点】（若有）：人物状态/能力/关系、地点方位、"
                   "世界观规则不得与锚点或前文已定设定冲突；\n") if lore_text else ""
    # v2.62：黄金三章（开篇钩子）+ 承接上章结尾（续写衔接）
    # v2.63：开场方式由故事框架决定，不再硬性规定「危机/紧迫开场」
    # v1.170 用户要求：系统/默认写作要求只保留职责与必要事实，不再内置“开篇怎么写”的创作规则。
    # 开篇节奏、人物初见方式等由用户在文风/主AI提示词里自行设定。
    golden_bullet = ""
    handover_bullet = ("- 承接上章结尾（硬要求）：开笔前先读【上章结尾现场】，本章开头必须从"
                       "上一章停下的时间/地点/动作/半句话直接续起，先回应上章结尾的悬念、情绪与现场，"
                       "再推进本章事件——不得另起炉灶重新开场、不得重复概述上章、人物无需再自我介绍"
                       "（读者是连续看下来的）。除非主AI明确在本章方向里写了「转场/时间跳」，否则默认"
                       "无缝衔接；\n"
                       "- 若主AI要求转场/时间跳跃：也必须先用一两句交代怎么从上一章的画面过渡过来"
                       "（如「次日」「山门外」），不许瞬移式跳接；\n") if chapter_no > 1 else ""
    beats_block = ""
    if beats:
        beats_block = "【本章人物/剧情变化参考（主AI规划，不是逐条打卡清单；按叙事需要取舍融合，"
        beats_block += "不能遗漏关键人物动机/剧情因果，但不要写成流水账复述）】\n" + \
            "\n".join("· %s" % b for b in beats)
    intent_block = ""
    if planning_note and str(planning_note).strip():
        intent_block = "【本章意图（主AI基于故事框架裁定，据此定调，不视为固定模板）】%s" % \
            str(planning_note).strip()
    notes_block = ""
    if character_notes:
        _cn = character_notes
        if isinstance(_cn, str):
            _cn = [{"name": "", "note": _cn}]
        elif isinstance(_cn, dict):
            if "name" in _cn or "note" in _cn:
                _cn = [_cn]
            else:
                _cn = [{"name": _k, "note": _v} for _k, _v in _cn.items()]
        _nl = []
        for _it in (_cn or []):
            if isinstance(_it, dict):
                _nm = str(_it.get("name") or "").strip()
                _nt = str(_it.get("note") or "").strip()
                if _nt:
                    _nl.append("· %s：%s" % (_nm or "角色", _nt))
            elif str(_it).strip():
                _nl.append("· %s" % str(_it).strip())
        if _nl:
            notes_block = ("【主AI转述的角色行为要点（正文AI看不到角色推理原文，只按这些可执行要点写）】\n"
                           + "\n".join(_nl))
    revise_block = ""
    if revise_base and str(revise_base).strip():
        revise_block = ("【待修改的当前正文（打回重写用）】\n"
                        "下面是本章已经写出的正文。默认**保留其中已经写好的场景、句子与细节**，"
                        "只按【修改意见】扩写或改写指定段落；不要无故推倒重写没问题的部分。"
                        "若修改意见明确指出结构/顺序/节奏需要大改（如场景顺序错、整段该删该重排），"
                        "允许按意见重组对应段落，但必须复用原稿中可用的场景和细节。"
                        "输出仍是完整的正式正文。\n%s" % str(revise_base).strip())
    # v1.154 三段式顺序：续写起点（最前）→ 主AI本章要求 → 参考资料（设定/前文/范例）
    _head = []
    _main = ["【主AI本章要求（先执行这几块；范例只供局部写法参考，不决定本章要写多细；两者冲突时以主AI为准）】"]
    _refs = [
        fmt_story(project, include_blueprint=False),
        "【主AI管理笔记（剧情压缩卷）】%s" % ((project.story_summary or "").strip() or "（暂无）"),
    ]
    _tail = []
    # v1.148 上章结尾现场：正文AI的直接起笔点。以前前文全文沉在尾部当"参考"，
    # 正文AI「接前文意愿弱」——现在把上一章最后一段提炼到最前面并立为硬接续点。
    # v1.152：上章结尾现场扩到 900 字，并留存最后一句，供末尾“起笔自检”重复强调
    _prev_tail = _prev_last = _prev_title = ""
    _prev_index = 0
    if chapter_no > 1:
        _prev_idx = [i for i in sorted(store.list_chapter_indices()) if i < chapter_no]
        if _prev_idx:
            _pl = store.load_chapter(_prev_idx[-1])
            if _pl and _pl.status == "approved" and (_pl.content or "").strip():
                _c = _pl.content.strip()
                _prev_tail = _c[-900:].rstrip()
                _prev_title = _pl.title or ""
                _prev_index = _pl.index
                _flat = _prev_tail.replace("\n", " ").strip()
                _cut = max(_flat.rfind("。"), _flat.rfind("！"), _flat.rfind("？"),
                           _flat.rfind("…"))
                _prev_last = (_flat[_cut + 1:].strip()
                              if _cut >= 0 and len(_flat) - _cut > 2 else _flat[-90:])
                _head.append("【上章结尾现场（本章开头必须从这里直接接起）】\n"
                             "——第%d章《%s》结尾最后 900 字——\n%s"
                             % (_prev_index, _prev_title, _prev_tail))
                _head.append("铁律：本章开头必须从上面的现场直接续写——同一时间/地点/动作/半句话延续，"
                             "先回应上章结尾的悬念/情绪/现场，再推进本章事件；不得另起炉灶、"
                             "不得重复概述上章、人物无需再自我介绍（读者是连续看下来的）；"
                             "主AI明说转场才允许切换画面，转场也要交代过渡。\n"
                             "**接续 ≠ 复读**：不要原样照抄上章最后一句/最后半句再往下接（v1.153）；"
                             "要从它的**下一拍**写起——一个动作、一个反应、一句对话，"
                             "让读者看出「接着刚才」，而不是把上章结尾重贴一遍。")
    # v1.92 正文AI前文脉络：开放伏笔台账（含咋埋的）+ 出场角色立场动机行为
    prior_block = _writer_prior_context(project, store, chapter_no, inferences)
    if prior_block:
        _refs.append(prior_block)
    if lore_text:
        _refs.append(lore_text)
    _main += [
        beats_block,
        intent_block,
        "【本章场景焦点】%s" % scene_focus,
        "【主笔裁定与写作方向】%s" % direction,
    ]
    if notes_block:
        _main.append(notes_block)
    if revise_block:
        _main.append(revise_block)
    # v1.170 用户要求：不再内置“谁该出场/初次见面怎么写”的创作规则——这些由主AI方向与用户设定决定。
    # 最近 N 章正文全文（供行文衔接/风格延续参考；0 表示不读前文）
    done = sorted(store.list_chapter_indices())
    recent_n = int(recent_chapters or 0)
    if done and recent_n > 0:
        tail = [i for i in done if i < chapter_no][-recent_n:]
        if tail:
            _refs.append("【前 %d 章正文（衔接参考——续写必须从**上一章结尾**的原句/现场接起，"
                         "不得另起炉灶；上一章话说到一半就从半句续，场景悬在哪就从哪开始）】"
                         % len(tail))
            for i in tail:
                ch_prev = store.load_chapter(i)
                if ch_prev and ch_prev.status == "approved":
                    content = ch_prev.content or ""
                    # v1.161 用户铁律：正文AI读前文一律全文，不再按 >20000 字省略中间段
                    excerpt = content
                    _refs.append("——第%d章《%s》——\n%s" % (
                        ch_prev.index, ch_prev.title or "", excerpt))
    if foreshadow_lines:
        _main.append("【本章伏笔指令】%s" % "；".join(foreshadow_lines))
    style_ref = (project.story_style_ref or "").strip()
    if style_ref:
        _refs.append(
            "【参考文风样本（用户指定的文风标杆，写作时必须主动模仿其语感、句式、节奏与描写手法，"
            "但不能照抄其内容）】\n%s" % style_ref)
    style_note = (project.story_style_note or "").strip()
    if style_note:
        _refs.append(
            "【风格要点（归纳自文风样本与前文，写作时整体体现这种文风，不可写成相反风格；"
            "不要求逐条照搬句式）】\n%s" % style_note)
    # v1.129 情景卡注入已彻底删除（用户要求下线该功能）——即使调用方传 scene_cards 也忽略。
    # 写作参考改由下方【写作范文参考】块提供（用户范文片段库自动匹配）。
    if draft and draft.strip():
        _refs.append("【本章草稿（用户提供，**必须以其情节为底**扩写润色成正式正文，禁止改变剧情）】\n%s"
                     % draft.strip())
    # v1.129 写作范文参考（替代情景卡）；v1.130 语义=同类事件的内容范例；
    # v1.138 改为「学讲故事」：范例回答"同样一件事怎样讲才好看"，不是情节/道具模板。
    if ref_samples:
        _ref = ["【同类事件范例（用户提供）】\n"
                "范例只展示同类事件可用的写法（起手/试探/交锋/反应/收束的详略取舍、动作反应与节奏），"
                "不是每章都必须照搬的展开模板；主AI决定本章发生什么、写多细。若本章只是过渡/铺垫/伏笔，"
                "可只借局部手法，不必写成完整大场面；两者冲突时以主AI为准，"
                "不得为了套范例把剧情拉长或加戏。只参考写法，禁止照抄句子、人名、专名。"]
        for _i, _s in enumerate((ref_samples or []), 1):
            _t = str((_s or {}).get("text") or "").strip()
            _n = str((_s or {}).get("note") or "").strip()
            _ev = str((_s or {}).get("event") or "").strip()
            _ti = str((_s or {}).get("title") or "").strip()
            _tag = "｜".join([x for x in (_ev, _ti, _n) if x])
            if _t:
                _ref.append("■ 范例%d%s：\n%s"
                            % (_i, ("（%s）" % _tag) if _tag else "", _t))
                if (_s or {}).get("raw"):
                    _ref.append("（以上是整本素材里截取的相关段落，可能不完整："
                                "只借它讲故事的手法，不要当成完整事件的节奏模板。）")
        if len(_ref) > 1:
            _refs.append("\n".join(_ref))
    # v1.17 篇幅上下限：用户自设（min_chars/max_chars）优先，否则按目标×0.8/×1.15 自动
    if min_chars and max_chars and int(min_chars) > 0 and int(max_chars) >= int(min_chars):
        _lo = max(300, int(min_chars))
        _hi = int(max_chars)
        _len_text = ("本章参考篇幅约 %d～%d 字（中文）；以人物/剧情完整为先，"
                     "不为凑字数注水，也不为压字数删掉关键动机/因果/转折过程"
                     % (_lo, _hi))
    else:
        _len_text = ("本章参考篇幅约 %d 字（约 %d～%d 字，中文）；以人物/剧情完整为先，"
                     "不为凑字数注水，也不为压字数删掉关键动机/因果/转折过程"
                     % (target_chars, max(300, target_chars - 500), target_chars + 500))
    _tail.append(
        "【写作要求】\n"
        "- 篇幅（参考，不因字数偏差自动判失败）：%s；\n"
        "- 对话要贴合各角色说话风格，行为要符合其意图；\n"
        "- 以人物与剧情为先：根据本章要完成的人物/剧情变化选择承载方式（场景、对话、动作、心理或叙述）；"
        "关键的人物动机、剧情因果与转折过程必须写清楚，不能只复述结果；过渡和低价值信息可以简写；"
        "不要求每个剧情点都扩成完整场景，也不要为了凑场景把故事写成流水账；\n"
        "- 招式/技能/法宝/称号的威力与代价要与使用者实力层级相称"
        "（凡人武者不用毁天灭地之招、低阶不用高阶禁术）；\n"
        "%s"
        "%s"
        "- 若提供了【本章草稿】：以其情节为底**扩写润色**成正式正文——补足描写与细节、"
        "**可调整叙事结构**（如视角、叙述顺序）以优化叙事，"
        "但**禁止改变剧情走向、事件内容、人物决定与对话含义**；输出是完整的正式正文，"
        "不保留草稿的痕迹（不要出现'草稿'字样）；\n"
        "- 行文语感与前面已写章节保持一致（无前文时按用户提供的文风要求）；\n"
        "%s"
        "- 人物言行要合乎身份、人设与场景逻辑（动手有动机、强弱分明）；\n"
        "- 先输出一行章节标题（格式：第%d章 标题），空一行后输出正文。"
        % (_len_text, golden_bullet, handover_bullet, lore_bullet, chapter_no)
    )
    # v1.01 章节标题风格引导：贴合本书类型与书名气质；v1.88 支持用户自定义命名规则
    # （story_title_rules，项目页「文风参考」可填，填了最高优先——不硬禁任何句式，
    # 只要求「合适、贴内容、合类型」）
    _trules = ((project.story_title_rules or "") if project is not None else "").strip()
    # v1.155 已有章节标题：写章时就要求不重复，减少落库后重起标题的额外调用
    _used_titles = []
    for _i in sorted(store.list_chapter_indices()):
        if int(_i) == int(chapter_no):
            continue
        _chx = store.load_chapter(_i)
        if _chx and (_chx.title or "").strip():
            _used_titles.append(_chx.title.strip())
    if _used_titles:
        _tail.append("- 本章标题**不得与已有章节标题重复**（已有：%s）；"
                     "要浓缩本章发生的事，同义换字也算重复。"
                     % "、".join(_used_titles[-80:]))
    if _trules:
        _tail.append(
            "- 章节标题要浓缩**本章发生的事**（冲突/转折/威胁/秘密/动作/抉择/悬念），"
            "贴合书名《%s》的气质，一般 2~10 字（文学向可略长）；\n"
            "- 【你为本书设定的章节标题命名规则（最高优先，必须执行）】\n%s"
            % (project.title or "", _trules))
    else:
        # 内置默认规则（与「重置为默认」按钮同一文本，见 DEFAULT_TITLE_RULES）
        _tail.append(DEFAULT_TITLE_RULES)
    # v1.152 起笔自检放末尾（长提示词末尾注意力最强）：把上章最后一句再钉一次
    if _prev_tail:
        _anchor = (_prev_last or _prev_tail.replace("\n", " ").strip()[-90:]).strip()
        _tail.append("【起笔自检（动笔前最后确认，必须通过）】")
        _tail.append("1. 本章第一段是否从「%s」这个现场/半句话直接接起？"
                     "**而且没有原样复读这句话？**不是/复读了，就重写开头，不要往下写。"
                     % _anchor[:110])
        _tail.append("2. 上章结尾的人物、地点、正在做的事，有没有被无故换掉或跳过？")
        _tail.append("3. 如果本章确实要换时间/场景，第一段有没有用一两句交代过渡"
                     "（如「次日」「回到城中」）？没交代就是断裂。")
        _tail.append("4. 读者刚看完上章最后一句，紧接的下一段能不能看出「接着刚才」？"
                     "看不出来，就重写第一段。")
    lines = _head + _main + _refs + _tail
    return writer_system(project), "\n".join([x for x in lines if str(x).strip()])


def repair_chapter_must_fix(project, chapter, must_fix=None, feedback="",
                            target_chars=0):
    """v1.222：主AI审查指出 must_fix 时，先做定点修复（返回最小编辑），避免整章重写丢失局部注意力。
    模型判断问题是否适合局部编辑：适合则给 old/new 精确片段；确需整章调整才返回 mode=rewrite。
    """
    mf = [str(x).strip() for x in (must_fix or []) if str(x).strip()]
    if not mf and feedback:
        mf = [str(feedback).strip()]
    sys = (
        "你是本项目的正文AI，现在执行一次**定点修复**：主AI审查已经指出本章必须修改的问题。"
        "你的目标是准确修掉这些问题，同时尽量保持原正文中已经成立的人物、场景、节奏和文字。\n"
        "先判断这些问题属于哪种情况：\n"
        "- 局部可修复（一句话/一段话的指代不清、事实衔接、局部逻辑、措辞导致误读等）："
        "返回 mode=patch，只给最少必要的 edits；每条的 old 必须是【本章当前正文】中逐字出现的唯一片段，"
        "new 是替换后的文字，未涉及的部分保持原样；\n"
        "- 问题涉及整章结构、大段缺失、主线冲突，局部替换无法解决：返回 mode=rewrite、edits=[]，"
        "调用方会走整章重写。\n"
        "要求：完整解决【必须修改】里的每一条；【必须修改对应意见】用于理解位置和改法；"
        "编辑范围只覆盖必须修改项直接涉及的文字，保持其他已经成立的段落不动。\n"
        "只输出 JSON 对象，不要输出解释。"
    )
    parts = [
        "【必须修改（必须全部解决）】\n" + "\n".join("· %s" % x for x in mf[:6]),
    ]
    if str(feedback or "").strip():
        parts.append("【必须修改对应意见（用于定位与改法参考）】\n%s" % str(feedback).strip())
    parts.append("【本章当前正文（old 必须从这里逐字摘取）】\n%s" % (chapter.content or ""))
    parts.append(
        "【输出 JSON 格式】\n"
        '{"mode":"patch|rewrite","edits":[{"old":"当前正文中唯一出现的原文片段",'
        '"new":"替换后的文本"}],"reason":"一句话说明"}'
    )
    return sys, "\n\n".join(parts)


def fix_opening(project, chapter, prev_tail, prev_title="", prev_index=0, hint=""):
    """v1.156 只修本章开头与上章的衔接（不重写全章）。

    返回 (sys, user)：模型输出 {"opening": 新开头, "resume_anchor": 原文续接句}，
    由 engine 按 resume_anchor 在原正文里定位后拼接，后面的正文一个字不改。
    v1.157：判断窗口=本章前 1000 字；改写范围由模型/主AI意见决定（通常 300~1000 字），
    允许带一两句过渡的转场，不强行拉回上章现场。
    """
    sys = ("你是本项目的正文AI，现在只做一件小事：修正本章开头与上一章结尾的衔接。"
           "改动范围只限开头（改多少由你判断，通常 300~1000 字，够把衔接补顺即可，"
           "不要为了凑字数扩写；不要覆盖到本章第一个大转折之后），"
           "本章后面的正文一个字都不能改。")
    parts = [
        fmt_story(project),
        "【上章结尾（第%d章《%s》最后 900 字）】\n%s"
        % (int(prev_index or 0), prev_title or "", (prev_tail or "").strip()),
        "【本章当前开头（前 1000 字，衔接判断与改写都基于这一段）】\n%s"
        % (chapter.content or "")[:1000],
    ]
    if str(hint or "").strip():
        parts.append("【主AI审查意见（按它改；具体改多少由你判断）】%s"
                     % str(hint).strip())
    parts += [
        "【修正要求】\n"
        "- 新开头要从上章停下的**下一拍**写起（同一时间/地点/动作的延续，"
        "一个动作、一个反应或一句对话），让读者看出「接着刚才」，再推进本章事件；\n"
        "- **绝对不要原样复读上章最后一句/最后半句**，也不要把上章结尾重贴一遍；\n"
        "- **不要重述上章已经写过的动作与信息**（刚做过的事、刚说过的话、刚交代的金额/地点），"
        "只写这些之后的下一拍；新开头可以自然地承接现场，但不能变成上章的摘要；\n"
        "- **允许转场/时间跳跃**：如果本章本来就是换时间/换地点开场，"
        "用一两句话交代过渡（如「次日」「三日后」「回到城中」「与此同时」）即可，"
        "不需要强行拉回上章现场；\n"
        "- 不改本章后续已经写好的剧情、人物决定与对话，只换开头这一段。",
        "【输出】仅输出 JSON：\n"
        '{"opening":"改写后的开头（约 300~1000 字，写到原文续接处为止；'
        '不要包含 resume_anchor 那句话）",'
        '"resume_anchor":"紧接着要继续使用的本章原文第一句（从【本章当前开头】里**原样摘录**'
        '10~40字，一字不改，不要加引号）"}'
    ]
    return sys, "\n\n".join(parts)


def extend_chapter(project, chapter_no, content, target_chars, need_chars,
                   direction="", beats=None):
    """v1.156 字数不足时的「续写补足」：只输出接着往下写的新增正文，不重写已有内容。"""
    sys = ("你是本项目的正文AI。本章正文已经写好，但字数不足，需要你顺着最后一句话"
           "继续往下写一段，把还没写足的剧情补完。**只输出新增的续写正文**，"
           "不要重写、不要重复已有内容、不要总结前文、不要写章节标题或任何说明。")
    parts = [
        fmt_story(project),
        "【本章已写的完整正文（不要改动、不要复述）】\n%s" % (content or ""),
    ]
    if direction and str(direction).strip():
        parts.append("【本章写作方向（继续遵循）】%s" % str(direction).strip())
    if beats:
        parts.append("【本章剧情点（把尚未写足的补完）】\n" +
                     "\n".join("· %s" % b for b in beats))
    parts.append(
        "【续写要求】\n"
        "- 从上面正文的**最后一句直接往下写**（下一拍），不要重新开场、不要复述已写内容；\n"
        "- 本次新增约 %d 字（全章目标约 %d 字）；把没写够的环节写足，不注水、不拖沓；\n"
        "- 人物、地点、时间线与已写正文保持一致；结尾自然收束，不要写「未完待续」。\n"
        "现在只输出续写的新增正文。" % (max(200, int(need_chars)), int(target_chars)))
    return sys, "\n\n".join(parts)


def condense_chapter(project, chapter_no, content, low_chars, high_chars):
    """v1.156 字数超限时的「压缩重写」：保留全部剧情与对话含义，只压缩冗余描写。"""
    sys = ("你是本项目的正文AI。本章正文超出了参考篇幅，需要你把它**压缩重写**。"
           "必须保留核心人物动机、剧情因果、关键人物决定、关键对话含义与结尾钩子，只删减冗余描写、"
           "重复铺陈、可有可无的修饰；不得删掉人物动机或剧情因果的关键过程，不得改变结局与人物关系。"
           "只输出压缩后的完整正文，不要标题、不要修改说明。")
    parts = [
        fmt_story(project),
        "【本章正文（当前 %d 字，需要压缩到 %d～%d 字）】\n%s"
        % (len(content or ""), int(low_chars), int(high_chars), content or ""),
        "【压缩要求】\n"
        "- 参考目标 %d～%d 字（中文）；\n"
        "- 关键人物动机/剧情因果/人物决定必须保留，对话的核心意思不能变，只压缩描写与铺陈；\n"
        "- 不改变章节开头与上章的衔接，不改变结尾钩子；\n"
        "- 输出完整的压缩后正文（不要「第N章」标题，不要解释）。"
        % (int(low_chars), int(high_chars))
    ]
    return sys, "\n\n".join(parts)


def retitle_chapters(project, store, start, end, with_content=True):
    """批量重新设计章节标题（v1.01；v1.82 默认读**完整正文**）：按本书类型与书名气质取题，
    逐章**依据该章完整正文取题**（开头铺垫+中间冲突+结尾钩子全看到，杜绝只看开头被带偏、
    杜绝脱离内容瞎取名），也可关闭读正文只按梗概/原标题（省 token，取题精度下降）。
    只改标题不碰正文。返回 (sys, user)。"""
    chs = []
    for i in range(int(start), int(end) + 1):
        ch = store.load_chapter(i)
        if ch is None:
            continue
        excerpt = ""
        if with_content:
            body = (ch.content or "").strip()
            # v1.161 用户铁律：逐章取题读完整正文，不再按 >20000 字省略中间段
            excerpt = body.replace("\n", " ").strip()
        chs.append({"chapter": i,
                    "title": (ch.title or "").strip(),
                    "brief": (ch.brief or "").strip(),
                    "excerpt": excerpt})
    if not chs:
        raise ValueError("区间内没有可重命名的章节。")
    # v1.88 章节标题命名规则：内置通用默认（不硬禁任何句式，只要求合适/贴内容/合类型）
    # + 用户自定义（story_title_rules，项目页「文风参考」填写后最高优先）
    _trules = ((project.story_title_rules or "") if project is not None else "").strip()
    if _trules:
        _title_guide = [
            "- 先判断本书类型与基调（题材/文风从设定判断），标题要浓缩**这一章发生的事**"
            "（冲突/转折/威胁/秘密/动作/抉择/悬念），贴合**书名《%s》的气质**，一般 2~10 字"
            "（文学向可略长）；" % (project.title or ""),
            "- 【你为本书设定的章节标题命名规则（最高优先，必须执行）】%s" % _trules,
        ]
    else:
        _title_guide = ["%s" % DEFAULT_TITLE_RULES]
    user = "\n\n".join([
        fmt_story(project),
        "【任务】为下面各章**重新设计章节标题**（只改标题，不改正文与章节顺序）：",
        *_title_guide,
        "- 给了【正文摘录】的章节：**必须依据摘录里的实际内容取题**——这章的关键转折/威胁/"
        "秘密/钩子是什么，就围绕它取题；摘录不足以判断时再结合梗概与剧情走向，"
        "禁止脱离内容凭空硬套模板；",
        "- 没给【正文摘录】的章节（用户选择了省 token）：按梗概与前后文走向取题，"
        "能取多准取多准；",
        "- 不剧透关键转折与结局；原标题如合适可保留或微调；",
        "仅输出 JSON：{\"titles\":[{\"chapter\":章号,\"title\":\"新标题\"}]}",
        "【各章：原标题 / 梗概 / 正文摘录（摘录=该章完整正文）】",
        "\n".join("- 第%d章《%s》：梗概：%s；正文摘录：%s"
                  % (c["chapter"], c["title"] or "无题",
                     c["brief"] or "（无）", c["excerpt"] or "（未读取正文）") for c in chs),
    ])
    return writer_system(project) + "\n现在执行章节标题重设计。", user


def writer_feedback_block(project, limit=5):
    """v1.130 拼「正文AI写作反馈」注入块（未处理的最新几条）；无则空串。

    正文AI只对「本章事件是否被写充分」提诉求（哪些环节没写够、后续需要补什么），
    主AI据此决定是否在后续章节/细纲里补铺垫、拆章、延长事件线——主线与固定设定不受影响。
    """
    def _is_core_gap(f):
        v = f.get("core_gap")
        if isinstance(v, str):
            return v.strip().lower() in ("true", "1", "yes", "是", "有")
        return bool(v)

    pend = [f for f in (getattr(project, "writer_feedback", None) or [])
            if isinstance(f, dict) and not int(f.get("handled", 0) or 0)
            and _is_core_gap(f)][-limit:]
    if not pend:
        return ""
    lines = ["【正文AI核心缺口反馈（仅 core_gap=true：人物动机缺失/剧情因果断裂/关键变化只剩结果/"
             "事件无后果；普通描写/节奏建议不在此列。由你判断是否在后续安排中补足，"
             "不得因此改动主线与固定设定）】"]
    for f in pend:
        head = "- id=%s｜第%s章｜事件：%s｜判定：%s" % (
            str(f.get("id") or ""), int(f.get("chapter", 0) or 0),
            str(f.get("event") or "（未填）"), str(f.get("sufficiency") or "（未填）"))
        lines.append(head)
        _miss = [str(x).strip() for x in (f.get("missing") or []) if str(x).strip()]
        _req = [str(x).strip() for x in (f.get("requests") or []) if str(x).strip()]
        if _miss:
            lines.append("  没写够的环节：%s" % "；".join(_miss[:3]))
        if _req:
            lines.append("  诉求：%s" % "；".join(_req[:3]))
        _note = str(f.get("note") or "").strip()
        if _note:
            lines.append("  补充：%s" % _note)
    return "\n".join(lines)


def writer_feedback_ai(project, store, chapter, beats=None, arc_note=""):
    """v1.130 正文AI写完本章后的自评反馈（返回 (sys, user)）。

    只谈「人物与剧情是否立住」：人物动机/反应/关系变化、剧情因果与关键转折过程是否真的写出来，
    哪些缺口必须在当前章补、哪些只是后续可加强的建议。
    输出 JSON：{event, sufficiency, core_gap, missing[], requests[], note}。
    """
    sys_txt = (
        "你是本项目的正文AI（执笔者）。你刚写完一章。现在以执笔者身份向主AI（剧情总监）"
        "做一次**只关于人物与剧情**的自评：这一章最关键的人物变化和剧情因果是否立住。\n"
        "只有以下情况才把 core_gap 设为 true（核心缺口，需要当前章补写）：\n"
        "- 关键人物的行为没有动机，或反应/关系变化没有过程、读者看不懂他为什么这么做；\n"
        "- 关键剧情因果断裂，关键转折或关键变化只剩结果、过程被一句话跳过；\n"
        "- 事件发生了但没有任何后果，后续局面/人物状态完全没有改变。\n"
        "以下情况 core_gap 必须是 false（只作普通建议，不要触发当前章重写）：\n"
        "- 场景短、描写少、细节不够、节奏偏快、可以更细腻、可以多加环境/心理描写；\n"
        "- 只是某个非关键环节可以展开得更好，但人物动机和剧情因果已经成立。\n"
        "只输出 JSON：{\"event\":\"本章主事件/人物变化(≤20字)\",\"sufficiency\":\"充分|勉强|不足\","
        "\"core_gap\":true或false,"
        "\"missing\":[\"没写清的关键环节(≤30字)\"],"
        "\"requests\":[\"后续可补强的具体建议(≤30字)\"],"
        "\"note\":\"一句话补充(可空)\"}\n"
        "missing/requests 各 0~3 条，必须具体可执行，不写「加强描写」这类空话；"
        "没有核心缺口时 core_gap=false、sufficiency=充分、两个数组可留空。不要改正文，不要评价文风。"
    )
    lines = [fmt_story(project)]
    if beats:
        lines.append("【主AI给本章的剧情点】%s" % "；".join(str(b) for b in beats))
    if arc_note and str(arc_note).strip():
        lines.append(str(arc_note).strip())
    lines.append("【本章场景焦点】%s" % (getattr(chapter, "scene", "") or ""))
    lines.append("【本章正文】\n%s" % ((chapter.content or "")))
    return sys_txt, "\n".join(lines)


def review_chapter(project, store, chapter, target, beats=None,
                   direction="", planning_note="", character_notes=None):
    """主AI审查（全自动模式下决定是否继续）。

    beats：主AI规划的本章人物/剧情变化参考（若有）；审查时整体判断人物/剧情是否成立，
    不逐条打卡。
    direction/planning_note：主AI自己定的本章叙事方向与意图；审查时整体对照正文，
    不把方向当固定格式清单逐项比对。
    character_notes：主AI转述给正文AI的角色行为要点，审查时核对关键角色是否成立。
    """
    sys = main_system(project) + "\n现在执行本章审查。"
    beats_block = ""
    if beats:
        beats_block = "【本章人物/剧情变化参考（主AI规划；审查时看整体是否成立，不逐条打卡）】\n" + \
            "\n".join("· %s" % b for b in beats)
    demand_block = ""
    if str(direction or "").strip() or str(planning_note or "").strip():
        _d = "【主AI本章叙事方向（审查时整体判断人物/剧情是否成立，不逐条比对格式或强制台词）】"
        if str(planning_note or "").strip():
            _d += "\n本章意图：%s" % str(planning_note).strip()
        if str(direction or "").strip():
            _d += "\n%s" % str(direction).strip()
        demand_block = _d
    notes_block = ""
    if character_notes:
        _cn = character_notes
        if isinstance(_cn, str):
            _cn = [{"name": "", "note": _cn}]
        elif isinstance(_cn, dict):
            if "name" in _cn or "note" in _cn:
                _cn = [_cn]
            else:
                _cn = [{"name": _k, "note": _v} for _k, _v in _cn.items()]
        _nl = []
        for _it in (_cn or []):
            if isinstance(_it, dict):
                _nm = str(_it.get("name") or "").strip()
                _nt = str(_it.get("note") or "").strip()
                if _nt:
                    _nl.append("· %s：%s" % (_nm or "角色", _nt))
            elif str(_it).strip():
                _nl.append("· %s" % str(_it).strip())
        if _nl:
            notes_block = ("【主AI转述的角色行为要点（正文AI只收到这些要点；审查时核对正文是否体现："
                           "动作/反应/说话方式/信息差）】\n" + "\n".join(_nl))
    # v1.152 给审查AI上章结尾，用于核对“开头是否接上章”
    prev_block = ""
    _pi = [i for i in sorted(store.list_chapter_indices()) if i < chapter.index]
    if _pi:
        _pc = store.load_chapter(_pi[-1])
        if _pc and _pc.status == "approved" and (_pc.content or "").strip():
            prev_block = ("【上章结尾（只用于核对本章开头是否接得上）】\n——第%d章《%s》结尾——\n%s"
                          % (_pc.index, _pc.title or "", _pc.content.strip()[-500:]))
    user = "\n\n".join([
        fmt_story(project),
        blueprint_phase_block(project, chapter.index),
        fmt_lore(project, _recent_scan(project, store)),
        overdue_foreshadow_lines(store.load_foreshadows(),
                                 current_no=project.written_chapters() + 1),
        beats_block,
        demand_block,
        notes_block,
        prev_block,
        "【本章正文】%s" % chapter.content,
        "【出场角色设定】",
    ])
    for cid in chapter.characters:
        card, lib = store.load_character(cid)
        if card:
            user += "\n" + fmt_card(card)
    user += "\n\n【下一章目标】%s" % target
    user += (
        "\n【审查要求】只核对剧情、呈现与连续性（不做文风/用词/句式检查，那些由其他环节负责）："
        "人设是否OOC、是否推进主线、本章事件是否完整；"
        "开头与上章衔接（v1.152/v1.157）：对照【上章结尾】检查本章开头——"
        "无交代的时间跳跃、场景瞬移、另起炉灶属问题；**但允许转场**：开头若用一两句话"
        "交代了过渡（如「次日」「三日后」「回到城中」「与此同时」），即使地点/时间变了"
        "也算接上，不算断裂；**整句原样复读上章最后一句/最后半句（连续约 15 字以上相同、"
        "重复但不推进）才算问题**，短句呼应不算；明显断裂必须 approved=false 并给出 "
        "rewrite_feedback——若问题只在开头，rewrite_feedback 要写明「只改开头衔接」"
        "并给出具体改法与建议改写范围（前约 300~1000 字，按复读/断裂的实际范围判断），"
        "不要要求重写全章；"
        "招式/技能/法宝/称号的威力与代价是否与使用者实力层级相称"
        "（凡人武者不用毁天灭地之招、低阶不用高阶禁术）；"
        "人物行为是否符合身份、人设与场景逻辑、动机是否成立；"
        "角色行为要点对照：若上方给出【主AI转述的角色行为要点】，它是行为参考而不是逐条打卡清单——"
        "核对关键角色在本章中的动机/反应/信息差是否大体成立；只有关键角色行为完全失去动机或严重跑偏才列入 must_fix，"
        "一般偏差列入 issues；"
        "设定一致性：对照【项目设定锚点】（若有）与本章正文，检查是否存在设定矛盾——"
        "人物状态/能力/关系、时间线、地点方位、世界观规则与锚点或前文已定设定冲突"
        "（如角色前文已断臂本章却完好、已毁地点又出现、人物对应当知道的信息表现得毫不知情等）；"
        "身体状态/物理常识一致性：角色伤/病/肿/痛/疲劳/体温等状态是否与动作、建议、时间线相符"
        "（例如手腕已经肿了却写『等肿了再处理』属于逻辑反转；已经脱水却越喝水越渴等）；"
        "明显的身体状态/物理常识矛盾列入 issues，影响关键动作/决策的列入 must_fix；"
        "角色卡一致性：对照【出场角色设定】检查正文里的年龄、辈分、称谓、身份、说话方式是否与角色卡一致"
        "（例如角色卡写24岁，正文却称『九叔』『老头』）；明显冲突列入 issues，影响人物关系理解的列入 must_fix；"
        "能用一句改称谓/称呼解决的，可在 quick_fixes 给出替换，并在 why 写明对应角色卡设定；"
        "逾期伏笔：只作参考。**不得为了回收逾期伏笔硬插解释或打断当前人物/剧情**；"
        "只有当前剧情明显遗忘已到临界且与本章直接相关时才列入 issues，确无合适时机可延后，不必列问题；"
        "**人物/剧情变化完成度（第一要务）**：整体对照本章人物/剧情变化参考与叙事方向，判断人物变化/剧情推进是否成立——"
        "人物是否有目标/动机/认知或关系变化，事件是否有因果、关键选择是否有代价、结果是否改变后续局面；"
        "不要求每个点都扩成完整场景，不逐条打卡，也不要求每条都有结果；确需延后且不影响主线成立的，不必判问题；"
        "**人物与剧情的呈现（不是文风检查，也不是要求每点一场）**：关键人物动机、剧情因果、转折过程是否写清楚，"
        "而不是只把结果说一句就跳过去？是否出现人物突然行动却看不出原因、事件发生了却没有后果、"
        "整章只剩流水账复述多个事件而人物没有真正参与？只有「关键变化只被一句话概括、读者无法理解为什么/怎么发生」"
        "才算问题；**如果只是场景短、描写少、过渡略写，但人物动机和剧情因果清楚，不得据此判不通过或列入 must_fix**；"
        "**严重度分级（必须执行）**：issues 列出本章发现的所有问题（含轻微）；must_fix 只列"
        "**不改就不能通过**的问题（事实/连续性硬伤、与锚点或前文明显冲突、人设严重OOC、关键人物动机缺失、"
        "关键剧情因果断裂、关键变化只剩结果没有过程、事件没有任何后果、开头明显断裂、关键角色行为完全失去动机）；"
        "**must_fix 非空时 approved 必须为 false**；只有轻微/可选优化时 approved 才能为 true（并把这些列入 issues、"
        "must_fix 留空）。不要因文风、句式、用词、场景长短、细节多少或节奏快慢等非人物/剧情硬伤问题判定不通过。"
        "**数值/尺寸/数量核对**：只有正文里两个明确数值直接冲突时才列为问题；"
        "信息不足（例如只写了长宽、没写高度却判断放不下）不要判成矛盾，可在 issue_actions 标 note 说明。"
        "**一句话可修的局部轻微问题**（动作重复、明显错词、病句、身体状态用语等）："
        "仍列入 issues，不影响通过；纯文字且不改变事实的可在 quick_fixes 给出一条精确替换"
        "（old 必须是正文中唯一出现的原文片段、长度≤120字，new 是局部替换文字），供系统做不重写全章的微调；"
        "最多 5 条，尽量覆盖本章所有一句话可修的问题，不要只给最明显的一条。"
        "涉及数字/数量/比较级时，先按正文和角色设定里的实际数值核算清楚，"
        "确认新表述正确再给 quick_fixes；核算没把握就只列 issues 并在 issue_actions 标 note。"
        "**issues 处理类型**：给每条 issue 配一个 issue_actions 值（与 issues 顺序一一对应）："
        "fix=明确问题应修；note=仅提示/信息不足/可优化；accepted=创作调整可接受。"
        "quick_fixes 每条用 issue_no 写它修的是第几条 issue（从1开始）。"
        "**标题核对**：对照【本章标题】与正文核心事实——标题必须与正文一致，尤其标题含数字/数量/比较级时"
        "须与正文实际核算相符（如正文 620 石对 340 石，不能写「多出一倍」）。"
        "不符时列入 issues，并在 title_fix 给出一个更准确的标题（≤20字，无问题留空；只改标题，不改正文）。"
        "**下一章推进建议（next_direction）**：对照上方【蓝图当前阶段定位】——若本章仍在当前阶段内，"
        "只建议本阶段内的下一步，并注意阶段内里程碑的先后顺序；后续阶段或本阶段后面的里程碑留到对应位置，"
        "不要建议把后面才该发生的成果提前完成。\n"
        "仅输出 JSON："
        '{"approved":true或false,'
        '"issues":["发现的所有问题(含轻微；若无则空数组)"],'
        '"issue_actions":["fix|note|accepted(与issues顺序一一对应)"],'
        '"must_fix":["必须修改的问题(不改不能通过；若无则空数组[])"],'
        '"must_fix_feedback":"(仅针对 must_fix 的修改指令：写清位置和改法，不要混入普通 issues；无 must_fix 则留空)",'
        '"rewrite_feedback":"(若需重写/有must_fix)给作者的修改指令；通过且无must_fix则留空",'
        '"quick_fixes":[{"issue_no":1,"old":"正文中唯一出现的原文片段(≤120字)","new":"替换文本","why":"一句话说明"}](仅一句话可修的局部轻微问题,最多5条;issue_no对应issues第几条;无则空数组[]),'
        '"title_fix":"(标题与正文事实不符时给出更准确的标题，≤20字；无问题留空)",'
        '"brief":"本章梗概(120字内,供后续存档：写清发生了什么、人物/关系/认知变了什么、留下什么后果或悬念)",'
        '"next_direction":"下一章的推进方向建议(必须具体写下一章接住什么/推进什么；按蓝图当前阶段节奏；已收束写无)"}'
    )
    return sys, user


def editor_review(project, store, chapter):
    """AI 编辑审稿：以资深编辑视角通读整章，给全面修改意见。

    与主AI审查（判过不过+驱动重写）不同，编辑审稿输出面向作者的编辑批注：
    情节/人设/文风/节奏/逻辑/伏笔/对话逐项点评 + 具体修改建议。
    """
    sys = (
        "你是一位拥有二十年经验的资深小说编辑（审稿人），擅长长篇小说的结构、文风与连载质量把关。"
        "你的职责是像真人编辑一样通读整章，站在读者与平台的角度给出**可执行的修改意见**——"
        "包括：情节合理性与戏剧张力、人物言行是否偏离人设（OOC）、文风语感与句式问题、"
        "节奏张弛（该快则快该慢则慢）、伏笔的埋设与呼应、对话是否自然有个性、逻辑硬伤与时间线矛盾、"
        "招式/技能/法宝等威力与代价是否与使用者实力层级相称、"
        "人物行为是否合乎身份与场景逻辑（不尬）、"
        "设定一致性（对照项目设定锚点与前文已定设定，检查人物状态/能力/关系、时间线、地点方位、"
        "世界观规则是否有矛盾）等。"
        "你基于项目设定与角色卡判断，绝不臆造设定之外的内容；只点评本章，不替作者规划后续剧情。"
    )
    user_lines = [
        fmt_story(project),
        fmt_lore(project, _recent_scan(project, store)),
        "【本章标题】%s" % (chapter.title or "第%d章" % chapter.index),
        "【本章正文】%s" % chapter.content,
        "【本章出场角色设定】",
    ]
    got_card = False
    for cid in chapter.characters:
        card, _ = store.load_character(cid)
        if card:
            user_lines.append(fmt_card(card))
            got_card = True
    if not got_card:
        user_lines.append("（本章无角色卡记录或角色卡缺失）")
    user_lines.append(
        "【你的输出】仅输出 JSON：\n"
        '{"verdict":"整体评价（三选一：通过 / 问题较多 / 建议重写）",'
        '"strengths":["优点1","优点2",...],'
        '"issues":[{"category":"情节|人设|文风|节奏|逻辑|伏笔|对话|招式|行为|设定|其他","detail":"具体问题，尽量引用原文片段"}],'
        '"suggestions":["具体修改建议1（可直接执行）","建议2",...],'
        '"overall":"180字内总评：先总后分，语气像给作者的编辑批注"}'
    )
    user = "\n".join(user_lines)
    return sys, user


def update_after_chapter(project, store, chapter, open_fs_ids, planned_plants=()):
    """主AI战后更新：信息库、角色卡微调、角色状态(阵亡/游历)判断、伏笔回收。

    v1.101 新增正文反扫：new_foreshadows（正文AI/作者加戏新冒出的伏笔，登记进账本防丢线）
    + missed_plants（本章主AI安排的伏笔正文是否写实，未落地则提示）。
    """
    sys = "你是小说世界的维护引擎。本章正文已定稿，请更新世界状态。"
    extra = (project.story_main_prompt or "").strip()
    if extra:
        sys += "\n【用户对主AI的全局要求（最高优先，必须遵守）】\n%s" % extra
    user_lines = [
        fmt_story(project),
        fmt_lore(project, _recent_scan(project, store)),
        "【本章正文】%s" % chapter.content,
        "【本章出场角色及其当前角色卡】",
    ]
    for cid in chapter.characters:
        card, lib = store.load_character(cid)
        if card:
            user_lines.append(fmt_card(card))
            user_lines.append(fmt_library(lib))
        else:
            user_lines.append("- 未知角色ID：%s（角色卡已删除，忽略更新）" % cid)
    user_lines.append(
        "【你的任务】\n"
        "1. 对每个出场角色：\n"
        "   - 更新其信息库 library：**当前场景/处境 scenario**（本章结束后该角色身处何地、处境如何）、"
        "本章经历的事件 events、了解到的新信息 knowledge、可能获知的秘密 secrets、其他备注 notes；\n"
        "   - 若本章事件足以改变该角色**本身**（人设层面），给出 card_updates（只列发生变化的字段，可用: "
        "personality/goals/values/speech_style/relationships/description/plot_arc 等，"
        "description 是综合人设描述——仅当事件从本质上改变了其性格/言行习惯时才重写；"
        "处境变化请写入信息库 scenario，不要写进角色卡）；\n"
        "   - **人物剧情线（plot_arc）维护（v1.100）**：若本章涉及该角色身上的**未了之事/人物性质伏笔**"
        "（新埋、推进、变化——如暗怀身孕、身世线索又进一步、临死留言的指向出现新线索），"
        "把最新状态写进 card_updates.plot_arc（≤200字，写清前因后果与当前进展，如"
        "『自第12章起暗怀身孕未公开（仅贴身丫鬟知晓），本章显怀，正筹谋离京养胎』）；"
        "**没有变化或该角色没有人物线就不要给 plot_arc 字段**（避免覆盖旧记录）；\n"
        "   - 判断其世界状态 status：active(存活)/dead(阵亡，给出可信缘故)/traveling(离场游历)；不影响则填 unchanged；\n"
        "2. 角色阵亡或游历会导致信息传递中断——若某角色死亡，其掌握的未及传递信息自然消失或埋为悬念，不必强行解释。\n"
        "3. 检查开放伏笔（id 列表如下），若本章正文已自然回收/回应，列入 foreshadow_resolved。\n"
        "开放伏笔ID：%s\n"
        "4. **反扫本章正文（v1.101）**——正文里可能埋着主AI没安排的雷，必须把它登记回来：\n"
        "   - **new_foreshadows（正文新冒出的伏笔）**：通读【本章正文】，找出**账本上没有、本章主AI 也没安排过**"
        "的新伏笔/新悬念/新隐患——即正文AI 或作者加戏埋下的钩子（角色留一句没头没尾的话、出现一件透着蹊跷却"
        "与主线无关的物件/信件、某个举动明显留有后手等）。判断标准：有留白、有悬念感、读者会惦记『这后面有什么』；"
        "**纯日常描写/普通对话/氛围铺陈不算**。登记规则沿用伏笔双账本："
        "事件性质（跨章故事线）给 storyline（线名）+ related_chars（干系人）+ planted_note（在正文哪一幕、"
        "借什么露出的，≤60字）；人物性质（挂在某角色身上的事）给 target_character（必填）+ planted_note。"
        "**与账本已有伏笔重复的不报**（文本/线名/含义相同都算）；**本章主AI 安排过且正文写实了的不报**"
        "（那是正常落地，不是新增）；\n"
        "   - **missed_plants（本章安排的伏笔没写实）**：核对下列本章主AI 安排的伏笔文本，"
        "若正文里**完全没有出现、也看不出痕迹**（找不到对应描写），列入 missed 并给一句话原因；"
        "正文里有迹象就不算漏（不必逐字一致）。\n"
        "本章主AI 安排的伏笔：%s\n"
        "仅输出 JSON："
        '{"characters":[{"id":"角色ID","card_updates":{...仅人设变化字段...},"status":"active|dead|traveling|unchanged",'
        '"status_reason":"状态变化原因(unchanged则空)",'
        '"library":{"scenario":"当前场景/处境(50字内)",'
        '"events":[{"chapter":本章章号,"event":"经历的事","impact":"影响"}],'
        '"knowledge":[{"chapter":本章章号,"info":"了解到的新信息"}],'
        '"secrets":[...],"notes":"其他备注"}}],'
        '"foreshadow_resolved":["开放伏笔id"],'
        '"new_foreshadows":[{"text":"正文新出现的伏笔内容","f_category":"event|character(可空,自动推断)",'
        '"storyline":"(事件性质)线名,可空","related_chars":["干系人,可空"],'
        '"target_character":"依托角色名或空","planted_note":"在正文哪一幕/借什么露出的(≤60字)"}](无则空数组),'
        '"missed_plants":["本章安排但正文没写实的伏笔文本"](无则空数组)}'
        % ("、".join(open_fs_ids),
           "；".join(planned_plants) if planned_plants else "（本章无安排，跳过核对）")
    )
    return sys, "\n".join(user_lines)


def volume_closing(project, store, vol):
    """卷末总结与承接下一卷。"""
    sys = main_system(project) + "\n本卷已完结，请撰写卷末衔接。"
    indices = store.list_chapter_indices()
    user = "\n\n".join([
        fmt_story(project),
        "【全书最近章节】",
    ])
    for i in sorted(indices)[-6:]:
        ch = store.load_chapter(i)
        if ch:
            user += "\n- 第%d章：%s — %s" % (ch.index, ch.title, _brief_content(ch.content))
    user += (
        "\n\n仅输出 JSON："
        '{"summary":"卷末总结(150字内)：回顾本卷主线如何收束",'
        '"next":"承接下一卷(80字内)：结合故事设定已有的走向；若设定未规划下一卷则由你设计"}'
        "——禁止输出 JSON 之外的任何内容。"
    )
    return sys, user


def compress_summary(project, store, recent=8):
    """把前文归纳成主AI管理笔记；同时评估人物池，建议归档已无剧情价值的角色。"""
    sys = ("你是小说主AI的管理笔记整理器。把已写章节的剧情与各项信息归纳概括成一份详实的「管理笔记」，"
           "供主AI在后续章节决断/校验时快速把握全局，也让作者（用户）只看笔记就能知道前面发生了什么；"
           "要求按剧情脉络写清：之前发生了哪些事（起因→经过→结果）、涉及谁、对人物关系/局势有什么影响、"
           "当前各角色在何处/在做什么、哪些伏笔已埋/待回收、有哪些未兑现的承诺与设定——信息要具体可还原，"
           "宁可详细也不要压缩成干巴巴的要点；同时负责人物池管理，避免角色无限膨胀。")
    extra = (project.story_main_prompt or "").strip()
    if extra:
        sys += "\n【用户对主AI的全局要求（最高优先，必须遵守）】\n%s" % extra
    indices = sorted(store.list_chapter_indices())
    user_lines = [
        fmt_story(project),
        "【当前主AI管理笔记（旧版，可被覆盖重写；其中仍然有效的前情与信息必须保留，不得丢弃）】%s" % (
            (project.story_summary or "").strip() or "（无）"),
        "【当前主AI笔记·后续剧情灵感（旧版；其中仍值得展开的方向必须保留，不得因本次重写丢失）】%s" % (
            ("；".join(str(i) for i in (getattr(project, "story_ideas", None) or []))) or "（无）"),
        "【近期章节摘要（最近 %d 章）】" % recent,
    ]
    for i in indices[-recent:]:
        ch = store.load_chapter(i)
        if ch:
            brief = (ch.brief or "").strip() or _brief_content(ch.content)
            user_lines.append("- 第%d章：%s — %s" % (ch.index, ch.title or "无题", brief))
    user_lines.append("【开放伏笔（含逾期标注；仅作参考，按当前人物/剧情需要自然推进或回收，不为回收硬插戏）】\n%s" %
                      open_foreshadows_text(store.load_foreshadows(),
                                            current_no=project.written_chapters()))
    user_lines.append("【当前主AI知识库】%s" % (
        (project.story_knowledge or "").strip() or "（无）"))
    _idx_lines = []
    for e in (getattr(project, "story_note_index", None) or []):
        if not isinstance(e, dict):
            continue
        _idx_lines.append("- [%s] %s：%s（%s）%s" % (
            e.get("cat") or "其他", e.get("title") or "", e.get("summary") or "",
            "open" if (e.get("status") or "open") == "open" else "done",
            (" 第%s章" % ",".join(str(c) for c in (e.get("chapters") or [])[:6]))
            if e.get("chapters") else ""))
    user_lines.append("【现有笔记库索引（可被重写；仍影响后续的必须保留，已完结的可删）】\n%s"
                      % ("\n".join(_idx_lines) or "（无）"))
    user_lines.append(char_pool(project, store))
    user_lines.append(
        "【你的任务】\n"
        "1. 归纳概括管理笔记（写入 note 字段，篇幅可较自由——通常 800~1500 字，"
        "剧情量大时宁多勿少），按剧情脉络写清，包含：\n"
        "   - 主线进度：已推进到哪一步、当前局面、下一步要衔接什么；\n"
        "   - 已发生的关键剧情（按时间/因果顺序归纳）：最近这段前面发生了什么——"
        "事件起因→经过→结果、涉及谁、对人物关系与全局局势带来了什么影响；"
        "同时把旧笔记中仍然有效的前情**完整保留下来**（不是只留一句概括），"
        "保证用户单看这份笔记就能还原前面发生过的故事；\n"
        "   - 人物现状与立场动机：各出场角色现在身处何地、状态如何、与主角/势力的关系到了哪一步，"
        "以及**当前立场/动机/对主角的态度**（每人一两句，写清事实而非空话；正文AI会按此写言行）；\n"
        "   - 伏笔状态（v1.100 双账本）：哪些已埋/待回收——"
        "**事件性质伏笔（故事线）按线详录**：每条线写清 线名 + 埋于第几章 + 当时怎么埋的 + "
        "当前推进到哪一步 + 下一步应在哪里回收/展开（主AI靠这条持续展开不丢线）；"
        "**人物性质伏笔只写角色名+一句话**（详细前因后果存在该角色卡 plot_arc，此处简略即可、不重复占篇幅）；\n"
        "   - 重要承诺与未兑现设定（别丢）。\n"
        "2. 重要角色档案（key_characters 数组，每个一条：name + info 一句话）：\n"
        "   - 把**当前仍在剧情前线、后续很可能再出场**的角色挑出来（一般 5-15 个），"
        "info 写清：ta 现在身处何地、状态如何、与主角/势力的关系到了哪一步、"
        "接下来可能的动向或未解的心结（如：『身在铁砧城，暗查城主府账册，与主角关系回暖但仍有戒心』）；\n"
        "   - 每人再给 arc 字段（**该角色身上的未了之事/人物性质伏笔当前状态**，≤80字，"
        "如『暗怀身孕未公开（第12章起），正筹谋离京养胎』『第21章临死留言\"后面还有人\"，所指未明』；"
        "没有就写空字符串）——系统会把 arc 回写进对应角色卡 plot_arc，供后续章节主AI直接查阅；\n"
        "   - 只列重要角色，NPC/一次性龙套不列；信息要具体可执行，供主AI后续决断直接使用；\n"
        "3. 后续剧情灵感（ideas 数组，每条一句话）：\n"
        "   - 把值得展开的剧情方向写下来：待回收伏笔的展开方式、悬而未决的冲突、"
        "可回归角色的回归时机、新势力/新场景的引入点、人物关系的升级或破裂机会等；\n"
        "   - 3-8 条即可，宁缺毋滥，要具体（如：『某城支线：老板娘与城主府的旧怨可在主角下次到访时引爆』）；\n"
        "4. 人物池管理：识别**已无剧情价值**的角色（一次性龙套、剧情线已收尾、"
        "单场景用完不再出场、长期未出场且本卷主线不再需要），列入 archive 数组（附角色 id 与一句话理由）；"
        "**核心角色、仍有剧情价值或埋有回收伏笔的角色绝不归档**；"
        "拿不准的小角色宁可归档（归档进角色卡库可随时恢复，不丢数据）也不要让它继续占在籍名额。\n"
        "5. 知识库整理（knowledge 字段，**整份重写而不是追加**）：把【当前主AI知识库】去重合并，"
        "删掉已经写进正文的历史过程、战斗流水、人物情绪与角色卡已有的信息，"
        "只保留**仍会影响后续**的内容：世界/力量体系规则、地名与称谓定名、"
        "尚未回收的伏笔锚点（锚点+后续指向，不写经过）、可复用的灵感。\n"
        "   输出整理后的**完整知识库**（每条一行「- 内容」，≤50 字/条，总量 ≤1500 字、最多 40 条）；"
        "**不要输出章节流水**。原库为空且没有新内容时返回空字符串（系统会保留原样）。\n"
        "6. 主AI笔记库索引（note_index 字段，**整份重写**）：把【现有笔记库索引】去重合并、"
        "删掉已经完结/已经写进正文不再需要的条目，只留**仍影响后续**的结构化备忘——"
        "每条含 cat（主线/支线/伏笔锚点/势力/地点/物品/规则/未解问题/其他）、title（≤14字）、"
        "summary（≤60字，写清当前状态与下一步）、chapters（相关章号，最多6个）、status（open/done）。"
        "条数 ≤50；没有就返回空数组。\n"
        "仅输出 JSON：{\"note\":\"管理笔记正文(800-1500字，按剧情脉络归纳前文)\","
        "\"key_characters\":[{\"name\":\"角色名\",\"info\":\"现状/动向一句话\","
        "\"arc\":\"该角色身上的未了之事/人物伏笔当前状态(≤80字,无则空串)\"}],"
        "\"ideas\":[\"后续剧情灵感1\",\"灵感2\"],"
        "\"archive\":[{\"id\":\"角色ID\",\"reason\":\"一句话理由\"}],"
        "\"note_index\":[{\"cat\":\"主线\",\"title\":\"≤14字\",\"summary\":\"≤60字\","
        "\"chapters\":[12,13],\"status\":\"open|done\"}],"
        "\"knowledge\":\"整理后的整份知识库(每条一行,无则留空)\"}"
    )
    return sys, "\n".join(user_lines)


def knowledge_compress_ai(project):
    """v1.133 单独整理主AI知识库：去重合并、删流水、只留长期设定/伏笔锚点。"""
    sys = ("你是小说主AI的知识库整理器。知识库只该保留**长期有效、后续还会用到**的稳定信息；"
           "历史剧情过程属于章节正文与主AI管理笔记，不属于知识库。\n"
           "整理规则：\n"
           "1. 去重、合并同类条目（同一设定只留一条最完整的）；\n"
           "2. 删掉：已写进正文的事件经过/战斗过程/人物情绪与关系变化/角色卡里已有的档案信息；\n"
           "3. 只保留：世界与力量体系规则、地点/组织/称谓的正式定名、"
           "尚未回收的伏笔锚点（锚点 + 后续指向，不写经过）、将来要复用的可迁移灵感；\n"
           "4. 不得新增原文没有的事实，不得改变已有设定的含义；\n"
           "5. 每条一行、以「- 」开头、≤50 字；总数≤40 条、总量≤1500 字；\n"
           "6. 若原库没有可保留的内容，输出空字符串。\n"
           "只输出整理后的知识库正文，不要解释、不要代码块、不要标题。")
    user = ("【当前主AI知识库】\n%s\n\n【输出】整理后的知识库正文（每行一条，以「- 」开头）。"
            % ((project.story_knowledge or "").strip() or "（空）"))
    return sys, user


def note_index_ai(project, store, recent=6):
    """v1.136 单独整理主AI笔记库索引（去重、合并、删已完结、补漏）。"""
    sys = ("你是小说主AI的笔记库管理员。笔记库是**结构化索引**，用来补充角色卡与伏笔台账"
           "记不下的东西（势力关系、地点规则、物品来历、约定、未解问题等），不是剧情复述。\n"
           "整理规则：\n"
           "1. 去重合并同类条目；已完结/已写进正文不再需要的条目删掉；\n"
           "2. 只保留**仍会影响后续**的：当前状态 + 下一步/未解点；不写过程；\n"
           "3. cat 只能是：主线/支线/伏笔锚点/势力/地点/物品/规则/未解问题/其他；\n"
           "4. title ≤14 字；summary ≤60 字；chapters 为相关章号（最多6个）；"
           "status 为 open 或 done；\n"
           "5. 最多 50 条；不得编造正文里没有的事实。\n"
           "只输出 JSON：{\"items\":[{\"cat\":\"\",\"title\":\"\",\"summary\":\"\","
           "\"chapters\":[],\"status\":\"open\"}]}")
    lines = ["【现有笔记库索引】"]
    for e in (getattr(project, "story_note_index", None) or []):
        if isinstance(e, dict):
            lines.append("- [%s] %s：%s（%s）" % (e.get("cat") or "其他",
                                                  e.get("title") or "",
                                                  e.get("summary") or "",
                                                  e.get("status") or "open"))
    lines.append("【管理笔记（前情压缩卷）】%s" % ((project.story_summary or "").strip() or "（无）"))
    lines.append("【最近章节】")
    for i in sorted(store.list_chapter_indices())[-recent:]:
        ch = store.load_chapter(i)
        if ch:
            lines.append("- 第%d章：%s — %s" % (
                ch.index, ch.title or "无题",
                (ch.brief or "").strip() or _brief_content(ch.content)))
    return sys, "\n".join(lines)


def plan_story_ai(opening, user_notes, total_chapters_constraint="",
                  targets=("story", "world", "rules"), main_prompt="",
                  allow_partial=False, style_note="", writer_prompt="",
                  style_context=""):
    """AI 按用户想法起草故事设定（三块可勾选：剧情/世界观/特殊规则）。

    返回 JSON dict，键取 targets 中的项：story/world/rules。
    不预设题材：网文、纯文学、悬疑、言情、现实向都按用户想法处理；不强制分卷、不强制金手指、
    不强制宏大世界观，但要求信息完整、可执行、人物/剧情/因果具体，栏名出现（不适用写『无』）。
    main_prompt / style_note / writer_prompt / style_context：把用户的全局要求与创作风格在立项时
    一并注入，避免立项设定与后续正文风格冲突。
    """
    sys = (
        "你是一位小说创作顾问。你的任务是把用户的想法起草成**一套完整、可长期执行的故事设定**"
        "（剧情发展/世界观/特殊规则三块）。这套设定**会原样存入项目概况，主AI 后续每一章的判断"
        "都只看这三栏**——所以这不是一次性草稿：结构必须完整、内容必须可执行，宁可充实也不要"
        "一句带过。写什么由用户想法决定（不预设题材、不强行拔高格局、不默认网文套路），"
        "**但输出信息必须完整，一律按下述规范成文**。\n"
        "【硬性总则】三块都按规范回答：每个「栏名：」都必须出现，栏里确实没内容就写"
        "『栏名：无』，但**不允许省略任何栏名**；禁止用『氛围感/张力/精彩/细腻』这类不可执行的"
        "空洞词，用动词+对象、写明人物动机与剧情因果。\n"
        "**表达形式（v1.97 硬性）**：三块一律用**给人看的自然语言文段**输出——就用普通中文句子、"
        "换行和『·』『①』这类自然标记分条，**严禁输出任何编程式语法**：不允许大括号{}、方括号[]、"
        "冒号引号键值对（'键': '值'）或 Python/JSON 字典数组写法；卷/事件/栏里的条目直接写中文，"
        "每卷或每事件一行/一段，读起来像一本书的设计稿，而不是数据结构。"
    )
    if allow_partial:
        sys += (
            "\n【本轮为修订轮】只返回你实际修改的栏目即可；未修改的栏目可以省略，"
            "调用方会沿用上一版。不要为了凑全而重复未改动内容，也不要把未返回的栏目写成空值。"
        )
    part_notes = []
    if "story" in targets:
        part_notes.append(
            "「story」剧情发展：按故事类型组织，**四段信息必须齐全，但不强制分卷形式**：\n"
            "一、主线与核心冲突：全书核心主线、人物核心诉求与终局方向（60-120字）；\n"
            "二、推进阶段：由你按全书规模与类型判断——长篇/网文可写卷划分（卷题5-15字、起止章号、"
            "本卷剧情任务30-60字，章号覆盖全书总章数）；短篇/文学向可写阶段或章节弧线（阶段名、"
            "大致章号、这一阶段人物/关系/局势如何变化）；没有传统分卷就写『阶段：无』，不要硬造卷名；\n"
            "三、阶段内关键事件与人物变化：每阶段列主要事件（事件名5-15字+占用章数范围+一句话推进"
            "15-30字），写清事件对人物动机/关系/局势的影响；\n"
            "四、结尾方向：终局如何收束、留哪些余味或钩子（30-60字）。\n"
            "没有用户想法时按你判断的题材基调自行构思，但**结构必须完整、章节号必须落得下**；"
            "本块建议 400-900 字。")
    if "world" in targets:
        part_notes.append(
            "「world」世界观：**按五栏回答，栏名全部出现**——①世界背景（时代/基调/大背景）；"
            "②地理或故事空间；③势力/人物关系网（组织及关系，若故事不涉及就写无）；"
            "④规则/力量体系（现实/文学向可写社会规则或『无超自然规则』）；"
            "⑤种族/文明（如有）。每栏用「栏名：」开头；某栏确实不适用就写『栏名：无』，"
            "但**栏名不许缺**；每条目按剧情需要写实写具体（30-100字/条），"
            "不堆砌无关设定，也不许一句话敷衍。本块建议 300-800 字。")
    if "rules" in targets:
        part_notes.append(
            "「rules」特殊规则/其他设定：**按三栏回答，栏名全部出现**——"
            "①主角特殊能力/优势（若有；现实/文学向可写『无』）；②禁忌（剧情与写作层面都不允许的，"
            "如：不降智、不拖沓）；③叙事偏好（节奏/视角/文风等要求）。每栏用「栏名：」开头；"
            "没有就写『栏名：无』，栏名不许缺；有实质内容就写具体（20-60字/条）。本块建议 200-600 字。")
    user_lines = [
        "【用户的故事想法】%s" % (user_notes or "（无）"),
        "【用户已有的开局/设定草稿（可留空）】%s" % (opening or "（无）"),
        "【章数约束】%s" % (total_chapters_constraint or "（无，章数由用户后续在项目页决定）"),
    ]
    # v1.221：立项也遵守用户对主AI/正文风格的总要求，避免设定与写作风格冲突
    _mp = (main_prompt or "").strip()
    _sn = (style_note or "").strip()
    _wp = (writer_prompt or "").strip()
    _sc = (style_context or "").strip()
    if _mp:
        user_lines.append(
            "【用户对主AI的全局要求（最高优先，起草的设定必须与之吻合）】%s" % _mp)
    if _sn:
        user_lines.append(
            "【用户指定的风格要点（立项设定与叙事基调必须契合，不得写出相反风格）】%s" % _sn)
    if _wp:
        user_lines.append(
            "【正文AI角色/风格限定（立项设定需为这种写法留出空间）】%s" % _wp)
    if _sc:
        user_lines.append(
            "【拆书设计风格/剧情技法参考（参考其推进与伏笔设计，不照抄具体情节）】%s" % _sc)
    user_lines.append("【需要你起草的部分】%s" % "\n".join(part_notes))
    if allow_partial:
        user_lines.append(
            "【修订轮返回规则】只返回本次实际修改的栏目（story/world/rules 中改了的那些）；"
            "未修改的栏目可以省略，系统会自动沿用上一版；不要输出空字符串占位。")
    user_lines.append(
        "只输出 JSON 对象，键为以上需要起草的部分（story/world/rules），值为自然语言草稿文字，"
        "按上述结构展开（story 约400~900字、world 约300~800字、rules 约200~600字，按剧情需要取长）。"
        "不要输出 JSON 之外的任何说明。")
    user = "\n".join(user_lines)
    return sys, user


def book_blueprint_ai(project, total_chapters=0):
    """v1.221：立项审核通过后、正式写第一章前，把三栏设定转成可逐章对照的全书执行蓝图。

    只做长期骨架（分卷/阶段、人物弧线、关键事件因果、伏笔埋收、详略取舍），
    不重写设定、不写章节正文；返回自然语言文本，存入 project.story_blueprint。
    """
    sys = (
        main_system(project)
        + "\n现在执行任务：把已通过的故事设定整理成**全书执行蓝图**（供后续每一章主AI对照推进）。"
        "这是对现有三栏设定的执行化整理，不是重写设定：不得推翻或改动已确定的剧情/世界观/特殊规则，"
        "不得另起炉灶换结局；只把设定里已确定的内容排成可执行的阶段与因果骨架。\n"
        "【输出结构（自然语言，不用 JSON/编程式语法）】\n"
        "一、分卷/阶段与大致章号：按全书总章数估算阶段（长篇可按卷，短篇/文学向可按阶段或章节弧线），"
        "写清大致范围（粗分即可，不逐章排满；每个阶段单独一行，并用「第X—Y章」阿拉伯数字格式标范围，"
        "如「第16—40章」）、这一阶段的核心任务、阶段内 2-4 个关键里程碑的先后顺序（用①→②→③标出）"
        "与结束时局势/关系的变化；\n"
        "二、人物弧线：主要人物在每个阶段的目标、阻碍、认知/关系变化与关键选择；不要让角色只当工具人；\n"
        "三、关键事件因果链：每个阶段的关键事件写清「因为什么→谁做了什么→造成什么后果→把故事推向哪里」，"
        "事件之间要有承接，不要只列事件名；\n"
        "四、伏笔与线索：主要伏笔在哪一阶段埋、如何推进、预计哪一阶段回收；自然推进，不硬插；\n"
        "五、详略取舍：哪些阶段/事件适合停下写足（人物转折、关键因果、情感落点），哪些过渡可简写；"
        "标明各阶段最不能丢掉的人物/剧情要点。\n"
        "【定位】这是可调整的阶段骨架，不是逐章命令：后续以已写剧情和主AI每章实际规划为准，"
        "可随故事发展修改；总章数只要求阶段大致覆盖（未给则按设定中的卷/阶段估算）；"
        "事实与设定一致；每条具体可执行；全文约 800~1800 字，只输出蓝图正文，不要解释。"
    )
    lines = [fmt_story(project)]
    if int(total_chapters or 0) > 0:
        lines.append("【全书总章数（必须按此排阶段章号）】%d 章" % int(total_chapters))
    _sn = (getattr(project, "story_style_note", "") or "").strip()
    _wp = (getattr(project, "story_writer_prompt", "") or "").strip()
    if _sn:
        lines.append("【风格要点（蓝图安排详略与节奏时要契合，不能与风格相反）】%s" % _sn)
    if _wp:
        lines.append("【正文AI角色/风格限定（为这种写法留出展开/留白空间）】%s" % _wp)
    lines.append("请输出全书执行蓝图（自然语言，五部分齐全）。")
    return sys, "\n\n".join(lines)


def revise_story_ai(project, store, targets, user_req, current, constraint="",
                    from_chapter=1):
    """v1.98 故事设定页「AI 辅助·按我的要求修改」：在现有三栏基础上，按用户修改要求
    修订剧情/世界观/特殊规则（只改要求的部分，其余尽量原样保留），输出完整修订版。

    v1.124 from_chapter>1：**只调整/补充第 N 章之后的设定**——剧情改写从第 N 章之后
    的走向开始（第 N 章之前的已推进剧情与结构保持不动），世界观/特殊规则按「补充新增」
    为主、对既有条目只做必要的一致性衔接；修改时必须参考主AI现有记录信息
    （管理笔记/重要角色档案/后续剧情灵感/项目知识库/未回收伏笔），保证后续章节规划
    与已写内容、待展开方向自洽。

    与 plan_story_ai 同一套硬性规范（栏名必在/无则写『栏名：无』/自然语言禁编程式语法/禁空洞词），
    且**直接受主AI全局提示词（story_main_prompt）与拆书风格参考影响**——设计/修改剧情本就是
    主AI的工作。返回 (sys, user)；调用方 llm.chat_json 解析 {"story","world","rules"}。
    """
    require = (user_req or "").strip() or "（未给出具体修改要求——请按现有设定与主AI全局要求做整体完善，结构必须保持完整）"
    from_ch = max(1, int(from_chapter or 1) or 1)
    _secs = []
    if "story" in targets:
        _secs.append(
            "「story」剧情发展修订版：按四段信息输出——一、主线与核心冲突；"
            "二、推进阶段（长篇可写卷划分/章号，短篇/文学向可写阶段或章节弧线，不强制分卷）；"
            "三、阶段内关键事件与人物变化（事件名(章数范围)+对人物/局势的影响）；"
            "四、结尾方向。本块约400~900字。")
    if "world" in targets:
        _secs.append(
            "「world」世界观修订版：按五栏输出——①世界背景 ②地理/大概念 ③势力格局 ④力量体系 ⑤种族文明；"
            "本块约300~800字。")
    if "rules" in targets:
        _secs.append(
            "「rules」特殊规则修订版：按三栏输出——①主角特殊能力/优势（不适用写无） ②禁忌 ③叙事偏好；"
            "本块约200~600字。")
    sys = (
        main_system(project)
        + "\n现在执行任务：按用户给出的修改要求，修订本项目的【剧情发展 / 世界观 / 特殊规则】设定。"
        "这是设定修订任务，不是章节正文写作。"
    )
    _extra = (getattr(project, "story_main_prompt", None) or "").strip()
    if _extra:
        sys += "\n【用户对主AI的全局要求（最高优先，必须遵守——修订后的设定要与它一致）】\n%s" % _extra
    lines = [
        "【现有剧情发展】%s" % ((current or {}).get("story") or "（无）"),
        "【现有世界观】%s" % ((current or {}).get("world") or "（无）"),
        "【现有特殊规则】%s" % ((current or {}).get("rules") or "（无）"),
        "【用户的修改要求】%s" % require,
        "【章数约束】%s" % (constraint or "（无，保持现有章数安排）"),
    ]
    if from_ch > 1:
        lines.append(
            "【修订范围（硬性，v1.124）】只调整/补充**第 %d 章之后**的设定：\n"
            "· 剧情发展：第 %d 章之前的已有走向、卷结构与关键事件**保持不动**；"
            "从第 %d 章之后的推进按用户要求改写或细化（若用户要求涉及更前面的既有情节调整，"
            "只在涉及因果的地方做最小衔接修订）；\n"
            "· 世界观/特殊规则：以**补充新增**为主（新增地域/势力/能力/规则等），"
            "对既有条目只做与后续章节自洽的必要衔接，不擅自推翻已有设定；\n"
            "· 必须与**已写章节**衔接：修订后的后续章号范围不得与已生成的章节冲突，"
            "从已写到的章号之后继续展开。" % (from_ch, from_ch, from_ch))
    # v1.124 主AI现有记录参考（后续章节内容自洽的关键依据）
    rec = []
    try:
        if (project.story_summary or "").strip():
            rec.append("【主AI管理笔记（剧情压缩卷，含已写章节走向）】%s"
                       % (project.story_summary or "").strip())
        if (project.story_characters or []):
            rec.append("【重要角色档案（修订后要让角色线衔接得上）】%s" %
                       "；".join("%s：%s" % (str(c.get("name") or ""),
                                            str(c.get("info") or ""))
                                 for c in project.story_characters
                                 if isinstance(c, dict)))
        if (project.story_ideas or []):
            rec.append("【后续剧情灵感（待展开的方向，修订时尽量保留或并入）】%s"
                       % "；".join(str(x) for x in project.story_ideas))
        if (project.story_knowledge or "").strip():
            rec.append("【项目知识库（重要伏笔/设定备忘，修订不得与其矛盾）】%s"
                       % (project.story_knowledge or "").strip())
        # v1.190 现有细纲（活大纲）必须参与修订，否则改后面的设定会跟已排好的章节冲突。
        _arcs = [a for a in (getattr(project, "story_arcs", None) or [])
                 if isinstance(a, dict)]
        if _arcs:
            _al = []
            for a in sorted(_arcs, key=lambda x: (int(x.get("start", 0) or 0),
                                                  int(x.get("end", 0) or 0))):
                _st = int(a.get("start", 0) or 0)
                _ed = int(a.get("end", 0) or 0)
                _ti = str(a.get("title") or "").strip()
                _nt = str(a.get("note") or "").strip()
                _lk = "【用户锁定，不得改动】" if int(a.get("locked", 0) or 0) else ""
                if _nt:
                    _al.append("- 第%d-%d章《%s》%s\n%s"
                               % (_st, _ed, _ti or "（无题）", _lk, _nt))
            if _al:
                rec.append("【现有临时细纲（活大纲；修订后续剧情必须与之衔接，"
                           "锁定段不得改动）】\n%s" % "\n".join(_al))
        # v1.190 设定锚点是用户维护的硬性设定，修订世界观/规则时不得推翻。
        _lore_scan = "\n".join([
            str((current or {}).get("story") or ""),
            str((current or {}).get("world") or ""),
            str((current or {}).get("rules") or ""),
            (project.story_summary or ""),
            require,
        ])
        _lore = fmt_lore(project, _lore_scan, limit=0)
        if _lore:
            rec.append(_lore)
        if store is not None and hasattr(store, "load_foreshadows"):
            _op = [f for f in store.load_foreshadows() if not f.is_closed]
            if _op:
                rec.append("【未回收伏笔（修订剧情时要兼容它们的回收安排）】%s"
                           % "；".join(str(f.text or "") for f in _op))
    except Exception:
        pass
    if rec:
        lines.append("【主AI现有记录（修订时的对齐依据，参考它们保证后续章节与已写内容自洽）】\n%s"
                     % "\n".join(rec))
    lines.append("【修改原则（硬性）】只按用户要求修改对应栏：用户要求改哪些内容就改哪些，"
                 "**没被要求改的段落尽量原样保留**（只做必要的衔接与一致性调整）；不推翻重写、"
                 "不擅自扩充与要求无关的设定；修订后的三栏彼此自洽、并与主AI全局要求一致。")
    lines.append("【输出规范（硬性）】被勾选输出的每一栏都按规范结构书写，栏名必须全部出现，"
                 "某栏确实没有内容就写『栏名：无』；一律用**给人看的自然语言文段**（普通中文、换行、"
                 "『·』『①』分条），**严禁输出任何编程式语法**（大括号{}、方括号[]、引号键值对或"
                 "Python/JSON 字典数组写法）；禁空洞词；每栏输出**完整修订版**，不要只写改动点。\n"
                 "%s" % "\n".join(_secs))
    lines.append("仅输出 JSON 对象：{\"story\":\"…\",\"world\":\"…\",\"rules\":\"…\"}"
                 "（只包含被勾选要修订的栏；值为自然语言完整文本；不要输出 JSON 之外的任何说明）。")
    user = "\n\n".join(lines)
    return sys, user


def plan_chapters_ai(idea, story="", world="", rules="", author_constraint=""):
    """v1.73 一键成书「AI 自动判断章节数」：让 AI 根据故事想法+三栏设定判断全书合理总章数。

    返回 JSON {"chapters": int}（建议值）,由调用方 clamp 到 [1, 3000]。
    提示词要求按题材复杂度/剧情量定篇幅：短篇 20-40、中篇 60-120、长篇 200-500、
    超长篇 800+；不要只按用户有无明确数字——用户已给数字时直接遵循。
    v1.80：想法里写了章数要求时（如「不低于120章」）author_constraint 就是那条原话，
    这里把它当硬性约束：不低于/至少 N 章 = 下限，只可上浮不可低于。
    """
    sys = (
        "你是资深小说策划编辑。根据用户的小说想法与已起草的故事设定，判断这本书**全书总共"
        "写多少章**最合适：\n"
        "· 考虑题材复杂度、卷划分、事件量、主线长度——设定起草时已有的卷划分是最可靠的"
        "篇幅依据；\n"
        "· 参考量级（不是硬性规定，依剧情量灵活）：短篇 20-40 章、中篇 60-120 章、"
        "长篇 200-500 章、超长篇 800 章以上；\n"
        "· **【用户章节要求】必须严格遵循**：用户写了「不低于/至少 N 章」表示全书至少 N 章"
        "（只可上浮、不可低于）；写了「约 N 章」以 N 为基准小幅浮动；两者都是硬约束，"
        "不允许无视用户数字自行定一个更小的数；\n"
        "· 只输出 JSON：{\"chapters\": 数字}，不要多余解释。"
    )
    idea_txt = (idea or "").strip() or "（无想法）"
    user = "\n".join([
        "【用户的想法/要求】%s" % idea_txt,
        "【用户章节要求（有则必须严格遵循，不可低于）】%s" % ((author_constraint or "").strip() or "（未指定）"),
        "【剧情发展（草案）】%s" % ((story or "").strip() or "（无）"),
        "【世界观（草案）】%s" % ((world or "").strip() or "（无）"),
        "【特殊规则（草案）】%s" % ((rules or "").strip() or "（无）"),
        "请判断全书总章数，只输出 JSON。",
    ])
    return sys, user


def extract_scene_card_ai(type_name, sample_text, prompt=None):
    """v1.19 根据用户提供的文本，提取某类型情景的规则卡内容。

    与 generate_scene_card_ai 同结构（核心定位 + 分节细则 + 写作执行自检清单，字数不限），
    但规则从「参考文本」的实际写法中提炼（可迁移的具体手法），不照抄原文；
    返回纯文本，由调用方允许用户编辑后再入库。
    v1.20 prompt：提取提示词（sys 侧）——传入用自定义，None 用内置初始（取自「初始提取.txt」微调）。
    """
    sys = prompt or _DEFAULT_EXTRACT_SYS
    sample = (sample_text or "").strip()
    user = "\n".join([
        "【情景类型】%s" % (type_name or "（未命名，请按参考文本实际体现的情景归类）"),
        "【参考文本】\n%s" % (sample or "（未提供文本）"),
        "【输出结构（必须完全按此组织，层与层之间用空行隔开）】",
        "- 第一行：一句「你是一位……的……家/作者，擅长……」式角色定位（声明该类情景下作者的身份与专长）；",
        "- 然后是「**核心定位：**」段：用一两句话点明该类情景写作的底层逻辑（读者在看什么、这段情景的本质是什么），"
        "所有细则都由它派生；",
        "- 然后按情景拆成若干「**一、……：**」「**二、……：**」…分节（可用：动作与对抗/对白与交锋/情绪与心理/"
        "节奏与起伏/氛围与环境/人物关系等，按情景需要取舍节数，不必凑齐固定节数），每节内用「- 」短句给"
        "**具体可执行**的规则（写什么、怎么写、必须出现什么、禁止什么），禁止空泛套话；",
        "- 最后一节必须是「**写作执行与自检清单：**」，把前面所有硬性要求收敛成逐条编号的清单"
        "（写完后逐条自检，任何一条不满足必须重写）；",
        "- **字数不做要求**——细则宁可写足写透也不要压缩成干条；但禁止注水重复同一意思。",
        "- **提炼要求**：规则必须来自参考文本中「%s」类情景的实际写法（句式/动作/对白/节奏/细节/"
        "情绪处理等可迁移的具体手法），把这些手法提炼成泛化规则；**禁止照抄原文句子、人物、情节**——"
        "参考文本只是素材，规则要能套用到任何同情景的正文。若参考文本里没有该类情景的写法，"
        "明确说明并退化为该类情景的通用规则。" % (type_name or "本类"),
    ])
    return sys, user


# v1.20 从文本提取情景规则卡的初始提取提示词（微调自用户提供的「初始提取.txt」：
# 保留通用文风分析师七维度骨架，输出收敛为情景规则卡结构，强调只提风格忽略情节人物）
_DEFAULT_EXTRACT_SYS = (
    "你现在是一位专业的小说写作风格分析师和情景规则卡设计师。\n"
    "我提供了一段参考文本（可能只是一类情景的片段，体裁不限）。\n"
    "你的任务是：\n"
    "仔细阅读参考文本，只提取写作风格特征，完全忽略具体人物姓名、背景设定、具体情节线索和事件发展。\n"
    "重点总结以下通用文学风格维度（必须详细、具体、可操作）：\n"
    "1. 语言质感与用词习惯：词汇的雅俗偏好（如：古风雅致、现代冷峻、口语化、书面语等），"
    "常用的高频形容词、动词及特定领域的术语；句式的长短节奏控制。\n"
    "2. 叙事视角与声音：叙述者的口吻（冷静旁观、深情沉浸、幽默调侃、压抑克制等），"
    "人称选择及其对读者代入感的影响，内心独白与外部描写的比例。\n"
    "3. 修辞与意象系统：最常用的比喻类型（明喻/暗喻/通感），核心意象群（如：自然景物、机械冷硬、"
    "色彩光影等），以及如何处理抽象情感的具体化表达。\n"
    "4. 环境与氛围营造：如何通过环境描写烘托情绪（情景交融的手法），对光线、声音、气味、温度等"
    "感官细节的侧重优先级及融合方式。\n"
    "5. 节奏与结构技巧：场景切换的方式（蒙太奇/线性推进），对话与动作描写的配比，"
    "高潮或转折点的情绪爆发力构建手法，留白与详述的艺术。\n"
    "6. 人物塑造风格：如何通过侧面描写、微表情、潜台词展现角色性格，而非直接陈述；"
    "角色互动的张力来源（权力关系、情感流动等）。\n"
    "7. 整体基调与美学风格：是华丽繁复、极简冷淡、荒诞黑色、还是温暖治愈？语调的情感浓度如何控制。\n"
    "将以上所有风格特征高度浓缩、系统化，整合成一个完整、详细、可直接复制的「该类情景写作规则卡」。\n"
    "规则卡必须以「你是一位……」开头，包含明确的「写作指令」和「禁止事项」，"
    "确保AI在生成新内容时100%遵循提炼出的规则，而非模仿原文剧情。\n"
    "***现在，请开始分析我给你的参考文本，直接给出规则卡，不要给我看分析过程，不要废话。"
)


def generate_scene_card_ai(type_name, detail=None):
    """v1.18 AI 一键写作某类型的情景规则卡内容（武打/文斗/见父母装傻充愣等）。

    v1.23 新增 detail 参数：用户给的细节方向/要求（可选，如「偏兵刃近身、狠辣致命」「大开大合、
    点到即止」），注入生成提示词让该卡的规则按方向设计；留空时与原行为完全一致。

    按「通用情景写作提示词.txt」范例结构组织：核心定位 + 分节细则 + 写作执行自检清单；
    字数不做要求（以完整可行为准）；返回纯文本，由调用方允许用户编辑后再入库。
    """
    sys = (
        "你是一位资深小说写作规则设计师，深谙各类小说各情景的写法差异。"
        "你的任务是为一类「正文情景」设计一段正文AI可直接照做的写作规则，"
        "让正文AI在该情景下写出有起伏、不寡淡、不含糊的内容。"
        "你的输出必须严格模仿范例「情景写作提示词」的结构层次，"
        "只是把具体内容换成针对该类情景的专属规则。"
    )
    _lines_ai = [
        "【情景类型】%s" % (type_name or "（未命名，请按通用情景设计）"),
    ]
    if detail and str(detail).strip():
        _lines_ai.append(
            "【细节方向（用户指定，这张卡必须按此方向设计，不能写跑偏；"
            "用户没给细节方向时才按该类情景的通用思路设计）】%s" % str(detail).strip())
    _lines_ai += [
        "【输出结构（必须完全按此组织，层与层之间用空行隔开）】",
        "- 第一行：一句「你是一位……的……家/作者，擅长……」式角色定位（声明该类情景下作者的身份与专长）；",
        "- 然后是「**核心定位：**」段：用一两句话点明该类情景写作的底层逻辑（读者在看什么、这段情景的本质是什么），"
        "所有细则都由它派生；",
        "- 然后按情景拆成若干「**一、……：**」「**二、……：**」…分节（可用：动作与对抗/对白与交锋/情绪与心理/"
        "节奏与起伏/氛围与环境/人物关系等，按情景需要取舍节数，不必凑齐固定节数），每节内用「- 」短句给"
        "**具体可执行**的规则（写什么、怎么写、必须出现什么、禁止什么），禁止空泛套话；",
        "- 最后一节必须是「**写作执行与自检清单：**」，把前面所有硬性要求收敛成逐条编号的清单"
        "（写完后逐条自检，任何一条不满足必须重写）；",
        "- **字数不做要求**——细则宁可写足写透也不要压缩成干条；但禁止注水重复同一意思。",
        "- 针对「%s」类情景的专属要点：该情景的戏剧张力在哪、怎么写才有起伏"
        "（如武打=攻防节奏与杀招取舍、文斗=言语交锋与心理攻防、见家长装傻=台词机锋与"
        "身份落差），避免写成通用写作套话。" % (type_name or "本类"),
    ]
    user = "\n".join(_lines_ai)
    return sys, user


# ---------- v1.176 角色卡：人物设定按角色分量决定详略 ----------
_RICH_CARD_RULES = (
    "- **先判断角色在故事中的分量**：主角/核心配角/重要配角按下述建议写满；只出场一次的功能角色/路人只写与本次剧情必要的身份、外貌、性格、说话方式与当前处境，其余字段写「未设定」或「无」，**不要为凑字数编造背景、梦想、关系**。\n"
    "- 重要角色 appearance（200-400字）：体型身高、脸型五官、眼睛与目光、发型发色、皮肤、声音、"
    "惯常穿着与配饰、站姿步态、疤痕/纹身/旧伤、给人的第一印象、情绪变化时的外貌细节"
    "（脸色/眼神/呼吸/小动作）；\n"
    "- personality（300-500字）：核心性格 + 矛盾与阴暗面 + 情绪触发点 + 压力/愤怒/恐惧/"
    "亲密时的反应 + 防御机制 + 习惯动作/口头禅/小癖好 + 社交面具与真实自我 + 道德边界 + 软肋；\n"
    "- backstory（300-500字）：出身地/家庭、成长经历、关键转折/失去/创伤、教育或职业经历、"
    "做过的重要选择、这些经历如何塑造现在的性格与行为；\n"
    "- goals（重要角色 150-250 字；次要可短）：眼前目标、长期梦想、隐秘欲望、愿意付出的代价；\n"
    "- values（重要角色 120-250 字；次要可短）：信念、底线、忠诚对象、偏见/忌讳、尊敬与鄙视什么；\n"
    "- fears（重要角色 100-200 字；次要可短）：恐惧、羞耻、创伤触发点、弱点、面对它们时的反应；\n"
    "- speech_style（重要角色 120-200 字；次要可短）：用词雅俗、句子长短、语速、口头禅、称呼习惯、"
    "说谎/回避/沉默时的表现；\n"
    "- relationships（200-350字）：家庭/朋友/师长/宿敌/爱人等关系；写清角色如何看待对方、"
    "相处模式、未说出口的感情/亏欠/戒备；未指定的对象用泛称，不替主AI写当前主线关系事实；\n"
    "- description（重要角色 500-800 字；次要/路人可 150-300 或留空）：把以上内容合成一段"
    "立体人物小传，供正文AI快速理解；不要只重复标签；\n"
    "- traits 重要角色 4-8 个、次要 2-4 个；scenario 50-100 字当前基本处境；"
    "mes_example 3 组示例对话"
    "（只教说话方式）；system_prompt 可选扮演规则；tags 2-5 个；character_version 固定 \"main\"；"
    "creator_notes 一行设计备注。\n"
    "- **姓名与关系一致**：卡内 name 必须与角色要求里的姓名一致（没有给定才自行取名）；"
    "relationships/description 里提到的已设定角色必须使用故事设定、角色清单或已有角色中的全名，"
    "不要自行替换成别的名字；年龄/存活状态必须与设定一致。\n"
    "- **不要生成 first_mes（开场白）**。\n"
    "- 人物自身的秘密、隐情、旧怨可以写进 backstory/relationships；但**当前主线尚未发生的"
    "未来反转/伏笔不要替主AI写死**——`plot_arc` 由主AI维护，不要输出或改写；已有剧情事实必须服从。\n"
)

_RICH_CARD_SCHEMA = (
    '{"name":"姓名","role":"身份/职业(可空)","age":"年龄(可空)","gender":"性别(可空)",'
    '"personality":"性格分层描述(重要角色300-500字;次要可短/未设定)","traits":["4-8个特质标签"],'
    '"values":"价值观/底线(120-250字)","goals":"目标与梦想(150-250字)",'
    '"fears":"恐惧与弱点(100-200字)","speech_style":"说话风格(120-200字)",'
    '"backstory":"过去经历(重要角色300-500字;次要可短/未设定)","relationships":"人际关系(重要角色200-350字;次要可短/未设定)",'
    '"appearance":"外貌(200-400字)","description":"立体人物小传(重要角色500-800字;次要可短/未设定)",'
    '"scenario":"当前基本处境(50-100字)","mes_example":"3组示例对话",'
    '"system_prompt":"扮演规则(可空)","post_history_instructions":"(可空)",'
    '"tags":["2-5个标签"],"character_version":"main","creator_notes":"(可空)"}'
)


def generate_character_ai(description, project, store, simple=False):
    """AI 自动生成角色卡（酒馆 SillyTavern Persona 风格）。

    v1.176：人物设定要完整到能独立支撑剧情推理——外貌/性格/过去/目标/价值观/恐惧/
    说话方式/关系分开写；plot_arc 仍由主AI维护，不在此生成；不再生成开场白。
    v1.225：simple=True 用于主角卡多次重试失败后的简化兜底，只要求保底字段。
    """
    sys = "你是资深角色设计者，擅长塑造立体可信的人物，熟悉 SillyTavern（酒馆）角色卡体系。"
    pool_text = ""
    try:
        from prompts import char_pool
        pool_text = char_pool(project, store)
    except Exception:
        pass
    _idea = (getattr(project, "story_idea", "") or "").strip()
    _main_req = (getattr(project, "story_main_prompt", "") or "").strip()
    _user_blocks = []
    if _idea:
        _user_blocks.append("【用户原始想法（角色设计必须围绕它，不得另起炉灶）】\n%s" % _idea)
    if _main_req:
        _user_blocks.append("【用户对主AI的全局要求（最高优先，角色设计必须遵守）】\n%s" % _main_req)
    if simple:
        user_simple = "\n\n".join([
            fmt_story(project),
            story_context(project, store) if store else "",
            pool_text,
            *_user_blocks,
            "【角色要求】%s" % (description or "设计一个与当前主线相关的角色"),
            "生成一张**简化版基础角色卡**：先保证姓名/定位/性格/背景目标准确，"
            "篇幅从简、字段能少就少。",
            "仅输出 JSON："
            '{"name":"姓名","role":"身份/定位","personality":"性格要点(可空)",'
            '"description":"背景/目标/能力一句话","scenario":"当前处境(可空)"}'
        ])
        return sys, user_simple
    user = "\n\n".join([
        fmt_story(project),
        story_context(project, store) if store else "",
        pool_text,
        *_user_blocks,
        "【角色要求】%s" % (description or "设计一个与当前主线相关的配角"),
        (
            "生成一张**能支撑剧情推理**的角色卡（酒馆 chara_card_v2 规范）。"
            "按角色分量决定详略：重要角色写满，路人/功能角色只写必要项，没必要的字段写未设定，不要硬凑。\n"
            + _RICH_CARD_RULES +
            "- **先核对上面的【全量名册】：角色名必须在名册中不存在（或明显不同），"
            "绝不生成与现有角色同名的角色卡。**\n"
            "仅输出 JSON：" + _RICH_CARD_SCHEMA
        ),
    ])
    return sys, user


def rewrite_section_plan(field_label, full_text, feedback, context="", main_prompt=""):
    """改写一个整栏立项内容（纯文本流式，不走 JSON）。"""
    sys = ("你是小说设定编辑。用户要求重写立项草案中的一个栏目，你只改写这个栏目，"
           "其他栏目不得改动，不要输出 JSON、标题或解释。")
    blocks = []
    if (main_prompt or "").strip():
        blocks.append("【用户对主AI的全局要求】\n%s" % main_prompt.strip())
    if (context or "").strip():
        blocks.append("【当前草案其他栏目（只作上下文，不得输出）】\n%s" % context.strip())
    blocks += [
        "【当前整栏：%s】\n%s" % (field_label, full_text),
        "【修改要求】%s" % feedback,
        "只输出重写后的这一栏完整文本，不要输出其他栏目。",
    ]
    return sys, "\n\n".join(blocks)


def rewrite_selected_plan(field_label, full_text, selected_text, feedback,
                          context="", main_prompt=""):
    """只改写用户在立项草案中选中的一段，其余文本保持不动。"""
    sys = ("你是小说设定编辑。用户选中了立项草案中的一段文字，你只改写这段选中文字，"
           "不要重写整栏、不要改动未选中的内容、不要输出解释。")
    blocks = []
    if (main_prompt or "").strip():
        blocks.append("【用户对主AI的全局要求】\n%s" % main_prompt.strip())
    if (context or "").strip():
        blocks.append("【当前草案其他内容（只作上下文，不得输出）】\n%s" % context.strip())
    blocks += [
        "【当前整栏：%s】\n%s" % (field_label, full_text),
        "【必须改写的选中片段】\n%s" % selected_text,
        "【修改要求】%s" % feedback,
        "只输出替换这段选中文字的新文字；不要输出整栏、不要加标题、不要加引号或解释。"
        "风格、长度、信息密度尽量与上下文一致。",
    ]
    return sys, "\n\n".join(blocks)


def plan_cast_list(description, project, store):
    """v1.201：先只列角色清单（姓名/定位/一句话作用），不生成完整角色卡。

    完整卡由调用方逐个 generate_character_ai 生成，避免一次输出 4~8 张整卡导致
    超长 JSON、整批失败和整批重试。
    """
    sys = ("你是资深小说角色策划，擅长从故事设定和本卷需求中先定角色阵容，"
           "再把每个角色交给后续单个角色卡生成。")
    pool_text = ""
    try:
        from prompts import char_pool
        pool_text = char_pool(project, store)
    except Exception:
        pass
    _idea = (getattr(project, "story_idea", "") or "").strip()
    _main_req = (getattr(project, "story_main_prompt", "") or "").strip()
    blocks = []
    if _idea:
        blocks.append("【用户原始想法】\n%s" % _idea)
    if _main_req:
        blocks.append("【用户对主AI的全局要求】\n%s" % _main_req)
    user = "\n\n".join([
        fmt_story(project),
        story_context(project, store) if store else "",
        pool_text,
        *blocks,
        "【角色需求】%s" % (description or "设计开篇阶段需要的核心角色"),
        "只输出**角色清单**，不要写完整角色卡、外貌、性格、过去、对话示例等字段。",
        "数量按需求：通常 4~8 个，不得少于 3 个；第一章会出场/被提到的角色都要在列。",
        "name 必填且唯一，不得与【全量名册】已有角色同名或近似；本清单内也不得重名。",
        "每个角色只给：name（姓名）、role（身份/定位）、hint（一句话：本卷作用/与主角关系）。",
        '仅输出 JSON：{"characters":[{"name":"姓名","role":"身份/定位","hint":"一句话作用"}]}',
    ])
    return sys, user


def generate_batch_roles(description, project, store):
    """AI 按用户自然语言需求批量生成角色卡：需求里直接指定角色/数量，AI 自行拆解。"""
    sys = ("你是资深角色设计者，擅长把一段模糊的需求拆解成一组立体可信、互不重复的角色，"
           "熟悉 SillyTavern（酒馆）角色卡体系。")
    pool_text = ""
    try:
        from prompts import char_pool
        pool_text = char_pool(project, store)
    except Exception:
        pass
    _idea = (getattr(project, "story_idea", "") or "").strip()
    _main_req = (getattr(project, "story_main_prompt", "") or "").strip()
    _user_blocks = []
    if _idea:
        _user_blocks.append("【用户原始想法（角色设计必须围绕它，不得另起炉灶）】\n%s" % _idea)
    if _main_req:
        _user_blocks.append("【用户对主AI的全局要求（最高优先，角色设计必须遵守）】\n%s" % _main_req)
    user = "\n\n".join([
        fmt_story(project),
        story_context(project, store) if store else "",
        pool_text,
        *_user_blocks,
        "【角色需求】%s" % (description or "设计 3 个与本卷主线相关的配角"),
        (
            "把上面的需求拆解成具体角色（**数量按需求决定且必须给满**：需求里明确写了几个"
            "（如『ABC 三个角色』）就必须输出几个，缺一不可——本批条数不足会整批不合格重试；"
            "需求未明确数量时 2-8 个）。每个角色都要**人物设定能支撑推理**，但详略按角色分量判断：核心角色写满，路人/功能角色只写必要项，没必要的字段写未设定，不要硬凑：\n"
            "- **name 是必填项、必须唯一**：不得与【全量名册】中任何角色同名或近似"
            "（会与已有角色合并），本批内部也不得重名——重名/缺名都会导致整批不合格被重试；\n"
            + _RICH_CARD_RULES +
            "- 角色之间要有辨识度，不能是同一性格换皮。\n"
            "仅输出 JSON："
            '{"characters":[' + _RICH_CARD_SCHEMA + ']}'
        ),
    ])
    return sys, user


# ======================================================================
# 去AI味（对已生成章节做后处理润色：不改剧情，只动表达/描写/用词）
# ======================================================================
DEAI_DEFAULT_RULES = """【清除/改写类】
1. “不是……而是……”式说教转折（“他感到恐惧，不是因为……而是因为……”）——删掉，改用直接呈现；
2. 上帝视角解释句（“他不知道……”“他忽然明白……”“他意识到……”“他想……”）——能改用动作/对话呈现的就改写，纯解释直接删；
3. 段末升华说教（“这让他明白，人生就是这样……”“原来世间……”“他终于懂得……”）——删掉，给读者留白；
4. 程度副词堆砌（很、非常、极其、彻底、完全、瞬间、无比）——多数删去，有必要处换具体细节（“很冷”→“呵气成霜”）；
5. AI 高频动作套话（指尖发白、目光一凝、嘴角勾起一抹、心头一凛、眼神一暗、喉结滚动）——换成有具体细节的动作或删；
6. 连用“似乎/仿佛/好像”——全段至多保留一处；
7. 描述写成解释（“他感到愤怒”“她心里委屈”）——改用动作、神态、语言呈现；
8. 说教口吻：俯视读者地把道理讲出来——删。

【句式/词形替换类】（只替换，不动结构内容）
1. “缓缓”等慢动作副词连用——删或换一步具体动作；
2. “不由地/忍不住/下意识地”——视语境删或换；
3. “顿时/当即/霎时”——至多留一处；
4. “一股……涌上心头/心头一热”——换直接描写；
5. “眸中/眼底”——口语化上下文换“眼中/眼神”。"""


def deai_audit(project, chapter, rules="", nearby_text=""):
    """去AI味·整体审查：通读整章，按规则找出所有 AI 味问题位置（引用原文片段 + 问题类型 + 建议）。

    审查结果再喂给 deai_chapter 的 audit_issues，让清洗/替换/重写有据可依——
    而不是单纯按句子机械替换（用户要求：不先审查整体，只换句子没意义）。
    nearby_text：v1.07 前后章节参考（main_ai 组装传入）——核对剧情衔接用，
    审查时若发现本章与前后文已写内容冲突（人物状态/地点/时间线），也列入问题。
    """
    sys = writer_system(project)
    parts = [
        "【任务】对本章做**整体文风审查**：逐句通读全文，按下面规则找出所有 AI 味问题。"
        "重点排查：\n"
        "1. “不是……而是……”式说教转折；\n"
        "2. 上帝视角解释句（他不知道/他忽然明白/他意识到/他想…）；\n"
        "3. 段末升华说教（这让他明白…/原来世间…/他终于懂得…）；\n"
        "4. 程度副词与重词堆砌（很/非常/极其/彻底/完全/瞬间/无比/砸/砍/撕裂/狠狠/猛地）；\n"
        "5. AI 高频动作套话（指尖发白/目光一凝/嘴角勾起一抹/心头一凛/眼神一暗/喉结滚动/眼底一沉）；\n"
        "6. “似乎/仿佛/好像”连用、慢动作副词（缓缓）滥用；\n"
        "7. 描述写成解释（他感到愤怒/她心里委屈）等；\n"
        "8. 说教口吻、俯视读者的道理总结。\n"
        "**宁可多列不可漏**：只要某句明显有上述问题的都要列出。",
        "【用户校对规则（可编辑；优先遵循，与上面重复的以它为准）】\n%s" % ((rules or "").strip() or DEAI_DEFAULT_RULES),
    ]
    if (nearby_text or "").strip():
        parts.append(nearby_text.strip())
    parts.append("【本章原文（完整）】\n%s" % (chapter.content or ""))
    parts.append(
        "【你的输出】仅输出 JSON：\n"
        '{"issues":[{"quote":"有问题的原文句子（逐字引用，30-80字）",'
        '"problem":"问题类型（如：上帝视角解释/说教转折/重词滥用/套话/程度副词堆砌）",'
        '"suggest":"建议怎么改（如：删去/改为动作呈现/换成轻量表达）"}],'
        '"summary":"整体文风评价（100字内：本章AI味的总体程度与最突出的问题）"}'
    )
    user = "\n\n".join(parts)
    return sys, user


def deai_chapter(project, chapter, mode="clean", rules="", selected_text="", directive="",
                 audit_issues=None, style_ref="", revise_note="", nearby_text=""):
    """去AI味提示词：mode = clean（按规则清洗）/ replace（句式词形替换）/ rewrite（整章或局部重写）。

    三种模式都要求剧情/事件/对话/人物行为/结局不变，输出润色后的整章完整正文。
    mode=rewrite 且给了 selected_text 时，只重写该段，其余内容必须逐字保留。
    audit_issues：可选，整体审查发现的问题清单（[{"quote","problem","suggest"},...]），
    处理时优先覆盖这些位置——避免只换句子、漏掉或误改整体。
    style_ref：v1.02 参考文风样本（可选）——**可贴多段不同情景的笔调**（打斗/文斗/日常/
    情绪酝酿等，v1.07 起不再限制"几百字"），去AI味时按原文所处情景取对应笔调模仿，不照抄内容。
    revise_note：v1.04 自动去AI味上一轮验收未达标的反馈（可选）——本轮重写必须修正的点
    （剧情不一致处/字数浮动方向/文风问题），注入整章重写任务；留空=不注入。
    nearby_text：v1.07 前后章节参考（main_ai 组装传入）——核对剧情衔接用，
    改写时不得改变与前后文已写内容相关的状态（人物/地点/时间线/事件连续性）。
    """
    sys = writer_system(project)
    rule_text = (rules or "").strip() or DEAI_DEFAULT_RULES
    # v2.60：八股核心治理始终随去AI味规则生效（与校对同一标准，用户自定义规则不绕开）
    rule_text = (rule_text + "\n\n【AI八股文分级治理（核心治理，始终生效；与用户规则冲突时以本段为准）】\n"
                 + PROOFREAD_CORE_GOVERNANCE)
    if mode == "replace":
        head = ("现在对本章做「句式/词形替换」。只对个别明显的 AI 味用词/句式做等义替换"
                "（优先执行规则中【句式/词形替换类】条目，【清除/改写类】仅在必要时做最小处理），"
                "保持语序结构、内容与篇幅基本不变，改动越少越好，不新增描写、不改剧情。")
    elif mode == "rewrite":
        head = ("现在对本章做「重写润色」。保持全部剧情、事件、对话内容、人物行为、出场与结局逐字不变，"
                "只重写文字表达本身，让行文更自然、更有纸书味。")
    else:
        head = ("现在对本章做一轮「去AI味清洗」。**先逐条比对规则，在原文中只找出确切命中规则的句子/片段**\n"
                "（如“不是……而是……”转折句、“他不知道……”上帝视角解释句、程度副词堆砌处、AI 高频套话模板、"
                "段末升华说教、描述写成解释等），**只重写/删改/替换这些命中处**；\n"
                "**其余一切内容——包括未命中的每一句话、每一个标点——必须逐字保留，一个字都不许改动**；\n"
                "不新增描写、不补戏、不改剧情；篇幅与命中处的增减一致。")
    lines = [
        "【任务】%s" % head,
        "【去AI味规则（必须逐条遵守）】",
        rule_text,
    ]
    if (revise_note or "").strip():
        lines.append("【上一轮验收反馈（本轮必须修正；与规则冲突以本段为准）】\n%s"
                     % revise_note.strip())
    if (style_ref or "").strip():
        lines.append("【参考文风样本（可能含多段不同情景的笔调：打斗/文斗/日常/情绪酝酿等，"
                     "每段对应一类情景；去AI味时按原文所处情景取对应笔调模仿其句式/节奏/描写手法与用词习惯；"
                     "只学味道，不照抄内容）】")
        lines.append(style_ref.strip())
    if (nearby_text or "").strip():
        lines.append(nearby_text.strip())
    if audit_issues:
        lines.append("【整体审查已发现的问题（处理时优先覆盖这些位置；其余内容仍按规则/要求处理）】")
        for i, it in enumerate(audit_issues[:40], 1):
            if not isinstance(it, dict):
                continue
            q = str(it.get("quote") or "").strip()
            p = str(it.get("problem") or "").strip()
            s = str(it.get("suggest") or "").strip()
            if q:
                lines.append("%d. 原文「%s」（%s%s）"
                             % (i, q, p or "AI味问题",
                                ("；建议：%s" % s) if s else ""))
        lines.append("（若发现的问题与你的判断一致就重点处理；不一致处以你的判断为准，"
                     "未命中任何问题的内容仍须逐字保留。）")
    if mode == "rewrite" and selected_text and selected_text.strip():
        lines.append("【本次只重写下面这一部分（其余内容必须逐字保留原样，一个字都不要改）】")
        lines.append(selected_text.strip())
        if directive and directive.strip():
            lines.append("【修改意图】%s" % directive.strip())
    lines.append("【本章原文（完整）】")
    lines.append(chapter.content or "")
    lines.append("【输出】只输出润色后的本章完整正文，不要任何解释、前言、标题或标记。")
    return sys, "\n".join(lines)


def deai_verify(project, chapter, original, polished, rules="", style_ref="", nearby_text=""):
    """去AI味·自动验收（v1.04 一键自动去AI味）：对比原文与润色稿，评三件事——

    ① 文风契合度 style_score（0-100）：有参考样本时=润色稿与样本语感/句式/节奏的契合程度
       （并按【去AI味规则】检查 AI 味是否清除干净，残留套话/上帝视角/说教/重词堆砌会扣分）；
       无参考样本时=去AI味完成度（润色稿是否自然、AI 味残留多少，越高越自然）；
    ② 剧情一致性 plot_same（true/false）：事件、对话内容与含义、人物行为、事实信息、出场与结局
       是否与原文完全一致——去AI味只许改文字表达，任何剧情/信息变动都算不一致；
    ③ style_issues：未达标的文风问题（≤60字，可空）。
    nearby_text：v1.07 前后章节参考（main_ai 组装传入）——验收另核：润色稿与前后文衔接
    （人物状态/地点/时间线/已发生事件）不得冲突偏移，冲突则 plot_same 判 false。
    仅输出 JSON 供工作流判定是否达标自动合并。判定从严（v1.05）：你的结论直接决定稿件能否自动写回。
    """
    sys = ("你是一位**标准极严**的小说文字验收员，验收结论直接决定稿件能否自动写回章节。"
           "**宁严勿松**：拿不准就给低分、判不一致，绝不因为整体观感尚可就放行；"
           "任何一处可感知的 AI 味残留、任何一点剧情层面的变动都如实扣分/判定。"
           "你只验收打分，绝不修改任何文本。")
    parts = [
        "【任务】对比【原文】与【润色稿】，严格验收三项：",
        "1. style_score（0-100，**按锚点从严打分，拉开差距，不要通篇七八十分**）：" + (
            "润色稿的语感/句式/节奏/描写手法与【参考文风样本】的契合程度，高于一切观感；"
            "并按【去AI味规则】逐条核对残留。**扣分锚点**：90-100=优秀（几乎无 AI 味、"
            "明显向样本语感靠拢）；80-89=良好（个别残留，可接受）；70-79=一般（残留可感知，"
            "如套话/解释腔/副词堆砌仍有）；**<70=不合格（AI 味明显）**；"
            if (style_ref or "").strip() else
            "去AI味完成度（润色稿读起来是否自然、AI 味残留多少）。**扣分锚点**："
            "90-100=优秀（几乎无 AI 味）；80-89=良好（个别残留，可接受）；70-79=一般"
            "（套话/上帝视角/说教/副词堆砌仍有残留）；**<70=不合格（AI 味明显）**；"),
        "2. plot_same（true/false，**从严核对**）：润色稿与原文在**事件推进、对话内容与含义、"
        "人物行为与反应、事实信息（人名/地名/数字/关系/时间线）、出场与结局**上必须完全一致。"
        "逐项核对：①事件有没有增减/调序/合并；②对话措辞变没变含义（含语气/态度/潜台词）；"
        "③人物动作/反应/决定是否一致；④有没有新增原文没有的描写信息或删掉原文信息；"
        "⑤视角/人称/叙述顺序重排是否影响信息。**只要任何一项可能改变读者对剧情的理解，"
        "即判 false**；仅个别词语同义替换、句型重写而不变含义不算不一致。false 时 plot_issue 必填具体位置；",
        "3. style_issues：未达标的文风问题（≤60 字；无问题写「无」）。",
    ]
    if (style_ref or "").strip():
        parts.append("【参考文风样本（可能含多段不同情景的笔调，按原文所处情景取对应笔调对照评分）】\n%s"
                     % style_ref.strip())
    if (nearby_text or "").strip():
        parts.append(nearby_text.strip())
    parts.append("【去AI味规则（验收按它逐条检查残留）】\n%s"
                 % ((rules or "").strip() or DEAI_DEFAULT_RULES))
    parts.append("【原文（完整）】\n%s" % (original or ""))
    parts.append("【润色稿（完整）】\n%s" % (polished or ""))
    parts.append(
        "【你的输出】仅输出 JSON（**严格按上面的扣分锚点与核对清单打分判定**）：\n"
        '{"style_score":0-100,"style_issues":"文风问题(无问题写无)",'
        '"plot_same":true或false,"plot_issue":"剧情不一致之处(可空，plot_same=false时必填)"}'
    )
    return sys, "\n\n".join(parts)


# ======================================================================
# 写后校对（正文AI写完 → 主AI审查 之间：只改文本，不改剧情）
# ======================================================================
DEFAULT_PROOFREAD_RULES = """【一、描写逻辑错误（必须修正）】
1. 物品/道具位置前后矛盾：前文把某物放在某处（如放在桌上、挂在墙边），后文不能莫名跑到人物身上或别处；
2. 人物位置/姿态前后矛盾：前文把人物安置在房间某处（坐着/站着/躺着/抱着某人），后文不能瞬移到别处、或突然保持抱着的姿势；
3. 时间线/顺序矛盾：天色、昼夜、季节、先后顺序前后一致，不许出现天亮了又天黑、先说出门又写还在屋内等错乱；
4. 数字/数量矛盾：人数、物品数量、距离、时间长度前后一致。

【二、语句、字词、修辞（酌情修正）】
1. 程度很重、语气很重的词要少用：「砸」「砍」「撕裂」「狠狠」「猛地」「轰然」这类词不要出现在日常表达里，
   只在冲突激烈、情绪到达顶点的场景按程度使用；程度要匹配场景，不滥用；
2. 慎用被用滥的修辞与套话：如「像被撕碎」「指尖泛白」「眼底一沉」「空气仿佛凝固」等，避免堆砌；
   比喻、夸张要贴合场景、避免堆砌；
3. 语句通顺、用词准确、去除重复赘述；口语与书面语协调，标点与分段符合规范。

【三、绝对红线（违反即不合格）】
1. 只修改描写、用词、语句与修辞，绝不改变剧情走向、对话内容与含义、人物的决定和行为结果；
2. 不增删情节、不新增或删除角色动作、不改变任何事实信息、不改动结局。

【四、AI八股文分级治理（防模板化；只治读感，不注水、不改剧情）】
1. 禁用高频套词（出现即改，优先按替换方向处理）：
   「深吸一口气」→删或改动作（如"他呼出一口气"）；「眼中闪过一丝…」→删或用具体神态（"他垂下眼"）；
   「嘴角勾起一抹…」→删或用具体表情；「不禁」→删或用具体反应；「缓缓开口」→直接用动作引出说话；
   「仿佛…」→慎用，能删则删；
2. 句式套路（连续出现即改）：连续三句以上排比/对仗；「不是……而是……」滥用；「……，带着……」
   式状语堆叠；预告式收尾（"她不知道的是……"）；解释腔/上帝感（"之所以……是因为……"）；
3. 情绪空转：每个情绪词都配微动作（"他眼眶一红，攥紧了拳头"连发）、空转总结句（"一丝悲伤涌上心头"）——
   情绪要直写且有后果，删空转；
4. 节奏均匀：段落通篇等长（段段 4-6 句）——按节拍调整：爽点压短、情绪链放长；
5. 对话腔调：所有人说话一个语气——按角色卡区分说话方式，多用动作引出；
6. 结尾升华：每章以总结/感慨/升华收尾——改回动作或对话收尾；
7. 分级判定与处理：禁用词 ≤5 处/千字且无连续 3+ 套路=轻（只处理上述 1、2）；
   6-15 处/千字或连续 3+ 套路=中（再处理 3、4、6 类）；>15 处/千字或多类并发=重
   （全部类别处理 + 重点段落重写，notes 中标「[需复核]」）；
8. 三条保护规则：①改最少——能改一个词就不改一句，能删一句就不重写一段，
   人名/地名/数字/专有名词优先保留；②删除有上限——轻 ≤15%、中 ≤25%、重 ≤35%，
   不得整段删除，删除前确认该处无伏笔/钩子/角色特征/情节推进，会丢就降级改写不删；
   ③只改怎么说，不改说什么——不新增原文没有的情节、设定、关系或时间线。"""

# v2.58：核心八股治理段——用户自定义校对规则时也**始终生效**（与用户规则冲突以本段为准）
PROOFREAD_CORE_GOVERNANCE = """（与用户规则冲突时以本段为准）
1. 禁用高频套词（出现即改）：「深吸一口气」→删或改动作；「眼中闪过一丝…」→删或用具体神态；
   「嘴角勾起一抹…」→删或用具体表情；「不禁」→删或用具体反应；「缓缓开口」→用动作引出说话；
   「仿佛…」→慎用能删则删；
2. 句式套路（连续出现即改）：连续三句以上排比/对仗；「不是……而是……」滥用；「……，带着……」
   状语堆叠；预告式收尾（"她不知道的是……"）；解释腔/上帝感（"之所以……是因为……"）；
3. 情绪空转：每个情绪词配微动作连发、空转总结句（"一丝悲伤涌上心头"）——删空转、情绪直写有后果；
4. 节奏均匀：段落通篇等长——按节拍调整（爽点压短、情绪链放长）；
5. 对话腔调：所有人一个语气——按角色卡区分，多用动作引出；
6. 结尾升华：总结/感慨/升华收尾——改回动作或对话收尾；
7. 分级：禁用词≤5处/千字且无连续3+套路=轻（处理1、2）；6-15处/千字或连续3+套路=中（再处理3、4、6）；
   >15处/千字或多类并发=重（全部+重点段落重写，notes标「[需复核]」）；
8. 保护规则：改最少（能改一词不改一句、人名地名数字专名优先保留）；删除有上限
   （轻≤15%中≤25%重≤35%、不得整段删除、会丢伏笔钩子就降级改写不删）；只改怎么说不改说什么。"""


def proofread_chapter(project, store, chapter, rules="", nearby_text=""):
    """写后校对提示词：正文AI完稿后、主AI审查前，由校对AI细读整章。

    只修改描写/用词/语句/修辞（按用户可编辑的 rules），不改剧情。输出修正后完整正文 + 修改说明。
    nearby_text：v1.07 前后章节参考（main_ai 组装传入）——校对时核对本章与前后文的剧情衔接
    （人物状态/地点/时间线/事件连续性），发现冲突在 notes 中说明并保持不改动已定剧情。
    """
    sys = (
        "你是一位极度细致的小说文字校对员，为长篇小说逐字把关。你的职责是通读整章正文，"
        "找出描写上的硬伤与行文上的毛病并直接改好：物品/人物位置姿态前后矛盾、时间数量错乱、"
        "身体状态/伤病/物理常识与描述或建议自相矛盾（如手腕已肿却写『等肿了再处理』，应改『等消肿』；"
        "脱水却越喝水越渴等）、程度过重的字词滥用、被用滥的修辞堆砌、语句不通顺，以及**AI八股文**（模板化表达："
        "高频套词、句式套路、情绪空转、节奏均匀、对话腔调一致、结尾升华、解释腔）。"
        "你**只做文本层面的修正**，绝不动剧情、对话含义、人物决定与行为结果；"
        "并对照【前后章节参考】（若有）核对本章与前后文的衔接是否一致——衔接冲突只在校对"
        "说明中提示，同样不改动已定剧情。"
        "修改要克制：没有问题的句子一个字都不改，改动的都是真正有问题的部分；"
        "按规则第4节对 AI 八股分级（轻/中/重）处理并统计命中处数 ai_hits。"
    )
    card_lines = ["【本章出场角色设定】"]
    got = False
    for cid in chapter.characters:
        card, _ = store.load_character(cid)
        if card:
            card_lines.append(fmt_card(card))
            got = True
    if not got:
        card_lines.append("（无角色卡记录）")
    user_parts = [
        fmt_story(project),
        "【本章标题】%s" % (chapter.title or "第%d章" % chapter.index),
    ]
    user_rules = (rules or "").strip()
    rules_block = user_rules or DEFAULT_PROOFREAD_RULES
    if user_rules:
        # v2.58：自定义规则时核心八股治理始终追加生效（默认规则已含【四】段）
        rules_block = (rules_block + "\n\n【AI八股文分级治理（核心治理，始终生效；"
                       "与用户规则冲突时以本段为准）】\n" + PROOFREAD_CORE_GOVERNANCE)
    user_parts.append("【校对规则（用户可编辑；必须逐条遵守）】\n%s" % rules_block)
    style_ref = (project.story_style_ref or "").strip()
    if style_ref:
        user_parts.append(
            "【参考文风样本（用户指定的文风标杆，可含多段不同情景的笔调（打斗/文斗/日常/情绪酝酿等）；"
            "校对时以其语感/句式/节奏为对照，按原文所处情景取对应笔调，"
            "把偏离文风的句子改回这个味道）】\n%s" % style_ref)
    if (nearby_text or "").strip():
        user_parts.append(nearby_text.strip())
    style_note = (project.story_style_note or "").strip()
    if style_note:
        user_parts.append(
            "【风格要点（归纳自文风样本与前文，校对时检查正文是否逐条体现，偏离的改回）】\n%s"
            % style_note)
    user_parts.append("【本章正文（完整）】\n%s" % (chapter.content or ""))
    user_parts.append("\n".join(card_lines))
    user_parts.append(
        "【你的输出】逐条对照校对规则细读全文后，按下面纯文本格式输出（不要用 JSON，不要额外解释）：\n"
        "<<<XH_BODY>>>\n"
        "（这里放修正后的本章完整正文；逐字包含全章，只有真正需要修改的地方被改，没问题的部分一字不动）\n"
        "<<<XH_NOTES>>>\n"
        "1. 哪一处、改了什么、为什么（如：第三段“狠狠砸在桌上”改为“放在桌上”——日常场景程度过重）\n"
        "2. ……（没有修改就写“无”）\n"
        "<<<XH_GRADE>>>轻|中|重|无\n"
        "<<<XH_HITS>>>数字（命中处数，无则写 0）\n"
        "注意：正文里不要出现上面这些标记；标记行必须单独成行。"
    )
    user = "\n\n".join(user_parts)
    return sys, user


def extract_style_points(project, store):
    """从文风样本 + 最近几章正文归纳可执行的风格要点（供写作/校对逐条模仿）。

    要点要具体可执行（句式节奏/用词习惯/对话方式/描写手法/段落组织），忌空泛套话。
    """
    sys = ("你是资深小说编辑，擅长把文风样本与正文凝练成**可执行**的风格要点"
           "（短句长句节奏、用词习惯、对话方式、描写手法、段落组织等），供写作时逐条模仿。"
           "只输出风格要点，不做其他。")
    parts = [
        "通读下面的文风样本与最近几章正文，归纳 3-6 条可执行风格要点，每条 ≤20 字。",
        "要求：具体可执行，忌空泛套话（如「文笔优美」「行文流畅」「语言生动」都不算要点）；"
        "宁可一条只讲一个具体的习惯，也不要一条笼统的概述。",
    ]
    sample = (project.story_style_ref or "").strip()
    if sample:
        parts.append("【参考文风样本】\n%s" % sample)
    recent = []
    for i in sorted(store.list_chapter_indices())[-3:]:
        ch = store.load_chapter(i)
        if ch and (ch.content or "").strip():
            recent.append("第%d章：%s" % (i, (ch.content or "").strip()))
    parts.append("【最近章节正文（节选，确认当前实际文风）】\n%s" %
                 ("\n".join(recent) if recent else "（尚无已写章节，仅依据文风样本）"))
    parts.append('仅输出 JSON：{"points":["要点1（≤20字）","要点2","要点3"...]}（3-6 条）')
    return sys, "\n\n".join(parts)


def classify_characters(project, store):
    """角色自动分类提示词：AI 通读全部角色卡，按剧情定位分成几类（主要角色/配角/NPC/反派/其他…），
    输出 {角色名: 分类名} 映射。分类名要简短（2-6 字），同一类归一类名。"""
    lines = ["【故事设定】%s" % (project.story_brief or "（未设定）")]
    lines.append("【全部角色卡】")
    for cid, name, _ in store.list_characters():
        card, _ = store.load_character(cid)
        if not card:
            continue
        desc = (card.description or card.personality or "").strip()
        lines.append("- %s（%s）：%s" % (card.name, card.role or "身份未知", (desc or "无描述")))
    sys = (
        "你是一位小说编辑，负责给一部连载的全部角色做档案分类。"
        "请根据每个角色的剧情定位与戏份重要性归类。"
    )
    user = "\n".join(lines) + (
        "\n\n【分类要求】\n"
        "1. 一般分 2-6 类即可，常用：主要角色（主角与核心配角）、配角（有戏份的次要角色）、"
        "NPC（路人/服务型角色）、反派（敌对势力，可并入主要或单列）、其他（未定/背景）。"
        "可按这个故事的具体情况调整或细分（如把反派单列、把宗门/家族成员归一组），"
        "但分类名要简短（2-6 字，如“主要角色”“反派”“酒馆日常”），不要给每个角色单独一类；\n"
        "2. 戏份重、推动主线、有完整人物弧光的归“主要角色”；有固定戏份但不主导主线的归“配角”；"
        "只出场一两次、承担功能（掌柜/护卫/路人）的归“NPC”；\n"
        "3. 已阵亡/已归档的角色也要归入合适类别（如“已离场”），不要漏掉。\n"
        "仅输出 JSON：{\"roles\":{\"角色名\":\"分类名\",...}}"
    )
    return sys, user


# ======================================================================
# AI 段落工具（v0.53 写作工作台桌面端/安卓端共用：选中文本就地润色）
# ======================================================================
def polish_paragraph(project, text, mode="polish", style_ref="", directive="",
                     ctx_style=True, ctx_notes=True, ctx_rp=True, store=None):
    """AI 段落工具提示词：对选中的一段文本做润色/扩写/缩写/去AI味，不改剧情与人物设定。

    mode: polish（润色文笔）/ expand（扩写补足）/ shorten（精简浓缩）/ deai（去AI味）。
    style_ref：v1.02 参考文风样本（可选，全局「去AI味」配置）——处理时模仿其语感句式，不照抄内容。
    directive：v1.67 用户附加要求（可选）——如"缩写成一半""保留所有对白""去AI味但保留口语"，
              优先于模式默认规则执行。
    ctx_style/ctx_notes/ctx_rp（v1.68 可配置上下文开关，省 token 可关）：
      ctx_style=正文AI提示词与文风要求（story_writer_prompt + 参考文风样本 + 风格要点）；
      ctx_notes=主AI笔记（管理笔记/重要角色档案/灵感/知识库）；
      ctx_rp=涉及人物读取推理（store 传入时读角色卡，按人设推理其言行并落实）。
    输出只给处理后的段落文本。
    """
    sys = writer_system(project)
    if mode == "expand":
        head = ("对下面这段文字做**扩写**：在保持情节推进、对话含义与人物行为完全不变的前提下，"
                "补充环境氛围、动作细节、感官描写、心理层次与节奏铺陈，让段落更丰满更有画面感，"
                "篇幅约为原文的 1.5~2 倍。不得新增事件、不改变原意、不堆砌辞藻。")
    elif mode == "shorten":
        head = ("对下面这段文字做**精简**：删去重复赘述、冗余修饰与拖沓铺陈，保留全部情节信息、"
                "对话核心与人物的关键行为，行文紧凑有力，篇幅压缩到原文的一半左右，"
                "不得丢失剧情要点。")
    elif mode == "deai":
        head = ("对下面这段文字做**去AI味润色**：清除翻译腔、模板化表达、空泛描写、解释腔与"
                "AI 高频套话（“仿佛…”“眼中闪过一丝…”“不禁…”“缓缓…”等），"
                "换成具体、自然、有纸书质感的中文表达，句式多变，符合故事语感。"
                "不改剧情、不增删事件、不改对话含义。")
    else:
        head = ("对下面这段文字做**文笔润色**：修正语病与不通顺处，用词更准确生动，"
                "节奏与长短句搭配自然，贴合小说叙述语感，保持原有情节、对话含义、人物行为与篇幅基本不变。")
    style_note = (project.story_style_note or "").strip()
    lines = ["【任务】%s" % head, "【待处理段落】", (text or "").strip()]
    if (directive or "").strip():
        lines.append("【用户附加要求（优先级最高，必须在结果中落实）】%s"
                     % directive.strip())
    if (style_ref or "").strip() and ctx_style:
        lines.append("【参考文风样本（处理时模仿它的语感/句式/节奏/描写手法；只学味道，不照抄内容）】%s"
                     % style_ref.strip())
    # v1.68 可配置上下文：正文AI文风要求 + 主AI笔记 + 涉及人物读取推理（省 token 可关）
    lines.extend(writing_ctx_blocks(project, store, ctx_style=ctx_style,
                                    ctx_notes=ctx_notes, ctx_rp=ctx_rp))
    lines.append("【输出】只输出处理后的段落文本本身，不要引言、解释、标题或任何标记。")
    return sys, "\n".join(lines)


def _story_setting_blocks(project, max_brief=1200, max_world=800, max_rules=600):
    """v1.72 码字任务读取的故事设定块（与主AI fmt_story 同源：剧情发展/世界观/特殊规则）。

    码字任务（续写/段落工具）需要世界观、剧情规划等主AI能看到的内容，不应只注入主AI笔记——
    否则续写不知道世界设定、主线规划而"没灵魂"。这里复用 fmt_story 的三栏语义，
    但按上下文预算做长度截断（后续再拼故事原文时用全文）。
    返回 str 列表（有内容的块），无内容为空列表。
    """
    blocks = []
    brief = (project.story_brief or "").strip()
    if not brief:
        # 旧版兼容：opening + 结构化卷规划拼接（与 fmt_story 一致）
        parts = []
        if (project.opening or "").strip():
            parts.append("开局设定：%s" % project.opening.strip())
        for v in project.volumes:
            parts.append("第%d卷（目标%d章）：%s" % (v.index, v.total_chapters, v.title or "无题"))
            for i, ev in enumerate(v.main_events, 1):
                parts.append("  %d. %s" % (i, ev))
            if v.ending:
                parts.append("  本卷结尾目标：%s" % v.ending)
            if v.next_hook:
                parts.append("  承接下一卷：%s" % v.next_hook)
            if v.notes:
                parts.append("  补充约束：%s" % v.notes)
        brief = "\n".join(parts)
    if brief:
        blocks.append("【剧情发展（主线/卷规划，任务须贴合，不得违背）】%s" % brief[:max_brief])
    world = (project.story_world or "").strip()
    if world:
        blocks.append("【世界观（世界的背景/势力格局/地理/力量体系，任务必须服从）】%s"
                      % world[:max_world])
    rules = (project.story_rules or "").strip()
    if rules:
        blocks.append("【特殊规则/其他设定（用户的硬性要求，任务不得违反）】%s"
                      % rules[:max_rules])
    return blocks


def writing_ctx_blocks(project, store, ctx_style=True, ctx_notes=True, ctx_rp=True):
    """v1.68 码字 AI 任务的可配置上下文章节（段落工具与续写共用，省 token 可关）。

    ctx_style：README 文风要求（story_writer_prompt 用户对正文AI的设定 + 风格要点 story_style_note）；
    ctx_notes：主AI笔记（管理笔记 story_summary / 重要角色档案 story_characters / 灵感 story_ideas / 知识库 story_knowledge）
               + v1.72 故事设定（剧情发展/世界观/特殊规则 fmt_story 三栏，主AI同源依据）；
    ctx_rp：涉及人物读取推理（store 传入时读角色卡，按人设推理其言行并落实）。
    返回 str 列表（要追加进任务提示词的块），无内容时为空列表。
    """
    lines = []
    if ctx_style:
        style_note = (project.story_style_note or "").strip()
        if style_note:
            lines.append("【本故事风格要点（处理时贴合这些要点）】%s" % style_note)
        wpro = (project.story_writer_prompt or "").strip()
        if wpro:
            lines.append("【正文AI提示词（用户对正文AI的角色设定/风格要求，最高优先，必须遵守）】%s"
                         % wpro)
    if ctx_notes:
        # v1.72 故事设定（剧情发展/世界观/特殊规则）——主AI 通过 fmt_story 注入的核心依据，
        # 码字任务此前只注入主AI笔记、漏掉世界观与剧情规划（用户质疑"看不到世界观/剧情规划"）
        lines.extend(_story_setting_blocks(project))
        if (project.story_summary or "").strip():
            lines.append("【主AI管理笔记（剧情进度/主线安排，处理时贴合）】%s"
                         % project.story_summary)
        kcs = getattr(project, "story_characters", None) or []
        if kcs:
            klines = ["【主AI笔记·重要角色档案（涉及人物贴合其人设）】"]
            for kc in kcs[:12]:
                nm = str(kc.get("name", "") or "").strip()
                info = str(kc.get("info", "") or "").strip()
                if nm:
                    klines.append("- %s：%s" % (nm, info or "（无备注）"))
            lines.append("\n".join(klines))
        ideas = getattr(project, "story_ideas", None) or []
        if ideas:
            lines.append("【主AI笔记·灵感/可展开方向（处理时可选贴合）】%s"
                         % "；".join(str(i) for i in ideas[:8]))
        if (project.story_knowledge or "").strip():
            lines.append("【主AI知识库（重要设定/伏笔备忘，处理时不得与冲突）】%s"
                         % project.story_knowledge)
    if ctx_rp and store is not None:
        rp_lines = _rp_char_lines(project, store)
        if rp_lines:
            lines.append("【涉及人物读取推理（按各角色既定人设推理其在本段中的行为/语言/情绪"
                         "并落实，不得违背人设）】\n%s" % "\n".join(rp_lines))
    return lines


def _rp_char_lines(project, store, limit=8):
    """v1.68 涉及人物读取推理：取近期出场 + 主AI笔记点名的重要角色卡，精简成行。

    返回如 ["■ 林晚（主角，在世）：意图…，行动倾向…", ...]；最多 limit 行。
    供段落工具/续写共用——按"最近出场（正文几章内）+ 管理笔记点名"加权排序，
    避免把几百张卡全塞进上下文；每张卡截取人设概况（性格/身份/说话风格/目标）。
    """
    items = store.list_characters()
    if not items:
        return []
    recent_ids = set()
    try:
        for i in store.list_chapter_indices()[-3:]:
            ch = store.load_chapter(i)
            if ch and ch.status == "approved":
                recent_ids.update(ch.characters or [])
    except Exception:
        pass
    note_names = set()
    for kc in getattr(project, "story_characters", None) or []:
        if isinstance(kc, dict) and kc.get("name"):
            note_names.add(str(kc["name"]))
    scored = []
    for cid, name, status in items:
        card, _lib = store.load_character(cid)
        if not card or not (card.name or "").strip():
            continue
        score = 0
        if cid in recent_ids or (card.name or "") in recent_ids:
            score += 2
        if (card.name or "") in note_names:
            score += 1
        scored.append((score, card))
    scored.sort(key=lambda x: -x[0])
    lines = []
    for _score, card in scored[:limit]:
        parts = ["■ %s" % (card.name or "")]
        if (card.role or "").strip():
            parts.append("%s" % card.role.strip())
        st = {"active": "在世", "dead": "已阵亡", "traveling": "外出游历",
              "archived": "已归档", "discarded": "已废弃"}.get(card.status, card.status)
        parts.append("状态：%s" % st)
        desc = (card.description or "").strip()
        if not desc and (card.personality or "").strip():
            desc = "性格：%s" % card.personality.strip()
        if desc:
            parts.append(desc)
        goals = (card.goals or "").strip()
        if goals:
            parts.append("目标：%s" % goals)
        lines.append("；".join(parts))
    return lines