# -*- coding: utf-8 -*-
"""一键成书（v0.54）：描述小说想法 + 章节数 → AI 自动立项（书名/剧情/世界观/规则）
→ 创建项目 → 自动生成核心角色 → 全自动连写 N 章；随时可停，停后项目留在书架正常管理。

与生成页其它对话框不同：本对话框内嵌自己的后台线程与信号桥（不占全局 running 锁，
避免与生成页的全自动互斥），进度用独立进度条 + 日志文本框展示。
"""
import re
import threading

from PySide6.QtCore import QObject, Qt, Signal, QThread
from PySide6.QtGui import QColor, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QHBoxLayout,
                               QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QPlainTextEdit, QProgressBar,
                               QPushButton, QScrollArea, QSpinBox, QTabWidget,
                               QTextBrowser, QTextEdit, QVBoxLayout, QWidget)

import llm
import main_ai
import storage
import engine as engine_mod
from gui_app import APP, current_project, engine_for, set_running
from gui_theme import T


def _as_text_list_safe(raw):
    """把审查 must_fix 的字符串/字典/列表统一成非空文本列表，避免把『无』当硬伤。"""
    if raw is None:
        return []
    if isinstance(raw, str):
        return [s.strip() for s in re.split(r"[\n;；]+", raw) if s.strip()]
    if isinstance(raw, dict):
        d = str(raw.get("detail") or raw.get("text") or raw.get("issue") or raw.get("message")
                or raw.get("reason") or "").strip()
        return [d] if d else []
    if isinstance(raw, (list, tuple)):
        out = []
        for x in raw:
            out.extend(_as_text_list_safe(x))
        return out
    s = str(raw).strip()
    return [s] if s else []


class _SelectionRewriteWorker(QThread):
    """v1.205 审核窗内选中片段改写：后台流式，UI 原地替换选区。"""
    chunk = Signal(str)
    ok = Signal(str)
    failed = Signal(str)

    def __init__(self, field_label, full_text, selected_text, feedback,
                 context="", main_prompt="", parent=None):
        super().__init__(parent)
        self._args = (field_label, full_text, selected_text, feedback, context, main_prompt)

    def run(self):
        try:
            out = main_ai.rewrite_selected_text(
                *self._args, on_chunk=lambda piece: self.chunk.emit(str(piece)))
            self.ok.emit(out)
        except Exception as e:
            self.failed.emit(str(e))


class _FieldRewriteWorker(QThread):
    """v1.207 审核窗内整栏/多栏重写：逐栏纯文本流式，不走 JSON 重试。"""
    field_start = Signal(str)
    chunk = Signal(str, str)
    field_done = Signal(str, str)
    all_done = Signal()
    failed = Signal(str, str)

    def __init__(self, fields, data, feedback, main_prompt="", parent=None):
        super().__init__(parent)
        self._fields = list(fields)
        self._data = dict(data)
        self._feedback = feedback
        self._main_prompt = main_prompt

    def run(self):
        labels = {"title": "书名", "story": "剧情发展",
                  "world": "世界观", "rules": "特殊规则"}
        for field in self._fields:
            self.field_start.emit(field)
            try:
                context = "【书名】%s\n【剧情】%s\n【世界观】%s\n【规则】%s" % (
                    self._data.get("title", ""), self._data.get("story", ""),
                    self._data.get("world", ""), self._data.get("rules", ""))
                out = main_ai.rewrite_section_text(
                    labels.get(field, field), self._data.get(field, ""),
                    self._feedback, context=context,
                    main_prompt=self._main_prompt,
                    on_chunk=lambda piece, f=field: self.chunk.emit(f, str(piece)))
            except Exception as e:
                self.failed.emit(field, str(e))
                return
            self._data[field] = out
            self.field_done.emit(field, out)
        self.all_done.emit()


class _BookWorker(QObject):
    """一键成书的后台线程载体：立项 + 连写，信号回传日志/进度/结果。"""

    log = Signal(str, str)      # (kind, msg)
    progress = Signal(int, int)  # (done_chapters, total_chapters)
    project_ready = Signal(str, str)  # v1.15 (dir, title)：立项完成（项目已建+三栏已写入）即通知 UI，不等第一章
    draft_ready = Signal(object)  # v1.181 立项草案待人工审核：{title,story,world,rules,round}
    draft_stream_start = Signal(str)  # v1.204 重写立项：开始流式预览（说明文字）
    draft_stream = Signal(str)        # v1.204 重写立项：流式分片
    done = Signal(object)        # dict: {"ok", "msg", "dir", "title", "chapters"} 或 {"ok":False,"error"}

    def __init__(self):
        super().__init__()
        self._stop = threading.Event()
        self._review_lock = threading.Lock()
        self._review_event = threading.Event()
        self._review_result = None

    def submit_review(self, result):
        """UI 审核结果：approve（可带编辑后的四栏）/ reject（带 feedback）/ cancel。"""
        with self._review_lock:
            self._review_result = dict(result or {})
        self._review_event.set()

    def _wait_review(self, draft):
        """发出立项草案并阻塞后台线程，直到 UI 审核通过/不通过/取消/停止。"""
        with self._review_lock:
            self._review_result = None
        self._review_event.clear()
        self.draft_ready.emit(dict(draft))
        while not self._review_event.wait(0.2):
            if self._stop.is_set():
                return {"action": "cancel"}
        with self._review_lock:
            res = self._review_result
            self._review_result = None
        self._review_event.clear()
        if self._stop.is_set():
            return {"action": "cancel"}
        return dict(res or {"action": "cancel"})

    def stop(self):
        self._stop.set()
        self._review_event.set()   # 唤醒正在等待人工审核的线程
        # 立即停止：主动 close 在途 LLM 请求连接（流式读取立刻抛 StopRequested→转 StopRequested 传播回 UI）
        import llm as _llm_abort
        _llm_abort.abort_active_resps(self._stop)   # v1.113 只关本任务，不切断其它页面请求

    def run(self, idea, chapters, total_chapters=0, project_dir=None,
            style_note="", break_style="", style_ref="", main_prompt="",
            writer_prompt="", book_title="", scene_cards_active=(), auto_chapters=None,
            review_draft=False, total_chapters_touched=True):
        """一键成书：project_dir 为 None = 完整流程（AI 立项 + 建项目 + 连写）；
        给定 project_dir = 「继续写」模式：在已有项目上从 next_chapter 自动连写剩余章节
        （跳过立项/建项目/核心角色——失败或停止后可点「继续写」往前推进，不用从头）。

        style_note / break_style / style_ref / main_prompt / writer_prompt：v1.00 新建模式
        把面板全部 AI 设置写入新项目（主AI每章注入，控制生成质量）；继续模式不覆盖项目
        已有设置（中途改设置用面板「应用以上设置到当前项目」按钮，从下一章生效、
        不用删已生成章节）。

        scene_cards_active：v1.21 新建模式把面板从**总库**勾选的情景卡名复制进新项目
        （project.scene_cards，[{name,content,source}]，source="user"；与总库独立——
        主AI每章按正文类型从中选卡，缺匹配类型时自做一张只进本库）。

        book_title：v1.13 新建模式可选书名——用户手动指定书名/项目名；留空则 AI 按想法起名。

        chapters：新建模式 = 本次连写章数；继续模式 = 目标章号（绝对）；
        total_chapters：新建模式写入项目卷目标。
        auto_chapters（v1.73）：None/False = 手动模式（按 chapters/total_chapters 走）；
        True = 「AI 自动判断章节数」——AI 先按想法+设定判断全书总章数，本次连写
        也直接写到该数（判断失败回退 total_chapters，仍失败用默认 30）。
        """
        import llm as _llm
        _llm.set_abort(self._stop)
        try:
            logs = []
            sink = lambda k, m: (logs.append((k, m)), self.log.emit(k, m))
            project_dir = (project_dir or "").strip()
            store = eng = project = None
            done_init = 0
            title = ""
            if project_dir:
                # ① 继续模式：载入已有项目（不重新立项）
                store = storage.ProjectStore(project_dir)
                project = store.load_project()
                if project is None:
                    self.done.emit({"ok": False, "error": "项目不存在或已损坏，无法继续。"})
                    return
                done_init = max(0, int(project.state.get("next_chapter", 1)) - 1)
                # v1.80 全书完成后点「继续写」= 主动要求继续，解除完结标记再写
                # （生成页全自动连写受完结标记保护，不会误续写）
                if project.state.get("story_complete"):
                    project.state["story_complete"] = False
                    store.save_project(project)
                    self.log.emit("info", "已解除完结状态，继续自动连写剩余章节。")
                title = project.title or "当前项目"
                APP["project_dir"] = project_dir
                from gui_app import bus
                bus.projectChanged.emit()
                eng = engine_for(project_dir)
                self.log.emit("info", "继续模式：在《%s》上从第 %d 章继续自动连写…"
                              % (title, done_init + 1))
            else:
                self.log.emit("info", "开始一键成书：正在由 AI 立项…")

            if project_dir:
                pass
            else:
                # 1) 书名：用户手动指定优先（v1.13），留空才由 AI 按想法起名（失败回退自动名）
                # v1.221：立项阶段就带上文风/正文AI风格/拆书设计风格，避免设定与写作风格冲突
                sn = (style_note or "").strip()
                bs = (break_style or "").strip()
                _style_ctx = ""
                if bs:
                    try:
                        import book_break as _bk221
                        _style_ctx = (_bk221.learning_text(bs) or "").strip()
                        if not _style_ctx:
                            sink("warn", "拆书设计风格「%s」未找到对应学习文本，已跳过。" % bs)
                            bs = ""
                    except Exception as e:
                        sink("warn", "读取拆书设计风格失败（%s），已跳过。" % e)
                        bs = ""
                _title_idea = idea
                if sn:
                    _title_idea += "\n【风格要点】" + sn
                if (writer_prompt or "").strip():
                    _title_idea += "\n【正文AI角色提示词】" + writer_prompt.strip()
                manual_title = (book_title or "").strip()
                title = manual_title
                if not title:
                    try:
                        title = main_ai.plan_title(_title_idea)
                    except llm.LLMError as e:
                        sink("warn", "起书名失败（%s），使用自动书名。" % e)
                if not (title or "").strip():
                    # v1.97 不再产出「AI 新书」占位名：从想法抽关键词当临时名，并明确告知可改名
                    title = main_ai._fallback_title(idea)
                    sink("warn", "AI 尚未起出合适的书名，已用临时书名《%s》，可随时改名。" % title)
                sink("info", "书名确定：《%s》" % title)

                # 2) AI 起草三栏设定 → v1.181 必须人工审核通过后才建项目/生成角色
                # 不通过时带着上一版 + 用户改进要求重写，直到通过。
                self.log.emit("info", "正在起草故事设定（剧情 / 世界观 / 特殊规则）…")
                # v1.119 立项按**全书计划总章数**约束（不是本次连写章数）：
                # 用户设 128 章但本次只生成到第 1 章，AI 仍按全书 128 章规划大纲/世界观；
                # main_prompt 一并注入（用户对主AI的总要求最高优先）
                # v1.221：勾选 AI 判断章节数时，不把界面禁用的默认 30 章硬塞进立项约束
                _is_auto_ch = bool(auto_chapters)
                plan_cons = ("全书章数待定（由你按想法与故事规模判断，后续再确定总章数）"
                             if _is_auto_ch else
                             "%d 章" % (int(total_chapters or 0) or chapters))
                prev_title = prev_story = prev_world = prev_rules = ""
                review_feedback = ""
                round_no = 0
                while True:
                    round_no += 1
                    _review_targets = None
                    if round_no > 1:
                        self.draft_stream_start.emit("正在重写第 %d 版立项草案（流式输出，只改你勾选的栏目）…" % round_no)
                    if round_no == 1:
                        if (main_prompt or "").strip():
                            sink("info", "主AI全局提示词已注入立项（%d 字）。" % len(main_prompt.strip()))
                        data = main_ai.plan_story_ai(
                            "", idea, plan_cons, ("story", "world", "rules"),
                            main_prompt=main_prompt, style_note=sn,
                            writer_prompt=(writer_prompt or "").strip(),
                            style_context=_style_ctx)
                    else:
                        _rt = review.get("targets") if isinstance(review, dict) else None
                        if isinstance(_rt, (list, tuple)) and _rt:
                            _review_targets = {str(x) for x in _rt}
                        else:
                            _review_targets = {"title", "story", "world", "rules"}
                        _on_chunk = (lambda piece: self.draft_stream.emit(piece))
                        # 书名：用户手动指定时不动；只有勾选“书名”才重起
                        if (not manual_title) and ("title" in _review_targets):
                            try:
                                _new_title = main_ai.plan_title(
                                    "%s\n【上一版书名】%s\n【人工审核不通过的意见】%s"
                                    % (idea, prev_title, review_feedback),
                                    on_chunk=_on_chunk)
                                title = (_new_title or prev_title).strip() or prev_title
                            except llm.LLMError as e:
                                sink("warn", "重起书名失败（%s），沿用上一版。" % e)
                                title = prev_title
                        elif "title" in _review_targets:
                            sink("info", "未重起书名：沿用《%s》。" % (prev_title or title))
                        prev_block = (
                            "【上一版书名】%s\n"
                            "【上一版剧情发展】\n%s\n"
                            "【上一版世界观】\n%s\n"
                            "【上一版特殊规则】\n%s"
                            % (prev_title, prev_story, prev_world, prev_rules))
                        _notes = ("%s\n\n【人工审核不通过，必须按以下要求修改上一版设定】\n%s"
                                  % (idea, review_feedback))
                        _story_targets = tuple(t for t in ("story", "world", "rules")
                                               if t in _review_targets)
                        if _story_targets:
                            data = main_ai.plan_story_ai(
                                prev_block, _notes, plan_cons, _story_targets,
                                main_prompt=main_prompt, allow_partial=True,
                                style_note=sn, writer_prompt=(writer_prompt or "").strip(),
                                style_context=_style_ctx, on_chunk=_on_chunk)
                        else:
                            data = {}
                            sink("info", "未勾选剧情/世界观/规则，这三栏全部沿用你当前内容。")
                    if not isinstance(data, dict):
                        data = {}
                    story = str(data.get("story") or "").strip() or (
                        prev_story if round_no > 1 else "")
                    world = str(data.get("world") or "").strip() or (
                        prev_world if round_no > 1 else "")
                    rules = str(data.get("rules") or "").strip() or (
                        prev_rules if round_no > 1 else "")
                    if round_no > 1:
                        for _k, _label in (("story", "剧情"), ("world", "世界观"),
                                           ("rules", "特殊规则")):
                            if not str(data.get(_k) or "").strip():
                                sink("info", "第 %d 版未返回%s，已沿用上一版。"
                                     % (round_no, _label))
                    # v1.221：首轮必须三栏齐全；缺栏自动补写一次，避免空世界观/空规则进入长篇
                    if round_no == 1:
                        _missing = [k for k, v in (("story", story), ("world", world),
                                                   ("rules", rules)) if not str(v).strip()]
                        if _missing:
                            sink("warn", "立项草案缺少 %s，正在补写一次…" % "、".join(_missing))
                            try:
                                _fill = main_ai.plan_story_ai(
                                    "【已生成的部分】\n剧情截取：%s\n世界观截取：%s\n规则截取：%s"
                                    % (story[:800], world[:800], rules[:800]),
                                    idea + "\n【必须补齐以下缺失栏目，三栏都要有实质内容】"
                                    + "、".join(_missing),
                                    plan_cons, tuple(_missing), main_prompt=main_prompt,
                                    allow_partial=True, style_note=sn,
                                    writer_prompt=(writer_prompt or "").strip(),
                                    style_context=_style_ctx)
                            except llm.LLMError as e:
                                sink("warn", "补写缺失栏目失败：%s" % e)
                                _fill = {}
                            if isinstance(_fill, dict):
                                story = story or str(_fill.get("story") or "").strip()
                                world = world or str(_fill.get("world") or "").strip()
                                rules = rules or str(_fill.get("rules") or "").strip()
                        _still = [label for k, label in (("story", "剧情"), ("world", "世界观"),
                                                         ("rules", "特殊规则"))
                                  if not str({"story": story, "world": world,
                                              "rules": rules}.get(k) or "").strip()]
                        if _still:
                            self.done.emit({
                                "ok": False,
                                "error": "AI 立项缺少%s，请补充想法后重试（不会用空设定开始写作）。"
                                         % "、".join(_still)})
                            return
                    if not (story or world or rules):
                        self.done.emit({"ok": False,
                                        "error": "AI 没有生成出故事设定，请换个想法重试。"})
                        return
                    sink("info", "第 %d 版立项草案已完成（剧情 %d 字 / 世界观 %d 字 / 规则 %d 字）。"
                         % (round_no, len(story), len(world), len(rules)))
                    if not review_draft:
                        sink("info", "未勾选「立项后人工审核」，AI 自动通过草案，直接创建项目并连写。")
                        break
                    draft = {
                        "title": title, "story": story, "world": world,
                        "rules": rules, "round": round_no,
                        "idea": idea, "main_prompt": main_prompt,
                    }
                    while True:
                        sink("info", "等待人工审核…")
                        review = self._wait_review(draft)
                        action = str(review.get("action") or "cancel")
                        if action != "rewrite_selection":
                            break
                        # v1.205 只重写用户选中的那段文字，未选中内容原样保留
                        sel = review.get("selection") or {}
                        field = str(sel.get("field") or "")
                        sel_text = str(sel.get("text") or "")
                        sel_feedback = str(review.get("feedback") or "").strip()
                        if field not in ("title", "story", "world", "rules") \
                                or not sel_text.strip() or not sel_feedback:
                            sink("warn", "没有选中文字或缺少修改要求，无法局部改写。")
                            continue
                        title = str(review.get("title") or title).strip() or title
                        story = str(review.get("story") or story).strip() or story
                        world = str(review.get("world") or world).strip() or world
                        rules = str(review.get("rules") or rules).strip() or rules
                        draft = {"title": title, "story": story, "world": world,
                                 "rules": rules, "round": round_no,
                                 "idea": idea, "main_prompt": main_prompt}
                        full = str(draft.get(field) or "")
                        try:
                            start = int(sel.get("start"))
                            end = int(sel.get("end"))
                        except (TypeError, ValueError):
                            start = end = -1
                        if start < 0 or end > len(full) or full[start:end] != sel_text:
                            start = full.find(sel_text)
                            if start < 0:
                                sink("warn", "未找到选中的原文（可能已被修改），请重新选择后再试。")
                                continue
                            end = start + len(sel_text)
                        label = {"title": "书名", "story": "剧情发展",
                                 "world": "世界观", "rules": "特殊规则"}[field]
                        self.draft_stream_start.emit(
                            "正在只重写选中的「%s」片段（流式输出，仅替换选区）…" % label)
                        try:
                            replacement = main_ai.rewrite_selected_text(
                                label, full, sel_text, sel_feedback,
                                context=("【书名】%s\n【剧情】%s\n【世界观】%s\n【规则】%s"
                                         % (title, story, world, rules)),
                                main_prompt=main_prompt,
                                on_chunk=lambda piece: self.draft_stream.emit(piece))
                        except llm.LLMError as e:
                            sink("warn", "选中片段改写失败：%s" % e)
                            continue
                        new_full = full[:start] + replacement + full[end:]
                        draft[field] = new_full
                        if field == "title":
                            title = new_full.strip()
                        elif field == "story":
                            story = new_full
                        elif field == "world":
                            world = new_full
                        else:
                            rules = new_full
                        sink("info", "已局部改写「%s」选中片段（%d 字 → %d 字），其余内容未动。"
                             % (label, len(sel_text), len(replacement)))
                    if action == "cancel":
                        self.done.emit({"ok": False, "cancelled": True,
                                        "error": "已取消一键成书（未创建项目）。"})
                        return
                    if action == "approve":
                        title = str(review.get("title") or title).strip() or title
                        story = str(review.get("story") or story).strip() or story
                        world = str(review.get("world") or world).strip() or world
                        rules = str(review.get("rules") or rules).strip() or rules
                        sink("info", "人工审核通过：《%s》。开始创建项目并生成核心角色。" % title)
                        break
                    # reject：保留用户可能在审核窗里改过的版本，作为下一轮“上一版”
                    review_feedback = str(review.get("feedback") or "").strip()
                    if not review_feedback:
                        review_feedback = "请让书名与故事设定更合理、更贴合用户想法。"
                    prev_title = str(review.get("title") or title).strip() or title
                    prev_story = str(review.get("story") or story).strip() or story
                    prev_world = str(review.get("world") or world).strip() or world
                    prev_rules = str(review.get("rules") or rules).strip() or rules
                    title, story, world, rules = (prev_title, prev_story,
                                                  prev_world, prev_rules)
                    sink("info", "人工审核未通过，按改进要求重写第 %d 版…" % (round_no + 1))

                # v1.221：人工审核通过（或自动通过）后仍必须三栏齐全，不能用空设定建项目
                _empty = [label for k, label in (("story", "剧情"), ("world", "世界观"),
                                                 ("rules", "特殊规则"))
                          if not str({"story": story, "world": world,
                                      "rules": rules}.get(k) or "").strip()]
                if _empty:
                    self.done.emit({
                        "ok": False,
                        "error": "立项缺少%s，未创建项目；请在审核窗补全或重试。" % "、".join(_empty)})
                    return

                # v1.73「AI 自动判断章节数」：按想法+三栏设定判断全书总章数，本次连写
                # 也直接写到该数（判断失败回退用户手填 total_chapters，再失败用默认 30）
                if auto_chapters:
                    _panel_total = max(0, int(total_chapters or 0))
                    # v1.223：用界面记录的“用户是否改过总章数”判断是否为显式输入，
                    # 不再用“值是不是 30”猜测默认值。
                    _panel_explicit = (_panel_total
                                       if (total_chapters_touched and _panel_total > 0) else 0)
                    _chap_constraint = idea
                    if _panel_explicit > 0:
                        _chap_constraint += ("\n【面板设定的全书总章数：本书共 %d 章，"
                                             "必须严格按这个数字判断，不得忽略】" % _panel_explicit)
                    ai_total = main_ai.plan_chapters(
                        idea, story=story, world=world, rules=rules,
                        author_constraint=_chap_constraint,
                        default=(_panel_explicit or 30))
                    total_ch = (max(1, int(_panel_explicit)) if _panel_explicit > 0
                                else max(1, int(ai_total)))
                    chapters = total_ch
                    sink("info", "AI 自动判断：本书全书约 %d 章，本次连写直接写到该数。"
                         % total_ch)
                else:
                    total_ch = max(0, int(total_chapters or 0))

                # 3) 创建项目并填入设定，切为当前项目（停止后也能在书架看到）
                project = storage.create_project(title)
                store = storage.ProjectStore(project.dir_name)
                project.story_idea = idea
                project.story_brief = story
                project.story_world = world
                project.story_rules = rules
                # v1.00 一键成书套用面板全部 AI 设置（主AI每章注入，控制生成质量）
                # v1.221：只写已在立项前校验过的拆书风格，避免写入不存在的风格名
                if sn:
                    project.story_style_note = sn
                    sink("info", "已套用文风参考·风格要点（%d 字）。" % len(sn))
                if bs:
                    project.story_break_style = bs
                    sink("info", "已套用拆书设计风格：%s（主AI每章学习其剧情设计技法）。" % bs)
                if (style_ref or "").strip():
                    project.story_style_ref = style_ref.strip()
                    sink("info", "已套用参考文风样本（%d 字）。" % len(style_ref.strip()))
                if (main_prompt or "").strip():
                    project.story_main_prompt = main_prompt.strip()
                    sink("info", "已套用主AI全局提示词（%d 字）。" % len(main_prompt.strip()))
                if (writer_prompt or "").strip():
                    project.story_writer_prompt = writer_prompt.strip()
                    sink("info", "已套用正文AI角色提示词（%d 字）。" % len(writer_prompt.strip()))
                # v1.21 本项目主AI可用情景卡库：面板从**总库**勾选的卡名 → 复制总库卡内容
                # 进新项目 project.scene_cards（source="user"；与总库独立，主AI每章按正文
                # 类型从这里选卡，缺匹配类型时自做一张只进本库）
                sc_names = [str(x).strip() for x in (scene_cards_active or [])
                            if str(x).strip()]
                if sc_names:
                    try:
                        import config as _cfg121
                        _by_name121 = {str(c.get("name") or "").strip(): c
                                       for c in (_cfg121.load_config()
                                                 .get("writer_scene_cards") or [])
                                       if isinstance(c, dict)
                                       and str(c.get("name") or "").strip()
                                       and str(c.get("content") or "").strip()}
                        project.scene_cards = [{"name": nm,
                                                "content": str(_by_name121[nm]
                                                               .get("content") or ""),
                                                "source": "user",
                                                # v1.29 补分类：一键成书立项从总库复制卡时
                                                # 保留 category，项目库不再全部变成未分类
                                                "category": str(_by_name121[nm]
                                                                .get("category") or "")}
                                               for nm in sc_names if nm in _by_name121]
                    except Exception:
                        project.scene_cards = []
                    if project.scene_cards:
                        sink("info", "已把 %d 张总库情景卡带入新项目（主AI每章按正文类型从中选卡，"
                             "缺匹配类型时自做一张只进本库）。" % len(project.scene_cards))
                # v1.80 修复：AI 自动判断出的章数要原样写进「全书计划」——此前这里无条件用
                # 面板手填值重新覆盖 total_ch，导致 AI 判断等于没生效（项目页/进度看到的
                # 还是手动填的数）
                if total_ch <= 0:
                    total_ch = max(0, int(total_chapters or 0))
                if total_ch > 0:
                    # 全书计划总章节：写入卷目标（主AI按此规划与判断完本）
                    project.volume_target = total_ch
                    project.state["volume_plan"] = {
                        "target_chapters": total_ch,
                        "description": "一键成书设定的全书总章节计划",
                    }
                store.save_project(project)
                APP["project_dir"] = project.dir_name
                from gui_app import bus
                bus.projectChanged.emit()

                # v1.15 立项完成即通知 UI：项目已建+三栏已写入，不等第一章写完就能看到
                self.project_ready.emit(project.dir_name, title)
                sink("info", "项目已创建：《%s》（书架里现在就能看到它）%s"
                     % (title, "；全书计划 %d 章" % total_ch if total_ch > 0 else ""))

                # v1.221：立项后生成一次「全书执行蓝图」，把三栏设定变成可长期对照的阶段骨架
                _bp_total = max(0, int(total_ch or chapters or total_chapters or 0))
                try:
                    _bp = main_ai.plan_book_blueprint(project, total_chapters=_bp_total)
                except _llm.StopRequested:
                    raise
                except Exception as e:
                    sink("warn", "全书执行蓝图生成失败（%s），将继续使用现有三栏设定。" % e)
                    _bp = ""
                if _bp:
                    project.story_blueprint = _bp
                    store.save_project(project)
                    sink("info", "已生成全书执行蓝图（%d 字）：分卷/阶段、人物弧线、事件因果、"
                                 "伏笔埋收与详略取舍已写入项目。" % len(_bp))
                else:
                    sink("warn", "全书执行蓝图未生成，后续将主要依靠故事设定推进。")

                # 4) 自动生成核心角色 + 连写 N 章；引擎日志接回本 worker，建卡失败/重试可见
                eng = engine_mod.NovelEngine(storage.ProjectStore(project.dir_name), sink)

                def stop_check():
                    return self._stop.is_set()

                # v1.221：核心角色生成失败不再静默继续——重试一次，仍失败或角色池为空则停止
                _world_ok = False
                for _attempt in (1, 2):
                    try:
                        eng.ensure_world(project)
                        _world_ok = True
                        break
                    except _llm.StopRequested:
                        raise
                    except Exception as e:
                        if _attempt == 1:
                            sink("warn", "自动生成核心角色失败（%s），正在重试一次…" % e)
                        else:
                            sink("error", "自动生成核心角色失败（%s），已停止一键成书；"
                                          "项目已保留，可在角色页手动重试生成核心角色。" % e)
                            self.done.emit({
                                "ok": False, "dir": project.dir_name, "title": title,
                                "chapters": 0,
                                "error": "核心角色生成失败：%s。项目已创建，修复 API 后可重试；"
                                         "未开始正文写作。" % e})
                            return
                if _world_ok:
                    try:
                        _chars = store.list_characters() or []
                    except Exception:
                        _chars = []
                    if not _chars:
                        sink("error", "核心角色池为空，未开始正文写作（避免写出没有人物支撑的章节）。")
                        self.done.emit({
                            "ok": False, "dir": project.dir_name, "title": title,
                            "chapters": 0,
                            "error": "核心角色池为空，已停止一键成书。项目已创建，"
                                     "请在角色页生成核心角色后再点「继续写」。"})
                        return

            # 连写循环（继续模式从断点绝对章号续写；新建模式从第 1 章写起）
            target_ch = max(1, int(chapters))
            if project_dir and target_ch <= done_init:
                sink("info", "《%s》已写到第 %d 章，没有需要继续写的章节。"
                     % (title, done_init))
                self.done.emit({
                    "ok": True,
                    "msg": "《%s》已写到第 %d 章，无需继续。" % (title, done_init),
                    "dir": project_dir, "title": title, "chapters": done_init})
                return
            last = done_init
            for ch_no in range(done_init + 1, target_ch + 1):
                if self._stop.is_set():
                    sink("info", "已收到停止指令，暂停自动生成（已写 %d 章，项目已建好可在书架继续）。"
                         % last)
                    break
                self.log.emit("info", "═══ 全自动连写 第 %d/%d 章 ═══" % (ch_no, target_ch))
                try:
                    ch = eng.generate_draft(project, beats_confirm=None)
                    if ch is None:
                        sink("warn", "第 %d 章未生成有效草稿（可能已完本或生成失败），"
                                     "自动连写停止，不计入已完成章数。" % ch_no)
                        break
                    if ch is not None:
                        _rv = (getattr(ch, "reasoning", None) or {}).get("review") or {}
                        if not isinstance(_rv, dict):
                            _rv = {}
                        _must = [x for x in _as_text_list_safe(_rv.get("must_fix"))
                                 if x not in ("无", "无。", "none", "None")]
                        _approved = str(_rv.get("approved")).strip().lower() == "true"
                        import config as _cfgmod
                        _auto_review_on = bool(_cfgmod.load_config().get("auto_rewrite", True))
                        if _auto_review_on and (not _rv or _must):
                            sink("error", "第 %d 章%s，已保留为草稿、不归档，自动连写停止。"
                                 % (ch_no, "审查指出必须修改的人物/剧情硬伤" if _rv
                                    else "审查未返回有效结果"))
                            break
                        if _auto_review_on and not _approved:
                            sink("warn", "第 %d 章审查未通过但无必须修改的人物/剧情硬伤，"
                                         "按可带着继续的普通问题处理，继续写入。" % ch_no)
                        eng.finalize_chapter(project, ch)
                except _llm.StopRequested:
                    sink("info", "已停止：立即中断当前章节写作（已写 %d 章，项目已建好可在书架继续）。"
                         % last)
                    break
                except _llm.LLMError as e:
                    sink("warn", "第 %d 章失败：%s（已写 %d 章，可点「继续写」往前推进）。"
                         % (ch_no, e, last))
                    break
                except Exception as e:
                    sink("error", "第 %d 章异常：%s" % (ch_no, e))
                    break
                self.progress.emit(ch_no, target_ch)
                last = ch_no
            done = last
            sink("info", "一键成书结束：共完成 %d 章。可在书架找到《%s》继续编辑/生成。"
                 % (done, title))
            self.done.emit({
                "ok": True,
                "msg": "已创建《%s》并完成 %d 章；停止后项目保留在书架，可随时继续。"
                       % (title, done),
                "dir": project.dir_name, "title": title, "chapters": done,
            })
        except Exception as e:
            import traceback
            traceback.print_exc()
            self.done.emit({"ok": False, "error": "一键成书失败：%s" % e})
        finally:
            _llm.set_abort(None)
            set_running(False)


class _BookDraftDialog(QDialog):
    """v1.181 一键成书·立项草案人工审核窗：可改书名/三栏设定后通过，或填意见打回重写。"""

    def __init__(self, draft, parent=None):
        super().__init__(parent)
        self._action = "cancel"
        self._saved = None
        self._selection = None
        self._idea = str((draft or {}).get("idea") or "")
        self._main_prompt = str((draft or {}).get("main_prompt") or "")
        self._rewriting = False
        self._selection_worker = None
        self._field_worker = None
        self._field_fields = []
        self._field_original = {}
        self._field_current = ""
        self._field_text = ""
        self.setWindowTitle("AI 立项草案 · 人工审核")
        self.resize(900, 780)
        lay = QVBoxLayout(self)
        tip = QLabel(
            "<b>AI 已完成书名和故事设定草案。</b>请审核；上面的内容可直接修改，"
            "改完点「保存修改」确认，再点「通过并继续」时以你保存的内容为准。<br>"
            "不满意就在下面填写改进要求、勾选要改的栏目，点「不通过」让 AI 只重写勾选部分；"
            "也可以在剧情/世界观/规则里选中一段，填写要求后点「只重写选中内容」，"
            "只替换选中的文字，其余原样保留。<br>通过后才会创建项目、生成角色和正文。")
        tip.setWordWrap(True)
        lay.addWidget(tip)

        trow = QHBoxLayout()
        trow.addWidget(QLabel("书名"))
        self.title_edit = QLineEdit(str((draft or {}).get("title") or ""))
        trow.addWidget(self.title_edit, 1)
        lay.addLayout(trow)

        self.tabs = QTabWidget()
        self.story_edit = QPlainTextEdit()
        self.story_edit.setPlainText(str((draft or {}).get("story") or ""))
        self.world_edit = QPlainTextEdit()
        self.world_edit.setPlainText(str((draft or {}).get("world") or ""))
        self.rules_edit = QPlainTextEdit()
        self.rules_edit.setPlainText(str((draft or {}).get("rules") or ""))
        for w, label in ((self.story_edit, "剧情发展"),
                         (self.world_edit, "世界观"),
                         (self.rules_edit, "特殊规则")):
            w.setMinimumHeight(300)
            self.tabs.addTab(w, label)
        lay.addWidget(self.tabs, 1)

        lay.addWidget(QLabel("审核不通过时的改进要求（通过时可不填）"))
        self.feedback_edit = QPlainTextEdit()
        self.feedback_edit.setPlaceholderText(
            "例：书名太直白，换成更有悬念的；剧情主线不要重生复仇，改成查案；"
            "世界观力量体系太复杂，压缩成单一的“借命刀”体系；规则里不要出现系统面板…")
        self.feedback_edit.setMaximumHeight(95)
        lay.addWidget(self.feedback_edit)

        lay.addWidget(QLabel("不通过时让 AI 修改的范围（只勾选想改的；未勾选沿用你当前内容）"))
        self.title_chk = QCheckBox("书名")
        self.story_chk = QCheckBox("剧情发展")
        self.world_chk = QCheckBox("世界观")
        self.rules_chk = QCheckBox("特殊规则")
        for c in (self.title_chk, self.story_chk, self.world_chk, self.rules_chk):
            c.setChecked(True)
        trow2 = QHBoxLayout()
        for c in (self.title_chk, self.story_chk, self.world_chk, self.rules_chk):
            trow2.addWidget(c)
        trow2.addStretch(1)
        lay.addLayout(trow2)
        self.save_status = QLabel("尚未保存修改。修改后请点「保存修改」确认。")
        self.save_status.setStyleSheet(T("color:#8a93a3;font-size:12px;"))
        lay.addWidget(self.save_status)

        brow = QHBoxLayout()
        brow.addStretch(1)
        self._btn_cancel = QPushButton("取消本次")
        self._btn_cancel.clicked.connect(self._cancel)
        brow.addWidget(self._btn_cancel)
        self._btn_save = QPushButton("💾 保存修改")
        self._btn_save.clicked.connect(self._save_clicked)
        brow.addWidget(self._btn_save)
        self._btn_rewrite_sel = QPushButton("✎ 只重写选中内容")
        self._btn_rewrite_sel.setToolTip("在书名/剧情/世界观/规则中选中一段文字，填写改进要求后点这里；只替换选中的片段，其余原文保持可见。")
        self._btn_rewrite_sel.clicked.connect(self._rewrite_selection)
        brow.addWidget(self._btn_rewrite_sel)
        self._btn_reject = QPushButton("↻ 不通过，按意见重写")
        self._btn_reject.setObjectName("danger")
        self._btn_reject.clicked.connect(self._reject)
        brow.addWidget(self._btn_reject)
        self._btn_approve = QPushButton("✓ 通过并继续")
        self._btn_approve.setObjectName("primary")
        self._btn_approve.clicked.connect(self._approve)
        brow.addWidget(self._btn_approve)
        self._btns = [self._btn_cancel, self._btn_save, self._btn_rewrite_sel,
                      self._btn_reject, self._btn_approve]
        lay.addLayout(brow)
        for w in (self.title_edit, self.story_edit, self.world_edit, self.rules_edit):
            if hasattr(w, "textChanged"):
                w.textChanged.connect(self._mark_dirty)
        for field, w in (("title", self.title_edit), ("story", self.story_edit),
                         ("world", self.world_edit), ("rules", self.rules_edit)):
            if hasattr(w, "selectionChanged"):
                w.selectionChanged.connect(lambda *a, _f=field: self._remember_selection(_f))

    def _mark_dirty(self, *_a):
        self._selection = None
        self.save_status.setText("有未保存修改；请点「保存修改」确认（不保存直接通过也会采用当前编辑内容）。")

    def _remember_selection(self, field):
        w = {"title": self.title_edit, "story": self.story_edit,
             "world": self.world_edit, "rules": self.rules_edit}.get(field)
        if w is None:
            return
        if field == "title":
            sel = w.selectedText()
            if not sel.strip():
                return
            start = w.selectionStart()
            self._selection = {"field": field, "text": sel,
                               "start": int(start), "end": int(start + len(sel))}
            return
        cur = w.textCursor()
        sel = cur.selectedText().replace("\u2029", "\n")
        if not sel.strip():
            return
        self._selection = {"field": field, "text": sel,
                           "start": int(cur.selectionStart()),
                           "end": int(cur.selectionEnd())}

    def _field_widget(self, field):
        return {"title": self.title_edit, "story": self.story_edit,
                "world": self.world_edit, "rules": self.rules_edit}.get(field)

    def _set_buttons_enabled(self, enabled):
        for b in getattr(self, "_btns", []):
            b.setEnabled(enabled)

    def _apply_inline_preview(self, field, full, start, end, replacement):
        """在审核窗里原地显示：未选中部分灰掉，选中替换区亮色。"""
        w = self._field_widget(field)
        if w is None:
            return
        new_full = full[:start] + replacement + full[end:]
        w.blockSignals(True)
        if field == "title":
            w.setText(new_full)
            w.setStyleSheet("QLineEdit{color:#737b88;}")
            if replacement:
                w.setSelection(start, len(replacement))
        else:
            w.setPlainText(new_full)
            w.setStyleSheet("QPlainTextEdit{color:#737b88;}")
            sels = []
            fmt_all = QTextCharFormat()
            fmt_all.setForeground(QColor("#737b88"))
            s1 = QTextEdit.ExtraSelection()
            s1.format = fmt_all
            c1 = QTextCursor(w.document())
            c1.setPosition(0)
            c1.setPosition(max(0, len(new_full)), QTextCursor.KeepAnchor)
            s1.cursor = c1
            sels.append(s1)
            if replacement:
                fmt_sel = QTextCharFormat()
                fmt_sel.setForeground(QColor("#f3f6fa"))
                fmt_sel.setBackground(QColor("#2d4d70"))
                s2 = QTextEdit.ExtraSelection()
                s2.format = fmt_sel
                c2 = QTextCursor(w.document())
                c2.setPosition(start)
                c2.setPosition(start + len(replacement), QTextCursor.KeepAnchor)
                s2.cursor = c2
                sels.append(s2)
                w.setTextCursor(c2)
            w.setExtraSelections(sels)
        w.blockSignals(False)

    def _restore_editor_edit_mode(self, field, full, start, end, selected_text):
        w = self._field_widget(field)
        if w is None:
            return
        w.blockSignals(True)
        if field == "title":
            w.setText(full)
            w.setStyleSheet("")
        else:
            w.setPlainText(full)
            w.setStyleSheet("")
            w.setExtraSelections([])
        w.setReadOnly(False)
        w.blockSignals(False)
        if selected_text:
            if field == "title":
                w.setSelection(start, len(selected_text))
            else:
                cur = QTextCursor(w.document())
                cur.setPosition(start)
                cur.setPosition(start + len(selected_text), QTextCursor.KeepAnchor)
                w.setTextCursor(cur)
            self._selection = {"field": field, "text": selected_text,
                               "start": int(start), "end": int(start + len(selected_text))}

    def _rewrite_selection(self):
        sel = getattr(self, "_selection", None) or {}
        field = str(sel.get("field") or "")
        sel_text = str(sel.get("text") or "")
        feedback = self.feedback_edit.toPlainText().strip()
        if not sel_text.strip():
            QMessageBox.warning(self, "没有选中文字",
                                "请先在书名/剧情/世界观/规则里选中一段要改写的文字。")
            return
        if not feedback:
            QMessageBox.warning(self, "缺少修改要求",
                                "请在下面填写对这段选中文字的具体修改要求。")
            return
        data = self._capture()
        full = str(data.get(field) or "")
        try:
            start = int(sel.get("start"))
            end = int(sel.get("end"))
        except (TypeError, ValueError):
            start = end = -1
        if start < 0 or end > len(full) or full[start:end] != sel_text:
            start = full.find(sel_text)
            if start < 0:
                QMessageBox.warning(self, "选区已失效", "找不到刚才选中的原文，请重新选择后再试。")
                return
            end = start + len(sel_text)
        label = {"title": "书名", "story": "剧情发展",
                 "world": "世界观", "rules": "特殊规则"}.get(field, field)
        context = ("【书名】%s\n【剧情】%s\n【世界观】%s\n【规则】%s"
                   % (data["title"], data["story"], data["world"], data["rules"]))
        self._rewriting = True
        self._selection_field = field
        self._selection_full = full
        self._selection_start = start
        self._selection_end = end
        self._selection_original = sel_text
        self._selection_replacement = ""
        self._selection_text = sel_text
        self._saved = None
        self._set_buttons_enabled(False)
        w = self._field_widget(field)
        if w is not None:
            w.setReadOnly(True)
        self._apply_inline_preview(field, full, start, end, "")
        self.save_status.setText(
            "⏳ 正在流式重写选中的%s片段；未选中内容已锁定为灰色，其余内容保持显示…" % label)
        worker = _SelectionRewriteWorker(
            label, full, sel_text, feedback, context=context,
            main_prompt=self._main_prompt, parent=self)
        worker.chunk.connect(self._on_selection_chunk)
        worker.ok.connect(self._on_selection_ok)
        worker.failed.connect(self._on_selection_failed)
        worker.finished.connect(worker.deleteLater)
        self._selection_worker = worker
        worker.start()

    def _on_selection_chunk(self, piece):
        if not self._rewriting:
            return
        self._selection_replacement += str(piece or "")
        self._apply_inline_preview(
            self._selection_field, self._selection_full,
            self._selection_start, self._selection_end,
            self._selection_replacement)

    def _on_selection_ok(self, replacement):
        if not self._rewriting:
            return
        self._rewriting = False
        self._selection_worker = None
        repl = str(replacement or "")
        self._apply_inline_preview(
            self._selection_field, self._selection_full,
            self._selection_start, self._selection_end, repl)
        # 完成后恢复可编辑，并把新片段作为当前选区保留
        new_full = (self._selection_full[:self._selection_start] + repl
                    + self._selection_full[self._selection_end:])
        self._restore_editor_edit_mode(
            self._selection_field, new_full, self._selection_start,
            self._selection_start + len(repl), repl)
        self._selection = {"field": self._selection_field, "text": repl,
                           "start": self._selection_start,
                           "end": self._selection_start + len(repl)}
        self._saved = None
        self._set_buttons_enabled(True)
        self.save_status.setText(
            "✅ 选中片段已改写并替换（%d 字 → %d 字）；其余内容未动，可继续编辑/通过。"
            % (len(self._selection_original), len(repl)))

    def _on_selection_failed(self, error):
        if not self._rewriting:
            return
        self._rewriting = False
        self._selection_worker = None
        self._restore_editor_edit_mode(
            self._selection_field, self._selection_full,
            self._selection_start, self._selection_end, self._selection_original)
        self._set_buttons_enabled(True)
        self.save_status.setText("❌ 选中片段改写失败，已还原原文：%s" % str(error)[:160])

    def closeEvent(self, event):
        if self._rewriting:
            event.ignore()
            return
        super().closeEvent(event)

    def reject(self):
        if self._rewriting:
            return
        super().reject()

    def _capture(self):
        return {
            "title": self.title_edit.text().strip(),
            "story": self.story_edit.toPlainText().strip(),
            "world": self.world_edit.toPlainText().strip(),
            "rules": self.rules_edit.toPlainText().strip(),
        }

    def _save(self):
        data = self._capture()
        if not data["title"]:
            QMessageBox.warning(self, "书名不能为空", "请先填写书名，或点「不通过」让 AI 重起书名。")
            return False
        self._saved = data
        self.save_status.setText("✅ 修改已保存；点「通过并继续」时以这些内容为准。")
        return True

    def _save_clicked(self):
        self._save()

    def _selected_targets(self):
        out = []
        if self.title_chk.isChecked():
            out.append("title")
        if self.story_chk.isChecked():
            out.append("story")
        if self.world_chk.isChecked():
            out.append("world")
        if self.rules_chk.isChecked():
            out.append("rules")
        return out

    def _approve(self):
        if not self._save():
            return
        self._action = "approve"
        self.accept()

    def _reject(self):
        feedback = self.feedback_edit.toPlainText().strip()
        if not feedback:
            QMessageBox.warning(self, "缺少改进要求",
                                "请先在下面填写改进要求，AI 才知道下一版往哪个方向改。")
            return
        targets = self._selected_targets()
        if not targets:
            QMessageBox.warning(self, "没有选择修改范围",
                                "请至少勾选一个要 AI 修改的栏目。")
            return
        self._start_field_rewrite(targets, feedback)

    def _set_field_rewrite_visual(self, active=None):
        targets = set(self._field_fields)
        for field, w in (("title", self.title_edit), ("story", self.story_edit),
                         ("world", self.world_edit), ("rules", self.rules_edit)):
            if not self._rewriting:
                w.blockSignals(True)
                w.setStyleSheet("")
                w.setReadOnly(False)
                w.blockSignals(False)
                continue
            w.blockSignals(True)
            w.setReadOnly(True)
            if field == active:
                w.setStyleSheet("color:#f3f6fa;background:#1f2f42;")
            elif field in targets:
                w.setStyleSheet("color:#8a93a3;background:#171a1f;")
            else:
                w.setStyleSheet("color:#737b88;background:#171a1f;")
            w.blockSignals(False)

    def _start_field_rewrite(self, targets, feedback):
        data = self._capture()
        self._saved = data
        self._rewriting = True
        self._field_fields = list(targets)
        self._field_original = dict(data)
        self._field_current = ""
        self._field_text = ""
        self._selection = None
        self._set_buttons_enabled(False)
        self._set_field_rewrite_visual()
        self.save_status.setText("⏳ 正在流式重写勾选栏目；未勾选栏目保持灰色锁定…")
        worker = _FieldRewriteWorker(targets, data, feedback,
                                     main_prompt=self._main_prompt, parent=self)
        worker.field_start.connect(self._on_field_start)
        worker.chunk.connect(self._on_field_chunk)
        worker.field_done.connect(self._on_field_done)
        worker.all_done.connect(self._on_fields_done)
        worker.failed.connect(self._on_field_failed)
        worker.finished.connect(worker.deleteLater)
        self._field_worker = worker
        worker.start()

    def _on_field_start(self, field):
        if not self._rewriting:
            return
        self._field_current = field
        self._field_text = ""
        w = self._field_widget(field)
        if w is not None:
            w.blockSignals(True)
            if field == "title":
                w.setText("")
            else:
                w.setPlainText("")
                w.setExtraSelections([])
            w.blockSignals(False)
        self._set_field_rewrite_visual(field)
        label = {"title": "书名", "story": "剧情发展",
                 "world": "世界观", "rules": "特殊规则"}.get(field, field)
        self.save_status.setText("⏳ 正在流式重写「%s」；其他栏目已锁定为灰色…" % label)

    def _on_field_chunk(self, field, piece):
        if not self._rewriting or field != self._field_current:
            return
        self._field_text += str(piece or "")
        w = self._field_widget(field)
        if w is None:
            return
        w.blockSignals(True)
        if field == "title":
            w.setText(self._field_text)
        else:
            w.setPlainText(self._field_text)
            sb = w.verticalScrollBar()
            sb.setValue(sb.maximum())
        w.blockSignals(False)

    def _on_field_done(self, field, text):
        if not self._rewriting:
            return
        w = self._field_widget(field)
        if w is not None:
            w.blockSignals(True)
            if field == "title":
                w.setText(str(text or ""))
            else:
                w.setPlainText(str(text or ""))
            w.blockSignals(False)
        self._field_current = ""
        self._field_text = ""

    def _on_fields_done(self):
        if not self._rewriting:
            return
        self._rewriting = False
        self._field_worker = None
        self._set_field_rewrite_visual()
        self._saved = None
        self._selection = None
        self._field_fields = []
        self._set_buttons_enabled(True)
        self.save_status.setText("✅ 已按意见流式重写勾选栏目；未勾选栏目未动，可继续编辑/通过/再改。")

    def _on_field_failed(self, field, error):
        if not self._rewriting:
            return
        self._rewriting = False
        self._field_worker = None
        # 还原出错栏目；之前已完成的栏目保留
        w = self._field_widget(field)
        if w is not None:
            old = str(self._field_original.get(field, ""))
            w.blockSignals(True)
            if field == "title":
                w.setText(old)
            else:
                w.setPlainText(old)
                w.setExtraSelections([])
            w.blockSignals(False)
        self._set_field_rewrite_visual()
        self._saved = None
        self._field_fields = []
        self._set_buttons_enabled(True)
        label = {"title": "书名", "story": "剧情发展",
                 "world": "世界观", "rules": "特殊规则"}.get(field, field)
        self.save_status.setText("❌ 「%s」重写失败，已还原该栏：%s" % (label, str(error)[:160]))

    def _cancel(self):
        self._action = "cancel"
        self.reject()

    def result_payload(self):
        data = self._saved or self._capture()
        return {
            "action": self._action,
            "title": data["title"],
            "story": data["story"],
            "world": data["world"],
            "rules": data["rules"],
            "feedback": self.feedback_edit.toPlainText().strip(),
            "targets": self._selected_targets(),
            "selection": getattr(self, "_selection", None),
        }


class _BookStreamDialog(QDialog):
    """v1.204 重写立项时的流式预览窗（只读，随模型输出实时追加）。"""

    def __init__(self, stage="AI 正在重写立项草案…", parent=None):
        super().__init__(parent)
        self.setWindowTitle("AI 重写立项草案 · 流式预览")
        self.resize(900, 720)
        lay = QVBoxLayout(self)
        self.info = QLabel(stage)
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        self.text = QPlainTextEdit()
        self.text.setReadOnly(True)
        self.text.setMinimumHeight(520)
        lay.addWidget(self.text, 1)
        tip = QLabel("模型正在流式输出；完成后会自动打开审核窗，可继续修改/勾选局部重写范围。")
        tip.setStyleSheet(T("color:#8a93a3;font-size:12px;"))
        lay.addWidget(tip)

    def set_stage(self, text):
        self.info.setText(str(text or ""))

    def append_text(self, chunk):
        if not chunk:
            return
        self.text.insertPlainText(str(chunk))
        sb = self.text.verticalScrollBar()
        sb.setValue(sb.maximum())


class BookPanel(QWidget):
    """一键成书面板（v0.53 独立 UI）：描述 + 总章节数 + 本次生成到多少章 → 自动立项连写；可停止。

    既可作为项目页的独立 tab 页嵌入（与「新建项目」平级），也可包进对话框窗口使用。
    """

    def __init__(self, parent=None, show_title=True):
        super().__init__(parent)
        self._worker = None
        # v1.00 内容较高（AI 设置区多行）→ 内部包滚动容器，防小窗口/200% 缩放下压扁
        self._body = QWidget()
        lay = QVBoxLayout(self._body)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        if show_title:
            tip = QLabel("<h3 style='margin:0;'>✨ 一键成书（AI 自动立项 + 人工审核 + 全自动连写）</h3>"
                         "描述你想要什么样的小说，AI 自动完成：起书名 → 起草剧情/世界观/特殊规则"
                         " → <b>可选人工审核（勾选后才暂停；可改、可打回重写）</b> → 创建项目（书架立即可见）"
                         "→ 生成核心角色 → 全自动连写。\n"
                         "可随时点「停止」立即中断（不等本章写完）；已完成的章节保留在书架，"
                         "之后随时继续写/改设定/重写章节。")
        else:
            tip = QLabel("描述你想要什么样的小说，AI 自动完成：起书名 → 起草剧情/世界观/特殊规则"
                         " → <b>可选人工审核（勾选后才暂停；可改、可打回重写）</b> → 创建项目（书架立即可见）"
                         "→ 生成核心角色 → 全自动连写。\n"
                         "可随时点「停止」立即中断（不等本章写完）；已完成的章节保留在书架，"
                         "之后随时继续写/改设定/重写章节。")
        tip.setWordWrap(True)
        tip.setStyleSheet(T("color:#8a93a3;font-size:12px;"))
        lay.addWidget(tip)

        lay.addWidget(QLabel("基本提示词 / 小说想法（想写什么、什么题材、主角/基调/看点等）"))
        self.idea_edit = QPlainTextEdit()
        self.idea_edit.setPlaceholderText(
            "例：一个现代都市白领意外穿越到修仙废土，觉醒「捡垃圾」金手指——捡到的废铜烂铁都能变成神器碎片，"
            "从被人嘲笑的废柴一路逆袭，还要养一只话痨流浪狗…\n"
            "基调轻松诙谐带点热血，短章快节奏。")
        self.idea_edit.setMaximumHeight(120)
        lay.addWidget(self.idea_edit)

        # v1.13 书名/项目名可手动指定（留空则由 AI 按想法起名——立项时优先用这里的书名）
        brow = QHBoxLayout()
        brow.addWidget(QLabel("📖 书名 / 项目名（可选）"))
        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("留空则 AI 按你的想法自动起名")
        brow.addWidget(self.title_edit, 1)
        lay.addLayout(brow)

        # v1.182 可选：默认关闭=保持原全自动；勾选后立项草案暂停，人工审核通过才建项目
        self.review_chk = QCheckBox("立项后人工审核（可选：勾选后暂停，可改书名/三栏或打回重写）")
        self.review_chk.setChecked(False)
        self.review_chk.setToolTip("不勾选：AI 立项后直接建项目、生成角色、连写（原全自动流程）。\n"
                                   "勾选：AI 起草书名/剧情/世界观/规则后暂停，你可以直接改，"
                                   "或填写改进要求让 AI 重写；通过后才继续。")
        lay.addWidget(self.review_chk)

        # 两个目标分列：全书总章节（写入项目计划） + 本次一键生成到多少章（本次连写）
        trow = QHBoxLayout()
        trow.addWidget(QLabel("小说总章节数（全书计划）"))
        self.total_spin = QSpinBox()
        self.total_spin.setRange(1, 3000)
        self.total_spin.setValue(30)
        self._total_touched = False
        self.total_spin.valueChanged.connect(self._mark_total_touched)
        self.total_spin.setToolTip("这本小说全书计划写多少章——会写入项目「当前卷目标」，"
                                   "主AI按此规划剧情节奏与完本判断；之后可以随时改")
        trow.addWidget(self.total_spin)
        trow.addSpacing(24)
        # v1.73「AI 自动判断章节数」：勾选后由 AI 按想法+设定判断全书总章数，
        # 本次连写也直接写到判断出的章数（可随时停止，项目保留）
        self.auto_chk = QCheckBox("AI 自动判断章节数")
        self.auto_chk.setToolTip("不手填章节数：立项时 AI 根据你的想法和故事设定自动判断这本书"
                                 "全书写多少章，本次连写也直接写到判断出的章数。\n"
                                 "（若 AI 判断失败则回退上面填写的总章节数）")
        self.auto_chk.toggled.connect(self._auto_toggled)
        trow.addWidget(self.auto_chk)
        trow.addSpacing(24)
        trow.addWidget(QLabel("本次一键生成到"))
        self.ch_spin = QSpinBox()
        self.ch_spin.setRange(1, 9999)
        self.ch_spin.setValue(5)
        self.ch_spin.setToolTip("这次让 AI 连写到多少章（可直接填本书的总章节数一次生成完；"
                                "约 2000~4000 字/章，全自动可随时停止、停止后项目保留可继续；"
                                "勾选「AI 自动判断章节数」后此值由 AI 决定）")
        trow.addWidget(self.ch_spin)
        trow.addWidget(QLabel("章"))
        trow.addStretch(1)
        lay.addLayout(trow)
        lay.addWidget(QLabel("提示：本次生成章数可以小于总章节数——先让 AI 写开头几章，"
                             "看完风格满意后，回到「项目」页或生成页继续写后面的章节。"),
                      alignment=Qt.AlignmentFlag.AlignLeft)

        # v1.00 AI 设置区（完整覆盖项目级 AI 设置，控制一键成书生成质量）：
        # 文风参考（风格要点，可写「你是一个……」规则类要求）/ 参考文风样本 /
        # 主AI全局提示词 / 正文AI角色提示词 / 拆书设计风格。
        # 新建一键成书时全部自动写入新项目；已生成几章后改这里 → 点「应用」→ 从下一章
        # 生效，**不用删掉已生成的章节**。
        lay.addWidget(QLabel("✏️ 文风参考 · 风格要点（可选）：正文AI按此写作；支持规则类要求，"
                             "如「你是一个擅长宏大战争场面的网文作家，写作时……」"))
        self.style_note_edit = QPlainTextEdit()
        self.style_note_edit.setPlaceholderText(
            "例：你是一个擅长冷峻白描的网文作家——短句切割节奏、重感官氛围、对话简洁克制；"
            "动作场景用快节奏短句；少用成语与空泛抒情…")
        self.style_note_edit.setMaximumHeight(76)
        lay.addWidget(self.style_note_edit)

        lay.addWidget(QLabel("📄 参考文风样本（可选）：一段具体小说文本作为文风标杆，"
                             "写作时模仿其语感句式，不抄内容"))
        self.style_ref_edit = QPlainTextEdit()
        self.style_ref_edit.setPlaceholderText(
            "可贴多段不同情景的笔调样本（打斗/文斗/日常/情绪酝酿等各一小段，总长不限），"
            "AI 写作时按章节所处情景取对应笔调模仿语感/句式/节奏/描写手法…")
        self.style_ref_edit.setMaximumHeight(200)
        lay.addWidget(self.style_ref_edit)

        lay.addWidget(QLabel("🎯 主AI全局提示词（可选）：对主AI的总要求，"
                             "影响决断/校验/写后校对等全流程（如：主线要快节奏不拖沓、"
                             "杜绝降智、伏笔要按时回收…）"))
        self.main_prompt_edit = QPlainTextEdit()
        self.main_prompt_edit.setPlaceholderText(
            "例：剧情推进要快，每 3 章必须有一次实质进展；主角不能降智；伏笔不许忘…")
        self.main_prompt_edit.setMaximumHeight(76)
        lay.addWidget(self.main_prompt_edit)

        lay.addWidget(QLabel("🖋 正文AI角色提示词（可选）：对正文AI的额外指示，"
                             "只影响正文写作（如：多用动作推进、对话短而有力…）"))
        self.writer_prompt_edit = QPlainTextEdit()
        self.writer_prompt_edit.setPlaceholderText(
            "例：对话不超过三行；场景切换用空行；每章至少一处留白钩子…")
        self.writer_prompt_edit.setMaximumHeight(76)
        lay.addWidget(self.writer_prompt_edit)

        srow = QHBoxLayout()
        srow.addWidget(QLabel("📚 拆书设计风格（可选）"))
        self.break_combo = QComboBox()
        self.break_combo.setToolTip("从拆书风格库选一部已拆书的设计风格——主AI每章会学习其"
                                    "剧情推动/伏笔设计技法（只学技法不抄情节）；需先在「拆书工坊」"
                                    "保存风格，这里会自动列出")
        srow.addWidget(self.break_combo, 1)
        self.apply_style_btn = QPushButton("✓ 应用以上设置到当前项目")
        self.apply_style_btn.setObjectName("accent")
        self.apply_style_btn.setToolTip("把上面的文风/参考样本/主AI与正文AI提示词/拆书风格写入"
                                        "当前项目——后续章节立即生效，不用删掉已生成的章节")
        self.apply_style_btn.clicked.connect(self._apply_style_to_project)
        srow.addWidget(self.apply_style_btn)
        lay.addLayout(srow)
        self._refresh_breaks()

        # v1.129 情景写作提示词 UI 已删除（用户实测无效）；写作参考改由
        # 「项目页·文风参考·③.6 写作范文片段库」提供（写章时系统按剧情自动匹配相近片段）。
        self._added_scene_cards = []

        brow = QHBoxLayout()
        brow.addStretch(1)
        self.start_btn = QPushButton("开始一键成书")
        self.start_btn.setObjectName("primary")
        self.start_btn.setToolTip("从头开始：AI 重新立项并新建一个项目来写（同名会加后缀，旧项目保留）")
        self.start_btn.clicked.connect(self._start)
        brow.addWidget(self.start_btn)
        # v0.72 继续写：在上一轮一键成书创建的项目上从断点自动连写剩余章节
        # （失败/停止后点它往前推进，不用重新立项从头写）
        self.continue_btn = QPushButton("▶ 继续写")
        self.continue_btn.setEnabled(False)
        self.continue_btn.setToolTip("在上一轮一键成书创建的项目上，从断点继续自动连写"
                                     "（写到「本次一键生成到」指定章数）")
        self.continue_btn.clicked.connect(self._continue)
        brow.addWidget(self.continue_btn)
        self.stop_btn = QPushButton("■ 停止")
        self.stop_btn.setObjectName("danger")
        self.stop_btn.setEnabled(False)
        self.stop_btn.setToolTip("立即停止：中断当前 LLM 请求，不再等本章写完；项目已建好的章节保留在书架")
        self.stop_btn.clicked.connect(self._stop)
        brow.addWidget(self.stop_btn)
        lay.addLayout(brow)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 1)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("0 / 0 章")
        self.progress_bar.setVisible(False)
        lay.addWidget(self.progress_bar)

        self.log_view = QTextBrowser()
        self.log_view.setOpenExternalLinks(False)
        lay.addWidget(self.log_view, 1)

        self.hint = QLabel("")
        self.hint.setStyleSheet(T("color:#8a93a3;font-size:12px;"))
        lay.addWidget(self.hint)

        # 内容包滚动容器（v1.00：AI 设置区多行后整体更高）
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(scroll.frameShape().NoFrame)
        scroll.setWidget(self._body)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

        self._log_items = []
        self._last_dir = None   # v0.72 上一轮一键成书创建的项目（「继续写」目标）
        self._draft_dialog = None
        self._stream_dialog = None
        self._worker = _BookWorker()
        self._worker.log.connect(self._on_log)
        self._worker.progress.connect(self._on_progress)
        self._worker.project_ready.connect(self._on_project_ready)
        self._worker.draft_ready.connect(self._on_draft_ready)
        self._worker.draft_stream_start.connect(self._on_draft_stream_start)
        self._worker.draft_stream.connect(self._on_draft_chunk)
        self._worker.done.connect(self._on_done)

    # ---------- 内部 ----------
    def _refresh_breaks(self):
        """刷新拆书风格下拉（保留当前选择；风格库在拆书工坊保存/删除后调用）。"""
        cur = self.break_combo.currentText()
        self.break_combo.blockSignals(True)
        self.break_combo.clear()
        self.break_combo.addItem("不使用（默认）")
        try:
            import book_break
            for it in book_break.list_breaks():
                self.break_combo.addItem(it["name"])
        except Exception:
            pass
        if cur:
            idx = self.break_combo.findText(cur)
            if idx >= 0:
                self.break_combo.setCurrentIndex(idx)
        self.break_combo.blockSignals(False)

    def _current_style_values(self):
        """面板当前全部 AI 设置（空值表示不设置）：文风要点/参考样本/主AI提示词/
        正文AI提示词/拆书风格/本项目情景写作提示词卡名。"""
        def _t(w):
            return w.toPlainText().strip() if hasattr(w, "toPlainText") else str(w or "").strip()
        brk = self.break_combo.currentText().strip()
        if brk == "不使用（默认）":
            brk = ""
        # v1.24 加入式：本面板要带入项目的情景卡 = 已加入列表（点「＋ 加入」从总库勾选）
        sc = list(self._added_scene_cards)
        return {"note": _t(self.style_note_edit), "style_ref": _t(self.style_ref_edit),
                "main_prompt": _t(self.main_prompt_edit), "writer_prompt": _t(self.writer_prompt_edit),
                "break_style": brk, "scene_cards": sc}

    def _refresh_scene_cards(self, active=None):
        """v1.129 情景卡功能已删除；兼容空实现（无控件时直接返回）。"""
        if not hasattr(self, "scene_cards_list"):
            return
        """v1.24 加入式：列表只显示已加入本面板的卡（不淹没全部总库卡）。

        active：可选，传入卡名列表时先重置已加入集合（兼容旧调用方）；None 用现集合。
        """
        try:
            import config as _cfg118
            lib = _cfg118.load_config().get("writer_scene_cards") or []
            lib_by_name = {str(c.get("name") or "").strip(): c for c in lib
                           if str(c.get("name") or "").strip()}
        except Exception:
            lib_by_name = {}
        if active is not None:
            self._added_scene_cards = [str(x).strip() for x in active if str(x).strip()]
        added = [n for n in self._added_scene_cards if n in lib_by_name]
        self.scene_cards_list.blockSignals(True)
        self.scene_cards_list.clear()
        if not added:
            if not lib_by_name:
                tip_txt = ("（总库为空——先点「去情景提示词页建卡」新增 / AI 一键生成 / 从文本提取"
                           "情景卡，保存后点「＋ 加入」勾选）")
            else:
                tip_txt = ("（未加入任何情景卡——点「＋ 加入」从总库勾选要带入本项目的卡）")
            tip = QListWidgetItem(tip_txt)
            tip.setFlags(Qt.ItemFlag.NoItemFlags)
            self.scene_cards_list.addItem(tip)
        else:
            for n in added:
                c = lib_by_name.get(n, {})
                cat = str(c.get("category") or "").strip()
                label = ("[%s] %s" % (cat, n) if cat else n)
                self.scene_cards_list.addItem(label)
        self.scene_cards_list.blockSignals(False)
        self._added_scene_cards = added

    def _card_pick(self):
        """v1.24 加入式：弹总库多选对话框，勾选 = 本面板要带的卡（已加入的默认勾选，全量替换）。"""
        try:
            import config as _cfg118
            lib = _cfg118.load_config().get("writer_scene_cards") or []
        except Exception:
            lib = []
        if not lib:
            self.hint.setText("总库为空——先点「去情景提示词页建卡」新增/AI 生成/从文本提取情景卡，"
                              "保存后再回来加入。")
            return
        from gui_scene_cards import _PickCardsDialog
        dlg = _PickCardsDialog(lib, set(), self, checked=list(self._added_scene_cards))
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        picked = dlg.picked()
        self._added_scene_cards = picked
        self._refresh_scene_cards()
        if picked:
            self.hint.setText("已选择 %d 张情景卡（勾选 = 本项目要带；可再点「＋ 加入」调整）。"
                              % len(picked))
            try:
                from gui_app import log_fn
                log_fn("info", "一键成书加入情景卡：%s" % "、".join(picked))
            except Exception:
                pass
        else:
            self.hint.setText("未勾选任何情景卡——点卡行或左侧勾选框选中后再点「确定」。")

    def _goto_scene_cards(self):
        """v1.129 情景卡功能已删除（保留空实现兼容旧调用）。"""
        self.hint.setText("情景卡功能已删除；写作参考请到「项目·文风参考·③.6 事件写法范例库」.")

    def _apply_style_to_project(self):
        """把面板全部 AI 设置写入当前项目——后续章节立即生效，不用删已生成章节。"""
        v = self._current_style_values()
        store, project = current_project()
        if not project:
            self.hint.setText("还没有项目：点「开始一键成书」后会自动套用面板上的 AI 设置。")
            return
        mapping = [("note", "story_style_note", "文风参考·风格要点"),
                   ("style_ref", "story_style_ref", "参考文风样本"),
                   ("main_prompt", "story_main_prompt", "主AI全局提示词"),
                   ("writer_prompt", "story_writer_prompt", "正文AI角色提示词"),
                   ("break_style", "story_break_style", "拆书设计风格")]
        changed = []
        for key, field, label in mapping:
            val = v.get(key) or ""
            cur = str(getattr(project, field) or "").strip()
            if val != cur:
                setattr(project, field, val)
                changed.append(label)
        # v1.21 本项目主AI可用情景卡库：面板从总库勾选的卡名 → 复制总库卡内容进
        # project.scene_cards（source="user"；与旧 scene_cards_active 卡名列表比对，无变化不重复保存）
        sc = v.get("scene_cards") or []
        cur_sc = [str(c.get("name") or "").strip() for c in
                  (getattr(project, "scene_cards", None) or []) if isinstance(c, dict)]
        if sc != cur_sc:
            try:
                import config as _cfg121b
                _by_name121b = {str(c.get("name") or "").strip(): c
                                for c in (_cfg121b.load_config()
                                          .get("writer_scene_cards") or [])
                                if isinstance(c, dict)
                                and str(c.get("name") or "").strip()
                                and str(c.get("content") or "").strip()}
                project.scene_cards = [{"name": nm,
                                        "content": str(_by_name121b[nm]
                                                       .get("content") or ""),
                                        "source": "user",
                                        # v1.29 补分类：应用面板设置复制总库卡时保留分类
                                        "category": str(_by_name121b[nm]
                                                        .get("category") or "")}
                                       for nm in sc if nm in _by_name121b]
            except Exception:
                project.scene_cards = []
            changed.append("情景写作提示词（%d 张）" % len(project.scene_cards))
        if not changed:
            self.hint.setText("面板设置与当前项目一致（或全为空）——没有需要应用的改动。")
            return
        store.save_project(project)
        done_n = max(0, int(project.state.get("next_chapter", 1)) - 1)
        self.hint.setText("✓ 已应用：%s —— 后续章节立即按此写作；已生成的 %d 章不受影响，无需删除。"
                          % ("、".join(changed), done_n))

    def _log_html(self, kind, msg):
        colors = {"info": T("#d7dce4"), "warn": T("#c9a832"), "error": T("#c96f6f")}
        return "<div style='color:%s;margin:3px 0;font-size:13px;'>%s</div>" % (
            colors.get(kind, T("#d7dce4")), msg.replace("<", "&lt;"))

    def _on_log(self, kind, msg):
        icon = {"warn": "▲ ", "error": "✖ "}.get(kind, "")
        self._log_items.append((kind, icon + msg))
        cursor = self.log_view.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        cursor.insertHtml(self._log_html(kind, icon + msg))
        bar = self.log_view.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _on_progress(self, done, total):
        self.progress_bar.setRange(0, total)
        self.progress_bar.setValue(done)
        self.progress_bar.setFormat("%d / %d 章" % (done, total))

    def _refresh_project_page(self):
        """刷新项目页（书架下拉 + 故事设定三栏回填），让新项目/新设定立即可见。"""
        from gui_app import bus
        bus.projectChanged.emit()
        try:
            pg = self.parent()
            while pg is not None:
                if hasattr(pg, "page_project") and hasattr(pg.page_project, "on_show"):
                    pg.page_project.on_show()
                    break
                if hasattr(pg, "refresh_projects") and hasattr(pg, "tabs"):
                    pg.on_show()
                    break
                pg = pg.parent()
        except Exception:
            pass

    def _on_project_ready(self, dir_name, title):
        """v1.15 立项完成即刷新：项目已建 + 三栏设定已写入——不等第一章写完，
        书架与故事设定页立刻能看到 AI 设计的剧情/世界观/特殊规则。"""
        self._refresh_project_page()
        self.hint.setText("✓ 项目《%s》已创建，AI 已生成剧情/世界观/特殊规则——"
                          "书架与「故事设定」现在就能看到；正在连写第一章…"
                          % (title or "未命名"))

    def _close_stream_dialog(self):
        dlg = getattr(self, "_stream_dialog", None)
        self._stream_dialog = None
        if dlg is not None:
            try:
                dlg.close()
                dlg.deleteLater()
            except Exception:
                pass

    def _on_draft_stream_start(self, stage):
        self._close_stream_dialog()
        dlg = _BookStreamDialog(stage, self)
        self._stream_dialog = dlg
        dlg.show()

    def _on_draft_chunk(self, piece):
        if not str(piece or ""):
            return
        if self._stream_dialog is None:
            self._on_draft_stream_start("AI 正在重写立项草案…")
        if self._stream_dialog is not None:
            self._stream_dialog.append_text(piece)

    def _on_draft_ready(self, draft):
        """v1.181 立项草案审核：后台线程暂停，等用户通过/打回/取消。"""
        if self._worker is None:
            return
        self._close_stream_dialog()
        self.hint.setText("AI 立项草案已生成，等待你审核书名和故事设定…")
        dlg = _BookDraftDialog(draft, self)
        self._draft_dialog = dlg
        try:
            rc = dlg.exec()
        finally:
            self._draft_dialog = None
        result = dlg.result_payload() if rc == QDialog.DialogCode.Accepted else {
            "action": "cancel"}
        action = result.get("action")
        if action == "approve":
            self.hint.setText("✓ 立项已通过，正在创建项目并生成核心角色…")
        elif action == "reject":
            self.hint.setText("已提交改进要求，AI 正在重写立项草案…")
        else:
            self.hint.setText("已取消本次一键成书（未创建项目）。")
        w = self._worker
        if w is not None:
            w.submit_review(result)

    def _on_done(self, payload):
        self._close_stream_dialog()
        self.start_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)
        self.stop_btn.setText("■ 停止")
        self.progress_bar.setVisible(False)
        self.continue_btn.setEnabled(bool(self._last_dir) or bool(payload.get("dir")))
        if payload.get("ok") and payload.get("dir"):
            self._last_dir = payload["dir"]
        set_running(False)
        if payload.get("cancelled"):
            self.hint.setText(str(payload.get("error") or "已取消一键成书（未创建项目）。"))
        elif payload.get("ok"):
            self.hint.setText("✓ " + payload["msg"])
            # 刷新项目页（一键成书界面在项目页 tab）让新项目立即可见
            self._refresh_project_page()
        else:
            self.hint.setText("✖ " + str(payload.get("error", "未知错误")))
            # v0.72 失败弹窗直接给出恢复入口：继续写 / 从头再来 / 取消
            try:
                mb = QMessageBox(self)
                mb.setWindowTitle("一键成书未完成")
                mb.setText("一键成书没有全部完成：\n%s\n\n接下来怎么处理？" % str(payload.get("error", "未知错误")))
                if self._last_dir:
                    b_go = mb.addButton("▶ 继续写（断点续写剩余章节）",
                                        QMessageBox.ButtonRole.AcceptRole)
                b_new = mb.addButton("从头再来（重新立项新建项目）",
                                     QMessageBox.ButtonRole.DestructiveRole)
                mb.addButton("取消", QMessageBox.ButtonRole.RejectRole)
                mb.exec()
                clicked = mb.clickedButton()
                if self._last_dir and clicked is b_go:
                    self._continue()
                elif clicked is b_new:
                    self._start()
            except Exception:
                pass
        self._worker = None

    def _mark_total_touched(self, _value=None):
        self._total_touched = True

    def _auto_toggled(self, on):
        """v1.73「AI 自动判断章节数」勾选：禁用两个章节 spin（由 AI 判断），取消恢复。"""
        self.total_spin.setEnabled(not on)
        self.ch_spin.setEnabled(not on)

    def _start(self):
        idea = self.idea_edit.toPlainText().strip()
        if not idea:
            self.hint.setText("请先描述你想写什么小说（一句话也行）。")
            return
        if self._worker is None:
            self._worker = _BookWorker()
            self._worker.log.connect(self._on_log)
            self._worker.progress.connect(self._on_progress)
            self._worker.project_ready.connect(self._on_project_ready)
            self._worker.draft_ready.connect(self._on_draft_ready)
            self._worker.draft_stream_start.connect(self._on_draft_stream_start)
            self._worker.draft_stream.connect(self._on_draft_chunk)
            self._worker.done.connect(self._on_done)
        self._draft_dialog = None
        self._log_items = []
        self.log_view.clear()
        self.hint.setText("一键成书进行中：可随时点「停止」，停后项目已在书架里。")
        self.start_btn.setEnabled(False)
        self.continue_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, 1)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("正在立项…")
        chapters = self.ch_spin.value()
        total_chapters = self.total_spin.value()
        book_title = self.title_edit.text().strip()
        auto_chapters = self.auto_chk.isChecked()
        set_running(True)
        _sv = self._current_style_values()
        threading.Thread(target=self._worker.run,
                         args=(idea, chapters, total_chapters, None,
                               _sv["note"], _sv["break_style"], _sv["style_ref"],
                               _sv["main_prompt"], _sv["writer_prompt"]),
                         kwargs={"book_title": book_title,
                                 "scene_cards_active": list(_sv["scene_cards"]),
                                 "auto_chapters": auto_chapters,
                                 "review_draft": self.review_chk.isChecked(),
                                 "total_chapters_touched": bool(self._total_touched)},
                         daemon=True).start()

    def _continue(self):
        """v0.72 继续写：在上一轮一键成书创建的项目上，从断点自动连写剩余章节。"""
        if not self._last_dir:
            self.hint.setText("还没有可继续的项目——先「开始一键成书」从头创建。")
            return
        store = storage.ProjectStore(self._last_dir)
        project = store.load_project()
        if project is None:
            self.hint.setText("✖ 之前的项目已不存在，无法继续。")
            self.continue_btn.setEnabled(False)
            self._last_dir = None
            return
        cur = max(0, int(project.state.get("next_chapter", 1)) - 1)
        target = max(cur + 1, self.ch_spin.value())
        if target <= cur:
            self.hint.setText("《%s》已写到第 %d 章——把「本次一键生成到」设得比当前进度大即可继续写。"
                              % (project.title, cur))
            return
        ret = QMessageBox.question(
            self, "继续写",
            "将在《%s》上从第 %d 章继续自动连写，一直写到第 %d 章。\n\n"
            "（不会重新立项、不会覆盖已写章节；可随时「停止」。）\n\n确定继续吗？"
            % (project.title, cur + 1, target))
        if ret != QMessageBox.StandardButton.Yes:
            return
        if self._worker is None:
            self._worker = _BookWorker()
            self._worker.log.connect(self._on_log)
            self._worker.progress.connect(self._on_progress)
            self._worker.project_ready.connect(self._on_project_ready)
            self._worker.draft_ready.connect(self._on_draft_ready)
            self._worker.draft_stream_start.connect(self._on_draft_stream_start)
            self._worker.draft_stream.connect(self._on_draft_chunk)
            self._worker.done.connect(self._on_done)
        self._draft_dialog = None
        self._log_items = []
        self.log_view.clear()
        self.hint.setText("继续写进行中：在《%s》上从第 %d 章连写到第 %d 章…"
                          % (project.title, cur + 1, target))
        self.start_btn.setEnabled(False)
        self.continue_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)
        self.progress_bar.setVisible(True)
        self.progress_bar.setRange(0, 1)
        self.progress_bar.setValue(0)
        self.progress_bar.setFormat("正在续写…")
        set_running(True)
        threading.Thread(target=self._worker.run,
                         args=("", target, 0, self._last_dir), daemon=True).start()

    def _stop(self):
        if self._worker is not None:
            # 立即停止：置停止事件 + 主动 close 在途 LLM 请求连接（流式读取立刻抛 StopRequested），
            # 不再等当前章写完（与生成页 _auto_stop 的「立即中断」语义一致）
            import llm as _llm_abort
            self._worker.stop()
            _llm_abort.abort_active_resps(getattr(self._worker, "_stop", None))  # v1.113 只关本任务
            if self._draft_dialog is not None:
                self._draft_dialog.reject()
            self.stop_btn.setEnabled(False)
            self.stop_btn.setText("正在停止…")
            self.hint.setText("正在停止…立即中断当前请求（已完成的章节保留在书架）。")


class AutoBookDialog(QDialog):
    """一键成书独立窗口（包装 BookPanel，供需要弹窗的入口使用）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("✨ 一键成书（AI 立项 + 人工审核 + 全自动连写）")
        self.setMinimumWidth(680)
        self.resize(780, 640)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.panel = BookPanel(self, show_title=True)
        lay.addWidget(self.panel)