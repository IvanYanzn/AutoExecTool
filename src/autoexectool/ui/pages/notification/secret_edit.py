from __future__ import annotations

from collections.abc import Callable
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLineEdit,
    QPlainTextEdit,
    QToolButton,
    QWidget,
)

from autoexectool.notification.models import invalid

KEEP = object()
HIDE_AFTER_MS = 30_000


def eye_icon(opened: bool) -> QIcon:
    pix = QPixmap(40, 40)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(QColor("#3D4B59"), 3)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    path = QPainterPath(QPointF(4, 20))
    path.quadTo(20, 4, 36, 20)
    path.quadTo(20, 36, 4, 20)
    p.drawPath(path)
    p.drawEllipse(QRectF(15, 15, 10, 10))
    if not opened:
        p.drawLine(8, 33, 32, 7)
    p.end()
    return QIcon(pix)


def kv_to_text(value: Any) -> str:
    return "\n".join(f"{k}: {v}" for k, v in (value or {}).items())


def text_to_kv(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        name, sep, value = line.partition(":")
        if not sep or not name.strip():
            raise invalid("请求头格式应为「名称: 值」，每行一项。")
        out[name.strip()] = value.strip()
    return out


class SecretEdit(QWidget):
    """敏感输入框。已保存的值默认脱敏，经 reveal 授权后才显示明文。"""

    def __init__(
        self,
        *,
        multiline: bool = False,
        placeholder: str = "",
        hint: str = "",
        reveal: Callable[[], str | None] | None = None,
        clearable: bool = False,
    ) -> None:
        super().__init__()
        self._multiline = multiline
        self._hint = hint
        self._reveal = reveal if hint else None
        self._original: str | None = None  # 已解锁的原值
        self._value = ""
        self._shown = False
        self._cleared = False

        self.edit: QLineEdit | QPlainTextEdit
        if multiline:
            self.edit = QPlainTextEdit()
            self.edit.setFixedHeight(72)
        else:
            self.edit = QLineEdit()
        self.edit.setPlaceholderText(placeholder)
        self.eye = QToolButton()
        self.eye.setAutoRaise(True)
        self.eye.clicked.connect(self.toggle)
        # 新填写的多行内容直接编辑，无需切换
        self.eye.setVisible(not (multiline and not hint))
        self.btn_clear = QToolButton()
        self.btn_clear.setText("清除")
        self.btn_clear.clicked.connect(self._toggle_clear)
        self.btn_clear.setVisible(bool(self._reveal) and clearable)

        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.edit, 1)
        row.addWidget(self.eye)
        row.addWidget(self.btn_clear)

        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(HIDE_AFTER_MS)
        self.timer.timeout.connect(self.hide_value)
        self._render()

    @property
    def stored(self) -> bool:
        return self._reveal is not None

    @property
    def shown(self) -> bool:
        return self._shown

    def _text(self) -> str:
        return self.edit.toPlainText() if self._multiline else self.edit.text()  # type: ignore

    def _set_text(self, text: str) -> None:
        if self._multiline:
            self.edit.setPlainText(text)  # type: ignore[union-attr]
        else:
            self.edit.setText(text)  # type: ignore[union-attr]

    def _capture(self) -> None:
        if not self._cleared and (self._shown or not self.stored):
            self._value = self._text()

    def _render(self) -> None:
        self.eye.setIcon(eye_icon(self._shown))
        self.eye.setToolTip("隐藏" if self._shown else "显示完整内容")
        self.eye.setAccessibleName(self.eye.toolTip())
        self.btn_clear.setText("撤销" if self._cleared else "清除")
        self.eye.setEnabled(not self._cleared)
        masked = not self._shown and self.stored
        if isinstance(self.edit, QLineEdit):
            self.edit.setEchoMode(
                QLineEdit.EchoMode.Password if not self._shown and not self.stored
                else QLineEdit.EchoMode.Normal
            )
        self.edit.setReadOnly(masked)
        if self._cleared:
            self._set_text("（保存后清除）")
        elif masked:
            changed = self._original is not None and self._value != self._original
            self._set_text("********（已修改）" if changed else self._hint)
        else:
            self._set_text(self._value)

    def toggle(self) -> None:
        if self._shown:
            self.hide_value()
            return
        self._capture()
        if self.stored:
            # 每次重新显示都确认授权仍有效
            value = self._reveal()  # type: ignore[misc]
            if value is None:
                return
            if self._original is None:
                self._original = self._value = value
        self._shown = True
        self._render()
        self.edit.setFocus()
        if self.stored:
            self.timer.start()

    def hide_value(self) -> None:
        if not self._shown:
            return
        self._capture()
        self.timer.stop()
        self._shown = False
        self._render()

    def _toggle_clear(self) -> None:
        if not self._cleared:
            if self._reveal is None or self._reveal() is None:
                return
            self.hide_value()
        self._cleared = not self._cleared
        self._render()

    def change(self) -> Any:
        """返回 KEEP、None（清除）或新值。"""
        self._capture()
        if self._cleared:
            return None
        if self.stored and (self._original is None or self._value == self._original):
            return KEEP
        if self._multiline:
            return text_to_kv(self._value) or None
        return self._value or None
