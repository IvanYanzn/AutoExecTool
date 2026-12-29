import smtplib

import httpx
import pytest

from autoexectool.domain.errors import AppError
from autoexectool.notification.channels import dingtalk, feishu
from autoexectool.notification.channels.base import Target
from autoexectool.notification.channels.email import EmailChannel
from autoexectool.notification.channels.system import SystemChannel
from autoexectool.notification.channels.webhook import WebhookChannel
from autoexectool.notification.channels.wecom import WecomChannel
from autoexectool.notification.models import Message, Recipient
from autoexectool.notification.sanitize import sanitize

WECOM = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=0123456789abcdef0123"
DING = "https://oapi.dingtalk.com/robot/send?access_token=0123456789abcdef0123"
FEISHU = "https://open.feishu.cn/open-apis/bot/v2/hook/0123456789abcdef0123"
MSG = Message("标题", "正文")
PEOPLE = [Target("甲", "u1"), Target("乙", "13800000000", "mobile")]


def test_signatures():
    assert dingtalk.sign("1599360473000", "SECtest") == \
        "9uMBwWNha8Pcr4QQCL9YQitwL0E0g2JIxycWz23gAkE="
    assert feishu.sign("1599360473", "test") == "NVcdmaRhTlOqmXksontxmKEP4AYWAMD5VOczwSqarks="


def test_wecom(fake_http):
    ch = WecomChannel()
    cfg = ch.normalize({"webhook_url": WECOM})
    assert ch.send(cfg, Message("t", "长" * 2000), PEOPLE).ok
    text = fake_http.body["text"]
    assert len(text["content"].encode()) <= 2048
    assert text["mentioned_list"] == ["u1"]
    assert text["mentioned_mobile_list"] == ["13800000000"]
    fake_http.reply = {"errcode": 93000, "errmsg": "invalid"}
    out = ch.send(cfg, MSG, [])
    assert not out.ok and not out.retryable and "无效" in out.detail
    fake_http.reply = {"errcode": -1}
    assert ch.send(cfg, MSG, []).retryable


def test_target_fallback():
    ch = WecomChannel()
    assert ch.target_of(Recipient("1", "a", mobile="13800000000")).kind == "mobile"
    assert ch.target_of(Recipient("1", "a", mobile="1", external_ids={"wecom": "x"})).value == "x"


def test_dingtalk(fake_http):
    ch = dingtalk.DingtalkChannel()
    cfg = ch.normalize({"webhook_url": DING, "sign_secret": "SECx", "keyword": "告警"})
    fake_http.reply = {"errcode": "0"}
    assert ch.send(cfg, MSG, PEOPLE).ok
    assert "sign=" in str(fake_http.requests[-1].url)
    assert fake_http.body["text"]["content"].startswith("【告警】")
    assert fake_http.body["at"] == {"atMobiles": ["13800000000"], "atUserIds": ["u1"],
                                    "isAtAll": False}
    fake_http.reply = {"errcode": 410100}
    assert not ch.send(cfg, MSG, []).retryable


def test_feishu(fake_http):
    ch = feishu.FeishuChannel()
    cfg = ch.normalize({"webhook_url": FEISHU, "sign_secret": "s"})
    msg = Message("t", '<at user_id="all">x</at>' + '"' * 20000)
    assert ch.send(cfg, msg, [Target('<张>"', "ou_abc")]).ok
    text = fake_http.body["content"]["text"]
    assert text.count("<at") == 1 and text.endswith('<at user_id="ou_abc">张</at>')
    assert len(fake_http.requests[-1].content) <= 16 * 1024
    assert fake_http.body["sign"]
    fake_http.reply = {"StatusCode": 0}
    assert ch.send(cfg, MSG, []).ok
    fake_http.reply = {"code": 11232}
    assert ch.send(cfg, MSG, []).retryable
    with pytest.raises(AppError):
        ch.validate_identity("zhangsan")


@pytest.mark.parametrize("url", [
    "http://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=1",
    "https://evil.com/cgi-bin/webhook/send?key=1",
    "https://qyapi.weixin.qq.com.evil.com/cgi-bin/webhook/send?key=1",
    "https://u:p@qyapi.weixin.qq.com/cgi-bin/webhook/send?key=1",
    "https://qyapi.weixin.qq.com:8443/cgi-bin/webhook/send?key=1",
    "https://qyapi.weixin.qq.com/cgi-bin/webhook/send",
])
def test_bot_url_rejected(url):
    with pytest.raises(AppError):
        WecomChannel().normalize({"webhook_url": url})


def test_webhook(fake_http):
    ch = WebhookChannel()
    for bad in ({"url": "http://example.com/x"}, {"url": "http://8.8.8.8/x"},
                {"url": "http://10.0.0.1/x", "headers": {"A": "b"}},
                {"url": "https://e.com", "headers": {"Host": "b"}},
                {"url": "https://e.com", "headers": {"A": "b\r\nC: d"}}):
        with pytest.raises(AppError):
            ch.normalize(bad)
    ch.normalize({"url": "http://192.168.1.2:8080/x"})
    cfg = ch.normalize({"url": "https://e.com/h", "headers": {"Authorization": "Bearer t"}})
    assert ch.send(cfg, MSG, [Target("甲", "u1")]).ok
    assert fake_http.body["recipients"] == [{"name": "甲", "id": "u1"}]
    assert fake_http.requests[-1].headers["Authorization"] == "Bearer t"
    fake_http.status = 503
    assert ch.send(cfg, MSG, []).retryable
    fake_http.status = 302
    assert not ch.send(cfg, MSG, []).ok
    fake_http.error = httpx.ConnectError("x")
    assert ch.send(cfg, MSG, []).retryable
    fake_http.error = httpx.ReadTimeout("x")
    assert not ch.send(cfg, MSG, []).retryable


class FakeSMTP:
    def __init__(self, refused=None, error=None):
        self.refused, self.error, self.calls = refused or {}, error, []

    def starttls(self, context=None):
        raise smtplib.SMTPNotSupportedError("no")

    def login(self, u, p):
        if self.error:
            raise self.error

    def send_message(self, mail, from_addr, to_addrs):
        self.calls.append((mail, to_addrs))
        return self.refused

    def quit(self):
        pass


MAIL = {"host": "smtp.e.com", "username": "ops@e.com", "password": "pw", "from_addr": "ops@e.com"}


def test_email(monkeypatch):
    ch = EmailChannel()
    cfg = ch.normalize(MAIL)
    smtp = FakeSMTP({"b@e.com": (550, b"no")})
    monkeypatch.setattr(ch, "_connect", lambda c: smtp)
    targets = [Target("a", "a@e.com"), Target("a2", "A@e.com"), Target("b", "b@e.com")]
    out = ch.send(cfg, Message("a\nBcc: x@y.z", "正文"), targets)
    mail, to = smtp.calls[0]
    assert out.ok and list(out.failed_targets) == ["b@e.com"]
    assert to == ["a@e.com", "b@e.com"] and mail["To"] == "ops@e.com" and mail["Bcc"] is None
    assert "a@e.com" not in mail.as_string()

    smtp.error = smtplib.SMTPAuthenticationError(535, b"x")
    assert "认证失败" in ch.send(cfg, MSG, targets).detail
    assert "STARTTLS" in ch.send({**cfg, "security": "starttls"}, MSG, targets).detail
    assert len(smtp.calls) == 1


def test_email_validation():
    ch = EmailChannel()
    for bad in ({**MAIL, "security": "none"}, {**MAIL, "host": "10.0.0.1", "security": "none"},
                {**MAIL, "password": ""}, {**MAIL, "from_addr": "x"}):
        with pytest.raises(AppError):
            ch.normalize(bad)
    ch.normalize({"host": "10.0.0.1", "security": "none", "port": 25, "from_addr": "a@e.com"})


def test_system():
    ch, got = SystemChannel(), []
    assert ch.send({}, MSG, []).skipped
    ch.notifier = lambda *a: got.append(a) or True
    assert ch.send(ch.normalize({}), Message("t" * 100, "b" * 500), []).ok
    assert len(got[0][0]) == 60 and len(got[0][1]) == 250 and got[0][3] == 8


@pytest.mark.parametrize("raw,leak", [
    ("password=hunter2", "hunter2"),
    ('{"db_password": "hun ter2"}', "ter2"),
    ("Authorization: Bearer abc.def", "abc.def"),
    ("mysql://root:s3cr3t@db/x", "s3cr3t"),
    ("https://x.com/?a=1&key=kkk1", "kkk1"),
    ("run --token tok123 now", "tok123"),
    ("-----BEGIN RSA PRIVATE KEY-----\nMIIE\n-----END RSA PRIVATE KEY-----", "MIIE"),
    ("MIIE\n-----END PRIVATE KEY-----\nafter", "MIIE"),
    ("call 13812345678", "13812345678"),
    ("id 110101199003071234", "110101199003071234"),
])
def test_sanitize(raw, leak):
    assert leak not in sanitize(raw, personal=True)
