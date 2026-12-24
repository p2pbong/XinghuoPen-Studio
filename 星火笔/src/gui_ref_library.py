# -*- coding: utf-8 -*-
"""事件范例库（v1.134）。

本职：接替已下线的情景卡——给正文AI提供「同一类事件怎么写具体」的完整范例。
每条必须是一个有始有终的完整事件（打斗从起手到收手/分胜负、突破从铺垫到代价）。

页面结构：左=按事件类型分组的树（带计数、标题、字数、碎片标记），右=全文编辑器；
工具条提供单键多格式导入、AI 按完整事件划分整本小说、AI 分类整理（可选 API）、导出。
"""
import datetime
import json
import os
import re
import threading
import uuid

from PySide6.QtCore import QThread, QTimer, Qt, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox,
                               QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                               QFrame, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                               QListWidgetItem, QMessageBox, QProgressBar,
                               QPushButton, QRadioButton, QSplitter, QTableWidget,
                               QTableWidgetItem, QTextEdit, QTreeWidget,
                               QTreeWidgetItem, QVBoxLayout, QWidget)

import ref_store
import ref_taxonomy
from gui_app import current_project, log_fn
from gui_theme import T

SCOPE_GLOBAL = "global"
SCOPE_PROJECT = "project"

EVENT_PRESETS = ref_taxonomy.all_event_names()
_CHAPTER_RE = re.compile(
    r"^\s*(?:第\s*[零一二三四五六七八九十百千万0-9]+\s*[章节回]"
    r"|卷\s*[零一二三四五六七八九十0-9]+|Chapter\s+\d+)", re.IGNORECASE)


def split_novel_text(text, mode="chapter", min_chars=80):
    """机械切分（仅兜底保留）：chapter=按第X章，blank=按空行，whole=整段。"""
    raw = (text or "").replace("\r\n", "\n").strip()
    if not raw:
        return []
    if mode == "whole":
        return [raw]
    segs = []
    if mode == "chapter":
        cur = []
        for line in raw.split("\n"):
            if _CHAPTER_RE.match(line) and "".join(cur).strip():
                segs.append("\n".join(cur).strip())
                cur = [line]
            else:
                cur.append(line)
        if "".join(cur).strip():
            segs.append("\n".join(cur).strip())
    else:
        for blk in re.split(r"\n\s*\n+", raw):
            if blk.strip():
                segs.append(blk.strip())
    merged = []
    for seg in segs:
        if merged and len(seg) < min_chars:
            merged[-1] = merged[-1] + "\n" + seg
        else:
            merged.append(seg)
    return [s for s in merged if len(s) >= 20]


def _text(s):
    return str((s or {}).get("text") or "").strip()


def _event_color(ev):
    """事件类型配色（与图书分类一致）：A 战斗红 / B 言语蓝 / C 成长绿 / D 情感紫。"""
    try:
        import ref_taxonomy
        code = str(ref_taxonomy.code_for_event(ev) or "E9")
    except Exception:
        code = "E9"
    return {"A": "#c0392b", "B": "#2c6fd1", "C": "#1e7b45",
            "D": "#8e44ad"}.get(code[:1], "#5b6470")


def _normalize(items):
    out = []
    for x in items or []:
        if isinstance(x, str):
            x = {"text": x}
        if not isinstance(x, dict):
            continue
        t = _text(x)
        if not t:
            continue
        ev = str(x.get("event") or "").strip()
        out.append({"id": str(x.get("id") or uuid.uuid4().hex[:8]), "text": t,
                    "note": str(x.get("note") or "").strip(),
                    "event": ev if ev in EVENT_PRESETS else (ev or ""),
                    "title": str(x.get("title") or "").strip()[:18],
                    "summary": str(x.get("summary") or "").strip()[:160],
                    "code": str(x.get("code") or "").strip(),
                    "flag": "fragment" if str(x.get("flag") or "") == "fragment" else "",
                    "used": max(0, int(x.get("used", 0) or 0))})
    return out


# ---------------- 线程 ----------------
class _ExtractWorker(QThread):
    """划分素材。jobs=[(raw_id, title, text, start_para)]。

    done(items, info, err)：info={raw_id: {consumed,total,chunk_chars,ctx_chars}}；
    暂停时 run() 正常返回（items 为已划出的部分），不会让线程被销毁。
    """
    progress = Signal(str)
    batch = Signal(list)            # 每划完一块实时推给界面
    done = Signal(list, object, str)

    def __init__(self, jobs, profile=None):
        super().__init__()
        self.jobs = jobs
        self.profile = profile
        self._stop = False
        self._stop_ev = threading.Event()

    def stop(self):
        """暂停：置位后立刻掐断在途请求（不用等当前块写完）。"""
        self._stop = True
        self._stop_ev.set()
        try:
            import llm
            llm.abort_active_resps(self._stop_ev)
        except Exception:
            pass

    def run(self):
        import llm
        import ref_extract
        out, info, errors = [], {}, []
        llm.set_abort(self._stop_ev)
        try:
            for raw_id, name, text, start in self.jobs:
                if self._stop_ev.is_set():
                    break
                self.progress.emit("正在划分：%s" % name)
                try:
                    res = ref_extract.extract_events(
                        text, profile=self.profile, start_para=start,
                        progress=lambda d, t, m: self.progress.emit("%s · %s" % (name, m)),
                        should_stop=lambda: self._stop_ev.is_set(),
                        on_batch=lambda items: self.batch.emit(
                            [dict(x, _src=name) for x in items]))
                except llm.StopRequested:
                    break
                except Exception as e:      # noqa: BLE001
                    # 单本失败不影响其它本；进度保持原值，下次从断点重试
                    errors.append("%s：%s" % (name, str(e) or e.__class__.__name__))
                    continue
                for g in res.get("items") or []:
                    g["_src"] = name
                    out.append(g)
                info[raw_id] = {"consumed": int(res.get("consumed") or 0),
                                "total": int(res.get("total") or 0),
                                "chunk_chars": int(res.get("chunk_chars") or 0),
                                "ctx_chars": res.get("ctx_chars")}
                if res.get("error"):
                    errors.append("%s：%s" % (name, res["error"]))
                    # 失败块之前的进度已由 consumed 记录；继续下一本（若有）
            self.done.emit(out, info, "；".join(errors))
        except llm.StopRequested:
            self.done.emit(out, info, "")
        except Exception as e:      # noqa: BLE001
            self.done.emit(out, info, str(e))
        finally:
            llm.set_abort(None)


class _ClassifyWorker(QThread):
    progress = Signal(str)
    done = Signal(list, str)

    def __init__(self, items, profile=None):
        super().__init__()
        self.items = items
        self.profile = profile
        self._stop = False
        self._stop_ev = threading.Event()

    def stop(self):
        self._stop = True
        self._stop_ev.set()
        try:
            import llm
            llm.abort_active_resps(self._stop_ev)
        except Exception:
            pass

    def run(self):
        import llm
        import ref_classify
        llm.set_abort(self._stop_ev)
        try:
            got = ref_classify.classify_items(
                self.items, profile=self.profile,
                progress=lambda d, t, m: self.progress.emit(m),
                should_stop=lambda: self._stop_ev.is_set())
            self.done.emit(got, "")
        except llm.StopRequested:
            self.done.emit([], "")
        except Exception as e:      # noqa: BLE001
            self.done.emit([], str(e))
        finally:
            llm.set_abort(None)


class _TaskDialog(QDialog):
    """带「暂停并保留结果」的模态进度框（v1.139）。

    之前用 QProgressDialog + 局部 worker 变量：用户取消后 worker 仍可能在跑，
    函数一返回 Python 就把 QThread 回收 → 运行中的 QThread 被销毁 = 直接崩溃。
    这里对话框持有 worker 引用、等 done 信号才关闭，线程结束后才允许释放。
    """

    def __init__(self, parent, title, start_text, worker,
                 pause_text="暂停（保留已划分结果）", live=False):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.resize(560, 170)
        self.worker = worker
        self._result = None
        self._closed = False
        self._stopping = False
        lay = QVBoxLayout(self)
        self.label = QLabel(start_text)
        self.label.setWordWrap(True)
        lay.addWidget(self.label)
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        lay.addWidget(self.bar)
        self.live_list = None
        if live:
            # v1.139 实时显示：每划完一块就追加，不用等整本跑完
            self.resize(780, 470)
            self.live_list = QListWidget()
            self.live_list.setAlternatingRowColors(True)
            self.live_list.setMinimumHeight(200)
            lay.addWidget(self.live_list, 1)
            self.live_count = QLabel("已划出 0 条（先实时看着；跑完后再在结果里勾选入库）")
            self.live_count.setStyleSheet("color:#8a93a3;font-size:12px;")
            lay.addWidget(self.live_count)
            if hasattr(worker, "batch"):
                worker.batch.connect(self._on_batch)
        row = QHBoxLayout()
        row.addStretch(1)
        self.stop_btn = QPushButton(pause_text)
        self.stop_btn.clicked.connect(self._stop)
        row.addWidget(self.stop_btn)
        lay.addLayout(row)
        worker.progress.connect(self.label.setText)
        worker.done.connect(self._on_done)
        worker.finished.connect(self._on_finished)

    def _on_batch(self, items):
        if self.live_list is None:
            return
        for it in items or []:
            ev = str(it.get("event") or "其他")
            title = str(it.get("note") or "")
            label = "%s%s（%d字）" % (ev,
                                     ("《%s》" % title) if title else "",
                                     len(str(it.get("text") or "")))
            node = QListWidgetItem(label)
            node.setForeground(QColor(_event_color(ev)))
            node.setToolTip(str(it.get("text") or "")[:500])
            self.live_list.addItem(node)
        self.live_count.setText("已划出 %d 条（先实时看着；跑完后再在结果里勾选入库）"
                                % self.live_list.count())
        self.live_list.scrollToBottom()

    def _stop(self):
        if self._stopping:
            return
        self._stopping = True
        self.stop_btn.setEnabled(False)
        self.stop_btn.setText("正在暂停…（中断当前请求）")
        self.label.setText("收到暂停：正在中断当前请求；已经划出来的会保留，下次从断点继续。")
        self.worker.stop()

    def _on_done(self, *args):
        self._result = args
        self._closed = True
        self.accept()

    def _on_finished(self):
        if not self._closed:
            self._closed = True
            self.accept()

    def closeEvent(self, e):
        if not self.worker.isFinished() and not self._stopping:
            self._stop()
            e.ignore()
            return
        super().closeEvent(e)

    def result_args(self):
        return self._result


# ---------------- 对话框 ----------------
class _SummarizeWorker(QThread):
    progress = Signal(str)
    done = Signal(list, str)

    def __init__(self, items, profile=None):
        super().__init__()
        self.items = items
        self.profile = profile
        self._stop_ev = threading.Event()

    def stop(self):
        self._stop_ev.set()
        try:
            import llm
            llm.abort_active_resps(self._stop_ev)
        except Exception:
            pass

    def run(self):
        import llm
        import ref_summarize
        llm.set_abort(self._stop_ev)
        try:
            got = ref_summarize.summarize_items(
                self.items, profile=self.profile,
                progress=lambda d, t, m: self.progress.emit(m),
                should_stop=lambda: self._stop_ev.is_set())
            self.done.emit(got, "")
        except llm.StopRequested:
            self.done.emit([], "")
        except Exception as e:      # noqa: BLE001
            self.done.emit([], str(e))
        finally:
            llm.set_abort(None)


class _RulesDialog(QDialog):
    """v1.142 用户给分类 AI 的自定义要求（全局生效）。"""

    def __init__(self, parent, text):
        super().__init__(parent)
        self.setWindowTitle("分类要求（给分类 AI 的提示词）")
        self.resize(760, 480)
        lay = QVBoxLayout(self)
        tip = QLabel("写下你希望分类 AI 遵守的口径/偏好（例如按题材、按战斗规模、按情绪强度分）。"
                     "它会作为最高优先级的补充要求，和内置三级类目表一起使用；"
                     "输出仍是固定 JSON，不会破坏分类流程。")
        tip.setWordWrap(True)
        lay.addWidget(tip)
        self.edit = QTextEdit()
        self.edit.setPlainText(text or "")
        self.edit.setPlaceholderText("例：优先按「战斗规模」归类；城战/守城一律放 A2c；"
                                     "科幻题材的舰队战归入自定义类别…")
        lay.addWidget(self.edit, 1)
        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.button(QDialogButtonBox.Ok).setText("保存")
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    def text(self):
        return self.edit.toPlainText().strip()


class _CategoryDialog(QDialog):
    """v1.142 手动追加一个自定义三级类别。"""

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("新增自定义类别")
        self.resize(560, 260)
        lay = QVBoxLayout(self)
        tip = QLabel("自定义类别会追加到分类表（Z 开头），分类 AI、界面书架、写章匹配都会使用；"
                     "关闭窗口不删除。")
        tip.setWordWrap(True)
        lay.addWidget(tip)
        form = QFormLayout()
        self.l1 = QLineEdit()
        self.l1.setPlaceholderText("一级类别，如：科幻战争")
        self.l2 = QLineEdit()
        self.l2.setPlaceholderText("二级类别，如：星际舰队")
        self.ev = QLineEdit()
        self.ev.setPlaceholderText("三级类别名（必填），如：舰队决战")
        self.desc = QLineEdit()
        self.desc.setPlaceholderText("一句话说明（可空）")
        form.addRow("一级：", self.l1)
        form.addRow("二级：", self.l2)
        form.addRow("三级：", self.ev)
        form.addRow("说明：", self.desc)
        lay.addLayout(form)
        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.button(QDialogButtonBox.Ok).setText("添加")
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)


class _BatchDeleteDialog(QDialog):
    """v1.145 批量删除：选中 / 全部碎片 / 按某个一、二、三级分类整类删。"""

    def __init__(self, parent, samples, sel_ids):
        super().__init__(parent)
        self.setWindowTitle("批量删除范例")
        self.resize(520, 280)
        lay = QVBoxLayout(self)
        tip = QLabel("按范围整批删除（不碰整本素材，只删「已整理案例」）：")
        tip.setWordWrap(True)
        lay.addWidget(tip)
        self.rb_sel = QRadioButton("仅选中（%d 条）" % len(sel_ids))
        self.rb_sel.setEnabled(bool(sel_ids))
        self.rb_frag = QRadioButton("全部碎片（%d 条）" % sum(
            1 for s in samples if s.get("flag") == "fragment"))
        self.rb_frag.setEnabled(True)
        self.rb_all = QRadioButton("当前库全部案例（%d 条）" % len(samples))
        self.rb_all.setEnabled(bool(samples))
        self.rb_code = QRadioButton("按分类：")
        lay.addWidget(self.rb_sel)
        lay.addWidget(self.rb_frag)
        lay.addWidget(self.rb_all)
        lay.addWidget(self.rb_code)
        row = QHBoxLayout()
        row.addWidget(self.rb_code)
        self.combo = QComboBox()
        self.combo.addItem("（选择一个分类）", None)
        # 统计当前库里实际存在的分类：一级 / 二级 / 三级叶子分别列出来
        from collections import OrderedDict
        l1s, l2s, leaves = OrderedDict(), OrderedDict(), OrderedDict()
        for s in samples:
            code = str(s.get("code") or "").strip() or ref_taxonomy.code_for_event(
                s.get("event"))
            l1, l2, leaf = ref_taxonomy.path_for_code(code)
            l1s.setdefault(l1, [0, ""])
            l1s[l1][0] += 1
            l2k = code[:2]
            l2s.setdefault((l2, l2k), 0)
            l2s[(l2, l2k)] += 1
            leaves.setdefault((code, leaf, l2, l1), 0)
            leaves[(code, leaf, l2, l1)] += 1
        if l1s:
            self.combo.addItem("— 一级 —", None)
            for name, (cnt, _x) in l1s.items():
                self.combo.addItem("%s（%d 条）" % (name, cnt), ("l1", name))
        if l2s:
            self.combo.addItem("— 二级 —", None)
            for (l2name, l2k), cnt in sorted(l2s.items(), key=lambda x: x[0][1]):
                self.combo.addItem("%s %s（%d 条）" % (l2k, l2name, cnt), ("l2", l2k))
        if leaves:
            self.combo.addItem("— 三级叶子 —", None)
            for (code, leaf, _l2, _l1), cnt in sorted(leaves.items(),
                                                     key=lambda x: x[0][0]):
                self.combo.addItem("%s %s（%d 条）" % (code, leaf, cnt), ("leaf", code))
        row.addWidget(self.combo, 1)
        lay.addLayout(row)
        self.rb_code.toggled.connect(lambda on: self.combo.setEnabled(on))
        self.combo.setEnabled(False)
        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.button(QDialogButtonBox.Ok).setText("下一步")
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)
        self.rb_sel.setChecked(bool(sel_ids))

    def chosen(self):
        if self.rb_sel.isChecked():
            return "sel", None
        if self.rb_frag.isChecked():
            return "frag", None
        if self.rb_all.isChecked():
            return "all", None
        return "code", self.combo.currentData()


class _ExportDialog(QDialog):
    """导出选项：范围（全部/选中）+ 形式（合并单文件 / 每条单独文件）+ 格式（JSON/TXT）。"""

    def __init__(self, parent, total, selected):
        super().__init__(parent)
        self.setWindowTitle("导出事件范例")
        self.resize(460, 230)
        lay = QVBoxLayout(self)
        tip = QLabel("导入支持 JSON/TXT/MD 多选；导出也可以选范围、格式，"
                     "以及「合并成一个文件」或「每条单独一个文件」（方便分开管理/再导入）。")
        tip.setWordWrap(True)
        lay.addWidget(tip)
        row = QHBoxLayout()
        row.addWidget(QLabel("范围："))
        self.scope = QComboBox()
        self.scope.addItem("全部 %d 条" % total, "all")
        if selected:
            self.scope.addItem("仅选中 %d 条" % selected, "sel")
        row.addWidget(self.scope, 1)
        lay.addLayout(row)
        row2 = QHBoxLayout()
        row2.addWidget(QLabel("形式："))
        self.fmt = QComboBox()
        self.fmt.addItem("合并为一个 JSON 文件", "json")
        self.fmt.addItem("合并为一个 TXT 文件", "txt")
        self.fmt.addItem("每条单独一个 JSON 文件", "json_dir")
        self.fmt.addItem("每条单独一个 TXT 文件", "txt_dir")
        row2.addWidget(self.fmt, 1)
        lay.addLayout(row2)
        note = QLabel("单独文件会按「序号_事件_标题」命名；JSON 单条文件可直接再导入。")
        note.setWordWrap(True)
        note.setStyleSheet("color:%s;font-size:12px;" % T("#8a93a3"))
        lay.addWidget(note)
        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.button(QDialogButtonBox.Ok).setText("导出")
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    def chosen(self):
        return self.scope.currentData(), self.fmt.currentData()


class _CandidateDialog(QDialog):
    """AI 划分结果：勾选要入库的完整事件。"""

    def __init__(self, parent, items):
        super().__init__(parent)
        self.setWindowTitle("AI 划分结果（勾选要入库的完整事件）")
        self.resize(940, 580)
        self.items = items
        lay = QVBoxLayout(self)
        tip = QLabel("每行是一条按「完整事件」切出的原文片段（未改写）。只勾选真正完整的；"
                     "双击可看全文。")
        tip.setWordWrap(True)
        lay.addWidget(tip)
        self.table = QTableWidget(len(items), 6)
        self.table.setHorizontalHeaderLabels(["", "事件类型", "字数", "标题", "简介", "预览"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        for c, w in ((0, 30), (1, 100), (2, 60), (3, 150), (4, 260)):
            self.table.setColumnWidth(c, w)
        self.table.horizontalHeader().setStretchLastSection(True)
        for i, it in enumerate(items):
            c = QTableWidgetItem("")
            c.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
            c.setCheckState(Qt.Checked)
            self.table.setItem(i, 0, c)
            self.table.setItem(i, 1, QTableWidgetItem(it.get("event") or "其他"))
            self.table.setItem(i, 2, QTableWidgetItem(str(len(it.get("text") or ""))))
            self.table.setItem(i, 3, QTableWidgetItem(it.get("note") or ""))
            self.table.setItem(i, 4, QTableWidgetItem(it.get("summary") or ""))
            prev = (it.get("text") or "").replace("\n", " ")
            self.table.setItem(i, 5, QTableWidgetItem(prev[:90] + ("…" if len(prev) > 90 else "")))
        lay.addWidget(self.table, 1)
        row = QHBoxLayout()
        for t, v in (("全选", True), ("全不选", False)):
            b = QPushButton(t)
            b.clicked.connect(lambda _=False, _v=v: self._check(_v))
            row.addWidget(b)
        row.addStretch(1)
        lay.addLayout(row)
        btns = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        btns.button(QDialogButtonBox.Ok).setText("导入勾选")
        btns.accepted.connect(self.accept)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)
        self.table.itemDoubleClicked.connect(lambda _it: self._preview())

    def _check(self, on):
        st = Qt.Checked if on else Qt.Unchecked
        for i in range(self.table.rowCount()):
            self.table.item(i, 0).setCheckState(st)

    def _preview(self):
        r = self.table.currentRow()
        if 0 <= r < len(self.items):
            dlg = QDialog(self)
            dlg.setWindowTitle(str(self.items[r].get("note") or "事件预览"))
            dlg.resize(780, 600)
            lay = QVBoxLayout(dlg)
            e = QTextEdit(self.items[r].get("text") or "")
            e.setReadOnly(True)
            lay.addWidget(e)
            b = QDialogButtonBox(QDialogButtonBox.Close)
            b.rejected.connect(dlg.reject)
            lay.addWidget(b)
            dlg.exec()

    def selected(self):
        return [self.items[i] for i in range(self.table.rowCount())
                if self.table.item(i, 0).checkState() == Qt.Checked]


class _ClassifyDialog(QDialog):
    """AI 分类整理：选择 API/范围 → 结果预览（勾选应用）。"""

    def __init__(self, parent, items, selected=None):
        super().__init__(parent)
        self.setWindowTitle("AI 分类整理范例库")
        self.resize(920, 620)
        self.items = items
        self.selected = [dict(x) for x in (selected or [])]
        self.results = []
        lay = QVBoxLayout(self)
        tip = QLabel("让 AI 给每条范例判定事件类型、起一句话标题，并标出「是不是完整事件」。"
                     "碎片只做标记（可筛选后自己删），不会自动删。\n"
                     "使用的 API 在「设置 → 用途分工 → 事件范例库·划分/分类」里选；"
                     "未指定时跟随主AI决断配置。")
        tip.setWordWrap(True)
        lay.addWidget(tip)
        row = QHBoxLayout()
        row.addWidget(QLabel("范围："))
        self.scope = QComboBox()
        self.scope.addItem("全部 %d 条" % len(items), "all")
        self.scope.addItem("只处理未分类/碎片", "todo")
        if self.selected:
            self.scope.addItem("只处理当前选中 %d 条" % len(self.selected), "sel")
        row.addWidget(self.scope)
        run = QPushButton("开始分析")
        run.setObjectName("primary")
        run.clicked.connect(self._run)
        row.addWidget(run)
        lay.addLayout(row)
        self.status = QLabel("")
        self.status.setStyleSheet("color:%s" % T("#8a93a3"))
        lay.addWidget(self.status)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["", "标题", "事件类型", "完整性", "判断依据"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setColumnWidth(0, 30)
        self.table.setColumnWidth(1, 200)
        self.table.setColumnWidth(2, 100)
        self.table.setColumnWidth(3, 90)
        self.table.horizontalHeader().setStretchLastSection(True)
        lay.addWidget(self.table, 1)
        btns = QDialogButtonBox(QDialogButtonBox.Apply | QDialogButtonBox.Close)
        btns.button(QDialogButtonBox.Apply).setText("应用勾选结果")
        btns.button(QDialogButtonBox.Apply).setEnabled(False)
        self._apply_btn = btns.button(QDialogButtonBox.Apply)
        btns.button(QDialogButtonBox.Apply).clicked.connect(self._apply)
        btns.rejected.connect(self.reject)
        lay.addWidget(btns)

    def _targets(self):
        scope = self.scope.currentData()
        if scope == "sel":
            return list(self.selected)
        if scope == "todo":
            return [x for x in self.items
                    if (x.get("event") or "") not in EVENT_PRESETS[:-1]
                    or x.get("flag") == "fragment" or not x.get("title")]
        return list(self.items)

    def _run(self):
        targets = self._targets()
        if not targets:
            self.status.setText("没有需要处理的条目。")
            return
        worker = _ClassifyWorker(targets, None)
        dlg = _TaskDialog(self, "AI 分类整理", "正在分析…", worker,
                          pause_text="暂停（保留已完成部分）")
        worker.start()
        dlg.exec()
        worker.wait(5000)
        self._worker = worker
        args = dlg.result_args() or ([], "线程异常结束（没有返回结果）")
        rows, err = (args[0], args[1]) if len(args) >= 2 else ([], "线程异常结束")
        if err:
            self.status.setText("失败：%s" % err)
            return
        self.results = rows
        self._fill()
        self._apply_btn.setEnabled(bool(rows))
        self.status.setText("完成 %d 条（勾选后点「应用勾选结果」）。" % len(rows))

    def _fill(self):
        by_id = {str(x.get("id")): x for x in self.items}
        self.table.setRowCount(len(self.results))
        for i, r in enumerate(self.results):
            c = QTableWidgetItem("")
            c.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            c.setCheckState(Qt.Checked)
            self.table.setItem(i, 0, c)
            self.table.setItem(i, 1, QTableWidgetItem(r.get("title") or ""))
            self.table.setItem(i, 2, QTableWidgetItem(r.get("event") or ""))
            q = "完整" if r.get("quality") == "complete" else "碎片"
            it = QTableWidgetItem(q)
            it.setForeground(QColor("#c0392b") if q == "碎片" else QColor("#1e7b45"))
            self.table.setItem(i, 3, it)
            self.table.setItem(i, 4, QTableWidgetItem(r.get("reason") or ""))

    def picked(self):
        return [self.results[i] for i in range(self.table.rowCount())
                if self.table.item(i, 0) and self.table.item(i, 0).checkState() == Qt.Checked]

    def _apply(self):
        self._applied = self.picked()
        self.accept()


# ---------------- 页面 ----------------
class RefLibraryPage(QWidget):
    def __init__(self, app):
        super().__init__()
        self.app = app
        self._rows = []
        self._raw_rows = []
        self._cur_id = ""
        self._cur_raw_id = ""
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 14, 18, 12)
        lay.setSpacing(10)

        head = QHBoxLayout()
        t = QLabel("事件范例库")
        t.setStyleSheet("font-size:19px;font-weight:700;")
        head.addWidget(t)
        self.chip_total = self._chip("0 条")
        self.chip_ok = self._chip("0 完整")
        self.chip_frag = self._chip("0 碎片")
        for c in (self.chip_total, self.chip_ok, self.chip_frag):
            head.addWidget(c)
        head.addStretch(1)
        head.addWidget(QLabel("库范围："))
        self.scope_combo = QComboBox()
        self.scope_combo.addItem("全局（跨项目共享）", SCOPE_GLOBAL)
        self.scope_combo.addItem("本项目（独立）", SCOPE_PROJECT)
        self.scope_combo.setToolTip(
            "全局库：所有书共用，一键成书/新项目不用重新导入；\n"
            "本项目库：只属于当前这本书，写章时与全局库一起匹配。")
        self.scope_combo.currentIndexChanged.connect(self._on_scope_changed)
        self._scope_touched = False
        self.scope_combo.activated.connect(lambda _i: setattr(self, "_scope_touched", True))
        head.addWidget(self.scope_combo)
        self.scope_badge = QLabel("🌐 全局库（跨项目）")
        self.scope_badge.setStyleSheet(
            "background:#e8f0fe;color:#2c6fd1;border-radius:9px;padding:3px 10px;"
            "font-size:12px;font-weight:700;")
        head.addWidget(self.scope_badge)
        lay.addLayout(head)

        desc = QLabel(
            "接替已下线的情景卡：写章时从「已整理案例」里按事件挑 1~2 条完整事件，"
            "示范这一类事该怎么写具体、节奏怎么分——人物、招式、因果仍用本书自己的。\n"
            "「全局」是所有项目共用的手艺库（一键成书直接可用）；「本项目」只属于当前这本书，"
            "写章时两者一起匹配。「素材库（未整理）」只放整本原文，不参与写章；用『划分素材』"
            "切成完整事件、勾选后才进已整理区。")
        desc.setWordWrap(True)
        desc.setStyleSheet("color:%s;font-size:12px;" % T("#8a93a3"))
        lay.addWidget(desc)

        # ---- 工具条 ----
        bar = QFrame()
        bar.setObjectName("panel")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(10, 8, 10, 8)
        bl.addWidget(QLabel("API：设置→用途分工→事件范例库"))
        for text, tip, fn, obj in (
                ("＋ 新建", "清空右侧，写一条新的完整事件", self._new, ""),
                ("导入案例…", "进入已整理区：JSON / TXT / MD 多选，自动识别", self._import_files, ""),
                ("导入整本小说…", "整本丢进「素材库（未整理）」，不参与写章；之后用 AI 划分慢慢处理",
                 self._import_raw, ""),
                ("🤖 划分素材", "从素材库选整本 → 用设置里指定的 API 按完整事件判界 → 勾选入已整理区",
                 self._ai_split, ""),
                ("🏷 AI 分类整理", "按图书分类规则归类、起标题、标碎片（API 用设置里的分工）", self._ai_classify, ""),
                ("📝 补简介", "给还没有简介的案例批量生成 ≤100 字简介（优先用简介做分类/检索）",
                 self._summarize_missing, ""),
                ("✎ 分类要求", "给分类 AI 写自定义要求（按题材/规模/情绪等口径），全局生效",
                 self._edit_class_rules, ""),
                ("＋ 自定义类别", "手动追加三级类别（Z 开头），分类 AI 和书架都会使用",
                 self._add_custom_category, ""),
                ("🌐 联网找范例", "库里找不到同类时联网检索；只收明确出自真实小说的片段",
                 self._web_find, ""),
                ("⇪ 复制本项目到全局", "把当前项目库的案例/素材复制进全局库（跨项目共享，相同内容会跳过）",
                 self._copy_to_global, ""),
                ("🗑 批量删除", "按选中/碎片/某一整个分类批量删除已整理案例（不碰整本素材）",
                 self._batch_delete, ""),
                ("导出…", "有选中导选中，否则全部；按扩展名出 JSON/TXT", self._export, "")):
            b = QPushButton(text)
            b.setToolTip(tip)
            if obj:
                b.setObjectName(obj)
            b.clicked.connect(fn)
            bl.addWidget(b)
        bl.addStretch(1)
        lay.addWidget(bar)

        # ---- 主体 ----
        split = QSplitter(Qt.Horizontal)
        left = QWidget()
        lv = QVBoxLayout(left)
        lv.setContentsMargins(0, 0, 0, 0)
        fr = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索标题/正文/备注…")
        self.search.textChanged.connect(self._on_search_changed)
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(260)
        self._search_timer.timeout.connect(self._refresh_tree)
        fr.addWidget(self.search, 1)
        self.only_frag = QCheckBox("只看碎片")
        self.only_frag.stateChanged.connect(self._refresh_tree)
        fr.addWidget(self.only_frag)
        lv.addLayout(fr)
        self.tree = QTreeWidget()
        self.tree.setUniformRowHeights(True)
        self.tree.setHeaderHidden(True)
        self.tree.setColumnCount(1)
        self.tree.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.tree.currentItemChanged.connect(self._on_tree_sel)
        self.tree.itemDoubleClicked.connect(lambda *_: self.text_edit.setFocus())
        lv.addWidget(self.tree, 1)
        split.addWidget(left)

        right = QFrame()
        right.setObjectName("panel")
        rv = QVBoxLayout(right)
        rv.setContentsMargins(12, 10, 12, 10)
        rv.setSpacing(8)
        r1 = QHBoxLayout()
        r1.addWidget(QLabel("标题："))
        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("一句话概括这起事件（可留空）")
        r1.addWidget(self.title_edit, 2)
        r1.addWidget(QLabel("事件类型："))
        self.event_combo = QComboBox()
        self.event_combo.setEditable(True)
        self.event_combo.addItems(EVENT_PRESETS)
        r1.addWidget(self.event_combo, 1)
        rv.addLayout(r1)
        r1b = QHBoxLayout()
        r1b.addWidget(QLabel("简介："))
        self.summary_edit = QLineEdit()
        self.summary_edit.setPlaceholderText("≤100字：谁对谁、做了什么、结果如何（供检索/分类用，可留空后 AI 批量补）")
        r1b.addWidget(self.summary_edit, 1)
        rv.addLayout(r1b)
        r2 = QHBoxLayout()
        r2.addWidget(QLabel("备注："))
        self.note_edit = QLineEdit()
        self.note_edit.setPlaceholderText("出处 / 适用场景 / 备注，可空")
        r2.addWidget(self.note_edit, 1)
        self.frag_check = QCheckBox("标记为碎片（不完整）")
        self.frag_check.setToolTip("只做标记，方便筛选清理；不影响写章匹配时的完整性优先")
        r2.addWidget(self.frag_check)
        rv.addLayout(r2)
        rh = QHBoxLayout()
        rh.addWidget(QLabel("范例正文（完整事件，可直接编辑）："))
        self.len_label = QLabel("")
        self.len_label.setStyleSheet("color:%s;font-size:12px;" % T("#8a93a3"))
        rh.addStretch(1)
        rh.addWidget(self.len_label)
        rv.addLayout(rh)
        self.text_edit = QTextEdit()
        self.text_edit.setMinimumHeight(280)
        self.text_edit.setPlaceholderText(
            "从事件开始写到收束：\n"
            "打斗=起手—试探—吃亏/占先—变招—建立优势—胜负落地—收势；\n"
            "突破=铺垫与风险—临界—过程—成败与代价；\n"
            "谈判=落座试探—亮底牌—交锋—让步/谈崩—收束。")
        self.text_edit.textChanged.connect(self._update_len)
        rv.addWidget(self.text_edit, 1)
        r3 = QHBoxLayout()
        save = QPushButton("💾 保存修改")
        save.setObjectName("primary")
        save.clicked.connect(lambda: self._save(False))
        r3.addWidget(save)
        save_new = QPushButton("另存为新范例")
        save_new.clicked.connect(lambda: self._save(True))
        r3.addWidget(save_new)
        dele = QPushButton("删除选中")
        dele.setObjectName("danger")
        dele.clicked.connect(self._delete)
        r3.addWidget(dele)
        r3.addStretch(1)
        self.msg = QLabel("")
        self.msg.setStyleSheet("color:%s;font-size:12px;" % T("#8a93a3"))
        r3.addWidget(self.msg)
        rv.addLayout(r3)
        split.addWidget(right)
        split.setSizes([340, 760])
        lay.addWidget(split, 1)
        # 默认：有项目时看本项目（用户原有数据就在这），没项目时看全局
        if current_project()[1] is not None:
            self.scope_combo.setCurrentIndex(1)
        self.reload()

    @staticmethod
    def _chip(text):
        l = QLabel(text)
        l.setStyleSheet("background:%s;color:%s;border-radius:9px;padding:2px 9px;font-size:12px;"
                        % (T("#eef1f6"), T("#5b6470")))
        return l

    # ---------- 数据 ----------
    def _scope(self):
        return self.scope_combo.currentData() or SCOPE_GLOBAL

    def _is_global(self):
        return self._scope() == SCOPE_GLOBAL

    def _on_scope_changed(self, _i=None):
        self._cur_id = ""
        self._cur_raw_id = ""
        if not self._is_global() and current_project()[1] is None:
            self.msg.setText("本项目库需要先载入项目；当前可继续用「全局」库。")
        elif self._is_global():
            if not (ref_store.load().get("samples") or []):
                self.msg.setText("全局库还是空的：可在这里导入；已有项目库内容可切到「本项目」点"
                                 "「⇪ 复制本项目到全局」搬过来。")
            else:
                self.msg.setText("全局库：所有书共用，一键成书/新书直接可用。")
        else:
            _s, _p = current_project()
            if _p is not None and (getattr(_p, "story_ref_samples", None) or []) \
                    and not (ref_store.load().get("samples") or []):
                self.msg.setText("提示：想让一键成书/新书也直接用这些范例，点「⇪ 复制本项目到全局」。")
        self._refresh_tree()

    def _on_search_changed(self, _t=None):
        # 防抖：打字时不要每敲一个字就整树重建（库大时肉眼可见地卡）
        self._search_timer.start()

    def _data(self):
        if self._is_global():
            return None, None, [dict(s) for s in (ref_store.load().get("samples") or [])
                                if isinstance(s, dict)]
        store, project = current_project()
        if not project:
            return None, None, []
        return store, project, [dict(s) for s in
                                (getattr(project, "story_ref_samples", None) or [])
                                if isinstance(s, dict)]

    def _persist(self, store, project, samples):
        if self._is_global():
            ref_store.save(samples=samples)
            return
        project.story_ref_samples = samples
        store.save_project(project)

    def on_show(self):
        # 首次打开：若全局库还空、当前项目已有老范例，自动切到「本项目」——
        # 别让老用户以为数据不见了（之后用户手动切换过就不再干预）
        if not getattr(self, "_scope_touched", False):
            p = current_project()[1]
            if p is not None and (getattr(p, "story_ref_samples", None) or []
                                  or getattr(p, "story_ref_raw", None) or []) \
                    and not (ref_store.load().get("samples") or []):
                self.scope_combo.blockSignals(True)
                self.scope_combo.setCurrentIndex(1)
                self.scope_combo.blockSignals(False)
        self.reload()

    def reload(self):
        self._refresh_tree()

    def _raw_data(self):
        if self._is_global():
            return None, None, [dict(r) for r in (ref_store.load().get("raw") or [])
                                if isinstance(r, dict)]
        store, project = current_project()
        if not project:
            return None, None, []
        return store, project, [dict(s) for s in
                                (getattr(project, "story_ref_raw", None) or [])
                                if isinstance(s, dict)]

    def _persist_raw(self, store, project, items):
        if self._is_global():
            ref_store.save(raw=items)
            return
        project.story_ref_raw = items
        store.save_project(project)

    def _refresh_tree(self):
        # 只读一次项目/全局库：以前 _data + _raw_data 各读一次项目 JSON，
        # 素材库里放着整本小说时每次刷新要解析两遍几 MB，搜索框每敲一个字都卡。
        if self._is_global():
            _g = ref_store.load()
            store = project = None
            samples = [dict(s) for s in (_g.get("samples") or []) if isinstance(s, dict)]
            raws = [dict(r) for r in (_g.get("raw") or []) if isinstance(r, dict)]
        else:
            store, project = current_project()
            if project is None:
                samples, raws = [], []
            else:
                samples = [dict(s) for s in
                           (getattr(project, "story_ref_samples", None) or [])
                           if isinstance(s, dict)]
                raws = [dict(s) for s in
                        (getattr(project, "story_ref_raw", None) or [])
                        if isinstance(s, dict)]
        kw = self.search.text().strip().lower()
        only_frag = self.only_frag.isChecked()
        is_global = self._is_global()
        if is_global:
            root_name = "🌐 全局范例（所有书共用）"
            root_color = QColor("#2c6fd1")
            self.scope_badge.setText("🌐 全局库（跨项目共用）")
            self.scope_badge.setStyleSheet(
                "background:#e8f0fe;color:#2c6fd1;border-radius:9px;padding:3px 10px;"
                "font-size:12px;font-weight:700;")
            self.scope_combo.setItemText(0, "全局（跨项目·%d）" % len(samples))
        else:
            _ttl = (getattr(project, "title", "") or "未载入项目")[:12]
            root_name = "📁 本项目范例（仅《%s》）" % _ttl
            root_color = QColor("#1e7b45")
            self.scope_badge.setText("📁 本项目库（仅《%s》）" % _ttl)
            self.scope_badge.setStyleSheet(
                "background:#e6f4ea;color:#1e7b45;border-radius:9px;padding:3px 10px;"
                "font-size:12px;font-weight:700;")
            if project is not None:
                self.scope_combo.setItemText(1, "本项目（独立·%d）" % len(samples))
        shown = []
        for s in samples:
            ev = s.get("event") or "其他"
            hay = "%s %s %s %s %s" % (s.get("title") or "", s.get("note") or "",
                                      s.get("text") or "", ev, s.get("code") or "")
            if kw and kw not in hay.lower():
                continue
            if only_frag and s.get("flag") != "fragment":
                continue
            shown.append(s)
        # v1.142 3000+ 条时不再一次性建几千个 QTreeWidgetItem（会卡/崩）：
        # 列表最多 800 条，搜索或切库缩小范围；统计仍按全量。
        total_shown = len(shown)
        shown = shown[:800]
        self.tree.blockSignals(True)
        self.tree.clear()
        self._rows = []
        self._raw_rows = [r for r in raws
                          if not kw or kw in ("%s %s %s" % (r.get("title") or "",
                                                            r.get("source") or "",
                                                            r.get("text") or "")).lower()]
        root_ok = QTreeWidgetItem(["%s（%d）" % (root_name, total_shown)])
        root_ok.setFlags(Qt.ItemIsEnabled)
        f = root_ok.font(0)
        f.setBold(True)
        root_ok.setFont(0, f)
        root_ok.setForeground(0, root_color)
        root_ok.setToolTip(0, "全局库：所有书共用，一键成书/新书直接可用。"
                           if is_global else
                           "本项目库：只属于这本书；写章时与全局库一起匹配。")
        self.tree.addTopLevelItem(root_ok)
        import ref_taxonomy as _tax
        # 三级书架：一级（A 战斗冲突）→ 二级（A1 兵刃对决）→ 三级（A1a 剑对剑）→ 条目
        buckets = {}
        for s in shown:
            code = str(s.get("code") or "").strip() or _tax.code_for_event(s.get("event"))
            l1, l2, leaf = _tax.path_for_code(code)
            buckets.setdefault(l1, {}).setdefault(l2, []).append((code, leaf, s))
        for _c, cname, subs in _tax.CATEGORIES:
            l2map = buckets.get(cname) or {}
            total_l1 = sum(len(v) for v in l2map.values())
            if not total_l1:
                continue
            cnode = QTreeWidgetItem(["%s（%d）" % (cname, total_l1)])
            cnode.setFlags(Qt.ItemIsEnabled)
            f = cnode.font(0)
            f.setBold(True)
            cnode.setFont(0, f)
            root_ok.addChild(cnode)
            for _l2, l2name, _leaves in subs:
                rows = l2map.get(l2name) or []
                if not rows:
                    continue
                enode = QTreeWidgetItem(["%s（%d）" % (l2name, len(rows))])
                enode.setFlags(Qt.ItemIsEnabled)
                cnode.addChild(enode)
                rows.sort(key=lambda x: (x[0], x[1]))
                for code, leaf, s in rows:
                    title = s.get("title") or ""
                    prev = _text(s).replace("\n", " ")
                    label = "%s%s（%d字）" % (("【碎片】" if s.get("flag") == "fragment" else ""),
                                             title or (s.get("summary") or "")[:16] or prev[:16],
                                             len(_text(s)))
                    it = QTreeWidgetItem([label])
                    it.setData(0, Qt.UserRole, str(s.get("id") or ""))
                    it.setToolTip(0, "%s｜%s\n%s\n\n%s"
                                  % (code, leaf, (s.get("summary") or "（暂无简介）"),
                                     _text(s)[:200]))
                    enode.addChild(it)
                    self._rows.append(s)
        # v1.142 用户自定义类别（Z1/Z2…）单独挂架，不混进内置 A~H
        _static_names = {cname for _c, cname, _s in _tax.CATEGORIES}
        for cname, l2map in buckets.items():
            if cname in _static_names:
                continue
            total_l1 = sum(len(v) for v in l2map.values())
            cnode = QTreeWidgetItem(["＋%s（%d）" % (cname, total_l1)])
            cnode.setFlags(Qt.ItemIsEnabled)
            f = cnode.font(0)
            f.setBold(True)
            cnode.setFont(0, f)
            root_ok.addChild(cnode)
            for l2name, rows in l2map.items():
                enode = QTreeWidgetItem(["%s（%d）" % (l2name, len(rows))])
                enode.setFlags(Qt.ItemIsEnabled)
                cnode.addChild(enode)
                for code, leaf, s in sorted(rows, key=lambda x: (x[0], x[1])):
                    label = "%s%s（%d字）" % (
                        ("【碎片】" if s.get("flag") == "fragment" else ""),
                        s.get("title") or (s.get("summary") or "")[:16]
                        or _text(s).replace("\n", " ")[:16], len(_text(s)))
                    it = QTreeWidgetItem([label])
                    it.setData(0, Qt.UserRole, str(s.get("id") or ""))
                    it.setToolTip(0, "%s｜%s\n%s\n\n%s"
                                  % (code, leaf, s.get("summary") or "（暂无简介）",
                                     _text(s)[:200]))
                    enode.addChild(it)
                    self._rows.append(s)
        root_raw = QTreeWidgetItem(["📚 素材库·未整理（%s，%d）"
                                    % ("全局" if is_global else "本项目",
                                       len(self._raw_rows))])
        root_raw.setFlags(Qt.ItemIsEnabled)
        f = root_raw.font(0)
        f.setBold(True)
        root_raw.setFont(0, f)
        root_raw.setForeground(0, QColor("#5b6470"))
        self.tree.addTopLevelItem(root_raw)
        for r in self._raw_rows:
            done = int(r.get("split_done") or 0)
            total_p = int(r.get("split_total") or 0)
            if done and total_p > 0:
                pct = min(100, int(done * 100 / total_p))
                suffix = " · 已划 %d%%" % pct
            elif done:
                suffix = " · 已划一部分"
            else:
                suffix = ""
            it = QTreeWidgetItem(["%s（%d字%s）" % (r.get("title") or r.get("source") or "未命名",
                                                    len(r.get("text") or ""), suffix)])
            it.setData(0, Qt.UserRole, "raw:" + str(r.get("id") or ""))
            it.setToolTip(0, "整本素材，不参与写章；选中后点「划分素材」处理（会从上次断点继续）。")
            root_raw.addChild(it)
        if len(self._rows) + len(self._raw_rows) <= 220:
            self.tree.expandAll()
        else:
            # 库很大时默认只展开两个根，分类/事件组折叠——expandAll 几百上千项会明显卡
            root_ok.setExpanded(True)
            root_raw.setExpanded(True)
        self.tree.blockSignals(False)
        total = len(samples)
        frag = sum(1 for s in samples if s.get("flag") == "fragment")
        kinds = len({s.get("event") or "其他" for s in samples})
        self.chip_total.setText("%d 条 · %d 类" % (total, kinds))
        self.chip_ok.setText("%d 完整" % max(0, total - frag))
        self.chip_frag.setText("%d 碎片" % frag)
        if project is None and not self._is_global():
            self.msg.setText("请先载入项目，或切换到「全局」库。")
        elif total_shown > len(shown):
            self.msg.setText("共 %d 条，列表先显示前 %d 条（3000+ 条不再一次建满，避免卡顿）；"
                             "用上方搜索缩小范围。" % (total_shown, len(shown)))
        if self._cur_id:
            self._select_by_id(self._cur_id)

    def _select_by_id(self, sid):
        for it, _p in self._iter_tree_items():
            if it.data(0, Qt.UserRole) == sid:
                self.tree.setCurrentItem(it)
                return

    def _iter_tree_items(self):
        def walk(node):
            for i in range(node.childCount()):
                c = node.child(i)
                yield c, node
                for x, p in walk(c):
                    yield x, p
        for i in range(self.tree.topLevelItemCount()):
            t = self.tree.topLevelItem(i)
            yield t, None
            for x, p in walk(t):
                yield x, p

    def _on_tree_sel(self, cur, _prev):
        if not cur:
            return
        sid = cur.data(0, Qt.UserRole)
        if not sid:
            return
        if str(sid).startswith("raw:"):
            rid = str(sid)[4:]
            r = next((x for x in self._raw_rows if str(x.get("id")) == rid), None)
            if not r:
                return
            self._cur_raw_id = rid
            self._cur_id = ""
            self.title_edit.setText(r.get("title") or "")
            self.event_combo.setCurrentText("")
            self.note_edit.setText(r.get("source") or "")
            self.frag_check.setChecked(False)
            self.text_edit.setPlainText(r.get("text") or "")
            self._update_len()
            done = int(r.get("split_done") or 0)
            total_p = int(r.get("split_total") or 0)
            if done and total_p > 0:
                pct = min(100, int(done * 100 / total_p))
                tail = "已划分到 %d%%（第 %d/%d 段），再点「划分素材」会从断点继续。" % (pct, done, total_p)
            elif done:
                tail = "已划分过一部分，再点「划分素材」会从断点继续。"
            else:
                tail = "选中后点「划分素材」切成完整事件后再入库。"
            self.msg.setText("整本素材（不参与写章）：可直接改原文；" + tail)
            return
        self._cur_raw_id = ""
        s = next((x for x in self._rows if str(x.get("id")) == sid), None)
        if not s:
            return
        self._cur_id = sid
        self.title_edit.setText(s.get("title") or "")
        self.summary_edit.setText(s.get("summary") or "")
        self.event_combo.setCurrentText(s.get("event") or "")
        self.note_edit.setText(s.get("note") or "")
        self.frag_check.setChecked(s.get("flag") == "fragment")
        self.text_edit.setPlainText(_text(s))
        self._update_len()

    def _update_len(self):
        n = len(self.text_edit.toPlainText())
        self.len_label.setText("%d 字%s" % (n, "" if n >= 200 else "（太短，可能不是完整事件）"))

    def _new(self):
        self._cur_id = ""
        self._cur_raw_id = ""
        self.title_edit.clear()
        self.summary_edit.clear()
        self.event_combo.setCurrentText("")
        self.note_edit.clear()
        self.frag_check.setChecked(False)
        self.text_edit.clear()
        self.text_edit.setFocus()
        self.msg.setText("新建：填好后点「另存为新范例」。")

    def _save(self, as_new):
        store, project, samples = self._data()
        if not project and not self._is_global():
            self.msg.setText("本项目库需要先载入项目。")
            return
        body = self.text_edit.toPlainText().strip()
        if len(body) < 20:
            self.msg.setText("正文太短——请放一个完整事件。")
            return
        if self._cur_raw_id:
            _s2, _p2, raws = self._raw_data()
            for i, r in enumerate(raws):
                if str(r.get("id")) == self._cur_raw_id:
                    raws[i]["title"] = self.title_edit.text().strip() or r.get("title") or ""
                    raws[i]["source"] = self.note_edit.text().strip()
                    raws[i]["text"] = body
                    raws[i]["chars"] = len(body)
                    break
            self._persist_raw(_s2, _p2, raws)
            self._refresh_tree()
            self.msg.setText("素材原文已保存。")
            return
        import ref_taxonomy as _tax
        ev = self.event_combo.currentText().strip()
        row = {"text": body,
               "title": self.title_edit.text().strip()[:18],
               "summary": self.summary_edit.text().strip()[:160],
               "event": ev,
               "code": _tax.code_for_event(ev),
               "note": self.note_edit.text().strip(),
               "flag": "fragment" if self.frag_check.isChecked() else "",
               "used": 0}
        if as_new or not self._cur_id:
            row["id"] = uuid.uuid4().hex[:8]
            samples.append(row)
            self._persist(store, project, samples)
            self._cur_id = row["id"]
            self._refresh_tree()
            self.msg.setText("已新增 1 条。")
            log_fn("info", "事件范例新增 1 条（%s，%d 字）。" % (row["event"] or "未分类", len(body)))
            return
        for i, s in enumerate(samples):
            if str(s.get("id")) == self._cur_id:
                row["id"] = self._cur_id
                row["used"] = int(s.get("used", 0) or 0)
                samples[i] = row
                break
        self._persist(store, project, samples)
        self._refresh_tree()
        self.msg.setText("已保存修改。")

    def _selected_ids(self):
        ids = []
        for it in self.tree.selectedItems():
            sid = it.data(0, Qt.UserRole)
            if sid and not str(sid).startswith("raw:"):
                ids.append(str(sid))
        if not ids and self._cur_id:
            ids = [self._cur_id]
        return ids

    def _delete(self):
        ids = set(self._selected_ids())
        raw_ids = set()
        for it in self.tree.selectedItems():
            sid = str(it.data(0, Qt.UserRole) or "")
            if sid.startswith("raw:"):
                raw_ids.add(sid[4:])
        if not ids and not raw_ids:
            self.msg.setText("请先在左边选中要删除的条目。")
            return
        if raw_ids:
            _s3, _p3, raws = self._raw_data()
            keep_raw = [r for r in raws if str(r.get("id")) not in raw_ids]
            self._persist_raw(_s3, _p3, keep_raw)
        store, project, samples = self._data()
        keep = [s for s in samples if str(s.get("id")) not in ids]
        self._persist(store, project, keep)
        self._cur_id = ""
        self._cur_raw_id = ""
        self._new()
        self._refresh_tree()
        self.msg.setText("已删除：案例 %d 条、素材 %d 本。" % (len(samples) - len(keep), len(raw_ids)))
        log_fn("info", "事件范例删除 %d 条、素材 %d 本。" % (len(samples) - len(keep), len(raw_ids)))

    def _batch_delete(self):
        """v1.145 批量删除：按选中 / 全部碎片 / 一整个分类（一、二、三级）整批删。"""
        store, project, samples, _raws = self._load_both()
        if not project and not self._is_global():
            self.msg.setText("本项目库需要先载入项目，或切换到「全局」库。")
            return
        sel = set(self._selected_ids())

        def _eff(s):
            return str(s.get("code") or "").strip() or ref_taxonomy.code_for_event(
                s.get("event"))

        dlg = _BatchDeleteDialog(self, samples, sel)
        if dlg.exec() != QDialog.Accepted:
            return
        mode, key = dlg.chosen()
        ids = set()
        label = ""
        if mode == "sel":
            ids = sel
            label = "当前选中"
        elif mode == "frag":
            ids = {str(s.get("id")) for s in samples if s.get("flag") == "fragment"}
            label = "全部碎片"
        elif mode == "all":
            ids = {str(s.get("id")) for s in samples if str(s.get("id") or "")}
            label = "当前库全部案例"
        elif mode == "code" and key:
            lvl, code = key
            for s in samples:
                c = _eff(s)
                if lvl == "leaf":
                    hit = c == code
                elif lvl == "l2":
                    hit = c[:2] == code
                else:
                    hit = ref_taxonomy.path_for_code(c)[0] == code
                if hit:
                    ids.add(str(s.get("id")))
            label = "分类「%s」" % (code or "")
        ids = {x for x in ids if x}
        if not ids:
            QMessageBox.information(self, "提示", "这一项下面没有可删除的案例。")
            return
        if QMessageBox.question(
                self, "批量删除",
                "确定删除 %s 下的 %d 条案例？\n（只删「已整理案例」，整本素材不受影响；"
                "删除不可撤销。）" % (label, len(ids))) != QMessageBox.Yes:
            return
        keep = [s for s in samples if str(s.get("id") or "") not in ids]
        self._persist(store, project, keep)
        self._cur_id = ""
        self._new()
        self._refresh_tree()
        self.msg.setText("已批量删除 %d 条案例（%s）。" % (len(samples) - len(keep), label))
        log_fn("info", "事件范例批量删除 %d 条（%s）。" % (len(samples) - len(keep), label))

    # ---------- 导入 ----------
    def _merge(self, samples, items):
        have = {_text(s) for s in samples}
        added = skipped = 0
        for x in items:
            t = _text(x)
            if not t or t in have:
                skipped += 1
                continue
            have.add(t)
            samples.append(x)
            added += 1
        return added, skipped

    def _read(self, path):
        """读文本：先 UTF-8，失败再 GB18030（中文小说 txt 常见 GBK 编码）。"""
        for enc in ("utf-8-sig", "gb18030", "utf-16"):
            try:
                with open(path, "r", encoding=enc) as f:
                    return f.read()
            except (UnicodeDecodeError, UnicodeError):
                continue
            except Exception:
                return ""
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as f:
                return f.read()
        except Exception:
            return ""

    def _parse_any(self, path):
        raw = self._read(path)
        if not raw.strip():
            return [], "空文件"
        if path.lower().endswith(".json") or raw.lstrip()[:1] in "[{":
            try:
                data = json.loads(raw)
            except Exception:
                return [], "JSON 解析失败"
            if isinstance(data, dict):
                data = data.get("samples") or data.get("items") or []
            return _normalize(data if isinstance(data, list) else []), ""
        ev = self.event_combo.currentText().strip()
        return ([{"id": uuid.uuid4().hex[:8], "text": raw.strip(),
                  "note": os.path.basename(path), "event": ev,
                  "title": "", "flag": "", "used": 0}], "")

    def _import_files(self):
        store, project, samples = self._data()
        if not project and not self._is_global():
            self.msg.setText("本项目库需要先载入项目，或切换到「全局」库导入。")
            return
        paths, _ = QFileDialog.getOpenFileNames(
            self, "导入范例（JSON / TXT / MD，可多选）", "",
            "范例文件 (*.json *.txt *.md);;所有文件 (*.*)")
        if not paths:
            return
        items, bad = [], []
        for p in paths:
            got, errmsg = self._parse_any(p)
            if errmsg:
                bad.append("%s（%s）" % (os.path.basename(p), errmsg))
            items.extend(got)
        added, skipped = self._merge(samples, items)
        self._persist(store, project, samples)
        self._refresh_tree()
        msg = "导入完成：新增 %d 条，跳过重复/空 %d 条。" % (added, skipped)
        if bad:
            msg += " 未导入：" + "；".join(bad)
        self.msg.setText(msg)
        log_fn("info", msg)

    def _import_raw(self):
        """整本小说进「素材库（未整理）」——不切块、不参与写章。"""
        store, project, raws = self._raw_data()
        if not project and not self._is_global():
            self.msg.setText("本项目库需要先载入项目，或切换到「全局」库导入。")
            return
        paths, _ = QFileDialog.getOpenFileNames(
            self, "导入整本小说（txt / md，可多选）", "",
            "小说文本 (*.txt *.md);;所有文件 (*.*)")
        if not paths:
            return
        added = 0
        for p in paths:
            text = self._read(p).strip()
            if len(text) < 200:
                continue
            raws.append({"id": uuid.uuid4().hex[:8],
                         "title": os.path.splitext(os.path.basename(p))[0],
                         "source": os.path.basename(p),
                         "text": text, "chars": len(text),
                         "added": datetime.datetime.now().strftime("%Y-%m-%d"),
                         "split_done": 0, "split_total": 0})
            added += 1
        if not added:
            QMessageBox.information(self, "提示", "文件太短，没有导入。")
            return
        self._persist_raw(store, project, raws)
        self._refresh_tree()
        self.msg.setText("已导入 %d 本到素材库（未整理）。选中后点「划分素材」处理。" % added)
        log_fn("info", "整本小说素材导入 %d 本（不参与写章，待 AI 划分）。" % added)

    # ---------- AI ----------
    def _profile(self):
        # v1.139 API 统一放设置页「用途分工→事件范例库」；页面不再单独选 API
        return None

    def _load_both(self):
        """一次载入当前范围的案例+素材（同一份项目对象，避免两次读写互相覆盖）。"""
        if self._is_global():
            _g = ref_store.load()
            samples = [dict(s) for s in (_g.get("samples") or []) if isinstance(s, dict)]
            raws = [dict(r) for r in (_g.get("raw") or []) if isinstance(r, dict)]
            return None, None, samples, raws
        store, project = current_project()
        if project is None:
            return None, None, [], []
        samples = [dict(s) for s in (getattr(project, "story_ref_samples", None) or [])
                   if isinstance(s, dict)]
        raws = [dict(s) for s in (getattr(project, "story_ref_raw", None) or [])
                if isinstance(s, dict)]
        return store, project, samples, raws

    def _ai_split(self):
        store, project, samples, raws = self._load_both()
        if not project and not self._is_global():
            self.msg.setText("本项目库需要先载入项目，或切换到「全局」库。")
            return
        sel_raw = []
        for it in self.tree.selectedItems():
            sid = str(it.data(0, Qt.UserRole) or "")
            if sid.startswith("raw:"):
                sel_raw.append(sid[4:])
        chosen = [r for r in raws if str(r.get("id")) in set(sel_raw)] if sel_raw else raws
        if not chosen:
            QMessageBox.information(
                self, "素材库是空的",
                "请先用「导入整本小说…」把整本丢进素材库；选中某一本再点「划分素材」可只处理它。")
            return
        pending, finished = [], []
        for r in chosen:
            done, total = int(r.get("split_done") or 0), int(r.get("split_total") or 0)
            if total > 0 and done >= total:
                finished.append(r)
            else:
                pending.append(r)
        restart = False
        if not pending:
            if QMessageBox.question(
                    self, "已经划分过",
                    "选中的 %d 本素材都已经划分到末尾了。\n要从头重新划分一遍吗？"
                    "（已入库的案例不会动，重复的会自动跳过）" % len(finished)) != QMessageBox.Yes:
                return
            restart = True
            pending = finished
        tip = ("将处理 %d 本（共 %d 字）：用设置里「用途分工→事件范例库」指定的 API "
               "按完整事件判界，结果预览勾选后才入已整理区。\n"
               "块大小按所连模型上下文的一半自动定（拉不到上下文就用 102400 字一块），"
               "会尽量在章节标题处断开，跨章事件不再被腰斩。\n"
               "每划完一块会实时列出来；中途可暂停。API 报错也不会丢掉前面划出的结果，"
               "断点会保留，下次接着划。\n"
               "使用的 API：设置→用途分工→事件范例库（未选则跟随主AI决断）"
               % (len(pending), sum(len(r.get("text") or "") for r in pending)))
        if finished and len(finished) < len(chosen):
            tip += "\n（另有 %d 本已划到末尾，本次跳过）" % len(finished)
        if QMessageBox.question(self, "划分素材", tip + "\n继续？") != QMessageBox.Yes:
            return
        jobs = [(str(r.get("id")), r.get("title") or r.get("source") or "素材",
                 r.get("text") or "", 0 if restart else int(r.get("split_done") or 0))
                for r in pending]
        worker = _ExtractWorker(jobs, self._profile())
        dlg = _TaskDialog(self, "AI 划分完整事件",
                          "准备中…（先探测模型上下文长度，再按完整事件判界）",
                          worker, live=True)
        worker.start()
        dlg.exec()
        worker.wait(5000)
        self._last_worker = worker      # 线程结束后再释放，防「运行中被销毁」崩溃
        args = dlg.result_args()
        items, info, err = (args if args and len(args) == 3
                            else ([], {}, "划分线程异常结束（没有返回结果）"))
        # 先把断点落盘：暂停/半途/报错都保留进度，下次接着划
        info = info if isinstance(info, dict) else {}
        for r in raws:
            rec = info.get(str(r.get("id")))
            if not rec:
                continue
            r["split_done"] = int(rec.get("consumed") or 0)
            r["split_total"] = int(rec.get("total") or 0)
        if info:
            self._persist_raw(store, project, raws)
        if err and not items:
            self._refresh_tree()
            QMessageBox.warning(
                self, "划分失败（进度已保存）",
                "%s\n\n还没有划出可用事件。断点停在失败处，"
                "再点「划分素材」会从断点重试；已经处理过的块不会重来。" % err)
            return
        if err:
            # v1.139 报错不再丢弃已划结果：先让用户勾选入库，再提示可从断点继续
            QMessageBox.warning(
                self, "划分中断，已保留结果",
                "%s\n\n已经把出错前划出的 %d 条保住了，断点也存好了。\n"
                "你可以先勾选入库；之后再点「划分素材」会从断点继续。"
                % (err, len(items)))
        if not items:
            self._refresh_tree()
            self.msg.setText("没有划出新的完整事件（进度已保存，可稍后从断点继续）。")
            return
        chunk = next((int(v.get("chunk_chars") or 0) for v in info.values()), 0)
        ctx = next((v.get("ctx_chars") for v in info.values()), None)
        cd = _CandidateDialog(self, items)
        cd.setWindowTitle("AI 划分结果（本次 %d 条，勾选要入库的完整事件）" % len(items))
        if cd.exec() != QDialog.Accepted:
            self._refresh_tree()
            self.msg.setText("本次划出的 %d 条已保留在素材进度里，可再点「划分素材」继续。" % len(items))
            return
        picked = cd.selected()
        import ref_taxonomy as _tax
        for it in picked:
            it.pop("_src", None)
            it.pop("chars", None)
            it["id"] = uuid.uuid4().hex[:8]
            it["title"] = it.get("note") or ""
            it["summary"] = str(it.get("summary") or "").strip()[:160]
            it["code"] = _tax.code_for_event(it.get("event"))
            it["flag"] = ""
            it["used"] = 0
        added, skipped = self._merge(samples, picked)
        self._persist(store, project, samples)
        self._refresh_tree()
        extra = ""
        if chunk:
            extra = "；单块约 %d 字%s" % (chunk, "（模型上下文约 %d 字）" % ctx if ctx else "（没探测到上下文，用默认 102400）")
        self.msg.setText("AI 划分入库：新增 %d 条（跳过重复 %d 条）%s。" % (added, skipped, extra))
        log_fn("info", "AI 智能划分入库 %d 条（候选 %d 条）%s。" % (added, len(items), extra))

    def _ai_classify(self):
        store, project, samples, _raws = self._load_both()
        if not project and not self._is_global():
            self.msg.setText("本项目库需要先载入项目，或切换到「全局」库。")
            return
        if not samples:
            QMessageBox.information(self, "提示", "范例库是空的。")
            return
        sel = self._selected_ids()
        sel_items = [x for x in samples if str(x.get("id")) in set(sel)]
        dlg = _ClassifyDialog(self, samples, sel_items)
        if dlg.exec() != QDialog.Accepted:
            return
        picked = getattr(dlg, "_applied", [])
        if not picked:
            return
        by_id = {r["id"]: r for r in picked}
        changed = 0
        for i, s in enumerate(samples):
            r = by_id.get(str(s.get("id")))
            if not r:
                continue
            s = dict(s)
            s["event"] = r.get("event") or s.get("event") or "其他"
            if r.get("title"):
                s["title"] = r["title"]
            s["flag"] = "fragment" if r.get("quality") == "fragment" else ""
            if r.get("code"):
                s["code"] = r["code"]
            samples[i] = s
            changed += 1
        self._persist(store, project, samples)
        self._refresh_tree()
        self.msg.setText("已应用 %d 条的 AI 分类结果。" % changed)
        log_fn("info", "AI 分类整理应用 %d 条（按完整事件/碎片标记）。" % changed)

    # ---------- 联网 / 导出 ----------
    def _web_find(self):
        """库内找不到同类时，联网检索真实小说片段（只收有明确出处的，不编造）。"""
        from PySide6.QtWidgets import QInputDialog
        import web_search
        store, project, samples = self._data()
        if not project and not self._is_global():
            self.msg.setText("本项目库需要先载入项目，或切换到「全局」库。")
            return
        ev = self.event_combo.currentText().strip() or "事件"
        kw, ok = QInputDialog.getText(
            self, "联网找范例",
            "要写的这类事件（如：剑斗对决 长街 枪）：\n"
            "只接受明确出自真实小说的片段；搜不到就换关键词，不要编造。",
            text=ev)
        if not ok or not kw.strip():
            return
        try:
            results = web_search.search(kw.strip() + " 小说 原文 片段", max_results=8)
        except Exception as e:
            QMessageBox.warning(self, "搜索失败", str(e))
            return
        if not results:
            QMessageBox.information(self, "提示", "没有搜到可用结果，换个关键词试试。")
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("联网检索结果（只导入明确出处的片段）")
        dlg.resize(900, 560)
        l = QVBoxLayout(dlg)
        tip = QLabel("下面是检索到的网页摘要。**不是所有摘要都是小说原文**——"
                     "请点开链接确认是完整事件、且出自明确的小说，再勾选导入；"
                     "导入后可在右侧编辑全文。禁止用模型改写/编造。")
        tip.setWordWrap(True)
        l.addWidget(tip)
        t = QTableWidget(len(results), 4)
        t.setHorizontalHeaderLabels(["", "标题", "来源", "摘要"])
        t.verticalHeader().setVisible(False)
        t.setEditTriggers(QAbstractItemView.NoEditTriggers)
        t.setColumnWidth(0, 30)
        t.setColumnWidth(1, 240)
        t.setColumnWidth(2, 220)
        t.horizontalHeader().setStretchLastSection(True)
        for i, r in enumerate(results):
            c = QTableWidgetItem("")
            c.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            c.setCheckState(Qt.Unchecked)
            t.setItem(i, 0, c)
            t.setItem(i, 1, QTableWidgetItem(str(r.get("title") or "")))
            t.setItem(i, 2, QTableWidgetItem(str(r.get("url") or "")))
            t.setItem(i, 3, QTableWidgetItem(str(r.get("snippet") or "")[:200]))
        l.addWidget(t, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("导入勾选（作为待编辑素材）")
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        l.addWidget(bb)
        if dlg.exec() != QDialog.Accepted:
            return
        picked = [results[i] for i in range(t.rowCount())
                  if t.item(i, 0).checkState() == Qt.Checked]
        if not picked:
            return
        import ref_taxonomy as _tax
        added = 0
        for r in picked:
            body = str(r.get("snippet") or "").strip()
            if len(body) < 40:
                continue
            samples.append({"id": uuid.uuid4().hex[:8], "text": body,
                            "title": (str(r.get("title") or "")[:18] or ev),
                            "event": ev, "code": _tax.code_for_event(ev),
                            "note": "来源：%s %s" % (r.get("title") or "", r.get("url") or ""),
                            "flag": "fragment", "used": 0})
            added += 1
        self._persist(store, project, samples)
        self._refresh_tree()
        self.msg.setText("已导入 %d 条检索结果（标记为碎片，请核对出处并补全全文后取消标记）。" % added)
        log_fn("info", "联网找范例：导入 %d 条待核对片段。" % added)

    def _edit_class_rules(self):
        dlg = _RulesDialog(self, str((ref_store.load() or {}).get("rules") or ""))
        if dlg.exec() != QDialog.Accepted:
            return
        ref_store.save(rules=dlg.text())
        self.msg.setText("分类要求已保存；下次「AI 分类整理」按它执行。")

    def _add_custom_category(self):
        dlg = _CategoryDialog(self)
        if dlg.exec() != QDialog.Accepted:
            return
        try:
            row = ref_taxonomy.add_custom(dlg.l1.text(), dlg.l2.text(),
                                          dlg.ev.text(), dlg.desc.text())
        except Exception as e:      # noqa: BLE001
            QMessageBox.warning(self, "添加失败", str(e))
            return
        if self.event_combo.findText(row["event"]) < 0:
            self.event_combo.addItem(row["event"])
        self._refresh_tree()
        self.msg.setText("已添加自定义类别：%s（%s）" % (row["event"], row["code"]))

    def _summarize_missing(self):
        """给没有简介的案例批量补 ≤100 字简介（用户自导/旧库都没有）。"""
        store, project, samples, _raws = self._load_both()
        if not project and not self._is_global():
            self.msg.setText("本项目库需要先载入项目，或切换到「全局」库。")
            return
        missing = [s for s in samples if not str(s.get("summary") or "").strip()]
        sel = set(self._selected_ids())
        if sel:
            missing = [s for s in missing if str(s.get("id")) in sel]
        if not missing:
            QMessageBox.information(self, "提示",
                                    "选中范围内没有缺简介的案例。" if sel else "库里所有案例都已有简介。")
            return
        if QMessageBox.question(
                self, "批量补简介",
                "将为 %d 条缺简介的案例生成 ≤100 字简介。\n"
                "每批 12 条，只发原文首尾（省 token）；可随时暂停，已生成的会保留。\n"
                "使用的 API：设置→用途分工→事件范例库（未选跟随主AI决断）\n继续？"
                % len(missing)) != QMessageBox.Yes:
            return
        worker = _SummarizeWorker([dict(s) for s in missing], None)
        dlg = _TaskDialog(self, "批量生成简介", "正在生成简介…", worker,
                          pause_text="暂停（保留已生成）")
        worker.start()
        dlg.exec()
        worker.wait(5000)
        self._last_worker = worker
        args = dlg.result_args() or ([], "线程异常结束")
        rows, err = (args[0], args[1]) if len(args) >= 2 else ([], "线程异常结束")
        if err:
            QMessageBox.warning(self, "生成失败", err)
            return
        by_id = {str(r.get("id")): str(r.get("summary") or "").strip()
                 for r in (rows or []) if isinstance(r, dict)}
        n = 0
        for i, s in enumerate(samples):
            sm = by_id.get(str(s.get("id") or ""))
            if sm and not str(s.get("summary") or "").strip():
                s = dict(s)
                s["summary"] = sm[:160]
                samples[i] = s
                n += 1
        self._persist(store, project, samples)
        self._refresh_tree()
        self.msg.setText("已补 %d 条简介%s。" % (n, "（其余未返回，可再点一次补）"
                                                if n < len(missing) else ""))
        log_fn("info", "事件范例批量补简介 %d/%d 条。" % (n, len(missing)))

    def _copy_to_global(self):
        """把当前项目库的案例/素材复制进全局库（跨项目复用，免去每本书重导）。"""
        _store, project = current_project()
        if not project:
            QMessageBox.information(self, "提示", "没有载入项目。")
            return
        if QMessageBox.question(
                self, "复制到全局库",
                "把当前项目《%s》的案例与整本素材复制进「全局库」？\n"
                "全局库所有项目共用；内容相同的条目会自动跳过。"
                % (project.title or "项目")) != QMessageBox.Yes:
            return
        glob = ref_store.load()
        gs = [dict(x) for x in (glob.get("samples") or []) if isinstance(x, dict)]
        gr = [dict(x) for x in (glob.get("raw") or []) if isinstance(x, dict)]
        have_s = {_text(x) for x in gs}
        have_r = {str(x.get("text") or "") for x in gr}
        add_s = add_r = 0
        for s in (getattr(project, "story_ref_samples", None) or []):
            if isinstance(s, dict) and _text(s) and _text(s) not in have_s:
                row = dict(s)
                row["id"] = uuid.uuid4().hex[:8]
                gs.append(row)
                have_s.add(_text(s))
                add_s += 1
        for r in (getattr(project, "story_ref_raw", None) or []):
            if isinstance(r, dict) and str(r.get("text") or "") \
                    and str(r.get("text") or "") not in have_r:
                row = dict(r)
                row["id"] = uuid.uuid4().hex[:8]
                gr.append(row)
                have_r.add(str(r.get("text") or ""))
                add_r += 1
        ref_store.save(samples=gs, raw=gr)
        if self._is_global():
            self._refresh_tree()
        self.msg.setText("已复制到全局库：案例 %d 条、素材 %d 本（重复已跳过）。"
                         % (add_s, add_r))
        log_fn("info", "事件范例复制到全局库：案例 %d 条、素材 %d 本。" % (add_s, add_r))

    def _export(self):
        store, project, samples = self._data()
        if not project and not self._is_global():
            self.msg.setText("本项目库需要先载入项目，或切换到「全局」库。")
            return
        ids = set(self._selected_ids())
        if not samples:
            QMessageBox.information(self, "提示", "没有可导出的范例。")
            return
        dlg = _ExportDialog(self, len(samples), len(ids))
        if dlg.exec() != QDialog.Accepted:
            return
        scope, mode = dlg.chosen()
        chosen = [s for s in samples if str(s.get("id")) in ids] if scope == "sel" else samples
        if not chosen:
            QMessageBox.information(self, "提示", "没有可导出的范例。")
            return
        base_title = (project.title if project else "全局范例库") or "全局范例库"
        title = re.sub(r"[\\/:*?\"<>|]+", "_", base_title)
        # 每条单独文件：选目录后逐条写；合并：选文件
        if mode in ("json_dir", "txt_dir"):
            folder = QFileDialog.getExistingDirectory(self, "选择导出目录（每条一个文件）")
            if not folder:
                return
            ext = "json" if mode == "json_dir" else "txt"
            ok_n = 0
            for i, s in enumerate(chosen, 1):
                ev = re.sub(r"[\\/:*?\"<>|]+", "_", str(s.get("event") or "未分类"))
                ti = re.sub(r"[\\/:*?\"<>|]+", "_", str(s.get("title") or "").strip())
                name = "%02d_%s%s.%s" % (i, ev, ("_" + ti) if ti else "", ext)
                path = os.path.join(folder, name)
                try:
                    if ext == "json":
                        payload = {"kind": "xinghuobi_ref_samples", "version": 1,
                                   "project": base_title,
                                   "exported_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
                                   "samples": [s]}
                        with open(path, "w", encoding="utf-8") as f:
                            json.dump(payload, f, ensure_ascii=False, indent=1)
                    else:
                        with open(path, "w", encoding="utf-8") as f:
                            f.write(_text(s))
                    ok_n += 1
                except Exception as e:      # noqa: BLE001
                    QMessageBox.warning(self, "导出失败", "%s：%s" % (name, e))
                    break
            self.msg.setText("已导出 %d 条到 %s（每条一个 %s 文件）"
                             % (ok_n, folder, ext.upper()))
            log_fn("info", "事件范例分开导出 %d 条：%s" % (ok_n, folder))
            return
        ext = "json" if mode == "json" else "txt"
        default = "%s_事件范例_%s.%s" % (title, datetime.date.today().strftime("%Y%m%d"), ext)
        path, _flt = QFileDialog.getSaveFileName(
            self, "导出范例（%d 条）" % len(chosen), default,
            "JSON (*.json);;文本 (*.txt)")
        if not path:
            return
        if not path.lower().endswith("." + ext):
            path += "." + ext
        try:
            if ext == "txt":
                blocks = []
                for i, s in enumerate(chosen, 1):
                    head = ["范例%d" % i]
                    for key, lab in (("event", "事件类型"), ("title", "标题"),
                                     ("code", "分类号"), ("note", "备注")):
                        if s.get(key):
                            head.append("%s：%s" % (lab, s[key]))
                    head.append("字数：%d" % len(_text(s)))
                    blocks.append("### " + "｜".join(head) + "\n\n" + _text(s))
                with open(path, "w", encoding="utf-8") as f:
                    f.write("\n\n----------\n\n".join(blocks))
            else:
                payload = {"kind": "xinghuobi_ref_samples", "version": 1,
                           "project": base_title,
                           "exported_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
                           "samples": chosen}
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False, indent=1)
        except Exception as e:
            QMessageBox.warning(self, "导出失败", str(e))
            return
        self.msg.setText("已导出 %d 条到 %s" % (len(chosen), os.path.basename(path)))
        log_fn("info", "导出事件范例 %d 条：%s" % (len(chosen), path))
