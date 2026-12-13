"""The gate: nothing goes out that was not armed by hand that day.

This is the safety property the rest of the design leans on, so it is
tested as a property rather than as a feature. The important test in
here is the dullest one — a brand new database, with a perfectly good
list and a perfectly good draft, sends nothing. Not "sends nothing
because a flag is off", but because there is no row saying what to send.
An absent row cannot be left switched on by mistake.

The second is the fingerprint. If testing a message did not bind to that
exact text, you could send yourself a careful test and then arm
something else, which would make the test theatre.

    python3 scripts/test_gate.py
"""
import os
import sys
import tempfile
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
SENDER = os.path.dirname(HERE)
sys.path.insert(0, SENDER)

import sendbudget as sb                                       # noqa: E402

PASS = FAIL = 0
LDN = ZoneInfo("Europe/London")
MON = datetime(2026, 12, 14, 10, 0, tzinfo=LDN)
TUE = MON + timedelta(days=1)

CFG = {
    "timezone": "Europe/London",
    "sendDays": [1, 2, 3, 4],
    "windowStart": "09:00",
    "windowEnd": "17:00",
    "providerDailyLimit": 550,
    "globalDailyCap": 10,
    "cooldownDays": 30,
    "mode": "live",
    "testRecipients": ["me@example.com"],
    "senders": {"mail": {"domain": "example.com", "mailbox": "info",
                         "fromName": "UJ", "passwordEnv": "SMTP_PASSWORD",
                         "dailyCap": 10, "hourlyLimit": 100,
                         "message": "intro"}},
    "smtp": {"host": "mail.privateemail.com", "port": 587},
}

SUBJ = "Quick question about work in {{town}}"
HTML = "<p>Hello there, we cover {{town}}.</p>"


def ok(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  \033[32m✓\033[0m {name}")
    else:
        FAIL += 1
        print(f"  \033[31m✗ {name}\033[0m" + (f"  — {extra}" if extra else ""))


def ledger():
    return sb.Budget(os.path.join(tempfile.mkdtemp(), "b.db"), CFG)


def with_list(b, rows=None):
    rows = rows or [("sam@a.com", {"town": "Hull"}, False),
                    ("pat@b.com", {"town": "Hull"}, False),
                    ("noreply@c.com", {"town": "Hull"}, True)]
    return b.create_list("vendors", "v.csv", ("email", "town"), rows)


print("\n\033[1mA NEW DATABASE SENDS NOTHING\033[0m")
b = ledger()
lid = with_list(b)
b.save_draft("intro", SUBJ, HTML)
ok("there is a list ready", b.lists()[0]["usable"] == 2)
ok("there is a draft ready", b.draft("intro") is not None)
ok("and still nothing is armed", b.armed("mail", MON) is None)
ok("so there is no next recipient", b.next_recipient("mail", MON) is None)
ok("and nothing is counted as remaining", b.remaining("mail", MON) == 0)

print("\n\033[1mARMING REQUIRES A TEST COPY OF THAT EXACT MESSAGE\033[0m")
try:
    b.arm("mail", MON, SUBJ, HTML, lid)
    ok("arming without a test is refused", False, "it was accepted")
except sb.ConfigError as exc:
    ok("arming without a test is refused", "test copy" in str(exc), str(exc))

b.record_test("mail", SUBJ, HTML)
ok("the test is remembered", b.tested("mail", SUBJ, HTML) is not None)
b.arm("mail", MON, SUBJ, HTML, lid)
ok("now it arms", b.armed("mail", MON) is not None)

print("\n\033[1mEDITING AFTER THE TEST LOCKS IT AGAIN\033[0m")
ok("one changed character in the body clears the test",
   b.tested("mail", SUBJ, HTML + " ") is None)
ok("and in the subject", b.tested("mail", SUBJ + "!", HTML) is None)
try:
    b.arm("mail", MON, SUBJ, HTML + "<p>and one more thing</p>", lid)
    ok("so the edited message cannot be armed", False, "it was accepted")
except sb.ConfigError:
    ok("so the edited message cannot be armed", True)
ok("the fingerprint is not fooled by swapping the halves",
   sb.Budget.fingerprint("ab", "c") != sb.Budget.fingerprint("a", "bc"))

print("\n\033[1mONE DAY, ONE SENDER\033[0m")
ok("today is armed", b.armed("mail", MON) is not None)
ok("tomorrow is not", b.armed("mail", TUE) is None)
ok("another sender is not", b.armed("other", MON) is None)
b2 = ledger()
with_list(b2)
b2.record_test("mail", SUBJ, HTML)
b2.arm("mail", MON, SUBJ, HTML, None)
ok("arming twice in a day replaces rather than doubles",
   (b2.arm("mail", MON, SUBJ, HTML, None),
    b2.armed("mail", MON)["subject"])[1] == SUBJ)

print("\n\033[1mCANCELLING\033[0m")
ok("disarm removes it", b.disarm("mail", MON) is True)
ok("and then nothing is armed again", b.armed("mail", MON) is None)
ok("and there is no next recipient", b.next_recipient("mail", MON) is None)
ok("disarming nothing is not an error", b.disarm("mail", MON) is False)

print("\n\033[1mWHO THE ARMED LIST OFFERS NEXT\033[0m")
b = ledger()
lid = with_list(b)
b.record_test("mail", SUBJ, HTML)
b.arm("mail", MON, SUBJ, HTML, lid)
first = b.next_recipient("mail", MON)
ok("it offers a real address", first["address"] == "sam@a.com", str(first))
ok("and that address's row, for the merge fields",
   first["row"].get("town") == "Hull", str(first))
ok("two are waiting", b.remaining("mail", MON) == 2)
# Weak if only the first address is checked, since a role address could
# still be last. Take the real ones out and see what is left.
b.suppress("sam@a.com", "x")
b.suppress("pat@b.com", "x")
ok("with every real address gone, the role one is still not offered",
   b.next_recipient("mail", MON) is None,
   str(b.next_recipient("mail", MON)))
ok("and it is not counted as remaining either",
   b.remaining("mail", MON) == 0)
b.unsuppress("sam@a.com")
b.unsuppress("pat@b.com")

b.suppress("sam@a.com", "bounced")
ok("a suppressed address is skipped",
   b.next_recipient("mail", MON)["address"] == "pat@b.com")
ok("and no longer counted", b.remaining("mail", MON) == 1)

claim = b.claim("mail", "pat@b.com", MON)
b.mark_sent(claim.id, "<id@x>")
ok("someone already sent to is skipped",
   b.next_recipient("mail", MON) is None)
ok("and the list reads as finished", b.remaining("mail", MON) == 0)

print("\n\033[1mAN ARM WITH NO LIST SENDS TO NOBODY\033[0m")
b = ledger()
b.record_test("mail", SUBJ, HTML)
b.arm("mail", MON, SUBJ, HTML, None)
ok("it is armed", b.armed("mail", MON) is not None)
ok("but offers no one", b.next_recipient("mail", MON) is None)
ok("and counts nobody", b.remaining("mail", MON) == 0)

print("\n\033[1mARMING REFUSES NONSENSE\033[0m")
b = ledger()
for subject, html, why in ((" ", HTML, "no subject"),
                           (SUBJ, "  ", "no body")):
    b.record_test("mail", subject, html)
    try:
        b.arm("mail", MON, subject, html, None)
        ok(f"{why} is refused", False, "it was accepted")
    except sb.ConfigError:
        ok(f"{why} is refused", True)

print("\n\033[1mA TEST COPY TO YOUR OWN ADDRESS IS A SPECIAL CASE\033[0m")
# Waiting until Monday morning to look at your own message is absurd, so
# a test copy skips the clock and the cooldown. Every one of those
# bypasses is gated on the address being one the config already names —
# so the interesting tests are the ones where it is not.
CFG_T = dict(CFG, mode="live", testRecipients=["me@example.com"])
b = sb.Budget(os.path.join(tempfile.mkdtemp(), "b.db"), CFG_T)
SAT = datetime(2026, 12, 19, 23, 30, tzinfo=LDN)      # Saturday, 11.30pm
MINE, THEIRS = "me@example.com", "stranger@x.com"

ok("a normal send on a Saturday night is refused",
   not b.claim("mail", THEIRS, SAT).allowed)
ok("and so is one flagged as a test, to a stranger",
   not b.claim("mail", THEIRS, SAT, test_copy=True).allowed,
   "the bypass must not work for an address we did not name")
c = b.claim("mail", MINE, SAT, test_copy=True)
ok("but a test copy to my own address goes", c.allowed, c.detail)
b.mark_sent(c.id, "<1@x>")

c2 = b.claim("mail", MINE, SAT, test_copy=True)
ok("and a second one the same day goes too", c2.allowed, c2.detail)
b.mark_sent(c2.id, "<2@x>")
c3 = b.claim("mail", MINE, SAT, test_copy=True)
ok("and a third, because editing and re-testing is the whole workflow",
   c3.allowed, c3.detail)
b.mark_sent(c3.id, "<3@x>")

ok("without the flag it is refused like anything else",
   not b.claim("mail", MINE, SAT).allowed)
ok("a test copy still cannot reach a suppressed address",
   (b.suppress(MINE, "asked"),
    b.claim("mail", MINE, SAT, test_copy=True).allowed)[1] is False)
b.unsuppress(MINE)

# The cap is about volume through the provider, which a test copy uses
# just as much as a real one, so it is NOT bypassed.
small = dict(CFG_T, globalDailyCap=2)
small["senders"] = {"mail": dict(CFG_T["senders"]["mail"], dailyCap=2)}
b2 = sb.Budget(os.path.join(tempfile.mkdtemp(), "b.db"), small)
for i in range(2):
    c = b2.claim("mail", MINE, SAT, test_copy=True)
    ok(f"test copy {i + 1} of 2 allowed", c.allowed, c.detail)
    b2.mark_sent(c.id, f"<{i}@x>")
ok("the third is stopped by the cap, which is not bypassed",
   not b2.claim("mail", MINE, SAT, test_copy=True).allowed,
   "a test copy is still a real message through the provider")

print("\n\033[1mA RUN CAN BE HELD WITHOUT BEING THROWN AWAY\033[0m")
b = ledger()
lid = with_list(b)
b.record_test("mail", SUBJ, HTML)
b.arm("mail", MON, SUBJ, HTML, lid)
ok("it starts unpaused", b.armed("mail", MON)["paused"] is False)
ok("and offers someone", b.next_recipient("mail", MON) is not None)
ok("pausing works", b.set_paused("mail", MON, True) is True)
ok("it reads as paused", b.armed("mail", MON)["paused"] is True)
ok("and offers nobody while held",
   b.next_recipient("mail", MON) is None,
   "this is what makes the Pause button actually stop sending")
ok("but the message is still there",
   b.armed("mail", MON)["subject"] == SUBJ)
ok("and the list is still attached",
   b.armed("mail", MON)["list_id"] == lid)
ok("resuming works", b.set_paused("mail", MON, False) is True)
ok("and it picks up where it stopped",
   b.next_recipient("mail", MON)["address"] == "sam@a.com")
ok("pausing a day with nothing armed changes nothing",
   b.set_paused("mail", TUE, True) is False)

print("\n\033[1mTHE LEDGER SAYS WHICH KIND EACH SEND WAS\033[0m")
b = ledger()
c = b.claim("mail", "sam@a.com", MON)
b.mark_sent(c.id, "<1@x>")
c = b.claim("mail", ADDR_TEST := "me@example.com", MON, test_copy=True)
b.mark_sent(c.id, "<2@x>")
kinds = [r["kind"] for r in b.recent(10)]
ok("a test copy is recorded as a test", "test" in kinds, str(kinds))
ok("a real send is recorded as a run", "run" in kinds, str(kinds))
ok("they are told apart",
   {r["recipient"]: r["kind"] for r in b.recent(10)}
   == {"sam@a.com": "run", "me@example.com": "test"},
   str({r["recipient"]: r["kind"] for r in b.recent(10)}),)

print("\n\033[1mONE CSV, SEVERAL DOMAINS, NOBODY MAILED TWICE\033[0m")
# This is the behaviour UJ asked for: point two domains at one list and
# each takes whoever is still free. It used to work only as a side
# effect of cooldownDays being 30 — setting it to 0, an edit that looks
# unrelated, let every domain mail everybody. The rule is its own thing
# now, so these run at BOTH settings.
TWO = dict(CFG)
TWO["senders"] = {
    n: {"domain": f"{n}.com", "mailbox": "info", "fromName": "UJ",
        "passwordEnv": f"SMTP_PASSWORD_{n.upper()}", "dailyCap": 50,
        "hourlyLimit": 100, "message": "intro"} for n in ("abc", "def")}

for cool in (30, 0):
    cfg_n = dict(TWO, cooldownDays=cool)
    b = sb.Budget(os.path.join(tempfile.mkdtemp(), "b.db"), cfg_n)
    lid = b.create_list("shared", "v.csv", ("email",),
                        [("one@x.com", {}, False), ("two@x.com", {}, False),
                         ("three@x.com", {}, False)])
    for who in ("abc", "def"):
        b.record_test(who, SUBJ, HTML)
        b.arm(who, MON, SUBJ, HTML, lid)

    first = b.next_recipient("abc", MON)["address"]
    c = b.claim("abc", first, MON, list_id=lid)
    b.mark_sent(c.id, "<1@x>")

    nxt = b.next_recipient("def", MON)
    ok(f"[cooldownDays={cool}] the other domain is offered someone else",
       nxt and nxt["address"] != first, f"offered {nxt}")
    refused = b.claim("def", first, MON, list_id=lid)
    ok(f"[cooldownDays={cool}] and is refused if it asks for the taken one",
       not refused.allowed, refused.reason)
    ok(f"[cooldownDays={cool}] the refusal names who took it",
       "abc" in (refused.detail or ""), refused.detail)

    # drain the rest between the two of them
    seen = [first]
    for who in ("def", "abc", "def", "abc"):
        t = b.next_recipient(who, MON)
        if t is None:
            continue
        cl = b.claim(who, t["address"], MON, list_id=lid)
        if cl.allowed:
            b.mark_sent(cl.id, "<x>")
            seen.append(t["address"])
    ok(f"[cooldownDays={cool}] all three went out exactly once",
       sorted(seen) == ["one@x.com", "three@x.com", "two@x.com"], str(seen))
    ok(f"[cooldownDays={cool}] and the list is empty for both",
       b.next_recipient("abc", MON) is None
       and b.next_recipient("def", MON) is None)
    b.close()

print("\n\033[1mTHE COUNTS AGREE WITH WHAT THE RUNNER DOES\033[0m")
b = sb.Budget(os.path.join(tempfile.mkdtemp(), "b.db"), TWO)
lid = b.create_list("shared", "v.csv", ("email",),
                    [(f"p{i}@x.com", {}, False) for i in range(5)])
for who in ("abc", "def"):
    b.record_test(who, SUBJ, HTML)
    b.arm(who, MON, SUBJ, HTML, lid)
ok("both domains see the same five to start",
   b.remaining("abc", MON) == 5 and b.remaining("def", MON) == 5)
ok("and the compose box agrees", b.ready_count(lid, MON) == 5)
t = b.next_recipient("abc", MON)
c = b.claim("abc", t["address"], MON, list_id=lid); b.mark_sent(c.id, "<1@x>")
ok("after one send, both see four",
   b.remaining("abc", MON) == 4 and b.remaining("def", MON) == 4,
   f'{b.remaining("abc", MON)} / {b.remaining("def", MON)}')
ok("and so does the compose box", b.ready_count(lid, MON) == 4,
   str(b.ready_count(lid, MON)))

print("\n\033[1mWHAT THE LISTS TAB SHOWS\033[0m")
p = b.list_progress(lid, MON)
ok("it counts the whole list", p["total"] == 5, str(p))
ok("it counts what has gone", p["sent"] == 1, str(p))
ok("it says which domain took it", p["by"] == {"abc": 1}, str(p["by"]))
ok("and what is left", p["left"] == 4, str(p))
t = b.next_recipient("def", MON)
c = b.claim("def", t["address"], MON, list_id=lid); b.mark_sent(c.id, "<2@x>")
p = b.list_progress(lid, MON)
ok("both domains show up once both have sent",
   p["by"] == {"abc": 1, "def": 1}, str(p["by"]))
ok("the arithmetic closes",
   p["sent"] + p["left"] + p["held"] + p["cooling"] == p["total"], str(p))
ok("a nonsense list id does not crash it",
   b.list_progress("nope", MON)["total"] == 0)

print("\n\033[1mA TEST COPY IS NOT A QUEUE ENTRY\033[0m")
b2 = sb.Budget(os.path.join(tempfile.mkdtemp(), "b.db"),
               dict(TWO, testRecipients=["me@example.com"]))
lid2 = b2.create_list("l", "v.csv", ("email",),
                      [("me@example.com", {}, False), ("other@x.com", {}, False)])
c = b2.claim("abc", "me@example.com", MON, test_copy=True)
b2.mark_sent(c.id, "<t@x>")
ok("a test copy records no list", b2.recent(1)[0]["kind"] == "test")
ok("so it does not take that address off the list",
   b2.ready_count(lid2, MON) == 2, str(b2.ready_count(lid2, MON)))

print("\n\033[1mDRAFTS\033[0m")
b = ledger()
b.save_draft("intro", "s1", "<p>a</p>")
ok("a draft is saved", b.draft("intro")["subject"] == "s1")
b.save_draft("intro", "s2", "<p>b</p>")
ok("saving again replaces it", b.draft("intro")["subject"] == "s2")
ok("and does not duplicate", len(b.drafts()) == 1)
b.save_draft("follow-up", "s3", "<p>c</p>")
ok("a second draft is separate", len(b.drafts()) == 2)
ok("deleting works", b.delete_draft("intro") is True)
ok("and it is gone", b.draft("intro") is None)
ok("deleting nothing is not an error", b.delete_draft("nope") is False)
try:
    b.save_draft("  ", "s", "h")
    ok("a nameless draft is refused", False, "it was accepted")
except sb.ConfigError:
    ok("a nameless draft is refused", True)

print("\n\033[1mLISTS\033[0m")
b = ledger()
lid = b.create_list("v", "a.csv", ("email", "town"),
                    [("a@x.com", {"town": "Hull"}, False),
                     ("b@x.com", {"town": "York"}, False),
                     ("noreply@x.com", {}, True)])
info = b.lists()[0]
ok("it counts everything", info["total"] == 3, str(info))
ok("and separately counts what can be sent to", info["usable"] == 2,
   str(info))
ok("the columns are kept for filtering later",
   info["columns"] == ("email", "town"), str(info["columns"]))
again = b.create_list("v", "b.csv", ("email",), [("c@x.com", {}, False)])
ok("re-uploading the same name replaces rather than merges",
   again == lid and b.lists()[0]["total"] == 1, str(b.lists()[0]))
ok("deleting works", b.delete_list(lid) is True)
ok("and takes its members with it", b.lists() == [])

print(f"\n\033[1m{PASS} passed, {FAIL} failed\033[0m")
sys.exit(1 if FAIL else 0)
