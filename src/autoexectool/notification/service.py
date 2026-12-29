from __future__ import annotations

import re
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from autoexectool.domain.errors import AppError
from autoexectool.logging.setup import get_logger
from autoexectool.notification import storage as db
from autoexectool.notification.channels.base import (
    ChannelAdapter,
    RecipientMode,
    SendOutcome,
    Target,
    is_email,
    is_empty,
)
from autoexectool.notification.delivery import Defer, DeliveryQueue, Job, RateLimiter
from autoexectool.notification.models import (
    ChannelDraft,
    ChannelView,
    DeliveryMeta,
    DeliveryResult,
    DeliveryStatus,
    Level,
    Message,
    Recipient,
    Record,
    Rule,
    invalid,
)
from autoexectool.notification.registry import ChannelRegistry
from autoexectool.notification.sanitize import (
    mask_email,
    one_line,
    sanitize,
    scrub,
    truncate,
)
from autoexectool.notification.secrets import (
    GrantKeeper,
    SecretBox,
    SecretError,
    mask_secret,
    secret_values,
)
from autoexectool.notification.storage import NotifyChannelRow, NotifyRecipientRow, NotifyRuleRow
from autoexectool.notification.templating import BODY_LIMIT, TITLE_LIMIT, TemplateRegistry

logger = get_logger("notification")

_ENABLED = "notify.enabled"
_SEEN = "notify.failures_seen_at"
_MOBILE = re.compile(r"^\+?\d{5,20}$")
_EXT_ID = re.compile(r"^[A-Za-z0-9_.@-]{1,128}$")
_BROKEN = "密钥无法解密，请重新填写"


def _name(value: str) -> str:
    name = one_line(value or "")
    if not 1 <= len(name) <= 64:
        raise invalid("名称长度应为 1–64 个字符。")
    return name


def _unique(items: Sequence[str]) -> list[str]:
    return list(dict.fromkeys(i for i in items if i))


@dataclass
class _Prepared:
    adapter: ChannelAdapter
    name: str
    config: dict[str, Any] = field(repr=False)
    plain: dict[str, Any]
    secrets: dict[str, Any] = field(repr=False)


@dataclass
class _Task:
    channel_id: str
    message: Message
    recipient_ids: tuple[str, ...]
    extra_emails: tuple[str, ...]
    meta: DeliveryMeta


class NotificationService:
    retry_delay = 3.0

    def __init__(
        self,
        store: db.NotifyStore,
        registry: ChannelRegistry,
        templates: TemplateRegistry,
        box: SecretBox,
        grants: GrantKeeper,
    ) -> None:
        self._store = store
        self.registry = registry
        self.templates = templates
        self._box = box
        self._grants = grants
        self._write_lock = threading.RLock()
        self._limiter = RateLimiter()
        self._queue = DeliveryQueue(self._run_job, self._drop_job)
        self._writes = 0
        self._writes_lock = threading.Lock()
        self._broken_cache: dict[str, bool] = {}
        self.dispatcher: Any = None  # 由 bootstrap 装配的事件订阅层

    # ---------- 设置 ----------
    @property
    def enabled(self) -> bool:
        return self._store.get_setting(_ENABLED, False) is True

    def set_enabled(self, value: bool) -> None:
        self._store.set_setting(_ENABLED, bool(value))

    def set_desktop_notifier(self, notifier: Any) -> None:
        adapter = self.registry.get("system")
        if adapter is not None:
            adapter.notifier = notifier  # type: ignore[attr-defined]

    # ---------- 授权 ----------
    @property
    def password_set(self) -> bool:
        return self._grants.password_set

    def authorize(self, channel_id: str, password: str) -> str:
        return self._grants.authorize(channel_id, password)

    def is_authorized(self, channel_id: str, grant: str | None) -> bool:
        return self._grants.valid(channel_id, grant)

    def revoke(self, grant: str | None) -> None:
        self._grants.revoke(grant)

    def reveal_secret(self, channel_id: str, key: str, grant: str | None) -> Any:
        self._grants.require(channel_id, grant)
        with self._store.tx() as s:
            row = self._channel_row(s, channel_id)
            blob = row.secret_blob
        try:
            value = self._box.decrypt(blob).get(key, "")
        except SecretError:
            raise invalid(_BROKEN) from None
        logger.info("secret revealed channel=%s field=%s", channel_id, key)
        return value

    # ---------- 渠道 ----------
    @staticmethod
    def _channel_row(s: Session, channel_id: str) -> NotifyChannelRow:
        row = s.get(NotifyChannelRow, channel_id)
        if row is None:
            raise invalid("渠道不存在或已被删除。")
        return row

    def _is_broken(self, blob: str) -> bool:
        if not blob:
            return False
        if blob not in self._broken_cache:
            try:
                self._box.decrypt(blob)
                self._broken_cache[blob] = False
            except SecretError:
                self._broken_cache[blob] = True
        return self._broken_cache[blob]

    def _view(self, row: NotifyChannelRow) -> ChannelView:
        adapter = self.registry.get(row.type)
        config = db.loads(row.config_json, {})
        hints = db.loads(row.secret_hints_json, {})
        if adapter is None:
            return ChannelView(row.id, row.name, row.type, "不支持的类型", bool(row.enabled), {},
                               hints, row.type, row.remark or "", supported=False)
        for spec in adapter.fields:
            if not spec.secret:
                config.setdefault(spec.key, spec.fallback())
        summary = adapter.describe(config) or next(
            (hints[f.key] for f in adapter.fields if f.secret and f.key in hints), "")
        return ChannelView(row.id, row.name, row.type, adapter.label, bool(row.enabled), config,
                           hints, summary, row.remark or "", True, self._is_broken(row.secret_blob))

    def list_channels(self) -> list[ChannelView]:
        with self._store.tx() as s:
            return [self._view(r) for r in self._store.rows(s, NotifyChannelRow)]

    def get_channel(self, channel_id: str) -> ChannelView | None:
        with self._store.tx() as s:
            row = s.get(NotifyChannelRow, channel_id)
            return self._view(row) if row else None

    def find_channel(self, name: str) -> ChannelView | None:
        with self._store.tx() as s:
            row = s.scalar(select(NotifyChannelRow).where(NotifyChannelRow.name == name))
            return self._view(row) if row else None

    def _prepare(self, s: Session, draft: ChannelDraft, grant: str | None) -> _Prepared:
        name = _name(draft.name)
        adapter = self.registry.get(draft.type)
        if adapter is None:
            raise invalid("不支持的渠道类型。")
        stored: dict[str, Any] = {}
        old_config: dict[str, Any] = {}
        if draft.id:
            row = self._channel_row(s, draft.id)
            if row.type != draft.type:
                raise invalid("渠道创建后不能修改类型。")
            old_config = db.loads(row.config_json, {})
            try:
                stored = self._box.decrypt(row.secret_blob)
            except SecretError:
                stored = {}

        raw: dict[str, Any] = {}
        guarded = False
        for spec in adapter.fields:
            if not spec.secret:
                raw[spec.key] = draft.config.get(spec.key, spec.fallback())
                continue
            old = stored.get(spec.key)
            if spec.key not in draft.secrets:
                raw[spec.key] = old
                continue
            new = draft.secrets[spec.key]
            if is_empty(new):
                new = None
            if not is_empty(old) and new != old:
                guarded = True
            raw[spec.key] = new

        if stored:
            if not guarded:
                coerced = adapter.coerce(raw)
                guarded = any(
                    spec.binds_secret
                    and str(coerced[spec.key]).lower()
                    != str(old_config.get(spec.key, spec.fallback())).lower()
                    for spec in adapter.fields
                )
            if guarded:
                self._grants.require(draft.id, grant)

        config = adapter.normalize(raw)
        plain = {f.key: config[f.key] for f in adapter.fields if not f.secret}
        secrets = {f.key: config[f.key] for f in adapter.fields
                   if f.secret and not is_empty(config[f.key])}
        return _Prepared(adapter, name, config, plain, secrets)

    def needs_password_setup(self, draft: ChannelDraft) -> bool:
        return not self.password_set and any(not is_empty(v) for v in draft.secrets.values())

    def save_channel(self, draft: ChannelDraft, grant: str | None = None) -> str:
        with self._write_lock, self._store.tx() as s:
            p = self._prepare(s, draft, grant)
            if p.secrets and not self.password_set:
                raise invalid("保存密钥前请先设置主密码。")
            if self._store.name_taken(s, NotifyChannelRow, p.name, draft.id):
                raise invalid(f"渠道名称「{p.name}」已存在。")
            now = db.now_utc()
            if draft.id:
                row = self._channel_row(s, draft.id)
            else:
                row = NotifyChannelRow(id=db.new_id(), type=draft.type, created_at=now)
                s.add(row)
            row.name = p.name
            row.enabled = int(draft.enabled)
            row.remark = (draft.remark or "").strip()[:500]
            row.config_json = db.dumps(p.plain)
            row.secret_blob = self._box.encrypt(p.secrets)
            row.secret_hints_json = db.dumps({
                f.key: mask_secret(p.secrets[f.key], f.mask)
                for f in p.adapter.fields if f.key in p.secrets
            })
            row.updated_at = now
            return row.id

    def set_channel_enabled(self, channel_id: str, enabled: bool) -> None:
        with self._write_lock, self._store.tx() as s:
            row = self._channel_row(s, channel_id)
            row.enabled, row.updated_at = int(enabled), db.now_utc()

    def delete_channel(self, channel_id: str) -> None:
        with self._write_lock, self._store.tx() as s:
            row = self._channel_row(s, channel_id)
            users = [r.name for r in self._rules(s) if channel_id in r.channel_ids]
            if users:
                raise invalid("该渠道正被以下推送规则使用，请先解除引用：" + "、".join(users))
            s.delete(row)

    def test_channel(
        self,
        draft: ChannelDraft,
        *,
        grant: str | None = None,
        recipient_ids: Sequence[str] = (),
        test_email: str = "",
    ) -> DeliveryResult:
        """用表单内容发送测试消息。配置或授权问题抛出 AppError。"""
        with self._store.tx() as s:
            p = self._prepare(s, replace(draft, name=draft.name.strip() or "测试渠道"), grant)
        extra: tuple[str, ...] = ()
        if p.adapter.accepts_email and test_email.strip():
            if not is_email(test_email.strip()):
                raise invalid("测试收件地址格式不正确。")
            extra = (test_email.strip(),)
        message = Message("【测试消息】自动化执行工具",
                          f"渠道「{p.name}」配置成功。\n时间：{datetime.now():%Y-%m-%d %H:%M:%S}")
        task = _Task(draft.id, message, tuple(recipient_ids), extra, DeliveryMeta(source="test"))
        result, _ = self._deliver(task, p.adapter, p.config, p.secrets, limit=False)
        self._record(task, result, p.name, draft.type)
        return result

    # ---------- 接收人 ----------
    def list_recipients(self) -> list[Recipient]:
        with self._store.tx() as s:
            return [db.to_recipient(r) for r in self._store.rows(s, NotifyRecipientRow)]

    def save_recipient(self, r: Recipient) -> str:
        name = _name(r.name)
        email = (r.email or "").strip()
        mobile = re.sub(r"[\s-]", "", r.mobile or "")
        remark = (r.remark or "").strip()
        if email and not is_email(email):
            raise invalid("邮箱格式不正确。")
        if mobile and not _MOBILE.match(mobile):
            raise invalid("手机号格式不正确。")
        if len(remark) > 500:
            raise invalid("备注不能超过 500 个字符。")
        known = self.registry.identities()
        ids: dict[str, str] = {}
        for key, value in (r.external_ids or {}).items():
            value = str(value or "").strip()
            if key not in known or not value:
                continue
            label = known[key].identity_label
            if value.lower() in ("all", "@all"):
                raise invalid(f"{label} 不能填写 {value}。")
            if not _EXT_ID.match(value):
                raise invalid(f"{label} 只能包含字母、数字和 _ - . @，最长 128 位。")
            known[key].validate_identity(value)
            ids[key] = value
        with self._write_lock, self._store.tx() as s:
            if self._store.name_taken(s, NotifyRecipientRow, name, r.id):
                raise invalid(f"接收人「{name}」已存在。")
            now = db.now_utc()
            if r.id:
                row = s.get(NotifyRecipientRow, r.id)
                if row is None:
                    raise invalid("接收人不存在或已被删除。")
                kept = {k: v for k, v in db.loads(row.external_ids_json, {}).items()
                        if k not in known}
                ids = {**kept, **ids}
            else:
                row = NotifyRecipientRow(id=db.new_id(), created_at=now)
            if not (email or mobile or ids):
                raise invalid("请至少填写邮箱、手机号或一个外部应用 ID。")
            row.name, row.email, row.mobile, row.remark = name, email, mobile, remark
            row.external_ids_json = db.dumps(ids)
            row.enabled, row.updated_at = int(r.enabled), now
            s.add(row)
            return row.id

    def set_recipient_enabled(self, recipient_id: str, enabled: bool) -> None:
        with self._write_lock, self._store.tx() as s:
            row = s.get(NotifyRecipientRow, recipient_id)
            if row is None:
                raise invalid("接收人不存在或已被删除。")
            row.enabled, row.updated_at = int(enabled), db.now_utc()

    def _removal_plan(self, s: Session, recipient_id: str) -> list[tuple[NotifyRuleRow, Rule]]:
        channels = {c.id: c for c in self._store.rows(s, NotifyChannelRow)}
        people = {r.id: db.to_recipient(r) for r in self._store.rows(s, NotifyRecipientRow)}
        plan = []
        for row in self._store.rows(s, NotifyRuleRow):
            rule = db.to_rule(row)
            if recipient_id not in rule.recipient_ids:
                continue
            rule.recipient_ids.remove(recipient_id)
            if self._uncovered(rule, channels, people):
                rule.enabled = False
            plan.append((row, rule))
        return plan

    def recipient_usage(self, recipient_id: str) -> list[tuple[str, bool]]:
        """返回 (规则名, 删除后是否会被停用)。"""
        with self._store.tx() as s:
            return [(rule.name, bool(row.enabled) and not rule.enabled)
                    for row, rule in self._removal_plan(s, recipient_id)]

    def delete_recipient(self, recipient_id: str, *, detach: bool = False) -> None:
        with self._write_lock, self._store.tx() as s:
            row = s.get(NotifyRecipientRow, recipient_id)
            if row is None:
                return
            plan = self._removal_plan(s, recipient_id)
            if plan and not detach:
                raise invalid("该接收人正被推送规则使用：" + "、".join(r.name for _, r in plan))
            for rule_row, rule in plan:
                db.fill_rule(rule_row, rule)
            s.delete(row)

    # ---------- 规则 ----------
    def _rules(self, s: Session) -> list[Rule]:
        return [db.to_rule(r) for r in self._store.rows(s, NotifyRuleRow)]

    def list_rules(self) -> list[Rule]:
        with self._store.tx() as s:
            return self._rules(s)

    def _uncovered(self, rule: Rule, channels: dict, people: dict[str, Recipient]) -> str:
        """返回缺少有效接收人的必填型渠道名。"""
        chosen = [people[i] for i in rule.recipient_ids if i in people and people[i].enabled]
        for cid in rule.channel_ids:
            adapter = self.registry.get(channels[cid].type) if cid in channels else None
            if adapter and adapter.recipient_mode == RecipientMode.REQUIRED:
                if not any(adapter.target_of(p) for p in chosen):
                    return (f"渠道「{channels[cid].name}」"
                            f"需要至少一个填写了{adapter.missing_hint}的接收人。")
        return ""

    def check_rule(self, rule: Rule) -> None:
        self.save_rule(rule, dry=True)

    def save_rule(self, rule: Rule, *, dry: bool = False) -> str:
        rule = replace(
            rule,
            name=_name(rule.name),
            events=_unique(rule.events),
            channel_ids=_unique(rule.channel_ids),
            recipient_ids=_unique(rule.recipient_ids),
            triggers=_unique(rule.triggers),
            paths=_unique([p.strip().replace("\\", "/") for p in rule.paths]),
            template_id=rule.template_id or "default",
        )
        if not rule.events:
            raise invalid("请至少选择一个事件。")
        if not rule.channel_ids:
            raise invalid("请至少选择一个渠道。")
        for items, limit, label in ((rule.channel_ids, 10, "渠道"),
                                    (rule.recipient_ids, 50, "接收人"),
                                    (rule.paths, 20, "路径过滤条件")):
            if len(items) > limit:
                raise invalid(f"{label}最多 {limit} 个。")
        with self._write_lock, self._store.tx() as s:
            if self._store.name_taken(s, NotifyRuleRow, rule.name, rule.id):
                raise invalid(f"规则名称「{rule.name}」已存在。")
            channels = {c.id: c for c in self._store.rows(s, NotifyChannelRow)}
            people = {r.id: db.to_recipient(r) for r in self._store.rows(s, NotifyRecipientRow)}
            if any(c not in channels for c in rule.channel_ids):
                raise invalid("所选渠道已被删除，请重新选择。")
            if any(r not in people for r in rule.recipient_ids):
                raise invalid("所选接收人已被删除，请重新选择。")
            problem = self._uncovered(rule, channels, people)
            if problem:
                raise invalid(problem)
            if dry:
                return rule.id
            if rule.id:
                row = s.get(NotifyRuleRow, rule.id)
                if row is None:
                    raise invalid("规则不存在或已被删除。")
            else:
                row = NotifyRuleRow(id=db.new_id(), created_at=db.now_utc())
                s.add(row)
            db.fill_rule(row, rule)
            return row.id

    def set_rule_enabled(self, rule_id: str, enabled: bool) -> None:
        with self._write_lock:
            rule = next((r for r in self.list_rules() if r.id == rule_id), None)
            if rule is None:
                raise invalid("规则不存在或已被删除。")
            if enabled:
                self.save_rule(replace(rule, enabled=True))
                return
            with self._store.tx() as s:
                row = s.get(NotifyRuleRow, rule_id)
                row.enabled, row.updated_at = 0, db.now_utc()

    def delete_rule(self, rule_id: str) -> None:
        with self._write_lock, self._store.tx() as s:
            row = s.get(NotifyRuleRow, rule_id)
            if row is not None:
                s.delete(row)

    def coverage(self, channel_ids: Sequence[str], recipient_ids: Sequence[str]) -> list[str]:
        channels = {c.id: c for c in self.list_channels()}
        people = {r.id: r for r in self.list_recipients()}
        chosen = [people[i] for i in recipient_ids if i in people]
        lines = []
        for cid in channel_ids:
            ch = channels.get(cid)
            adapter = self.registry.get(ch.type) if ch else None
            if adapter is None or adapter.recipient_mode == RecipientMode.NONE:
                continue
            mention = adapter.recipient_mode == RecipientMode.MENTION
            if not chosen:
                need = adapter.recipient_mode == RecipientMode.REQUIRED
                lines.append(f"{ch.name}：{'请选择接收人' if need else '不指定接收人'}")
                continue
            ok = [p for p in chosen if p.enabled and adapter.target_of(p)]
            lack = [p.name for p in chosen if p.enabled and not adapter.target_of(p)]
            off = [p.name for p in chosen if not p.enabled]
            text = f"{ch.name}：{'将 @ ' if mention else ''}{len(ok)}/{len(chosen)} 人"
            if lack:
                text += f"，{'、'.join(lack)}缺少{adapter.missing_hint}"
            if off:
                text += f"，{'、'.join(off)}已停用"
            lines.append(text)
        return lines

    def rule_warnings(self, rule: Rule) -> list[str]:
        channels = {c.id: c for c in self.list_channels()}
        people = {r.id: r for r in self.list_recipients()}
        warnings = []
        for cid in rule.channel_ids:
            ch = channels.get(cid)
            adapter = self.registry.get(ch.type) if ch else None
            if adapter is None or adapter.recipient_mode == RecipientMode.NONE:
                continue
            lack = [people[i].name for i in rule.recipient_ids
                    if i in people and not adapter.target_of(people[i])]
            if lack:
                warnings.append(f"「{ch.name}」将跳过缺少{adapter.missing_hint}的接收人：{'、'.join(lack)}")
        if rule.enabled:
            for other in self.list_rules():
                if (other.id != rule.id and other.enabled
                        and set(other.events) & set(rule.events)
                        and set(other.channel_ids) & set(rule.channel_ids)):
                    warnings.append(f"与规则「{other.name}」有相同的事件和渠道，可能重复推送。")
        return warnings

    # ---------- 记录 ----------
    def list_records(self, status: str = "", channel_id: str = "",
                     limit: int = 200) -> list[Record]:
        return self._store.list_records(status, channel_id, limit)

    def latest_records(self) -> dict[str, Record]:
        return self._store.latest_by_channel()

    def clear_records(self) -> None:
        self._store.clear_records()

    def purge_records(self) -> None:
        try:
            self._store.purge_records()
        except Exception as exc:  # noqa: BLE001
            logger.warning("purge records failed: %s", type(exc).__name__)

    def unseen_failures(self) -> int:
        seen = self._store.get_setting(_SEEN)
        try:
            since = datetime.fromisoformat(seen) if seen else None
        except (TypeError, ValueError):
            since = None
        return self._store.count_failures_since(since)

    def mark_failures_seen(self) -> None:
        self._store.set_setting(_SEEN, db.now_utc().isoformat())

    def _record(self, task: _Task, result: DeliveryResult, name: str, type_: str) -> None:
        m = task.meta
        detail = "；".join(x for x in (result.detail, m.note) if x)
        try:
            self._store.add_record(
                source=m.source[:32], event_id=m.event_id, event_code=m.event_code,
                ref_id=m.ref_id[:64], rule_id=m.rule_id, rule_name=m.rule_name,
                channel_id=task.channel_id, channel_name=name, channel_type=type_,
                template_id=m.template_id, title=task.message.title[:255],
                body=task.message.body, status=str(result.status), detail=truncate(detail, 500),
                recipients_json=db.dumps({"delivered": result.delivered_to,
                                          "missed": result.missed}),
                attempts=result.attempts, duration_ms=result.duration_ms,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("write record failed: %s", type(exc).__name__)
            return
        with self._writes_lock:
            due = self._writes % 200 == 0
            self._writes += 1
        if due:
            self.purge_records()

    # ---------- 发送 ----------
    @staticmethod
    def _clean(message: Message) -> Message:
        try:
            level = Level(message.level)
        except ValueError:
            level = Level.INFO
        return Message(
            truncate(one_line(sanitize(message.title, personal=True)), TITLE_LIMIT) or "通知",
            truncate(sanitize(message.body, personal=True), BODY_LIMIT),
            level,
            {str(k): sanitize(str(v), personal=True) for k, v in (message.context or {}).items()},
        )

    def send(self, channel_id: str, message: Message, *, recipient_ids: Sequence[str] = (),
             extra_emails: Sequence[str] = (), source: str = "api") -> DeliveryResult:
        try:
            task = _Task(channel_id, self._clean(message), tuple(recipient_ids),
                         tuple(extra_emails), DeliveryMeta(source=source))
            result, _, _ = self._execute(task, wait=False)
            return result
        except Exception as exc:  # noqa: BLE001
            logger.error("send failed: %s", type(exc).__name__)
            return DeliveryResult(channel_id, DeliveryStatus.FAILED, "推送服务内部错误")

    def submit(self, channel_id: str, message: Message, *, recipient_ids: Sequence[str] = (),
               extra_emails: Sequence[str] = (), source: str = "api") -> bool:
        try:
            return self.enqueue(channel_id, self._clean(message), recipient_ids,
                                DeliveryMeta(source=source), extra_emails)
        except Exception as exc:  # noqa: BLE001
            logger.error("submit failed: %s", type(exc).__name__)
            return False

    def enqueue(self, channel_id: str, message: Message, recipient_ids: Sequence[str],
                meta: DeliveryMeta, extra_emails: Sequence[str] = ()) -> bool:
        """供订阅层投递已脱敏的消息。"""
        task = _Task(channel_id, message, tuple(recipient_ids), tuple(extra_emails), meta)
        return self._queue.put(channel_id, task)

    def _run_job(self, job: Job) -> Defer | None:
        task: _Task = job.payload
        can_retry = job.attempts == 0
        result, delay, retry = self._execute(task, wait=True, attempts=job.attempts,
                                             can_retry=can_retry)
        if delay:
            return Defer(delay)
        if retry:
            job.attempts = result.attempts
            return Defer(self.retry_delay, retry=True)
        return None

    def _drop_job(self, job: Job, reason: str) -> None:
        ch = self.get_channel(job.channel_id)
        result = DeliveryResult(job.channel_id, DeliveryStatus.FAILED, reason,
                                attempts=job.attempts)
        self._record(job.payload, result, ch.name if ch else "（已删除）", ch.type if ch else "")

    def _execute(self, task: _Task, *, wait: bool, attempts: int = 0,
                 can_retry: bool = False) -> tuple[DeliveryResult, float, bool]:
        with self._store.tx() as s:
            row = s.get(NotifyChannelRow, task.channel_id)
        cid = task.channel_id
        name, type_ = (row.name, row.type) if row else ("（已删除）", "")
        adapter = self.registry.get(type_) if row else None
        retry = False
        if row is None:
            result = DeliveryResult(cid, DeliveryStatus.FAILED, "渠道不存在")
        elif not row.enabled:
            result = DeliveryResult(cid, DeliveryStatus.SKIPPED, "渠道已停用")
        elif adapter is None:
            result = DeliveryResult(cid, DeliveryStatus.FAILED, "不支持的渠道类型")
        else:
            try:
                secrets = self._box.decrypt(row.secret_blob)
                config = adapter.normalize({**db.loads(row.config_json, {}), **secrets})
            except SecretError:
                result = DeliveryResult(cid, DeliveryStatus.FAILED, _BROKEN)
            except AppError as exc:
                result = DeliveryResult(cid, DeliveryStatus.FAILED, f"渠道配置无效：{exc.message}")
            else:
                result, retry = self._deliver(task, adapter, config, secrets, limit=True,
                                              wait=wait)
                if result is None:
                    return None, retry, False  # type: ignore[return-value]
                result.attempts += attempts if result.attempts else 0
                if retry and can_retry and not self._queue.closing:
                    return result, 0.0, True
        self._record(task, result, name, type_)
        return result, 0.0, False

    def _resolve(self, adapter: ChannelAdapter, task: _Task) -> tuple[list[Target], list[str]]:
        if adapter.recipient_mode == RecipientMode.NONE:
            return [], []
        targets: list[Target] = []
        missed: list[str] = []
        if task.recipient_ids:
            people = {r.id: r for r in self.list_recipients()}
            for rid in _unique(task.recipient_ids):
                r = people.get(rid)
                if r is None:
                    missed.append("未知接收人：已被删除")
                elif not r.enabled:
                    missed.append(f"{r.name}：已停用")
                elif (t := adapter.target_of(r)) is None:
                    missed.append(f"{r.name}：缺少{adapter.missing_hint}")
                else:
                    targets.append(t)
        if adapter.accepts_email:
            for addr in task.extra_emails:
                addr = str(addr).strip()
                if is_email(addr):
                    targets.append(Target(mask_email(addr), addr, "email"))
                else:
                    missed.append(f"{mask_email(addr) or '空地址'}：邮箱格式不正确")
        return targets, missed

    def _deliver(self, task: _Task, adapter: ChannelAdapter, config: dict, secrets: dict, *,
                 limit: bool, wait: bool = False) -> tuple[Any, Any]:
        cid = task.channel_id
        targets, missed = self._resolve(adapter, task)
        if adapter.recipient_mode == RecipientMode.REQUIRED and not targets:
            failed = DeliveryResult(cid, DeliveryStatus.FAILED, "没有可用的接收人", missed=missed)
            return failed, False
        if limit:
            delay = self._limiter.acquire(cid, adapter.rate_limit, adapter.min_interval)
            if delay:
                if wait:
                    return None, delay
                return DeliveryResult(cid, DeliveryStatus.FAILED, "超过发送频率限制"), False
        started = time.monotonic()
        try:
            out = adapter.send(config, task.message, targets)
        except Exception as exc:  # noqa: BLE001
            logger.error("channel %s send crashed: %s", adapter.type, type(exc).__name__)
            out = SendOutcome(False, f"发送异常（{type(exc).__name__}）")
        elapsed = int((time.monotonic() - started) * 1000)
        detail = truncate(sanitize(scrub(out.detail, [*secret_values(secrets),
                                                      *(t.value for t in targets)]),
                                   personal=True), 500)
        if out.skipped:
            return DeliveryResult(cid, DeliveryStatus.SKIPPED, detail, duration_ms=elapsed), False
        if not out.ok:
            return (DeliveryResult(cid, DeliveryStatus.FAILED, detail, missed=missed, attempts=1,
                                   duration_ms=elapsed), out.retryable)
        delivered = [t.name for t in targets if t.value not in out.failed_targets]
        missed += [f"{t.name}：{out.failed_targets[t.value]}" for t in targets
                   if t.value in out.failed_targets]
        status = DeliveryStatus.PARTIAL if missed else DeliveryStatus.SUCCESS
        return DeliveryResult(cid, status, detail, delivered, missed, 1, elapsed), False

    # ---------- 生命周期 ----------
    def flush(self, timeout: float = 5.0) -> bool:
        end = time.monotonic() + timeout
        if self.dispatcher is not None and not self.dispatcher.flush(timeout):
            return False
        return self._queue.flush(end - time.monotonic())

    def shutdown(self, timeout: float = 5.0) -> None:
        try:
            end = time.monotonic() + timeout
            if self.dispatcher is not None:
                self.dispatcher.stop(timeout)
            self._queue.shutdown(max(0.0, end - time.monotonic()))
        except Exception as exc:  # noqa: BLE001
            logger.warning("shutdown failed: %s", type(exc).__name__)
