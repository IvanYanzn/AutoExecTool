"""表格单元格：截断显示时，鼠标移入仍能看到完整内容。"""

from __future__ import annotations

from PySide6.QtWidgets import QHeaderView, QTableWidget, QTableWidgetItem


def table_item(text: object, *, tooltip: str | None = None) -> QTableWidgetItem:
    value = "" if text is None else str(text)
    item = QTableWidgetItem(value)
    tip = value if tooltip is None else str(tooltip)
    if tip:
        item.setToolTip(tip)
    return item


def configure_table(table: QTableWidget, *, stretch_last: bool = True) -> None:
    """统一只读表格的点选、悬停和列宽，减少各页各自为政的生硬感。"""
    table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.setAlternatingRowColors(True)
    table.setMouseTracking(True)
    table.setWordWrap(False)
    table.verticalHeader().setVisible(False)
    header = table.horizontalHeader()
    header.setHighlightSections(False)
    header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    if stretch_last and table.columnCount() > 0:
        header.setStretchLastSection(True)
