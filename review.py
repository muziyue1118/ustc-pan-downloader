"""Batch review for an immutable download preview. No filesystem or network I/O."""
from __future__ import annotations

from datetime import datetime
from html import escape

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt, QTimer
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QAbstractItemView, QButtonGroup, QDialog, QFrame, QHeaderView, QHBoxLayout,
    QLabel, QLineEdit, QMenu, QMessageBox, QPushButton, QSizePolicy, QTableView,
    QVBoxLayout, QWidget,
)

from models import Plan


_ACTIONS = {"skip": "跳过", "copy": "另存副本", "overwrite": "覆盖本地"}
_COLORS = {"skip": "#64748b", "copy": "#1d4ed8", "overwrite": "#bc3328"}
_STYLES = """
QDialog#DownloadReview {background:#ffffff;}
QDialog#DownloadReview QLabel {color:#17243b;font-size:13px;background:transparent;}
QDialog#DownloadReview QLabel#ReviewTitle {font-weight:700;font-size:21px;}
QDialog#DownloadReview QLabel#ReviewSecondary {color:#64748b;}
QDialog#DownloadReview QLabel#ReviewTotal {font-weight:600;font-size:15px;}
QDialog#DownloadReview QLabel#ReviewNote {font-size:12px;color:#64748b;}
QDialog#DownloadReview QLabel#ReviewScope {font-weight:600;color:#334155;}
QDialog#DownloadReview QPushButton {
    color:#334155;background:white;border:1px solid #d9e0eb;
    border-radius:7px;padding:0 14px; min-height:32px; font-size:13px;
}
QDialog#DownloadReview QPushButton:hover {background:#eff6ff;border-color:#b3cdf9;color:#1d4ed8;}
QDialog#DownloadReview QPushButton:focus {border-color:#80acf8;}
QDialog#DownloadReview QPushButton:disabled {color:#98a5b7;background:#f8fafc;}
QDialog#DownloadReview QPushButton#ReviewDanger {color:#b42318;}
QDialog#DownloadReview QPushButton#ReviewDanger:hover {background:#fef2f2;border-color:#f6c5c1;}
QDialog#DownloadReview QPushButton#ReviewDanger:disabled {color:#a5acb4;}
QDialog#DownloadReview QPushButton#ReviewPrimary {
    background:#2563eb;border-color:#2563eb;color:white;font-weight:600;
    padding:0 21px;min-height:36px;
}
QDialog#DownloadReview QPushButton#ReviewPrimary:hover {background:#1d4ed8;}
QDialog#DownloadReview QPushButton#ReviewPrimary:disabled {background:#93b5ef;}
QDialog#DownloadReview QPushButton#ReviewClear {border:none;color:#2563eb;background:transparent;padding:0 6px;}
QDialog#DownloadReview QPushButton#ReviewClear:hover {background:#eaf1ff;}
QDialog#DownloadReview QPushButton#ReviewTab {
    color:#475569;background:transparent;border:1px solid transparent;
    padding:0 9px;min-height:32px;
}
QDialog#DownloadReview QPushButton#ReviewTab:hover {background:#f1f5f9;}
QDialog#DownloadReview QPushButton#ReviewTab:checked {
    background:#eaf1ff;color:#1d4ed8;font-weight:600;
}
QDialog#DownloadReview QPushButton#ReviewTab:disabled {color:#94a3b8;}
QDialog#DownloadReview QLineEdit#ReviewSearch {
    border-radius:7px; border:1px solid #d9e0eb; background:white; color:#17243b;
    padding:0 10px; min-height:32px; font-size:13px;
}
QDialog#DownloadReview QLineEdit#ReviewSearch:focus {border-color:#80acf8;}
QDialog#DownloadReview QFrame#ReviewList {border:1px solid #dfe6ef; border-radius:8px;}
QDialog#DownloadReview QTableView#ReviewTable {
    border:none;background:#fff;alternate-background-color:#f9fafc;color:#17243b;
    selection-background-color:#e3edff;selection-color:#152e66;font-size:13px;
}
QDialog#DownloadReview QTableView#ReviewTable::item {padding-left:8px;border:0;}
QDialog#DownloadReview QTableView#ReviewTable::item:hover {background:#eff5ff;}
QDialog#DownloadReview QHeaderView::section {
    background:#f3f6fb;color:#55687f;border:none;border-bottom:1px solid #e6edf5;
    font-size:12px;font-weight:600;padding-left:10px;
}
QDialog#DownloadReview QWidget#ReviewToolbar {background:#f5f7fb;border-radius:8px;}
QDialog#DownloadReview QMenu {background:white; color:#17243b; padding:4px; border:1px solid #dce5f0;}
QDialog#DownloadReview QMenu::item {padding:7px 20px;}
QDialog#DownloadReview QMenu::item:selected {background:#e3edff;color:#17243b;}
"""


def _amount(n: int) -> str:
    v = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if v < 1000:
            return f"{v:.0f} B" if unit == "B" else f"{v:.1f} {unit}"
        v /= 1000
    return f"{v:.1f} PB"


def _date(seconds) -> str:
    try:
        return datetime.fromtimestamp(seconds).strftime("%Y-%m-%d %H:%M") if seconds else "时间未知"
    except (ValueError, TypeError, OSError, OverflowError):
        return "时间未知"


def _details(entry) -> str:
    if entry is None:
        return "—"
    size = getattr(entry, "size", None)
    return (_amount(size) if size is not None else "大小未知") + "\n" + _date(getattr(entry, "mtime", 0))


def _label(text="", name=""):
    w = QLabel()
    w.setTextFormat(Qt.TextFormat.PlainText)
    w.setText(text)
    w.setObjectName(name)
    return w


def _button(label, name="", slot=None):
    btn = QPushButton(label)
    btn.setAutoDefault(False)
    btn.setObjectName(name)
    btn.setCursor(Qt.CursorShape.PointingHandCursor)
    if slot is not None:
        btn.clicked.connect(slot)
    return btn


class _Rows(QAbstractTableModel):
    """Only format metadata for visible rows, even for entire libraries."""

    _headers = {
        "conflicts": ("库内路径", "本地文件", "云端文件", "处理方式"),
        "missing": ("库内路径", "云端大小", "云端修改时间"),
        "same": ("库内路径", "文件大小", "云端修改时间"),
        "errors": ("无法处理的路径", "原因"),
        "dirs": ("库内目录", "云端修改时间"),
    }

    def __init__(self, plan, parent):
        super().__init__(parent)
        self.plan = plan
        self.group = "conflicts"
        self.paths = []
        self.actions = dict.fromkeys(plan.conflicts, "skip")

    def refresh(self, group, paths):
        self.beginResetModel()
        self.group = group
        self.paths = paths
        self.endResetModel()

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.paths)

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self._headers[self.group])

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            headers = self._headers[self.group]
            if 0 <= section < len(headers):
                return headers[section]
        return None

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        row, col = index.row(), index.column()
        if not index.isValid() or not 0 <= row < len(self.paths):
            return None
        p = self.paths[row]
        group, plan = self.group, self.plan
        if role == Qt.ItemDataRole.ForegroundRole:
            if group == "conflicts" and col == 3:
                return QColor(_COLORS[self.actions[p]])
            if group == "errors" and col:
                return QColor("#b42318")
            return None
        if role == Qt.ItemDataRole.ToolTipRole:
            # QLabel/Qt tooltips can autodetect HTML. Always escape cloud path text.
            msg = p or "资料库根目录"
            if group == "errors":
                msg += "\n" + str(plan.errors[p])
            elif group == "conflicts" and col == 3:
                msg = "点击可修改此文件的处理方式"
            return '<span style="white-space:pre-wrap">' + escape(msg) + "</span>"
        if role != Qt.ItemDataRole.DisplayRole:
            return None
        if col == 0:
            return p or "资料库根目录"
        if group == "errors":
            return str(plan.errors[p])
        if group == "dirs":
            return _date(plan.snapshot.dirs.get(p))
        item = plan.snapshot.files.get(p)
        if group == "conflicts":
            if col == 3:
                return _ACTIONS[self.actions[p]] + "  ∨"
            return _details(plan.conflicts[p] if col == 1 else item)
        if item:
            return _amount(item.size) if col == 1 else _date(item.mtime)
        return "—"


class Review(QDialog):
    """Edit proposed actions locally. Commit them only after confirmation."""

    def __init__(self, plan: Plan, parent=None):
        super().__init__(parent)
        self.plan = plan
        self.setObjectName("DownloadReview")
        self.setWindowTitle("下载前核对")
        self.setStyleSheet(_STYLES)
        self.setMinimumSize(800, 500)
        self.resize(966, 635)
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        snap = plan.snapshot
        groups = {
            "conflicts": ("同名冲突", list(plan.conflicts)),
            "errors": ("无法处理", list(plan.errors)),
            "missing": ("新增", plan.missing),
            "same": ("相同", plan.same),
            "dirs": ("目录", [p for p in snap.dirs if p]),
        }
        self.sources = {k: paths for k, (_, paths) in groups.items()}
        self.group = next((g for g, rows in self.sources.items() if rows), "dirs")
        self.stats = {"skip": len(plan.conflicts), "copy": 0, "overwrite": 0}
        self.bytes = sum(snap.files[p].size for p in plan.missing)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(22, 19, 22, 18)
        outer.setSpacing(12)
        head = QHBoxLayout()
        head.addWidget(_label("下载前核对", "ReviewTitle"))
        head.addSpacing(7)
        self.repo = _label("", "ReviewSecondary")
        self.repo.setToolTip(f"<span>{escape(snap.repo.name)}</span>")
        self.repo.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        head.addWidget(self.repo, 1)
        head.addWidget(_label(
            f"{len(snap.files):,} 个文件   ·   {len(self.sources['dirs']):,} 个目录", "ReviewSecondary"
        ))
        outer.addLayout(head)
        root = QHBoxLayout()
        root.addWidget(_label("本地位置", "ReviewSecondary"))
        self.target = _label()
        self.target.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.target.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.target.setToolTip(f"<span>{escape(plan.root)}</span>")
        root.addWidget(self.target, 1)
        outer.addLayout(root)

        self.tabs = {}
        tab_bar = QHBoxLayout()
        tab_bar.setSpacing(2)
        self.group_buttons = QButtonGroup(self)
        for key, (name, rows) in groups.items():
            if key == "errors" and not rows:
                continue
            btn = _button(f"{name}  {len(rows):,}", "ReviewTab")
            btn.setCheckable(True)
            btn.setChecked(key == self.group)
            btn.setEnabled(bool(rows) or key == self.group)
            btn.clicked.connect(lambda _, k=key: self._select_tab(k))
            self.tabs[key] = btn
            self.group_buttons.addButton(btn)
            tab_bar.addWidget(btn)
        tab_bar.addStretch()
        self.search = QLineEdit()
        self.search.setObjectName("ReviewSearch")
        self.search.setPlaceholderText("筛选当前列表")
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(135)
        self.search.setMaximumWidth(245)
        self.search.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.search_timer = QTimer(self)
        self.search_timer.setSingleShot(True)
        self.search_timer.setInterval(140)
        self.search_timer.timeout.connect(self._filter)
        self.search.textChanged.connect(self._pending_filter)
        self.search.returnPressed.connect(self._filter)
        tab_bar.addWidget(self.search, 3)
        outer.addLayout(tab_bar)

        self.bar = QWidget()
        self.bar.setObjectName("ReviewToolbar")
        row = QHBoxLayout(self.bar)
        row.setContentsMargins(12, 8, 9, 8)
        row.setSpacing(8)
        self.scope = _label("", "ReviewScope")
        row.addWidget(self.scope)
        self.clear = _button("取消选择", "ReviewClear", lambda: self.table.clearSelection())
        row.addWidget(self.clear)
        row.addStretch()
        self.buttons = {}
        for key, title in _ACTIONS.items():
            btn = _button(title, "ReviewDanger" if key == "overwrite" else "")
            btn.clicked.connect(lambda _, k=key: self._batch(k))
            row.addWidget(btn)
            self.buttons[key] = btn
        self.buttons["copy"].setToolTip("保留本地文件，将云端版本另存为新文件")
        self.buttons["skip"].setToolTip("保留本地文件，跳过对应云端文件")
        self.buttons["overwrite"].setToolTip("用云端版本替换已确认的本地文件")
        outer.addWidget(self.bar)

        panel = QFrame()
        panel.setObjectName("ReviewList")
        holder = QVBoxLayout(panel)
        holder.setSpacing(0)
        holder.setContentsMargins(4, 4, 4, 4)
        self.table = QTableView()
        self.table.setObjectName("ReviewTable")
        self.model = _Rows(plan, self.table)
        self.table.setModel(self.model)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setTextElideMode(Qt.TextElideMode.ElideMiddle)
        self.table.setShowGrid(False)
        self.table.setAlternatingRowColors(True)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setFixedHeight(33)
        self.table.horizontalHeader().setDefaultAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        self.table.selectionModel().selectionChanged.connect(self._refresh_scope)
        self.table.clicked.connect(self._cell_menu)
        holder.addWidget(self.table)
        self.blank = _label("", "ReviewSecondary")
        self.blank.setAlignment(Qt.AlignmentFlag.AlignCenter)
        holder.addWidget(self.blank, 1)
        outer.addWidget(panel, 1)
        self.tip = _label("", "ReviewSecondary")
        self.tip.setWordWrap(True)
        outer.addWidget(self.tip)

        footer = QHBoxLayout()
        footer.setSpacing(10)
        total = QVBoxLayout()
        total.setSpacing(3)
        self.total = _label("", "ReviewTotal")
        self.note = _label("", "ReviewNote")
        total.addWidget(self.total)
        total.addWidget(self.note)
        footer.addLayout(total, 1)
        cancel = _button("取消", slot=self.reject)
        cancel.setMinimumHeight(38)
        self.start = _button("开始下载", "ReviewPrimary", self.accept)
        footer.addWidget(cancel)
        footer.addWidget(self.start)
        outer.addLayout(footer)
        self._select_tab(self.group)
        self._totals()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "target"):
            self.target.setText(self.target.fontMetrics().elidedText(
                self.plan.root, Qt.TextElideMode.ElideMiddle, self.width() - 132
            ))
            self.repo.setText(self.repo.fontMetrics().elidedText(
                self.plan.snapshot.repo.name, Qt.TextElideMode.ElideMiddle, self.width() - 476
            ))

    def _select_tab(self, key):
        self.group = key
        self.search.clear()
        self.bar.setVisible(key == "conflicts")
        self.tip.setText({
            "conflicts": "默认跳过冲突。选中多行可批量处理，也可点击每行的处理方式。另存副本会保留本地原件。",
            "errors": "以下项目将跳过。将鼠标悬停在行上查看完整原因，处理问题后重新核对。",
            "missing": "这些文件在本地尚不存在。下载后将校验文件内容。",
            "same": "本地文件与云端内容一致，下载时会自动跳过。",
            "dirs": "保留目录结构，包括空目录。已有目录中的其他本地文件不会被删除。",
        }[key])
        self._filter()

    def _pending_filter(self):
        self.bar.setEnabled(False)
        self.search_timer.start()

    def _filter(self):
        self.search_timer.stop()
        key = self.group
        paths = self.sources[key]
        query = self.search.text().strip().casefold()
        if query:
            paths = [p for p in paths if query in p.casefold()]
        self.model.refresh(key, paths)
        self.table.setVisible(bool(paths))
        self.blank.setVisible(not paths)
        self.blank.setText("没有匹配的路径" if query else "没有子目录，可直接核对保存位置")
        self.table.verticalHeader().setDefaultSectionSize(55 if key == "conflicts" else 38)
        h = self.table.horizontalHeader()
        h.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        widths = {"conflicts": [158, 158, 115], "missing": [122, 180],
                  "same": [122, 180], "dirs": [180], "errors": [335]}
        for col, width in enumerate(widths[key], start=1):
            h.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
            self.table.setColumnWidth(col, width)
        self.table.scrollToTop()
        self._refresh_scope()

    def _refresh_scope(self):
        if self.group != "conflicts":
            return
        n = sum(r.height() for r in self.table.selectionModel().selection())
        count = len(self.model.paths)
        if n:
            text = f"应用于选中的 {n:,} 项"
        elif self.search.text().strip():
            text = f"应用于筛选出的 {count:,} 项"
        else:
            text = f"应用于全部 {count:,} 项"
        self.scope.setText(text)
        self.clear.setVisible(bool(n))
        self.bar.setEnabled(bool(count) and not self.search_timer.isActive())

    def _batch(self, action):
        if self.group != "conflicts" or self.search_timer.isActive():
            return
        selection = self.table.selectionModel().selection()
        rows = (i for span in selection for i in range(span.top(), span.bottom() + 1)) \
            if selection else range(len(self.model.paths))
        self._apply(rows, action)

    def _cell_menu(self, index):
        if self.group != "conflicts" or index.column() != 3 or self.search_timer.isActive():
            return
        row = index.row()
        p = self.model.paths[row]
        menu = QMenu(self)
        options = {}
        for code, label in _ACTIONS.items():
            act = menu.addAction(label)
            act.setCheckable(True)
            act.setChecked(code == self.model.actions[p])
            options[act] = code
        chosen = menu.exec(self.table.viewport().mapToGlobal(self.table.visualRect(index).bottomLeft()))
        if chosen in options:
            self._apply([row], options[chosen])
        menu.deleteLater()

    def _apply(self, rows, action):
        for i in rows:
            p = self.model.paths[i]
            old = self.model.actions[p]
            if old == action:
                continue
            self.stats[old] -= 1
            self.stats[action] += 1
            size = self.plan.snapshot.files[p].size
            self.bytes += size * (int(old == "skip") - int(action == "skip"))
            self.model.actions[p] = action
        if self.model.paths:
            self.model.dataChanged.emit(self.model.index(0, 3), self.model.index(len(self.model.paths) - 1, 3))
        self._totals()

    def _totals(self):
        c = self.stats
        n = len(self.plan.missing) + c["copy"] + c["overwrite"]
        self.total.setText(f"将下载 {n:,} 个文件    ·    约 {_amount(self.bytes)}" if n else "没有待下载文件，可补齐缺失目录")
        parts = []
        if self.plan.conflicts:
            parts.extend((f"覆盖 {c['overwrite']:,}", f"另存 {c['copy']:,}", f"跳过冲突 {c['skip']:,}"))
        if self.plan.errors:
            parts.append(f"无法处理 {len(self.plan.errors):,} 项")
        self.note.setText("   ·   ".join(parts) or "保留本地已有文件和目录")
        self.start.setText("开始下载" if n else "补齐目录")

    def accept(self):
        n = self.stats["overwrite"]
        if n:
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle("确认覆盖")
            box.setText(f"确定用云端版本覆盖 {n:,} 个本地文件？")
            box.setInformativeText("这包括筛选范围以外标记为覆盖的文件。覆盖后原有内容将无法恢复。")
            proceed = box.addButton("确认覆盖", QMessageBox.ButtonRole.DestructiveRole)
            back = box.addButton("返回核对", QMessageBox.ButtonRole.RejectRole)
            box.setDefaultButton(back)
            box.setEscapeButton(back)
            box.exec()
            if box.clickedButton() != proceed:
                return
        self.plan.actions = self.model.actions.copy()
        super().accept()
