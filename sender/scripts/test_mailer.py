"""Can a message get out that shouldn't, and does a failure leave a mess?

Two questions, and the second is the one that bites later. Every path
out of send_one must leave the ledger row resolved — sent or failed,
never 'sending'. A row stuck in 'sending' holds a slot against the day's
allowance for ever and the partial unique index then blocks any retry to
that address, so one crash would permanently poison one recipient.
"""
import os
import smtplib
import sys
import tempfile
from datetime import datetime, timezone
from email import message_from_string
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
SENDER = os.path.dirname(HERE)
sys.path.insert(0, SENDER)

import mailer as ml
import preflight as pf
import sendbudget as sb
import senderconfig as sc

PASS = FAIL = 0
LDN = ZoneInfo("Europe/London")
MON = datetime(2026, 12, 7, 10, 0, tzinfo=LDN)       # a sending moment
SAT = datetime(2026, 12, 12, 10, 0, tzinfo=LDN)      # not one
ADDR = "me@example.com"


def ok(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}" + (f"   {extra}" if extra else ""))


CFG = {
    "timezone": "Europe/London",
    "sendDays": [1, 2, 3, 4],
    "windowStart": "09:00",
    "windowEnd": "17:00",
    "providerDailyLimit": 550,
    "globalDailyCap": 3,
    "cooldownDays": 30,
    "mode": "test",
    "testRecipients": [ADDR, "other@example.com"],
    "smtp": {"host": "mail.privateemail.com", "port": 587},
    "senders": {"roxy": {"domain": "roxyapples.com", "mailbox": "hello",
                         "fromName": "UJ", "passwordEnv": "SMTP_PASSWORD_ROXY",
                         "dailyCap": 3, "hourlyLimit": 100,
                         "message": "intro"}},
}
IDS = sc.identities(CFG)
WHO = IDS["roxy"]
os.environ["SMTP_PASSWORD_ROXY"] = "s3cret"

KEY = "p=" + "M" * 200


def zone(ready=True):
    def resolve(name, rtype):
        name = name.rstrip(".")
        if rtype == "MX" and name == "roxyapples.com":
            return ["10 mx1.privateemail.com."]
        if rtype == "TXT" and name == "roxyapples.com":
            return ["v=spf1 include:spf.privateemail.com ~all"]
        if rtype == "TXT" and name == "privateemail._domainkey.roxyapples.com":
            return [f"v=DKIM1; k=rsa; {KEY}"] if ready else []
        if rtype == "TXT" and name == "_dmarc.roxyapples.com":
            return ["v=DMARC1; p=none; rua=mailto:me@x.com"] if ready else []
        if rtype == "NS" and name == "roxyapples.com":
            return ["ns1.registrar-servers.com."]
        return []
    return resolve


class FakeSMTP:
    """Enough of smtplib.SMTP to be lied to convincingly."""

    def __init__(self, starttls=True, login_error=None, send_error=None,
                 quit_error=None):
        self._starttls = starttls
        self._login_error = login_error
        self._send_error = send_error
        self._quit_error = quit_error
        self.did = []
        self.sent_message = None
        self.credentials = None

    def ehlo(self):
        self.did.append("ehlo")

    def has_extn(self, name):
        return name.lower() == "starttls" and self._starttls

    def starttls(self, context=None):
        self.did.append("starttls")
        self.tls_context = context

    def login(self, user, password):
        self.did.append("login")
        self.credentials = (user, password)
        if self._login_error:
            raise self._login_error

    def send_message(self, mail):
        self.did.append("send")
        if self._send_error:
            raise self._send_error
        self.sent_message = mail

    def quit(self):
        self.did.append("quit")
        if self._quit_error:
            raise self._quit_error


def budget(**over):
    cfg = dict(CFG)
    cfg.update(over)
    return sb.Budget(os.path.join(tempfile.mkdtemp(), "b.db"), cfg)


def mailer(fake=None, ready=True, b=None, **over):
    fake = fake if fake is not None else FakeSMTP()
    gate = pf.DomainGate(zone(ready))
    m = ml.Mailer(b or budget(**over), IDS, gate, "mail.privateemail.com", 587,
                  connect=lambda h, p: fake)
    return m, fake


NOTE = ml.Message(subject="Quick question about roofing",
                  text="Hello,\n\nAre you taking on work in Hull?\n\nUJ")


def rows(b):
    return b._db.execute(
        "select status, count(*) from send_log group by status").fetchall()


def statuses(b):
    return dict(rows(b))


# ── the message ──────────────────────────────────────────────────────

print("\n\033[1mTHE MESSAGE ITSELF\033[0m")
mail = ml.build(WHO, ADDR, NOTE, MON)
ok("From carries the display name and address",
   mail["From"] == "UJ <hello@roxyapples.com>", mail["From"])
ok("To is the recipient", mail["To"] == ADDR)
ok("Subject survives", mail["Subject"] == NOTE.subject)
ok("there is a Date", bool(mail["Date"]))
ok("the Message-ID is on the sending domain",
   mail["Message-ID"].endswith("@roxyapples.com>"), mail["Message-ID"])
ok("there is a way to unsubscribe",
   "mailto:hello@roxyapples.com" in mail["List-Unsubscribe"])
ok("one-click is NOT advertised, because no URL accepts POST yet",
   mail.get("List-Unsubscribe-Post") is None)
ok("the body is there", "taking on work in Hull" in mail.get_content())

rich = ml.build(WHO, ADDR, ml.Message("Hi", "plain words", "<p>rich words</p>"), MON)
ok("HTML becomes an alternative, not a replacement", rich.is_multipart())
parts = [p.get_content_type() for p in rich.walk() if not p.is_multipart()]
ok("  with plain text still in it", "text/plain" in parts, str(parts))
ok("  and the HTML beside it", "text/html" in parts, str(parts))

print("\n\033[1mHEADERS THAT WOULD BE AN INJECTION\033[0m")
for label, kwargs, recipient in [
    ("a newline in the subject",
     dict(subject="Hi\r\nBcc: everyone@example.com", text="x"), ADDR),
    ("an empty subject", dict(subject="   ", text="x"), ADDR),
    ("no body at all", dict(subject="Hi", text="  "), ADDR),
]:
    try:
        ml.build(WHO, recipient, ml.Message(**kwargs), MON)
        ok(f"{label} is refused", False, "it built a message")
    except ValueError:
        ok(f"{label} is refused", True)

for label, recipient in [("a newline in the recipient", "a@b.com\r\nBcc: c@d.com"),
                         ("something that is not an address", "nobody")]:
    try:
        ml.build(WHO, recipient, NOTE, MON)
        ok(f"{label} is refused", False)
    except ValueError:
        ok(f"{label} is refused", True)


# ── the wire ─────────────────────────────────────────────────────────

print("\n\033[1mTHE CONNECTION\033[0m")
fake = FakeSMTP()
mid = ml.deliver(WHO, "mail.privateemail.com", 587, mail, lambda h, p: fake)
ok("it says hello, upgrades, logs in, sends, hangs up",
   fake.did == ["ehlo", "starttls", "ehlo", "login", "send", "quit"],
   str(fake.did))
ok("TLS is negotiated before the password is sent",
   fake.did.index("starttls") < fake.did.index("login"))
ok("it authenticates as the full address",
   fake.credentials[0] == "hello@roxyapples.com", str(fake.credentials[0]))
ok("with the password from the environment", fake.credentials[1] == "s3cret")
ok("and the Message-ID comes back", mid == str(mail["Message-ID"]))
ok("the TLS context verifies certificates",
   fake.tls_context.verify_mode.name == "CERT_REQUIRED",
   str(fake.tls_context.verify_mode))
ok("and checks the hostname", fake.tls_context.check_hostname is True)

plain = FakeSMTP(starttls=False)
try:
    ml.deliver(WHO, "mail.privateemail.com", 587, mail, lambda h, p: plain)
    ok("a server with no STARTTLS is refused", False, "it sent anyway")
except ml.SendFailed as exc:
    ok("a server with no STARTTLS is refused", True)
    ok("  permanently", exc.permanent)
    ok("  and the password never went out", "login" not in plain.did, str(plain.did))

print("\n\033[1mWHEN THE PROVIDER SAYS NO\033[0m")
cases = [
    ("bad password", smtplib.SMTPAuthenticationError(535, b"5.7.8 bad"), True,
     "Check the mailbox exists"),
    ("mailbox full (4xx)", smtplib.SMTPResponseException(452, b"4.2.2 full"),
     False, "452"),
    ("no such recipient (5xx)",
     smtplib.SMTPResponseException(550, b"5.1.1 no such user"), True, "550"),
]
for label, error, permanent, needle in cases:
    f = FakeSMTP(login_error=error if "password" in label else None,
                 send_error=None if "password" in label else error)
    try:
        ml.deliver(WHO, "h", 587, mail, lambda h, p: f)
        ok(f"{label} raises", False, "it did not")
    except ml.SendFailed as exc:
        ok(f"{label} raises", True)
        ok(f"  permanent={permanent}", exc.permanent is permanent, str(exc))
        ok("  and says what happened", needle.lower() in str(exc).lower(), str(exc))

try:
    ml.deliver(WHO, "h", 587, mail, lambda h, p: (_ for _ in ()).throw(
        OSError("connection refused")))
    ok("an unreachable server raises", False)
except ml.SendFailed as exc:
    ok("an unreachable server raises", True)
    ok("  and is worth retrying", not exc.permanent)

# A provider that drops the connection at QUIT has still taken the message.
dropped = FakeSMTP(quit_error=smtplib.SMTPServerDisconnected("bye"))
try:
    got = ml.deliver(WHO, "h", 587, mail, lambda h, p: dropped)
    ok("a hang-up at QUIT does not undo a send that happened", got == str(mail["Message-ID"]))
except Exception as exc:                                   # noqa: BLE001
    ok("a hang-up at QUIT does not undo a send that happened", False, str(exc))


# ── the whole path ───────────────────────────────────────────────────

print("\n\033[1mONE MESSAGE, END TO END\033[0m")
m, fake = mailer()
res = m.send_one("roxy", ADDR, NOTE, MON)
ok("it sends", res.sent, res.detail)
ok("the reason is 'sent'", res.reason == ml.SENT)
ok("it hands back the Message-ID", res.message_id.endswith("@roxyapples.com>"))
ok("the provider got the message", fake.sent_message is not None)
ok("addressed to the right person", fake.sent_message["To"] == ADDR)
ok("the ledger says sent", statuses(m._budget) == {"sent": 1}, str(rows(m._budget)))
ok("and stored the Message-ID", m._budget._db.execute(
    "select message_id from send_log").fetchone()[0] == res.message_id)
ok("the panel counts it", m._budget.today(MON)["used"] == 1)

print("\n\033[1mEVERY REFUSAL, AND WHAT IT LEAVES BEHIND\033[0m")

# Domain not ready — before the claim, so no row at all.
m, fake = mailer(ready=False)
res = m.send_one("roxy", ADDR, NOTE, MON)
ok("a domain with no DKIM cannot send", not res.sent)
ok("  and says which records are missing",
   "DKIM" in res.detail and "DMARC" in res.detail, res.detail)
ok("  nothing was dialled", fake.did == [], str(fake.did))
ok("  and the ledger is untouched", rows(m._budget) == [], str(rows(m._budget)))

# Unknown sender.
m, fake = mailer()
res = m.send_one("nobody", ADDR, NOTE, MON)
ok("an unknown sender cannot send", not res.sent and res.reason == ml.UNKNOWN_SENDER)
ok("  and nothing was dialled", fake.did == [])

# Outside the window — Budget refuses, no row.
m, fake = mailer()
res = m.send_one("roxy", ADDR, NOTE, SAT)
ok("a Saturday cannot send", not res.sent)
ok("  for the right reason", res.reason == sb.NOT_A_SEND_DAY, res.reason)
ok("  and nothing was dialled", fake.did == [])
ok("  and the ledger is untouched", rows(m._budget) == [])

# Not a test recipient.
m, fake = mailer()
res = m.send_one("roxy", "stranger@example.com", NOTE, MON)
ok("test mode will not reach a stranger", not res.sent)
ok("  for the right reason", res.reason == sb.NOT_A_TEST_RECIPIENT)
ok("  and nothing was dialled", fake.did == [])

# Opted out.
b = budget()
b.suppress(ADDR, "asked to stop")
m, fake = mailer(b=b)
res = m.send_one("roxy", ADDR, NOTE, MON)
ok("someone who opted out is never mailed", not res.sent)
ok("  for the right reason", res.reason == sb.SUPPRESSED)
ok("  and nothing was dialled", fake.did == [])

# The cap.
b = budget()
m, _ = mailer(b=b)
sent = 0
for i, who_to in enumerate([ADDR, "other@example.com"]):
    if m.send_one("roxy", who_to, NOTE, MON).sent:
        sent += 1
ok("it sends up to the allowance", sent == 2, str(sent))
res = m.send_one("roxy", ADDR, NOTE, MON)
ok("but not the same person twice", not res.sent)
# With a 30-day cooldown that rule fires first; the same-day rule is the
# backstop underneath it. Either is a refusal, neither is a send.
ok("  for a repeat-contact reason",
   res.reason in (sb.TOO_SOON, sb.ALREADY_SENT), res.reason)
ok("  and it says how long", "30" in res.detail or "day" in res.detail.lower(),
   res.detail)

# With no cooldown at all, the same-day rule still stops a second message.
b2 = budget(cooldownDays=0)
m2, _ = mailer(b=b2)
ok("with no cooldown the first still sends", m2.send_one("roxy", ADDR, NOTE, MON).sent)
ok("and the same day's second is still refused",
   m2.send_one("roxy", ADDR, NOTE, MON).reason == sb.ALREADY_SENT)

print("\n\033[1mA FAILURE MUST NOT POISON THE LEDGER\033[0m")

# SMTP refuses permanently: the row is marked failed, not left 'sending'.
b = budget()
m, fake = mailer(fake=FakeSMTP(send_error=smtplib.SMTPResponseException(
    550, b"5.1.1 no such user")), b=b)
res = m.send_one("roxy", ADDR, NOTE, MON)
ok("a 5xx is reported", not res.sent and res.reason == ml.SMTP_REFUSED)
ok("  the row is failed, not left sending", statuses(b) == {"failed": 1},
   str(rows(b)))
ok("  the day's count is unaffected", b.today(MON)["used"] == 0)
ok("  the error is on the row", "550" in b._db.execute(
    "select error from send_log").fetchone()[0])
ok("  and the address can be tried again",
   m.send_one("roxy", ADDR, NOTE, MON).reason != sb.ALREADY_SENT)

# A 4xx is temporary.
b = budget()
m, _ = mailer(fake=FakeSMTP(send_error=smtplib.SMTPResponseException(
    451, b"4.3.0 try later")), b=b)
res = m.send_one("roxy", ADDR, NOTE, MON)
ok("a 4xx says try again later", res.reason == ml.SMTP_UNAVAILABLE)
ok("  and still resolves the row", statuses(b) == {"failed": 1})

# Something nobody predicted.
class Exploding(FakeSMTP):
    def send_message(self, mail):
        raise RuntimeError("something nobody thought of")

b = budget()
m, _ = mailer(fake=Exploding(), b=b)
res = m.send_one("roxy", ADDR, NOTE, MON)
ok("an unexpected error is caught", not res.sent)
ok("  the row is still resolved", statuses(b) == {"failed": 1}, str(rows(b)))
ok("  nothing is left in 'sending'", "sending" not in statuses(b))
ok("  and the slot is not lost", b.today(MON)["remaining"] == 3)

# A message that cannot be built, after the claim.
b = budget()
m, fake = mailer(b=b)
res = m.send_one("roxy", ADDR, ml.Message(subject="  ", text="x"), MON)
ok("an unbuildable message is caught", not res.sent and res.reason == ml.BAD_MESSAGE)
ok("  nothing was dialled", fake.did == [], str(fake.did))
ok("  and the row is resolved", statuses(b) == {"failed": 1})

print("\n\033[1mTHE ONE-LINE DOMAIN SWAP, THROUGH THE WHOLE PATH\033[0m")
swapped_cfg = dict(CFG, senders={"roxy": dict(CFG["senders"]["roxy"],
                                              domain="newdomain.com")})
swapped = sc.identities(swapped_cfg)
os.environ["SMTP_PASSWORD_ROXY"] = "s3cret"
# The new domain has no records yet, so nothing may go out from it.
m = ml.Mailer(budget(), swapped, pf.DomainGate(zone(True)),
              "mail.privateemail.com", 587, connect=lambda h, p: FakeSMTP())
res = m.send_one("roxy", ADDR, NOTE, MON)
ok("changing the domain to one that is not set up stops sending",
   not res.sent and res.reason == ml.DOMAIN_NOT_READY, res.detail)

# Once it is set up, it sends — from the new address, with no trace of the old.
def new_zone(name, rtype):
    name = name.rstrip(".")
    base = name.replace("newdomain.com", "roxyapples.com")
    return zone(True)(base, rtype)

f = FakeSMTP()
m = ml.Mailer(budget(), swapped, pf.DomainGate(new_zone),
              "mail.privateemail.com", 587, connect=lambda h, p: f)
res = m.send_one("roxy", ADDR, NOTE, MON)
ok("once the records exist it sends", res.sent, res.detail)
ok("  from the new address", f.sent_message["From"] == "UJ <hello@newdomain.com>",
   str(f.sent_message["From"]))
ok("  authenticating as the new mailbox",
   f.credentials[0] == "hello@newdomain.com", str(f.credentials[0]))
ok("  with a Message-ID on the new domain",
   res.message_id.endswith("@newdomain.com>"), res.message_id)
ok("  and nothing anywhere still says roxyapples",
   "roxyapples" not in (f.sent_message.as_string()))

print("\n\033[1mTHE SECRET\033[0m")
os.environ.pop("SMTP_PASSWORD_ROXY", None)
b = budget()
m, fake = mailer(b=b)
res = m.send_one("roxy", ADDR, NOTE, MON)
ok("no secret, no send", not res.sent)
ok("  and it names the variable", "SMTP_PASSWORD_ROXY" in res.detail, res.detail)
ok("  the row is resolved", statuses(b) == {"failed": 1}, str(rows(b)))
ok("  and the password was never put on the wire", "send" not in fake.did,
   str(fake.did))
os.environ["SMTP_PASSWORD_ROXY"] = "s3cret"

sent_text = ""
m, fake = mailer()
m.send_one("roxy", ADDR, NOTE, MON)
sent_text = fake.sent_message.as_string()
ok("the password is nowhere in the message", "s3cret" not in sent_text)

print(f"\n\033[1m{PASS} passed, {FAIL} failed\033[0m\n")
sys.exit(1 if FAIL else 0)
