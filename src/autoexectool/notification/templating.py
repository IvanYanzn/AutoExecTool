from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from autoexectool.notification.sanitize import one_line, truncate

DEFAULT_ID = "default"
TITLE_LIMIT = 120
BODY_LIMIT = 4000
_PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z0-9_.-]+)\s*\}\}")
_ID = re.compile(r"^[a-z0-9_-]{1,64}$")


def _fill(text: str, data: Mapping[str, str]) -> str:
    return _PLACEHOLDER.sub(lambda m: str(data.get(m.group(1), "") or ""), text)


@dataclass(frozen=True)
class Template:
    id: str
    name: str
    title: str
    body: str
    description: str = ""
    events: Mapping[str, Mapping[str, str]] = field(default_factory=dict)

    def render(self, event_code: str, data: Mapping[str, str]) -> tuple[str, str]:
        override = self.events.get(event_code) or {}
        title = truncate(one_line(_fill(override.get("title") or self.title, data)), TITLE_LIMIT)
        lines = []
        for line in (override.get("body") or self.body).splitlines():
            keys = _PLACEHOLDER.findall(line)
            if keys and not any(data.get(k) for k in keys):
                continue
            lines.append(_fill(line, data))
        return title, truncate("\n".join(lines).strip(), BODY_LIMIT)


def load_template(path: Path) -> Template:
    if path.stat().st_size > 64 * 1024:
        raise ValueError(f"模板文件过大：{path.name}")
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"模板格式错误：{path.name}")
    for key in ("id", "name", "title", "body"):
        if not isinstance(raw.get(key), str) or not raw[key].strip():
            raise ValueError(f"模板缺少 {key}：{path.name}")
    if not _ID.match(raw["id"]):
        raise ValueError(f"模板 id 无效：{raw['id']}")
    events = raw.get("events") or {}
    if not isinstance(events, dict) or not all(isinstance(v, dict) for v in events.values()):
        raise ValueError(f"模板 events 格式错误：{path.name}")
    return Template(raw["id"], raw["name"], raw["title"], raw["body"],
                    str(raw.get("description") or ""), events)


class TemplateRegistry:
    def __init__(self) -> None:
        self._items: dict[str, Template] = {}

    def register(self, template: Template) -> None:
        self._items[template.id] = template

    def list(self) -> list[Template]:
        return list(self._items.values())

    def get(self, template_id: str) -> Template | None:
        return self._items.get(template_id)

    def resolve(self, template_id: str) -> Template:
        return self._items.get(template_id) or self._items[DEFAULT_ID]


def default_templates() -> TemplateRegistry:
    registry = TemplateRegistry()
    registry.register(load_template(Path(__file__).parent / "templates" / "default.yaml"))
    if registry.get(DEFAULT_ID) is None:
        raise ValueError("缺少默认消息模板")
    return registry
