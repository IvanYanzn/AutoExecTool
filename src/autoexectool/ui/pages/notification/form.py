from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QLineEdit,
    QSpinBox,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from autoexectool.notification.channels.base import ChannelAdapter, FieldSpec, is_email
from autoexectool.ui.pages.notification.common import FormDialog, add_row, form_layout
from autoexectool.ui.pages.notification.secret_edit import KEEP, SecretEdit, kv_to_text


class Collapsible(QWidget):
    def __init__(self, title: str, content: QWidget, expanded: bool = False) -> None:
        super().__init__()
        self.content = content
        self.toggle = QToolButton()
        self.toggle.setText(title)
        self.toggle.setCheckable(True)
        self.toggle.setAutoRaise(True)
        self.toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.toggle)
        layout.addWidget(content)
        self.toggle.setChecked(expanded)
        self._apply(expanded)
        self.toggle.toggled.connect(self._toggled)

    def _toggled(self, on: bool) -> None:
        self._apply(on)
        window = self.window()
        if isinstance(window, FormDialog):
            window.fit()

    def _apply(self, on: bool) -> None:
        self.toggle.setArrowType(Qt.ArrowType.DownArrow if on else Qt.ArrowType.RightArrow)
        self.content.setVisible(on)


class ConfigForm(QWidget):
    def __init__(
        self,
        adapter: ChannelAdapter,
        values: Mapping[str, Any] | None = None,
        hints: Mapping[str, str] | None = None,
        reveal: Callable[[str], Any] | None = None,
    ) -> None:
        super().__init__()
        self.adapter = adapter
        self.widgets: dict[str, QWidget] = {}
        values, hints = values or {}, hints or {}
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        main = form_layout()
        outer.addLayout(main)
        adv_box = QWidget()
        adv = form_layout(adv_box)
        adv.setContentsMargins(0, 0, 0, 0)

        if adapter.presets:
            preset = QComboBox()
            preset.addItem("选择常用配置…", None)
            for name, fill in adapter.presets:
                preset.addItem(name, fill)
            preset.activated.connect(lambda i: self._fill(preset.itemData(i) or {}))
            add_row(main, "快速填充", preset)

        for spec in adapter.fields:
            w = self._build(spec, values.get(spec.key, spec.fallback()), hints.get(spec.key, ""),
                            reveal)
            w.setToolTip(spec.help)
            self.widgets[spec.key] = w
            add_row(adv if spec.advanced else main,
                    spec.label + (" *" if spec.required else ""), w)
        if not main.rowCount():
            outer.removeItem(main)
        if adv.rowCount():
            outer.addWidget(Collapsible("高级设置", adv_box))

        for spec in adapter.fields:
            w = self.widgets[spec.key]
            if isinstance(w, QComboBox):
                w.currentIndexChanged.connect(
                    lambda _i, k=spec.key, c=w:
                    self._fill(adapter.links.get((k, c.currentData()), {}))
                )
        for src, dst in adapter.autofill:
            self.widgets[src].editingFinished.connect(lambda s=src, d=dst: self._autofill(s, d))  # type: ignore[attr-defined]

    def _build(self, spec: FieldSpec, value: Any, hint: str,
               reveal: Callable[[str], Any] | None) -> QWidget:
        if spec.secret:
            multi = spec.kind == "kv"

            def get() -> str | None:
                got = reveal(spec.key) if reveal else None
                return kv_to_text(got) if multi and got is not None else got

            return SecretEdit(multiline=multi, placeholder=spec.placeholder or spec.help,
                              hint=hint, reveal=get, clearable=not spec.required)
        if spec.kind == "int":
            spin = QSpinBox()
            spin.setRange(spec.minimum, spec.maximum)
            spin.setValue(int(value))
            return spin
        if spec.kind == "bool":
            box = QCheckBox()
            box.setChecked(bool(value))
            return box
        if spec.kind == "choice":
            combo = QComboBox()
            for key, label in spec.choices:
                combo.addItem(label, key)
            combo.setCurrentIndex(max(0, combo.findData(value)))
            return combo
        edit = QLineEdit(str(value or ""))
        edit.setPlaceholderText(spec.placeholder or spec.help)
        return edit

    def _fill(self, values: Mapping[str, Any]) -> None:
        for key, value in values.items():
            w = self.widgets.get(key)
            if isinstance(w, QComboBox):
                w.setCurrentIndex(max(0, w.findData(value)))
            elif isinstance(w, QSpinBox):
                w.setValue(int(value))
            elif isinstance(w, QLineEdit):
                w.setText(str(value))

    def _autofill(self, src: str, dst: str) -> None:
        cfg = self.config()
        if is_email(cfg[src]) and not cfg[dst]:
            self._fill({dst: cfg[src]})

    def config(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, w in self.widgets.items():
            if isinstance(w, QSpinBox):
                out[key] = w.value()
            elif isinstance(w, QCheckBox):
                out[key] = w.isChecked()
            elif isinstance(w, QComboBox):
                out[key] = w.currentData()
            elif isinstance(w, QLineEdit):
                out[key] = w.text().strip()
        return out

    def secrets(self) -> dict[str, Any]:
        out = {}
        for key, w in self.widgets.items():
            if isinstance(w, SecretEdit):
                change = w.change()
                if change is not KEEP:
                    out[key] = change
        return out
