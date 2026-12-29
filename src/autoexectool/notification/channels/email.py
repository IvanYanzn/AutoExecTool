from __future__ import annotations

import re
import smtplib
import ssl
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Any

from autoexectool.notification.channels.base import (
    ChannelAdapter,
    FieldSpec,
    RecipientMode,
    SendOutcome,
    Target,
    is_email,
    is_intranet,
)
from autoexectool.notification.models import Message, Recipient, invalid
from autoexectool.notification.sanitize import one_line

_HOST = re.compile(r"^[A-Za-z0-9._:-]+$")


def _preset(name: str, host: str) -> tuple[str, dict[str, Any]]:
    return name, {"host": host, "security": "ssl", "port": 465}


class EmailChannel(ChannelAdapter):
    type = "email"
    label = "邮箱"
    guide = "通过 SMTP 发送邮件。多数邮箱需先在邮箱设置中开启 SMTP，并使用授权码代替登录密码。"
    recipient_mode = RecipientMode.REQUIRED
    missing_hint = "邮箱"
    accepts_email = True
    rate_limit = (30, 60)
    fields = (
        FieldSpec("host", "SMTP 服务器", required=True, binds_secret=True,
                  placeholder="smtp.example.com"),
        FieldSpec("security", "加密方式", "choice", required=True, default="ssl",
                  binds_secret=True,
                  choices=(("ssl", "SSL/TLS"), ("starttls", "STARTTLS"),
                           ("none", "不加密（仅内网中继）"))),
        FieldSpec("port", "端口", "int", required=True, default=465, minimum=1, maximum=65535,
                  binds_secret=True),
        FieldSpec("username", "账号", binds_secret=True, help="留空表示不登录，适用于内网中继"),
        FieldSpec("password", "密码或授权码", "secret", secret=True),
        FieldSpec("from_addr", "发件地址", required=True, placeholder="ops@example.com"),
        FieldSpec("from_name", "发件人名称", default="自动化执行工具", advanced=True),
    )
    presets = (
        _preset("QQ 邮箱", "smtp.qq.com"),
        _preset("163 邮箱", "smtp.163.com"),
        _preset("腾讯企业邮", "smtp.exmail.qq.com"),
        _preset("阿里企业邮", "smtp.qiye.aliyun.com"),
        _preset("飞书邮箱", "smtp.feishu.cn"),
    )
    links = {
        ("security", "ssl"): {"port": 465},
        ("security", "starttls"): {"port": 587},
        ("security", "none"): {"port": 25},
    }
    autofill = (("username", "from_addr"),)

    def validate(self, config: dict[str, Any]) -> dict[str, Any]:
        config["host"] = config["host"].lower()
        if not _HOST.match(config["host"]):
            raise invalid("SMTP 服务器只需填写主机名，例如 smtp.example.com。")
        if not is_email(config["from_addr"]):
            raise invalid("发件地址格式不正确。")
        config["from_name"] = one_line(config["from_name"])
        if config["security"] == "none":
            if not is_intranet(config["host"]):
                raise invalid("不加密连接只能用于内网 IP 地址或 localhost。")
            if config["username"] or config["password"]:
                raise invalid("不加密连接不能填写账号和密码。")
        if config["username"] and not config["password"]:
            raise invalid("填写账号后必须填写密码或授权码。")
        if config["password"] and not config["username"]:
            raise invalid("填写密码后必须填写账号。")
        return config

    def target_of(self, r: Recipient) -> Target | None:
        return Target(r.name, r.email, "email") if r.email else None

    def describe(self, config: dict[str, Any]) -> str:
        return f"{config.get('from_addr', '')} · {config.get('host', '')}:{config.get('port', '')}"

    def _connect(self, config: dict[str, Any]) -> smtplib.SMTP:
        host, port = config["host"], int(config["port"])
        if config["security"] == "ssl":
            return smtplib.SMTP_SSL(host, port, timeout=15, context=ssl.create_default_context())
        return smtplib.SMTP(host, port, timeout=15)

    def send(self, config: dict[str, Any], message: Message, targets: list[Target]) -> SendOutcome:
        addrs: dict[str, str] = {}
        for t in targets:
            addrs.setdefault(t.value.lower(), t.value)
        to_addrs = list(addrs.values())
        sender = config["from_addr"]
        mail = EmailMessage()
        mail["Subject"] = one_line(message.title)
        mail["From"] = Address(display_name=one_line(config.get("from_name") or ""),
                               addr_spec=sender)
        # 多个收件人时只放进信封，收件人之间互相不可见
        mail["To"] = to_addrs[0] if len(to_addrs) == 1 else sender
        mail["Date"] = formatdate(localtime=True)
        mail["Message-ID"] = make_msgid(domain=sender.rsplit("@", 1)[-1])
        mail.set_content(message.body or message.title, charset="utf-8")

        try:
            smtp = self._connect(config)
        except ssl.SSLCertVerificationError:
            return SendOutcome(False, "邮件服务器证书校验失败")
        except ssl.SSLError:
            return SendOutcome(False, "SSL 握手失败，请检查端口与加密方式是否匹配")
        except smtplib.SMTPException:
            return SendOutcome(False, "邮件服务器未正常响应，请检查端口与加密方式")
        except (TimeoutError, OSError):
            return SendOutcome(False, "无法连接邮件服务器", retryable=True)

        try:
            if config["security"] == "starttls":
                try:
                    smtp.starttls(context=ssl.create_default_context())
                except ssl.SSLCertVerificationError:
                    return SendOutcome(False, "邮件服务器证书校验失败")
                except (smtplib.SMTPException, OSError):
                    return SendOutcome(False, "STARTTLS 协商失败，已停止发送")
            if config.get("username"):
                smtp.login(config["username"], config["password"])
            refused = smtp.send_message(mail, from_addr=sender, to_addrs=to_addrs) or {}
        except smtplib.SMTPAuthenticationError:
            return SendOutcome(False, "邮箱认证失败，请检查账号和密码（授权码）")
        except smtplib.SMTPRecipientsRefused:
            return SendOutcome(False, "所有收件人都被邮件服务器拒绝")
        except smtplib.SMTPSenderRefused as exc:
            return SendOutcome(False, f"发件地址被拒绝（{exc.smtp_code}）")
        except smtplib.SMTPResponseException as exc:
            return SendOutcome(False, f"邮件服务器拒绝请求（{exc.smtp_code}）")
        except (smtplib.SMTPException, OSError, UnicodeError) as exc:
            return SendOutcome(False, f"邮件发送失败（{type(exc).__name__}）")
        finally:
            try:
                smtp.quit()
            except Exception:  # noqa: BLE001
                smtp.close()

        refused_keys = {k.lower(): v for k, v in refused.items()}
        failed = {
            t.value: f"被邮件服务器拒绝（{refused_keys[t.value.lower()][0]}）"
            for t in targets
            if t.value.lower() in refused_keys
        }
        if failed and len(failed) == len(targets):
            return SendOutcome(False, "所有收件人都被邮件服务器拒绝")
        return SendOutcome(True, "邮件已发送", failed_targets=failed)
