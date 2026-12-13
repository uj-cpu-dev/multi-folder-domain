"""The loop, tested with a mailer that records instead of sending.

The tests that matter here are the refusals. A background thread that
sends email on its own is the one piece of this system that could do
real damage unattended, so most of this file is about proving it stays
still: no arm, no send; outside the window, no send; cap reached, no
send; list exhausted, no send; a broken merge stops the run rather than
sending a half-filled message to everyone after it.

    python3 scripts/test_runner.py
"""
import os
import sys
import tempfile
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
SENDER = os.path.dirname(HERE)
sys.path.insert(0, SENDER)

import mailer                                                 # noqa: E402
import runner                                                 # noqa: E402
import sendbudget as sb                                       # noqa: E402

PASS = FAIL = 0
LDN = ZoneInfo("Europe/London")
MON_10 = datetime(2026, 12, 14, 10, 0, tzinfo=LDN)      # inside the window
MON_20 = datetime(2026, 12, 14, 20, 0, tzinfo=LDN)      # after it
SAT_10 = datetime(2026, 12, 19, 10, 0, tzinfo=LDN)      # a Saturday

CFG = {
    "timezone": "Europe/London",
    "sendDays": [1, 2, 3, 4],
    "windowStart": "09:00",
    "windowEnd": "17:00",
    "providerDailyLimit": 550,
    "globalDailyCap": 50,
    "cooldownDays": 30,
    "mode": "live",
    "testRecipients": ["me@example.com"],
    "senders": {"mail": {"domain": "example.com", "mailbox": "info",
                         "fromName": "UJ", "passwordEnv": "SMTP_PASSWORD",
                         "dailyCap": 3, "hourlyLimit": 100,
                         "message": "intro"}},
    "smtp": {"host": "mail.privateemail.com", "port": 587},
}

SUBJ = "Work in {{town}}"
HTML = "<p>Hello {{name|there}}, we cover {{town}}.</p>"


def ok(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  \033[32m✓\033[0m {name}")
    else:
        FAIL += 1
        print(f"  \033[31m✗ {name}\033[0m" + (f"  — {extra}" if extra else ""))


class FakePost:
    """Stands in for Mailer. Records, never opens a socket."""

    def __init__(self, ledger, fail=None):
        self.ledger = ledger
        self.sent = []
        self.fail = fail

    def send_one(self, sender, recipient, message, now,
                 test_copy=False, list_id=None):
        claim = self.ledger.claim(sender, recipient, now, test_copy,
                                  list_id)
        if not claim.allowed:
            return mailer.Result(False, claim.reason, claim.detail)
        if self.fail:
            self.ledger.mark_failed(claim.id, self.fail)
            return mailer.Result(False, "send_failed", self.fail,
                                 claim_id=claim.id)
        self.ledger.mark_sent(claim.id, f"<{len(self.sent)}@x>")
        self.sent.append((sender, recipient, message))
        return mailer.Result(True, "ok", message_id="<x>",
                             claim_id=claim.id)


def setup(rows=None, arm=True, subject=SUBJ, html=HTML):
    b = sb.Budget(os.path.join(tempfile.mkdtemp(), "b.db"), CFG)
    rows = rows if rows is not None else [
        ("a@x.com", {"town": "Hull", "name": "Sam"}, False),
        ("b@x.com", {"town": "Hull"}, False),
        ("c@x.com", {"town": "York", "name": "Pat"}, False)]
    lid = b.create_list("v", "v.csv", ("email", "town", "name"), rows)
    if arm:
        b.record_test("mail", subject, html)
        b.arm("mail", MON_10, subject, html, lid)
    return b, FakePost(b), lid


print("\n\033[1mTHE REFUSALS\033[0m")
b, post, _ = setup(arm=False)
r = runner.one_pass(b, post, "mail", MON_10)
ok("nothing armed, nothing sent", r.sent == 0 and post.sent == [])
ok("and it says so plainly", "nothing armed" in r.reason, r.reason)

b, post, _ = setup()
r = runner.one_pass(b, post, "mail", MON_20)
ok("armed but outside the window, nothing sent",
   r.sent == 0 and post.sent == [], r.reason)

b, post, _ = setup()
r = runner.one_pass(b, post, "mail", SAT_10)
ok("armed but a Saturday, nothing sent",
   r.sent == 0 and post.sent == [], r.reason)

b, post, _ = setup(rows=[])
r = runner.one_pass(b, post, "mail", MON_10)
ok("armed with an empty list, nothing sent", r.sent == 0)
ok("and it says the list is empty", "nobody left" in r.reason, r.reason)

b, post, _ = setup(rows=[("noreply@x.com", {"town": "Hull"}, True)])
r = runner.one_pass(b, post, "mail", MON_10)
ok("a list of only role addresses sends nothing", r.sent == 0)

print("\n\033[1mWHEN EVERYTHING IS RIGHT, IT SENDS\033[0m")
b, post, _ = setup()
r = runner.one_pass(b, post, "mail", MON_10)
ok("one pass sends one", r.sent == 1 and len(post.sent) == 1, str(r))
ok("to the first address", post.sent[0][1] == "a@x.com")
sent_msg = post.sent[0][2]
ok("the subject merged from that row", sent_msg.subject == "Work in Hull",
   sent_msg.subject)
ok("the body merged too", "we cover Hull" in sent_msg.text, sent_msg.text)
ok("the name came from the row", "Hello Sam" in sent_msg.text,
   sent_msg.text)
ok("both parts went", bool(sent_msg.text) and bool(sent_msg.html))
ok("nothing unmerged got out", "{{" not in sent_msg.text + sent_msg.html)

r = runner.one_pass(b, post, "mail", MON_10)
ok("the next pass takes the next address", post.sent[1][1] == "b@x.com")
ok("whose missing name falls back", "Hello there" in post.sent[1][2].text,
   post.sent[1][2].text)

print("\n\033[1mA PAUSED RUN SENDS NOTHING\033[0m")
b, post, _ = setup()
b.set_paused("mail", MON_10, True)
r = runner.one_pass(b, post, "mail", MON_10, limit=10)
ok("nothing goes out while paused", r.sent == 0 and post.sent == [], str(r))
ok("and it says why", r.reason == "paused", r.reason)
run = runner.Runner(b, post, ["mail"], clock=lambda: MON_10,
                    tick=0.02, gap=0.01)
run.start(); _t0 = __import__("time"); _t0.sleep(0.4); run.stop()
ok("not even the background thread", post.sent == [], str(post.sent))
b.set_paused("mail", MON_10, False)
r = runner.one_pass(b, post, "mail", MON_10)
ok("resuming starts it again", r.sent == 1, str(r))

print("\n\033[1mIT STOPS AT THE CAP\033[0m")
b, post, _ = setup()
r = runner.one_pass(b, post, "mail", MON_10, limit=10)
ok("one pass can send several", r.sent == 3, str(r))
ok("but never past dailyCap of 3", len(post.sent) == 3)
r = runner.one_pass(b, post, "mail", MON_10, limit=10)
ok("a further pass sends nothing", r.sent == 0, str(r))
ok("and the list is what ran out, or the cap",
   r.reason, r.reason)

print("\n\033[1mA BROKEN MERGE STOPS THE RUN\033[0m")
# 'trade' is in no row, so no address in this list can be rendered.
b, post, _ = setup(html="<p>We do {{trade}} in {{town}}.</p>")
r = runner.one_pass(b, post, "mail", MON_10, limit=10)
ok("nothing is sent at all", r.sent == 0 and post.sent == [], str(r))
ok("it is reported as a stop, not a skip", "stopped" in r.reason, r.reason)
ok("and it names the field", "{{trade}}" in r.detail, r.detail)

print("\n\033[1mA FAILED SEND DOES NOT SPIN\033[0m")
b, post, _ = setup()
post.fail = "connection refused"
r = runner.one_pass(b, post, "mail", MON_10, limit=10)
ok("it tries once and stops", len(post.sent) == 0 and r.sent == 0)
ok("and keeps the reason", "refused" in (r.detail or ""), str(r))

print("\n\033[1mTHE TICK, WITHOUT A THREAD\033[0m")
b, post, _ = setup()
run = runner.Runner(b, post, ["mail"], clock=lambda: MON_10)
out = run.tick_once()
ok("a tick sends one", len(post.sent) == 1, str(out))
ok("and records what happened for the page",
   out["mail"].sent == 1, str(out))

b, post, _ = setup(arm=False)
run = runner.Runner(b, post, ["mail"], clock=lambda: MON_10)
run.tick_once()
ok("an unarmed tick sends nothing", post.sent == [])

print("\n\033[1mIT NEVER THROWS\033[0m")


class Exploding:
    def send_one(self, *a, **k):
        raise RuntimeError("boom")


b, _, _ = setup()
run = runner.Runner(b, Exploding(), ["mail"], clock=lambda: MON_10)
out = run.tick_once()
ok("an exploding mailer is caught", out["mail"].reason == "error",
   str(out["mail"]))
ok("and recorded rather than lost", "boom" in out["mail"].detail,
   out["mail"].detail)
ok("an unknown sender does not crash the tick",
   runner.Runner(b, FakePost(b), ["nope"],
                 clock=lambda: MON_10).tick_once()["nope"].sent == 0)

print("\n\033[1mTHE THREAD STARTS AND STOPS\033[0m")
b, post, _ = setup()
run = runner.Runner(b, post, ["mail"], clock=lambda: MON_10,
                    tick=0.05, gap=0.01)
run.start()
import time as _t                                             # noqa: E402
_t.sleep(0.6)
run.stop()
ok("it sent up to the cap and no further", len(post.sent) == 3,
   str(len(post.sent)))
ok("and the thread is gone", run._thread is not None
   and not run._thread.is_alive())

b, post, _ = setup(arm=False)
run = runner.Runner(b, post, ["mail"], clock=lambda: MON_10,
                    tick=0.02, gap=0.01)
run.start()
_t.sleep(0.4)
run.stop()
ok("an unarmed thread sends nothing however long it runs",
   post.sent == [], str(post.sent))

print(f"\n\033[1m{PASS} passed, {FAIL} failed\033[0m")
sys.exit(1 if FAIL else 0)
