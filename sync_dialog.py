"""Qt controls for a single library's automatic cloud-to-disk task."""
from __future__ import annotations

from html import escape
import ntpath

from PySide6.QtCore import QAbstractTableModel, QModelIndex, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QDialog,
    QFileDialog, QFrame, QHBoxLayout, QHeaderView, QLineEdit, QMessageBox,
    QSizePolicy, QTableView, QVBoxLayout,
)
from visual import button, icon, label


def _row(container, space=9):
    row = QHBoxLayout()
    row.setSpacing(space)
    container.addLayout(row)
    return row


class _Issues(QAbstractTableModel):
    """Keep even a very long report cheap to open and browse."""
    def __init__(self, conflicts, errors, parent):
        super().__init__(parent)
        self.rows = [("冲突", p, msg) for p, msg in conflicts.items()]
        self.rows.extend(("失败", p, msg) for p, msg in errors.items())

    def columnCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else 3

    def rowCount(self, parent=QModelIndex()):
        return 0 if parent.isValid() else len(self.rows)

    def headerData(self, section, orientation, role=Qt.DisplayRole):
        if orientation == Qt.Horizontal and role == Qt.DisplayRole:
            return ("类型", "库内路径", "原因")[section]

    def data(self, index, role=Qt.DisplayRole):
        if not index.isValid():
            return None
        row = self.rows[index.row()]
        if role == Qt.DisplayRole:
            return row[index.column()] or ("资料库根目录" if index.column() == 1 else "—")
        if role == Qt.ToolTipRole:
            return "<span>" + "<br/>".join(escape(str(x)) for x in row[1:]) + "</span>"
        return None


class SyncDialog(QDialog):
    """After Accepted, values is a JSON-safe dict and check_now requests an immediate run."""

    def __init__(self, repo_name: str, root: str, settings: dict | None,
                 status: dict, running: bool, parent=None):
        super().__init__(parent)
        settings = settings or {}
        status = status or {}
        self.check_now = False
        self.running = running
        configured = bool(settings.get("enabled")) or running
        folder = (settings.get("root") if configured else root) or root or settings.get("root") or ""
        minutes = settings.get("minutes", 5)
        if minutes not in (1, 5, 10, 15, 30, 60):
            minutes = 5
        self.values = {"enabled": configured, "root": str(folder), "minutes": minutes}
        self.setWindowTitle("自动同步")
        self.setWindowIcon(icon("app"))
        self.setObjectName("SyncLibrary")
        self.setMinimumWidth(585)
        self.setStyleSheet("""
            QDialog#SyncLibrary QFrame#syncSettings {
                background:#f6f8fc; border:1px solid #e1e8f1; border-radius:10px;
            }
            QDialog#SyncLibrary QFrame#syncDetails {
                background:#ffffff; border:1px solid #e0e7f0; border-radius:8px;
            }
            QDialog#SyncLibrary QPushButton#syncInterval {
                color:#53647e; background:white; padding:5px 7px; border-color:#dbe2ed;
            }
            QDialog#SyncLibrary QPushButton#syncInterval:checked {
                color:#1d55cd; background:#e8f0ff; border:1px solid #77a2fa; font-weight:600;
            }
            QDialog#SyncLibrary QPushButton#syncInterval:hover {border-color:#90b0ed;}
            QDialog#SyncLibrary QPushButton#syncInterval:disabled {color:#8291a6;}
            QDialog#SyncLibrary QCheckBox {font-size:14px; font-weight:600;}
            QDialog#SyncLibrary QLabel#syncAlert {color:#ac4320;font-size:12px;}
        """)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(23, 19, 23, 18)
        outer.setSpacing(13)
        title = _row(outer)
        logo = label()
        logo.setPixmap(icon("refresh", "#2563e5").pixmap(23, 23))
        title.addWidget(logo)
        title.addWidget(label("自动同步", "title"))
        self.library_name = str(repo_name)
        self.library = label("", "sub")
        self.library.setToolTip(f"<span>{escape(self.library_name)}</span>")
        self.library.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        title.addWidget(self.library, 1)
        title.addWidget(label("云端 → 本地", "blue"))

        area = QFrame()
        area.setObjectName("syncSettings")
        outer.addWidget(area)
        main = QVBoxLayout(area)
        main.setContentsMargins(15, 13, 15, 15)
        main.setSpacing(11)
        cap = _row(main)
        self.enabled = QCheckBox("启用整个资料库的自动同步")
        self.enabled.setChecked(configured)
        cap.addWidget(self.enabled)
        cap.addStretch()
        if running:
            cap.addWidget(label("正在同步", "badge"))
        path_row = _row(main)
        path_row.addWidget(label("本地目录", "sub"))
        self.dest = QLineEdit()
        self.dest.setReadOnly(True)
        self.dest.setPlaceholderText("选择与资料库根目录对应的文件夹")
        self._set_root(str(folder))
        path_row.addWidget(self.dest, 1)
        self.browse = button("选择目录", "", "dir")
        self.browse.clicked.connect(self._browse)
        self.browse.setEnabled(not running)
        path_row.addWidget(self.browse)
        timing = _row(main, 7)
        timing.addWidget(label("检查间隔", "sub"))
        self.interval = QButtonGroup(self)
        for t in (1, 5, 10, 15, 30, 60):
            btn = button(f"{t} 分钟", "syncInterval")
            btn.setCheckable(True)
            self.interval.addButton(btn, t)
            btn.setChecked(t == minutes)
            btn.setEnabled(not running)
            timing.addWidget(btn, 1)

        note = label("只从云端下载。遇到本地修改会保留原件并列出冲突，云端删除的文件也会留在本地。\n"
                     "关闭主窗口后会在系统托盘继续同步。退出程序后停止。", "sub")
        note.setWordWrap(True)
        outer.addWidget(note)

        conflicts = status.get("conflicts") or {}
        errors = status.get("errors") or {}
        details = _row(outer)
        details.addWidget(label("最近一次检查", "section"))
        details.addWidget(label(str(status.get("last") or ""), "muted"))
        details.addStretch()
        if conflicts or errors:
            details.addWidget(label(f"冲突 {len(conflicts):,}   ·   失败 {len(errors):,}", "syncAlert"))
        status_message = status.get("message") or ("正在检查云端文件…" if running else "暂无检查记录")
        self.message = label(str(status_message), "sub")
        self.message.setWordWrap(True)
        self.message.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.message.setMaximumHeight(58)
        self.message.setToolTip(f"<span>{escape(str(status_message))}</span>")
        outer.addWidget(self.message)
        if conflicts or errors:
            self._details(outer, conflicts, errors)
            self.resize(724, 603)
        else:
            outer.addStretch(1)
            self.resize(695, 414)
        footer = _row(outer)
        self.now = button("立即检查", "", "refresh", "保存当前设置并立即检查一次")
        self.now.clicked.connect(self._now)
        footer.addWidget(self.now)
        footer.addStretch()
        cancel = button("取消")
        cancel.clicked.connect(self.reject)
        footer.addWidget(cancel)
        self.save = button("保存设置", "primary")
        self.save.clicked.connect(self.accept)
        footer.addWidget(self.save)
        self.enabled.toggled.connect(self._update)
        self._update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if hasattr(self, "library"):
            self.library.setText(self.library.fontMetrics().elidedText(
                self.library_name, Qt.ElideMiddle, max(100, self.width() - 281)))

    def _set_root(self, folder):
        self.dest.setText(folder)
        self.dest.setToolTip(f"<span>{escape(folder)}</span>")
        self.dest.setCursorPosition(len(folder))

    def _browse(self):
        folder = QFileDialog.getExistingDirectory(self, "选择资料库对应的本地目录", self.dest.text())
        if folder:
            self._set_root(ntpath.normpath(folder))

    def _update(self):
        enabled = self.enabled.isChecked()
        self.now.setEnabled(enabled and not self.running)
        self.now.setToolTip("保存当前设置并立即检查一次" if enabled else "请先勾选启用自动同步")
        self.save.setText("保存并停用" if self.values["enabled"] and not enabled else "保存设置")

    def _details(self, outer, conflicts, errors):
        frame = QFrame()
        frame.setObjectName("syncDetails")
        wrap = QVBoxLayout(frame)
        wrap.setContentsMargins(4, 4, 4, 4)
        self.table = QTableView()
        self.issues = _Issues(conflicts, errors, self.table)
        self.table.setModel(self.issues)
        self.table.setMinimumHeight(100)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setTextElideMode(Qt.ElideMiddle)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(34)
        h = self.table.horizontalHeader()
        h.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        h.resizeSection(0, 65)
        h.setSectionResizeMode(1, QHeaderView.Stretch)
        h.resizeSection(2, 252)
        wrap.addWidget(self.table)
        outer.addWidget(frame, 1)
        actions = _row(outer)
        self.hint = label("悬停查看完整路径和原因，按 Ctrl+C 复制所选项。", "muted")
        self.hint.setWordWrap(True)
        actions.addWidget(self.hint, 1)
        selected = button("复制所选", "link")
        selected.setEnabled(False)
        self.table.selectionModel().selectionChanged.connect(
            lambda: selected.setEnabled(self.table.selectionModel().hasSelection()))
        selected.clicked.connect(lambda: self._copy(False))
        actions.addWidget(selected)
        all_btn = button("复制全部", "link")
        all_btn.clicked.connect(lambda: self._copy(True))
        actions.addWidget(all_btn)
        shortcut = QShortcut(QKeySequence.Copy, self.table)
        shortcut.setContext(Qt.WidgetShortcut)
        shortcut.activated.connect(lambda: self._copy(False))

    def _copy(self, all_rows):
        if all_rows:
            rows = self.issues.rows
        else:
            rows = [self.issues.rows[i.row()] for i in self.table.selectionModel().selectedRows()]
        if not rows:
            return
        QApplication.clipboard().setText("\n".join("\t".join(map(str, row)) for row in rows))
        self.hint.setText(f"已复制 {len(rows):,} 项，包含路径和原因。")

    def _now(self):
        self._commit(True)

    def accept(self):
        self._commit(False)

    def _commit(self, immediate):
        enabled = self.enabled.isChecked()
        if immediate and (self.running or not enabled):
            return
        target = self.dest.text()
        if enabled and (not target or not ntpath.isabs(target)):
            QMessageBox.information(self, "选择同步目录", "请选择完整的本地文件夹路径。")
            return
        self.values = {"enabled": enabled, "root": ntpath.normpath(target) if target else "",
                       "minutes": self.interval.checkedId()}
        self.check_now = immediate
        super().accept()
