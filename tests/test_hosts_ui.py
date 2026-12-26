from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def test_host_row_click_loads_form_and_save_updates(tmp_path: Path) -> None:
    from PySide6.QtWidgets import QApplication

    from autoexectool.app.container import build_container
    from autoexectool.ui.pages.hosts_page import HostsPage

    app = QApplication.instance() or QApplication([])
    container = build_container(tmp_path / "data")
    page = HostsPage(container)
    host = page.svc.upsert_host(
        name="web-1",
        address="10.0.0.8",
        protocol="ssh",
        os_type="linux",
        port=22,
    )
    page.refresh()
    page.table.selectRow(0)
    assert page._editing_host_id == host.id
    assert page.name_edit.text() == "web-1"
    assert page.address_edit.text() == "10.0.0.8"

    page.name_edit.setText("web-1-edited")
    page.refresh()
    assert page.name_edit.text() == "web-1-edited"

    page._add_host()
    saved = page.svc.list_hosts()
    assert len(saved) == 1
    assert saved[0].id == host.id
    assert saved[0].name == "web-1-edited"
    page.close()
    assert app is not None


def test_protocol_change_fills_default_port(tmp_path: Path) -> None:
    from PySide6.QtWidgets import QApplication

    from autoexectool.app.container import build_container
    from autoexectool.ui.pages.hosts_page import HostsPage

    app = QApplication.instance() or QApplication([])
    page = HostsPage(build_container(tmp_path / "data"))
    page.protocol_combo.setCurrentText("ssh")
    assert page.port_edit.text() == "22"
    page.protocol_combo.setCurrentText("winrm")
    assert page.port_edit.text() == "5985"
    page.port_edit.setText("2200")
    page.protocol_combo.setCurrentText("ssh")
    assert page.port_edit.text() == "2200"
    page.close()
    assert app is not None


def test_group_row_click_selects_member_hosts(tmp_path: Path) -> None:
    from PySide6.QtWidgets import QApplication

    from autoexectool.app.container import build_container
    from autoexectool.ui.pages.hosts_page import HostsPage

    app = QApplication.instance() or QApplication([])
    page = HostsPage(build_container(tmp_path / "data"))
    a = page.svc.upsert_host(name="a", address="10.0.0.1", protocol="ssh", os_type="linux")
    b = page.svc.upsert_host(name="b", address="10.0.0.2", protocol="ssh", os_type="linux")
    group = page.svc.upsert_host_group(name="web", host_ids=[a.id, b.id])
    page.refresh()
    page.group_table.selectRow(0)
    assert page._editing_group_id == group.id
    assert page.group_name.text() == "web"
    assert set(page._selected_host_ids()) == {a.id, b.id}
    page.close()
    assert app is not None
