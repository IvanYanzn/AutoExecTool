from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session, sessionmaker

from autoexectool.notification.models import Recipient, Record, Rule
from autoexectool.storage.models import (
    NotifyChannelRow,
    NotifyRecipientRow,
    NotifyRecordRow,
    NotifyRuleRow,
    SettingRow,
)

__all__ = ["NotifyChannelRow", "NotifyRecipientRow", "NotifyRecordRow", "NotifyRuleRow"]


def now_utc() -> datetime:
    """SQLite 不保存时区，统一用无时区的 UTC。"""
    return datetime.now(UTC).replace(tzinfo=None)


def new_id() -> str:
    return str(uuid.uuid4())


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def loads(text: str | None, default: Any) -> Any:
    try:
        value = json.loads(text) if text else default
    except ValueError:
        return default
    return value if isinstance(value, type(default)) else default


def to_recipient(row: NotifyRecipientRow) -> Recipient:
    return Recipient(row.id, row.name, row.email or "", row.mobile or "",
                     loads(row.external_ids_json, {}), bool(row.enabled), row.remark or "")


def to_rule(row: NotifyRuleRow) -> Rule:
    filters = loads(row.filters_json, {})
    options = loads(row.options_json, {})
    return Rule(
        id=row.id,
        name=row.name,
        enabled=bool(row.enabled),
        events=loads(row.events_json, []),
        channel_ids=loads(row.channel_ids_json, []),
        recipient_ids=loads(row.recipient_ids_json, []),
        template_id=row.template_id or "default",
        triggers=list(filters.get("triggers") or []),
        paths=list(filters.get("paths") or []),
        include_error_output=bool(options.get("include_error_output")),
    )


def fill_rule(row: NotifyRuleRow, rule: Rule) -> None:
    row.name = rule.name
    row.enabled = int(rule.enabled)
    row.events_json = dumps(rule.events)
    row.channel_ids_json = dumps(rule.channel_ids)
    row.recipient_ids_json = dumps(rule.recipient_ids)
    row.template_id = rule.template_id
    row.filters_json = dumps({"triggers": rule.triggers, "paths": rule.paths})
    row.options_json = dumps({"include_error_output": rule.include_error_output})
    row.updated_at = now_utc()


def to_record(row: NotifyRecordRow) -> Record:
    people = loads(row.recipients_json, {})
    return Record(
        id=row.id, created_at=row.created_at.replace(tzinfo=UTC), source=row.source,
        event_id=row.event_id, event_code=row.event_code, ref_id=row.ref_id,
        rule_id=row.rule_id, rule_name=row.rule_name, channel_id=row.channel_id,
        channel_name=row.channel_name, channel_type=row.channel_type,
        template_id=row.template_id, title=row.title, body=row.body, status=row.status,
        detail=row.detail, delivered=tuple(people.get("delivered") or ()),
        missed=tuple(people.get("missed") or ()), attempts=row.attempts,
        duration_ms=row.duration_ms,
    )


class NotifyStore:
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._factory = session_factory

    @contextmanager
    def tx(self) -> Iterator[Session]:
        with self._factory() as session:
            try:
                yield session
                session.commit()
            except Exception:
                session.rollback()
                raise

    @staticmethod
    def rows(session: Session, model: Any) -> list[Any]:
        return list(session.scalars(select(model).order_by(model.created_at, model.name)))

    @staticmethod
    def name_taken(session: Session, model: Any, name: str, own_id: str) -> bool:
        found = session.scalar(select(model.id).where(model.name == name))
        return found is not None and found != own_id

    def get_setting(self, key: str, default: Any = None) -> Any:
        with self.tx() as s:
            row = s.get(SettingRow, key)
            if row is None:
                return default
            try:
                return json.loads(row.value_json)
            except ValueError:
                return default

    def set_setting(self, key: str, value: Any) -> None:
        with self.tx() as s:
            s.merge(SettingRow(key=key, value_json=dumps(value)))

    def add_record(self, **values: Any) -> None:
        with self.tx() as s:
            s.add(NotifyRecordRow(id=new_id(), created_at=now_utc(), **values))

    def list_records(self, status: str = "", channel_id: str = "",
                     limit: int = 200) -> list[Record]:
        q = select(NotifyRecordRow).order_by(NotifyRecordRow.created_at.desc()).limit(limit)
        if status:
            q = q.where(NotifyRecordRow.status == status)
        if channel_id:
            q = q.where(NotifyRecordRow.channel_id == channel_id)
        with self.tx() as s:
            return [to_record(r) for r in s.scalars(q)]

    def latest_by_channel(self) -> dict[str, Record]:
        latest = (
            select(NotifyRecordRow.channel_id, func.max(NotifyRecordRow.created_at).label("at"))
            .group_by(NotifyRecordRow.channel_id)
            .subquery()
        )
        q = select(NotifyRecordRow).join(
            latest,
            (NotifyRecordRow.channel_id == latest.c.channel_id)
            & (NotifyRecordRow.created_at == latest.c.at),
        )
        with self.tx() as s:
            return {r.channel_id: to_record(r) for r in s.scalars(q)}

    def count_failures_since(self, since: datetime | None) -> int:
        q = select(func.count()).select_from(NotifyRecordRow).where(
            NotifyRecordRow.status == "failed", NotifyRecordRow.source != "test"
        )
        if since is not None:
            q = q.where(NotifyRecordRow.created_at > since)
        with self.tx() as s:
            return int(s.scalar(q) or 0)

    def clear_records(self) -> None:
        with self.tx() as s:
            s.execute(delete(NotifyRecordRow))

    def purge_records(self, days: int = 30, keep: int = 5000) -> None:
        with self.tx() as s:
            s.execute(delete(NotifyRecordRow).where(
                NotifyRecordRow.created_at < now_utc() - timedelta(days=days)))
            cutoff = s.scalar(select(NotifyRecordRow.created_at)
                              .order_by(NotifyRecordRow.created_at.desc()).offset(keep).limit(1))
            if cutoff is not None:
                s.execute(delete(NotifyRecordRow).where(NotifyRecordRow.created_at <= cutoff))
