import pytest

from autoexectool.domain.errors import AppError
from autoexectool.notification.models import AuthRequired, ChannelDraft, Message
from autoexectool.notification.secrets import FULL_MASK, GrantKeeper, mask_secret
from autoexectool.security.crypto import MasterKeyManager

MAIL = {"host": "smtp.e.com", "port": 465, "security": "ssl", "username": "ops@e.com",
        "from_addr": "ops@e.com"}


@pytest.fixture
def cid(notify):
    return notify.save_channel(ChannelDraft("m", "email", MAIL, {"password": "topsecret"}))


def test_mask():
    url = "https://oapi.dingtalk.com/robot/send?access_token=0123456789abcdefa1b2"
    assert mask_secret(url, "tail") == "https://oapi.dingtalk.com/…****a1b2"
    assert mask_secret("https://e.com/hook", "tail") == FULL_MASK
    assert mask_secret("whatever") == FULL_MASK


def test_verify_does_not_unlock(tmp_path):
    mk = MasterKeyManager(tmp_path)
    assert not mk.verify("x")
    mk.initialize("pass1234")
    mk.lock()
    assert mk.verify("pass1234") and not mk.verify("nope")
    assert not mk.is_unlocked


def test_grant_scope_and_expiry():
    now = [0.0]
    keeper = GrantKeeper(lambda p: p == "ok", lambda: True, clock=lambda: now[0])
    token = keeper.authorize("a", "ok")
    assert keeper.valid("a", token) and not keeper.valid("b", token)
    now[0] = 301
    assert not keeper.valid("a", token)
    for _ in range(5):
        with pytest.raises(AppError):
            keeper.authorize("a", "bad")
    with pytest.raises(AppError, match="次数过多"):
        keeper.authorize("a", "ok")
    now[0] = 400
    token = keeper.authorize("a", "ok")
    keeper.revoke(token)
    assert not keeper.valid("a", token)


def test_reveal_requires_grant(notify, cid):
    with pytest.raises(AuthRequired):
        notify.reveal_secret(cid, "password", None)


@pytest.mark.parametrize("cfg,sec", [
    ({"host": "evil.com"}, {}), ({"port": 25}, {}), ({"security": "starttls"}, {}),
    ({"username": "x"}, {}), ({}, {"password": "new"}), ({}, {"password": None}),
])
def test_guarded_changes(notify, cid, cfg, sec):
    draft = ChannelDraft("m", "email", {**MAIL, **cfg}, sec, id=cid)
    with pytest.raises(AuthRequired):
        notify.save_channel(draft)
    with pytest.raises(AuthRequired):
        notify.test_channel(draft, test_email="a@e.com")


def test_allowed_changes(notify, cid):
    notify.save_channel(ChannelDraft("m2", "email", {**MAIL, "from_name": "n"}, id=cid))
    grant = notify.authorize(cid, "pass1234")
    notify.save_channel(ChannelDraft("m2", "email", MAIL, {"password": "new"}, id=cid), grant)
    assert notify.reveal_secret(cid, "password", grant) == "new"


def test_secret_scrubbed_from_errors(notify, fake_http):
    url = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=LEAKYLEAKYLEAKY123"
    cid = notify.save_channel(ChannelDraft("w", "wecom", {}, {"webhook_url": url}))
    fake_http.reply = {"errcode": 1, "errmsg": "bad LEAKYLEAKYLEAKY123"}
    assert "LEAKY" not in notify.send(cid, Message("t", "b")).detail
