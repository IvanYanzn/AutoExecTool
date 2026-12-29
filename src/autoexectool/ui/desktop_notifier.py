from __future__ import annotations

import threading

from PySide6.QtCore import QObject, Qt, Signal, Slot
from PySide6.QtWidgets import QStyle, QSystemTrayIcon, QWidget

_ICONS = {
    "warning": QSystemTrayIcon.MessageIcon.Warning,
    "error": QSystemTrayIcon.MessageIcon.Critical,
}


class DesktopNotifier(QObject):
    _requested = Signal(str, str, str, int)

    def __init__(self, window: QWidget) -> None:
        super().__init__(window)
        self._window = window
        self._tray: QSystemTrayIcon | None = None
        self._service = None
        self._available = (
            QSystemTrayIcon.isSystemTrayAvailable() and QSystemTrayIcon.supportsMessages()
        )
        self._requested.connect(self._show, Qt.ConnectionType.QueuedConnection)

    def attach(self, service) -> None:  # type: ignore[no-untyped-def]
        self._service = service
        if self._available:
            service.set_desktop_notifier(self.notify)
        threading.Thread(target=service.purge_records, name="aet-notify-purge",
                         daemon=True).start()

    def notify(self, title: str, body: str, level: str, seconds: int) -> bool:
        if not self._available:
            return False
        self._requested.emit(title, body, level, seconds)
        return True

    @Slot(str, str, str, int)
    def _show(self, title: str, body: str, level: str, seconds: int) -> None:
        if self._tray is None:
            icon = self._window.style().standardIcon(QStyle.StandardPixmap.SP_ComputerIcon)
            self._tray = QSystemTrayIcon(icon, self)
            self._tray.setToolTip(self._window.windowTitle())
            self._tray.messageClicked.connect(self._activate)
            self._tray.activated.connect(lambda *_: self._activate())
            self._tray.show()
        self._tray.showMessage(
            title, body or title, _ICONS.get(level, QSystemTrayIcon.MessageIcon.Information),
            seconds * 1000,
        )

    def _activate(self) -> None:
        if self._window.isMinimized():
            self._window.showNormal()
        self._window.show()
        self._window.raise_()
        self._window.activateWindow()

    def close(self) -> None:
        self._available = False
        if self._service is not None:
            self._service.set_desktop_notifier(None)
        if self._tray is not None:
            self._tray.hide()
