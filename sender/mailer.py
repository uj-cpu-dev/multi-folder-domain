"""Putting one message on the wire.

The only module here that speaks SMTP. Everything it needs to decide
*whether* to send has already been decided elsewhere — this asks, in
order, and sends only if all three say yes:

  preflight   is the sending domain set up (MX, SPF, DKIM, DMARC)?
  Budget      is it a working hour, under every cap, not a repeat,
              not an opt-out, and in test mode an allowed address?
  SMTP        did the provider accept it?

ORDER MATTERS, AND THIS IS THE ORDER

The domain check comes before the claim. A domain with no DKIM is not a
send that failed, it is a send that never should have been attempted, and
writing a failed row for it would put noise in the ledger for something
that is a configuration problem rather than a delivery one.

The claim comes before the message is built. claim() is the only thing
that authorises a send, and it writes a 'sending' row inside a locked
transaction, so two threads cannot both be handed the last of the day's
allowance. Everything after it either marks that row sent or marks it
failed — there is no path that leaves it hanging.

TLS IS NOT OPTIONAL

The password goes over this connection. If the server does not offer
STARTTLS, this raises rather than falling back to plaintext. A provider
that has stopped offering TLS is a provider something is wrong with.

NO NETWORK IN THE TESTS

The SMTP connection is made through a `connect` callable, the same trick
preflight uses for DNS. The real one returns smtplib.SMTP; the tests
return an object that records what it was asked to do. That is the only
way to test "the provider rejected the recipient" without a provider.
"""

from __future__ import annotations

import smtplib
import ssl
from dataclasses import dataclass
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Any, Callable

# Reasons a send did not happen. The Budget ones are passed straight
# through, so a caller only ever looks at one set of strings.
DOMAIN_NOT_READY = "domain_not_ready"
UNKNOWN_SENDER = "unknown_sender"
BAD_MESSAGE = "bad_message"
SMTP_REFUSED = "smtp_refused"          # the provider said no, permanently
SMTP_UNAVAILABLE = "smtp_unavailable"  # try again later
SENT = "sent"

DEFAULT_TIMEOUT = 30.0


class SendFailed(Exception):
    """SMTP would not take it. `permanent` says whether retrying is futile."""

    def __init__(self, message: str, permanent: bool = False):
        super().__init__(message)
        self.permanent = permanent


@dataclass(frozen=True)
class Message:
    """What to say. Not who to, and not from whom."""
    subject: str
    text: str
    html: str = ""


@dataclass(frozen=True)
class Result:
    sent: bool
    reason: str
    detail: str = ""
    message_id: str = ""
    claim_id: int | None = None


def _no_breaks(value: str, field: str) -> str:
    """A newline in a header is how someone else's Bcc gets added."""
    if any(c in value for c in "\r\n"):
        raise ValueError(f"{field} cannot contain a line break")
    return value


def build(identity, recipient: str, message: Message,
          now: datetime | None = None) -> EmailMessage:
    """The message itself, with the headers that make it deliverable."""
    subject = _no_breaks((message.subject or "").strip(), "subject")
    if not subject:
        raise ValueError("a message with no subject looks like spam to a filter")
    if not (message.text or "").strip():
        raise ValueError("a message needs a plain-text body, even if it has HTML")
    recipient = _no_breaks((recipient or "").strip().lower(), "recipient")
    if "@" not in recipient:
        raise ValueError(f"{recipient!r} is not an email address")

    mail = EmailMessage()
    mail["From"] = identity.header
    mail["To"] = recipient
    mail["Subject"] = subject
    mail["Date"] = formatdate(
        (now or datetime.now(timezone.utc)).timestamp(), localtime=False)

    # Generated on the sending domain so the Message-ID matches the From
    # domain — receivers notice when it does not — and kept, so a row in
    # the ledger can be tied to a message in the mailbox.
    mail["Message-ID"] = make_msgid(domain=identity.domain)

    # A way out that does not depend on this application being up. One-click
    # (RFC 8058) is deliberately absent: it needs a URL that accepts POST,
    # and advertising one that does not exist is worse than not offering it.
    mail["List-Unsubscribe"] = f"<mailto:{identity.address}?subject=unsubscribe>"

    mail.set_content(message.text)
    if message.html.strip():
        mail.add_alternative(message.html, subtype="html")
    return mail


def live_connect(timeout: float = DEFAULT_TIMEOUT) -> Callable[[str, int], Any]:
    """The real SMTP connection. Imported here so tests never need one."""
    def connect(host: str, port: int):
        return smtplib.SMTP(host, port, timeout=timeout)
    return connect


def deliver(identity, host: str, port: int, mail: EmailMessage,
            connect: Callable[[str, int], Any] | None = None) -> str:
    """Hand it to the provider. Returns the Message-ID. Raises SendFailed.

    The password is read here and nowhere else, and only once the
    connection is already encrypted.
    """
    connect = connect or live_connect()
    try:
        server = connect(host, port)
    except (OSError, smtplib.SMTPException) as exc:
        raise SendFailed(f"could not reach {host}:{port} — {exc}",
                         permanent=False) from exc

    try:
        server.ehlo()
        if not server.has_extn("starttls"):
            # Never fall back. The password is about to cross this wire.
            raise SendFailed(
                f"{host}:{port} does not offer STARTTLS, so the password "
                "would go in clear. Refusing to send.", permanent=True)
        server.starttls(context=ssl.create_default_context())
        server.ehlo()

        try:
            server.login(identity.username, identity.password())
        except smtplib.SMTPAuthenticationError as exc:
            raise SendFailed(
                f"{identity.username} was refused by {host} ({exc.smtp_code}). "
                f"Check the mailbox exists and that ${identity.password_env} "
                f"holds its current password.", permanent=True) from exc

        server.send_message(mail)
        return str(mail["Message-ID"])

    except smtplib.SMTPResponseException as exc:
        # 5xx is a decision, 4xx is a mood. Only one is worth retrying.
        permanent = 500 <= int(exc.smtp_code or 0) < 600
        detail = exc.smtp_error
        if isinstance(detail, bytes):
            detail = detail.decode("utf-8", "replace")
        raise SendFailed(f"{exc.smtp_code} {detail}", permanent=permanent) from exc
    except SendFailed:
        raise
    except (OSError, smtplib.SMTPException) as exc:
        raise SendFailed(f"{type(exc).__name__}: {exc}", permanent=False) from exc
    finally:
        try:
            server.quit()
        except Exception:                                  # noqa: BLE001
            # A provider that hangs up before QUIT has still taken the
            # message. Losing the connection here must not turn a send
            # that happened into one recorded as failed.
            pass


class Mailer:
    """One place where a message is authorised, built, sent and recorded."""

    def __init__(self, budget, identities: dict, gate, host: str, port: int,
                 connect: Callable[[str, int], Any] | None = None):
        self._budget = budget
        self._ids = identities
        self._gate = gate
        self._host = host
        self._port = port
        self._connect = connect

    def send_one(self, sender: str, recipient: str, message: Message,
                 now: datetime, test_copy: bool = False,
                 list_id: int | None = None) -> Result:
        who = self._ids.get(sender)
        if who is None:
            return Result(False, UNKNOWN_SENDER,
                          f"{sender!r} is not in 'senders'")

        # Before the claim: a domain that is not set up is a configuration
        # problem, not a delivery failure, and does not belong in the ledger.
        if self._gate is not None:
            try:
                check = self._gate.check(who.domain)
            except Exception as exc:                       # noqa: BLE001
                return Result(False, DOMAIN_NOT_READY,
                              f"could not check {who.domain}: {exc}")
            if not check.ready:
                return Result(False, DOMAIN_NOT_READY, check.summary())

        claim = self._budget.claim(sender, recipient, now, test_copy,
                                   list_id)
        if not claim.allowed:
            return Result(False, claim.reason, claim.detail)

        # From here the row exists and must be resolved either way.
        try:
            mail = build(who, recipient, message, now)
        except ValueError as exc:
            self._budget.mark_failed(claim.id, f"not sent: {exc}")
            return Result(False, BAD_MESSAGE, str(exc), claim_id=claim.id)

        try:
            message_id = deliver(who, self._host, self._port, mail,
                                 self._connect)
        except SendFailed as exc:
            self._budget.mark_failed(claim.id, str(exc))
            return Result(False,
                          SMTP_REFUSED if exc.permanent else SMTP_UNAVAILABLE,
                          str(exc), claim_id=claim.id)
        except Exception as exc:                           # noqa: BLE001
            # Anything unforeseen still resolves the row. A claim left in
            # 'sending' would hold a slot against the day's allowance for
            # ever, and the partial unique index would block a retry.
            self._budget.mark_failed(claim.id, f"{type(exc).__name__}: {exc}")
            return Result(False, SMTP_UNAVAILABLE,
                          f"{type(exc).__name__}: {exc}", claim_id=claim.id)

        self._budget.mark_sent(claim.id, message_id)
        return Result(True, SENT, f"accepted by {self._host}",
                      message_id=message_id, claim_id=claim.id)
