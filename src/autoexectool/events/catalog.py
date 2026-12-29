from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field


@dataclass(frozen=True)
class EventDef:
    code: str
    label: str
    group: str
    level: str
    description: str
    fields: tuple[str, ...] = ()
    default_selected: bool = False
    sample: Mapping[str, str] = field(default_factory=dict)
    ref_field: str = ""


class EventCatalog:
    def __init__(self) -> None:
        self._items: dict[str, EventDef] = {}

    def register(self, item: EventDef) -> None:
        self._items[item.code] = item

    def get(self, code: str) -> EventDef | None:
        return self._items.get(code)

    def all(self) -> list[EventDef]:
        return list(self._items.values())

    def label(self, code: str) -> str:
        item = self._items.get(code)
        return item.label if item else code

    def groups(self) -> dict[str, list[EventDef]]:
        out: dict[str, list[EventDef]] = {}
        for item in self._items.values():
            out.setdefault(item.group, []).append(item)
        return out
