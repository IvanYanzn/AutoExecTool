from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from PySide6.QtCore import QCoreApplication, QEvent, QObject, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from autoexectool.ui.widgets.table import configure_table, table_item

ID_ROLE = Qt.ItemDataRole.UserRole


class Background(QObject):
    """在守护线程执行函数，结果回到界面线程。"""

    _done = Signal(object, object)

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self._callback: Callable[[Any, Exception | None], None] | None = None
        self._done.connect(self._finish, Qt.ConnectionType.QueuedConnection)

    @property
    def busy(self) -> bool:
        return self._callback is not None

    def run(self, fn: Callable[[], Any], callback: Callable[[Any, Exception | None], None]) -> None:
        if self.busy:
            return
        self._callback = callback

        def work() -> None:
            result, error = None, None
            try:
                result = fn()
            except Exception as exc:  # noqa: BLE001
                error = exc
            try:
                self._done.emit(result, error)
            except RuntimeError:
                pass  # 窗口已销毁

        threading.Thread(target=work, name="aet-notify-ui", daemon=True).start()

    def _finish(self, result: Any, error: Exception | None) -> None:
        callback, self._callback = self._callback, None
        if callback:
            callback(result, error)


def muted(text: str = "") -> QLabel:
    label = QLabel(text)
    label.setObjectName("MutedLabel")
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


def form_layout(parent: QWidget | None = None) -> QFormLayout:
    form = QFormLayout(parent) if parent else QFormLayout()
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    return form


def add_row(form: QFormLayout, text: str, field: QWidget, label_width: int = 110) -> None:
    label = QLabel(text)
    label.setMinimumWidth(label_width)
    form.addRow(label, field)


def button(text: str, slot: Callable[[], Any], primary: bool = False) -> QPushButton:
    btn = QPushButton(text)
    if primary:
        btn.setObjectName("PrimaryButton")
    btn.setAutoDefault(False)
    btn.clicked.connect(lambda *_: slot())
    return btn


def confirm(parent: QWidget, text: str, title: str = "确认") -> bool:
    return QMessageBox.question(parent, title, text) == QMessageBox.StandardButton.Yes


def guarded(parent: QWidget, fn: Callable[[], Any]) -> bool:
    try:
        fn()
    except Exception as exc:  # noqa: BLE001
        QMessageBox.warning(parent, "提示", str(exc))
        return False
    return True


def make_table(headers: Sequence[str]) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(list(headers))
    configure_table(table)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    return table


def selected_id(table: QTableWidget) -> str:
    rows = table.selectionModel().selectedRows()
    if not rows:
        return ""
    item = table.item(rows[0].row(), 0)
    return item.data(ID_ROLE) if item else ""


def fill_table(table: QTableWidget, rows: Iterable[tuple[str, Sequence[Any]]]) -> None:
    keep = selected_id(table)
    table.setRowCount(0)
    for key, cells in rows:
        r = table.rowCount()
        table.insertRow(r)
        for c, value in enumerate(cells):
            item = table_item(value)
            if c == 0:
                item.setData(ID_ROLE, key)
            table.setItem(r, c, item)
        if key == keep:
            table.selectRow(r)
    table.resizeColumnsToContents()
    wanted = [max(table.columnWidth(c) + 8, 64) for c in range(table.columnCount())]
    widths = [min(w, 200) for w in wanted]
    spare = table.viewport().width() - sum(widths)
    for c, w in enumerate(wanted):
        extra = max(0, min(w - widths[c], spare))
        spare -= extra
        table.setColumnWidth(c, widths[c] + extra)


class CheckList(QListWidget):
    def __init__(self, height: int = 130) -> None:
        super().__init__()
        self.setFixedHeight(height)
        self.setSpacing(2)

    def add(self, key: str, text: str, checked: bool = False, search: str = "") -> None:
        item = QListWidgetItem(text)
        item.setData(ID_ROLE, key)
        item.setData(ID_ROLE + 1, (search or text).lower())
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
        self.addItem(item)

    def checked(self) -> list[str]:
        return [self.item(i).data(ID_ROLE) for i in range(self.count())
                if self.item(i).checkState() == Qt.CheckState.Checked]

    def filter(self, text: str) -> None:
        needle = text.strip().lower()
        for i in range(self.count()):
            item = self.item(i)
            item.setHidden(bool(needle) and needle not in item.data(ID_ROLE + 1))


class FormDialog(QDialog):
    def __init__(self, parent: QWidget | None, title: str, width: int = 560) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(width)
        self._width = width
        self._fitted = False
        outer = QVBoxLayout(self)
        # 内容区可滚动，按钮固定在底部，小屏幕上也能保存
        self._content = QWidget()
        self.body = QVBoxLayout(self._content)
        self.body.setContentsMargins(0, 0, 4, 0)
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setWidget(self._content)
        outer.addWidget(self._scroll, 1)
        self.buttons = QDialogButtonBox()
        self.btn_save = self.buttons.addButton("保存", QDialogButtonBox.ButtonRole.AcceptRole)
        self.btn_save.setObjectName("PrimaryButton")
        self.buttons.addButton("取消", QDialogButtonBox.ButtonRole.RejectRole)
        self.buttons.accepted.connect(self._accept)
        self.buttons.rejected.connect(self.reject)

    def finish_layout(self) -> None:
        self.body.addStretch(1)
        self.layout().addWidget(self.buttons)
        self.fit()

    def fit(self) -> None:
        """按内容调整窗口大小，高度不超过屏幕可用区域。"""
        self.ensurePolished()
        for child in self._content.findChildren(QWidget):
            child.ensurePolished()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.LayoutRequest)
        self.body.invalidate()
        hint = self.body.totalSizeHint()
        m = self.layout().contentsMargins()
        width = max(self._width, hint.width() + m.left() + m.right() + 16)
        inner = width - m.left() - m.right()
        height = max(hint.height(), self.body.totalHeightForWidth(inner))
        height += m.top() + m.bottom() + self.layout().spacing()
        height += self.buttons.sizeHint().height() + 4
        limit = self.screen().availableGeometry().height() - 60
        self.resize(width, min(height, max(limit, 400)))

    def showEvent(self, event) -> None:  # type: ignore[no-untyped-def]
        super().showEvent(event)
        if not self._fitted:
            self._fitted = True
            self.fit()

    def save(self) -> bool:
        raise NotImplementedError

    def _accept(self) -> None:
        ok: list[bool] = []
        if guarded(self, lambda: ok.append(self.save())) and ok[0]:
            self.accept()


class ListTab(QWidget):
    """带工具栏和表格的页签基类。"""

    headers: Sequence[str] = ()

    def __init__(self, service: Any) -> None:
        super().__init__()
        self.service = service
        self.layout_ = QVBoxLayout(self)
        self.toolbar = QHBoxLayout()
        self.layout_.addLayout(self.toolbar)
        self.table = make_table(self.headers)
        self.table.cellDoubleClicked.connect(lambda *_: self.edit())
        self._items: dict[str, Any] = {}

    def add_actions(self, *actions: tuple[str, Callable[[], Any]]) -> None:
        for i, (text, slot) in enumerate(actions):
            self.toolbar.addWidget(button(text, slot, primary=i == 0))
        self.toolbar.addStretch(1)

    def current(self) -> Any:
        item = self._items.get(selected_id(self.table))
        if item is None:
            QMessageBox.information(self, "提示", "请先选择一行。")
        return item

    def load(self) -> None:
        raise NotImplementedError

    def refresh(self) -> None:
        try:
            self.load()
        except Exception as exc:  # noqa: BLE001
            from autoexectool.logging.setup import get_logger

            get_logger("notification.ui").warning("refresh failed: %s", type(exc).__name__)

    def act(self, fn: Callable[[], Any]) -> bool:
        ok = guarded(self, fn)
        self.refresh()
        return ok

    def edit(self) -> None:
        return None


def state_text(enabled: bool) -> str:
    return "启用" if enabled else "停用"
