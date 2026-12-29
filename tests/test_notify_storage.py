from dataclasses import replace

import pytest

from autoexectool.domain.errors import AppError
from autoexectool.notification.models import ChannelDraft, Message, Recipient, Rule
from autoexectool.notification.secrets import SecretBox, SecretError
from autoexectool.notification.storage import NotifyChannelRow, NotifyRecipientRow

URL = "https://oapi.dingtalk.com/robot/send?access_token=SUPERSECRETVALUE1234"
MAIL = {"host": "smtp.e.com", "from_addr": "ops@e.com"}


def _ding(notify):
    return notify.save_channel(ChannelDraft("群", "dingtalk", {}, {"webhook_url": URL}))


def test_channel_roundtrip(notify):
    cid = _ding(notify)
    with notify._store.tx() as s:
        row = s.get(NotifyChannelRow, cid)
        assert "SUPERSECRET" not in row.secret_blob + row.config_json + row.secret_hints_json
    view = notify.find_channel("群")
    assert view.id == cid and "SUPERSECRET" not in repr(view)
    notify.save_channel(ChannelDraft("群2", "dingtalk", {"keyword": "k"}, id=cid))
    grant = notify.authorize(cid, "pass1234")
    assert notify.reveal_secret(cid, "webhook_url", grant) == URL
    with pytest.raises(AppError):
        notify.save_channel(ChannelDraft("群2", "fake"))
    with pytest.raises(AppError):
        notify.save_channel(ChannelDraft("群2", "fake", id=cid))
    notify.delete_channel(cid)
    assert notify.list_channels() == []


def test_broken_secret(notify):
    cid = _ding(notify)
    with notify._store.tx() as s:
        s.get(NotifyChannelRow, cid).secret_blob = "dpapi:v1:AAAA"
    assert notify.get_channel(cid).secrets_broken
    assert "重新填写" in notify.send(cid, Message("t", "b")).detail
    notify.save_channel(ChannelDraft("群", "dingtalk", {}, {"webhook_url": URL}, id=cid))
    assert not notify.get_channel(cid).secrets_broken


def test_unknown_type(notify):
    cid = notify.save_channel(ChannelDraft("x", "fake"))
    with notify._store.tx() as s:
        s.get(NotifyChannelRow, cid).type = "future"
    assert not notify.get_channel(cid).supported
    assert notify.send(cid, Message("t", "b")).status == "failed"
    notify.delete_channel(cid)


def test_fernet_box(tmp_path):
    box = SecretBox(tmp_path, use_dpapi=False)
    blob = box.encrypt({"a": "b"})
    assert box.decrypt(blob) == {"a": "b"}
    (tmp_path / "notify.key").unlink()
    with pytest.raises(SecretError):
        box.decrypt(blob)


@pytest.mark.parametrize("kw", [
    {}, {"email": "bad"}, {"mobile": "12"}, {"external_ids": {"wecom": "@all"}},
    {"external_ids": {"feishu": "abc"}}, {"external_ids": {"wecom": "a|b"}},
])
def test_recipient_validation(notify, kw):
    with pytest.raises(AppError):
        notify.save_recipient(Recipient("", "张三", **kw))


def test_recipient_keeps_unknown_ids(notify):
    rid = notify.save_recipient(Recipient("", "张三", mobile="138-0000-0000"))
    with notify._store.tx() as s:
        s.get(NotifyRecipientRow, rid).external_ids_json = '{"other": "1"}'
    r = notify.list_recipients()[0]
    assert r.mobile == "13800000000"
    notify.save_recipient(replace(r, external_ids={"wecom": "zs"}))
    assert notify.list_recipients()[0].external_ids == {"other": "1", "wecom": "zs"}


def test_rule_references(notify):
    cid = notify.save_channel(ChannelDraft("邮件", "email", MAIL))
    rid = notify.save_recipient(Recipient("", "张三", email="z@e.com"))
    rule = Rule("r", ["execution.failed"], [cid])
    with pytest.raises(AppError):
        notify.save_rule(rule)
    notify.save_rule(replace(rule, recipient_ids=[rid], paths=["prod\\*"]))
    assert notify.list_rules()[0].paths == ["prod/*"]
    assert notify.rule_warnings(replace(rule, name="r2", recipient_ids=[rid]))
    with pytest.raises(AppError, match="r"):
        notify.delete_channel(cid)
    with pytest.raises(AppError):
        notify.delete_recipient(rid)
    assert notify.recipient_usage(rid) == [("r", True)]
    notify.delete_recipient(rid, detach=True)
    left = notify.list_rules()[0]
    assert left.recipient_ids == [] and not left.enabled


def test_records(notify):
    notify.send("missing", Message("t", "b"))
    assert notify.unseen_failures() == 1
    notify.mark_failures_seen()
    assert notify.unseen_failures() == 0
    notify._store.purge_records(keep=0)
    assert notify.list_records() == []
