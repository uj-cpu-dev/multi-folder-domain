"""Every way I could think of to get more than the allowance out."""
import os
import sqlite3
import sys
import tempfile
import threading
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

# This file lives in sender/scripts/ so that deploy.py's payload skips it
# — build_payload drops any path with a "scripts" part in it, so the tests
# never reach the server and never eat the 60KB inline SSM budget. The
# module under test is one directory up.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sendbudget as sb

PASS = FAIL = 0
LDN = ZoneInfo("Europe/London")


def ok(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}" + (f"   {extra}" if extra else ""))


def raises(name, fn, needle=""):
    global PASS, FAIL
    try:
        fn()
    except sb.ConfigError as exc:
        if needle and needle.lower() not in str(exc).lower():
            FAIL += 1
            print(f"  FAIL {name}   wrong message: {exc}")
        else:
            PASS += 1
            print(f"  ok   {name}")
        return
    except Exception as exc:
        FAIL += 1
        print(f"  FAIL {name}   raised {type(exc).__name__}: {exc}")
        return
    FAIL += 1
    print(f"  FAIL {name}   no error raised")


def cfg(**over):
    base = {
        "timezone": "Europe/London",
        "sendDays": [1, 2, 3, 4],
        "windowStart": "09:00",
        "windowEnd": "17:00",
        "providerDailyLimit": 550,
        "globalDailyCap": 10,
        "mode": "live",
        "testRecipients": ["uj@example.com"],
        "cooldownDays": 0,
        "senders": {"roofers": {"dailyCap": 10, "hourlyLimit": 500},
                    "plumbers": {"dailyCap": 10, "hourlyLimit": 500}},
    }
    base.update(over)
    return base


def budget(**over):
    path = tempfile.mktemp(suffix=".db")
    return sb.Budget(path, cfg(**over)), path


# A Tuesday at 10:00 London — a valid sending moment.
TUE = datetime(2026, 12, 8, 10, 0, tzinfo=LDN)


print("\n\033[1mCONFIG — nothing may be assumed\033[0m")
for key in ("timezone", "sendDays", "windowStart", "windowEnd",
            "providerDailyLimit", "globalDailyCap", "mode",
            "testRecipients", "senders", "cooldownDays"):
    c = cfg()
    del c[key]
    raises(f"missing {key} refuses to start", lambda c=c: sb.Budget(":memory:", c), key)

raises("a bad timezone name", lambda: sb.Budget(":memory:", cfg(timezone="Europe/Hull")))
raises("an abbreviation is not a zone", lambda: sb.Budget(":memory:", cfg(timezone="BST")))
raises("empty sendDays", lambda: sb.Budget(":memory:", cfg(sendDays=[])))
raises("day 0 is not a weekday", lambda: sb.Budget(":memory:", cfg(sendDays=[0, 1])))
raises("day 8 is not a weekday", lambda: sb.Budget(":memory:", cfg(sendDays=[8])))
raises("window 25:00", lambda: sb.Budget(":memory:", cfg(windowStart="25:00")))
raises("window 9:00 without a leading zero", lambda: sb.Budget(":memory:", cfg(windowStart="9:00")))
raises("a window that wraps midnight", lambda: sb.Budget(":memory:", cfg(windowStart="22:00", windowEnd="02:00")))
raises("start equal to end", lambda: sb.Budget(":memory:", cfg(windowStart="09:00", windowEnd="09:00")))
raises("mode 'LIVE' is not 'live'", lambda: sb.Budget(":memory:", cfg(mode="LIVE")))
raises("mode 'production'", lambda: sb.Budget(":memory:", cfg(mode="production")))
raises("test mode with no recipients", lambda: sb.Budget(":memory:", cfg(mode="test", testRecipients=[])))
raises("no senders at all", lambda: sb.Budget(":memory:", cfg(senders={})))
raises("a sender with no dailyCap", lambda: sb.Budget(":memory:", cfg(senders={"x": {"hourlyLimit": 5}})))
raises("a sender with no hourlyLimit", lambda: sb.Budget(":memory:", cfg(senders={"x": {"dailyCap": 5}})))
raises("a negative cooldown", lambda: sb.Budget(":memory:", cfg(cooldownDays=-1)))
raises("a cooldown that is not a number", lambda: sb.Budget(":memory:", cfg(cooldownDays="7")))
raises("a cap that is not a number", lambda: sb.Budget(":memory:", cfg(senders={"x": {"dailyCap": "ten", "hourlyLimit": 5}})))
raises("True is not a number of messages", lambda: sb.Budget(":memory:", cfg(globalDailyCap=True)))
raises("a negative cap", lambda: sb.Budget(":memory:", cfg(globalDailyCap=-1)))


print("\n\033[1mTHE PROVIDER CEILING\033[0m")
b, _ = budget(globalDailyCap=5000)
ok("a config above the provider limit is clamped", b.cfg["globalDailyCap"] == 550,
   str(b.cfg["globalDailyCap"]))
ok("and says what it was clamped from", b.clamped_from == 5000)
b.close()

b, _ = budget(globalDailyCap=50)
ok("a config under the limit is left alone", b.cfg["globalDailyCap"] == 50)
ok("and reports no clamp", b.clamped_from is None)
sent = 0
for i in range(80):
    if b.claim("roofers", f"p{i}@x.com", TUE).allowed:
        sent += 1
ok("the cap holds across many claims", sent == 10, f"got {sent}")
b.close()


print("\n\033[1mCAPS\033[0m")
b, _ = budget(globalDailyCap=10, senders={"a": {"dailyCap": 3, "hourlyLimit": 500}, "bb": {"dailyCap": 99, "hourlyLimit": 500}})
got_a = sum(b.claim("a", f"x{i}@x.com", TUE).allowed for i in range(20))
ok("a sender stops at its own cap", got_a == 3, f"got {got_a}")
got_b = sum(b.claim("bb", f"y{i}@x.com", TUE).allowed for i in range(20))
ok("the other sender gets the rest of the global cap", got_b == 7, f"got {got_b}")
ok("the global total is exactly the cap", b.today(TUE)["used"] == 10)
ok("and remaining is zero", b.today(TUE)["remaining"] == 0)
r = b.claim("bb", "one-more@x.com", TUE)
ok("one past the cap is refused", not r.allowed)
ok("for the right reason", r.reason == sb.GLOBAL_CAP, r.reason)
b.close()

b, _ = budget(senders={"a": {"dailyCap": 0, "hourlyLimit": 500}})
r = b.claim("a", "x@x.com", TUE)
ok("a cap of zero sends nothing", not r.allowed and r.reason == sb.SENDER_CAP)
b.close()

b, _ = budget()
r = b.claim("nosuch", "x@x.com", TUE)
ok("an unknown sender is refused", not r.allowed and r.reason == sb.UNKNOWN_SENDER)
b.close()


print("\n\033[1mDAYS AND HOURS\033[0m")
b, _ = budget()
for day, name, allowed in [(7, "Mon", True), (8, "Tue", True), (9, "Wed", True),
                           (10, "Thu", True), (11, "Fri", False),
                           (12, "Sat", False), (13, "Sun", False)]:
    when = datetime(2026, 12, day, 10, 0, tzinfo=LDN)
    got = b.claim("roofers", f"{name}@x.com", when)
    ok(f"{name} {'sends' if allowed else 'does not send'}", got.allowed == allowed,
       got.reason)
b.close()

b, _ = budget()
for hh, mm, allowed in [(8, 59, False), (9, 0, True), (12, 0, True),
                        (16, 59, True), (17, 0, False), (23, 0, False)]:
    when = datetime(2026, 12, 8, hh, mm, tzinfo=LDN)
    got = b.claim("roofers", f"t{hh}{mm}@x.com", when)
    ok(f"{hh:02d}:{mm:02d} {'inside' if allowed else 'outside'} the window",
       got.allowed == allowed, got.reason)
ok("17:00 exactly is outside, not inside",
   not b.claim("roofers", "edge@x.com", datetime(2026, 12, 8, 17, 0, tzinfo=LDN)).allowed)
b.close()


print("\n\033[1mTHE DAY BOUNDARY\033[0m")
b, _ = budget(globalDailyCap=2, sendDays=[1, 2, 3, 4, 5, 6, 7],
              windowStart="00:00", windowEnd="23:59")
tue = datetime(2026, 12, 8, 23, 50, tzinfo=LDN)
wed = datetime(2026, 12, 9, 0, 10, tzinfo=LDN)
ok("two on Tuesday night", b.claim("roofers", "a@x.com", tue).allowed
   and b.claim("roofers", "b@x.com", tue).allowed)
ok("the third on Tuesday is refused", not b.claim("roofers", "c@x.com", tue).allowed)
ok("twenty minutes later, after midnight, the allowance is fresh",
   b.claim("roofers", "c@x.com", wed).allowed)
b.close()

# The same instant expressed in a different zone must land on the same
# local day, or a UTC-based caller could get a second allowance.
b, _ = budget(globalDailyCap=1, sendDays=[1, 2, 3, 4, 5, 6, 7],
              windowStart="00:00", windowEnd="23:59")
london = datetime(2026, 12, 8, 23, 30, tzinfo=LDN)
same_moment_utc = london.astimezone(ZoneInfo("UTC"))
ok("first claim lands", b.claim("roofers", "a@x.com", london).allowed)
r = b.claim("roofers", "b@x.com", same_moment_utc)
ok("the same instant in UTC does not get a second allowance", not r.allowed, r.reason)
b.close()


print("\n\033[1mBRITISH SUMMER TIME\033[0m")
# 2027-03-28 01:00 UTC: London jumps 01:00 -> 02:00. The day must not
# gain or lose an allowance.
b, _ = budget(globalDailyCap=3, sendDays=[1, 2, 3, 4, 5, 6, 7],
              windowStart="00:00", windowEnd="23:59")
before = datetime(2027, 3, 28, 0, 30, tzinfo=LDN)
after = datetime(2027, 3, 28, 2, 30, tzinfo=LDN)
ok("before the clocks go forward", b.claim("roofers", "a@x.com", before).allowed)
ok("after the clocks go forward, same day, same allowance",
   b.claim("roofers", "b@x.com", after).allowed)
ok("still the same day's tally", b.today(after)["used"] == 2)
ok("the clock change did not reset the day", b.today(after)["day"] == "2027-03-28")
b.close()

# 2027-10-31: London repeats 01:00-02:00. The ambiguous hour happens
# twice; both instants are the same local day, so the tally must carry.
b, _ = budget(globalDailyCap=2, sendDays=[1, 2, 3, 4, 5, 6, 7],
              windowStart="00:00", windowEnd="23:59")
first_pass = datetime(2027, 10, 31, 1, 30, tzinfo=LDN, fold=0)
second_pass = datetime(2027, 10, 31, 1, 30, tzinfo=LDN, fold=1)
ok("the ambiguous hour, first time round", b.claim("roofers", "a@x.com", first_pass).allowed)
ok("the ambiguous hour, second time round", b.claim("roofers", "b@x.com", second_pass).allowed)
ok("the repeated hour did not hand out a third", not b.claim("roofers", "c@x.com", second_pass).allowed)
b.close()


print("\n\033[1mDUPLICATES AND RETRIES\033[0m")
b, _ = budget(globalDailyCap=100)
first = b.claim("roofers", "same@x.com", TUE)
again = b.claim("roofers", "same@x.com", TUE)
ok("the same address twice in a day is refused", not again.allowed)
ok("for the right reason", again.reason == sb.ALREADY_SENT, again.reason)
ok("case and spacing do not get around it",
   not b.claim("roofers", "  SAME@X.COM  ", TUE).allowed)
ok("a different sender may still mail them",
   b.claim("plumbers", "same@x.com", TUE).allowed)
ok("the duplicate did not consume allowance", b.today(TUE)["used"] == 2)

b.mark_failed(first.id, "550 mailbox unavailable")
ok("a failed send stops counting", b.today(TUE)["used"] == 1)
retry = b.claim("roofers", "same@x.com", TUE)
ok("and the address can be tried again", retry.allowed)
b.mark_sent(retry.id, "<abc@roxy>")
ok("a sent message counts", b.today(TUE)["used"] == 2)
b.close()


print("\n\033[1mA CRASH MID-SEND\033[0m")
b, path = budget(globalDailyCap=5)
c = b.claim("roofers", "crash@x.com", TUE)
ok("claimed", c.allowed)
b.close()                      # as if the process died right there
b2 = sb.Budget(path, cfg(globalDailyCap=5))
ok("the abandoned row survives the restart", b2.today(TUE)["used"] == 1)
ok("and still counts against today", b2.today(TUE)["remaining"] == 4)
left = sum(b2.claim("roofers", f"n{i}@x.com", TUE).allowed for i in range(20))
ok("so the day gives out four more, not five", left == 4, f"got {left}")
b2.close()
os.unlink(path)


print("\n\033[1mTEST MODE IS A WALL, NOT A NOTE\033[0m")
b, _ = budget(mode="test", testRecipients=["uj@example.com", "Me@Example.com"])
ok("a stranger is refused",
   not b.claim("roofers", "contractor@realcompany.com", TUE).allowed)
ok("for the right reason",
   b.claim("roofers", "another@realcompany.com", TUE).reason == sb.NOT_A_TEST_RECIPIENT)
ok("my own address goes through", b.claim("roofers", "uj@example.com", TUE).allowed)
ok("the list is case-insensitive", b.claim("plumbers", "ME@EXAMPLE.COM", TUE).allowed)
ok("a refused stranger consumed no allowance", b.today(TUE)["used"] == 2)
b.close()

b, _ = budget(mode="live")
ok("live mode mails anyone", b.claim("roofers", "contractor@realcompany.com", TUE).allowed)
b.close()


print("\n\033[1mTWO THREADS RACING FOR THE LAST SLOT\033[0m")
b, _ = budget(globalDailyCap=10, senders={"roofers": {"dailyCap": 10, "hourlyLimit": 500}})
wins = []
lock = threading.Lock()


def worker(i):
    got = b.claim("roofers", f"race{i}@x.com", TUE)
    if got.allowed:
        with lock:
            wins.append(got.id)


threads = [threading.Thread(target=worker, args=(i,)) for i in range(60)]
for t in threads:
    t.start()
for t in threads:
    t.join()
ok("60 threads, exactly 10 get through", len(wins) == 10, f"got {len(wins)}")
ok("every winner got a distinct row", len(set(wins)) == len(wins))
ok("and the ledger agrees", b.today(TUE)["used"] == 10)
b.close()


print("\n\033[1mTWO PROCESSES ON ONE FILE\033[0m")
# The in-process lock cannot help here. This is WAL plus BEGIN IMMEDIATE
# plus busy_timeout doing the work — the case where the scheduler and a
# manual run overlap.
path = tempfile.mktemp(suffix=".db")
budgets = [sb.Budget(path, cfg(globalDailyCap=10, senders={"roofers": {"dailyCap": 10, "hourlyLimit": 500}}))
           for _ in range(4)]
wins2 = []
lock2 = threading.Lock()


def worker2(idx, i):
    got = budgets[idx].claim("roofers", f"multi{idx}-{i}@x.com", TUE)
    if got.allowed:
        with lock2:
            wins2.append(got.id)


threads = [threading.Thread(target=worker2, args=(i % 4, i)) for i in range(60)]
for t in threads:
    t.start()
for t in threads:
    t.join()
ok("4 connections, 60 threads, exactly 10 get through", len(wins2) == 10,
   f"got {len(wins2)}")
ok("no duplicate row ids", len(set(wins2)) == len(wins2))
check = sqlite3.connect(path)
rows = check.execute(
    "select count(*) from send_log where status in ('sending','sent')").fetchone()[0]
ok("the file itself holds exactly 10 live rows", rows == 10, f"got {rows}")
check.close()
for x in budgets:
    x.close()
os.unlink(path)


print("\n\033[1mSURVIVING A RESTART\033[0m")
path = tempfile.mktemp(suffix=".db")
b = sb.Budget(path, cfg(globalDailyCap=4))
for i in range(4):
    b.claim("roofers", f"r{i}@x.com", TUE)
ok("four used", b.today(TUE)["used"] == 4)
b.close()
b = sb.Budget(path, cfg(globalDailyCap=4))
ok("still four after a restart", b.today(TUE)["used"] == 4)
ok("and nothing more goes out today",
   not b.claim("roofers", "extra@x.com", TUE).allowed)
tomorrow = TUE + timedelta(days=1)
ok("tomorrow starts clean", b.today(tomorrow)["used"] == 0)
ok("and sends again", b.claim("roofers", "fresh@x.com", tomorrow).allowed)
b.close()
os.unlink(path)


print("\n\033[1mTHE TALLY THE PAGE SHOWS\033[0m")
b, _ = budget(globalDailyCap=20, senders={"roofers": {"dailyCap": 5, "hourlyLimit": 500},
                                          "plumbers": {"dailyCap": 5, "hourlyLimit": 500}})
for i in range(3):
    b.mark_sent(b.claim("roofers", f"s{i}@x.com", TUE).id)
b.mark_failed(b.claim("roofers", "f@x.com", TUE).id, "nope")
b.claim("plumbers", "p@x.com", TUE)
t = b.today(TUE)
ok("used counts sent and in-flight, not failed", t["used"] == 4, str(t["used"]))
ok("remaining is the allowance minus used", t["remaining"] == 16)
ok("the provider limit is reported", t["providerDailyLimit"] == 550)
ok("roofers shows 3 sent", t["bySender"]["roofers"]["sent"] == 3)
ok("roofers shows 1 failed", t["bySender"]["roofers"]["failed"] == 1)
ok("plumbers shows 1 in flight", t["bySender"]["plumbers"]["sending"] == 1)
b.close()

print("\n\033[1mTHE CLOCK, AND WHO SAYS WHAT TIME IT IS\033[0m")
b, _ = budget(globalDailyCap=3, sendDays=[1, 2, 3, 4, 5, 6, 7],
              windowStart="00:00", windowEnd="23:59")
for i in range(3):
    b.claim("roofers", f"c{i}@x.com", TUE)
back = TUE - timedelta(days=1)
r = b.claim("roofers", "yesterday@x.com", back)
ok("a send dated before the newest day on record is refused", not r.allowed)
ok("and says the clock looks wrong", r.reason == sb.CLOCK_WENT_BACK, r.reason)
ok("today's tally is untouched by the attempt", b.today(TUE)["used"] == 3)
ok("going forwards is still fine",
   b.claim("roofers", "tomorrow@x.com", TUE + timedelta(days=1)).allowed)
b.close()

b, _ = budget()
try:
    b.claim("roofers", "naive@x.com", datetime(2026, 12, 8, 12, 0))
    ok("a naive datetime is rejected", False, "it was accepted")
except ValueError as exc:
    ok("a naive datetime is rejected", True)
    ok("and the message says what to pass instead", "timezone.utc" in str(exc))
ok("an aware UTC datetime is fine",
   b.claim("roofers", "aware@x.com",
           datetime(2026, 12, 8, 10, 0, tzinfo=ZoneInfo("UTC"))).allowed)
b.close()


print("\n\033[1mA DATABASE IT CANNOT WRITE TO\033[0m")
# chmod is useless here because the tests run as root, and root ignores
# file permissions. Open the file read-only through SQLite itself instead,
# which is what a full disk or a read-only mount actually looks like.
path = tempfile.mktemp(suffix=".db")
b = sb.Budget(path, cfg())
b.claim("roofers", "first@x.com", TUE)
b.close()

b2 = sb.Budget(path, cfg())
b2._db.close()
b2._db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, check_same_thread=False)
try:
    r = b2.claim("roofers", "readonly@x.com", TUE)
    ok("a write failure never reports a send as allowed", not r.allowed,
       "it returned allowed=True")
except sqlite3.OperationalError as exc:
    ok("a write failure raises rather than allowing", "readonly" in str(exc).lower(),
       str(exc))
b2._db.close()
check = sqlite3.connect(path)
n = check.execute("select count(*) from send_log").fetchone()[0]
ok("and nothing was written", n == 1, f"{n} rows")
check.close()
os.unlink(path)

print("\n\033[1mTHE HOURLY LIMIT\033[0m")
b, _ = budget(globalDailyCap=550, providerDailyLimit=550,
              senders={"roofers": {"dailyCap": 550, "hourlyLimit": 100}})
burst = sum(b.claim("roofers", f"burst{i}@x.com", TUE).allowed for i in range(300))
ok("a burst stops at the hourly limit", burst == 100, f"got {burst}")
r = b.claim("roofers", "onemore@x.com", TUE)
ok("and says which limit it was", r.reason == sb.HOURLY_LIMIT, r.reason)
ok("the daily allowance is untouched", b.today(TUE)["remaining"] == 450)

# A clock hour would reset at the top of the hour and let 200 out across
# two minutes. A rolling hour does not.
edge = TUE.replace(hour=10, minute=59)
b2, _ = budget(globalDailyCap=550, providerDailyLimit=550,
               senders={"roofers": {"dailyCap": 550, "hourlyLimit": 100}})
n1 = sum(b2.claim("roofers", f"e{i}@x.com", edge).allowed for i in range(150))
n2 = sum(b2.claim("roofers", f"f{i}@x.com", edge + timedelta(minutes=2)).allowed
         for i in range(150))
ok("10:59 gets the hourly limit", n1 == 100, f"got {n1}")
ok("11:01 does NOT get a fresh one", n2 == 0, f"got {n2}")
later = edge + timedelta(minutes=62)
n3 = sum(b2.claim("roofers", f"g{i}@x.com", later).allowed for i in range(150))
ok("an hour and two minutes later it opens again", n3 == 100, f"got {n3}")
b.close(); b2.close()

b, _ = budget(globalDailyCap=550, providerDailyLimit=550,
              senders={"a": {"dailyCap": 550, "hourlyLimit": 5},
                       "bb": {"dailyCap": 550, "hourlyLimit": 5}})
ok("the hourly limit is per sender, not shared",
   sum(b.claim("a", f"h{i}@x.com", TUE).allowed for i in range(20)) == 5
   and sum(b.claim("bb", f"i{i}@x.com", TUE).allowed for i in range(20)) == 5)
b.close()


print("\n\033[1mNOT THE SAME PERSON FOUR DAYS RUNNING\033[0m")
b, _ = budget(globalDailyCap=550, providerDailyLimit=550, cooldownDays=30,
              sendDays=[1, 2, 3, 4],
              senders={"roofers": {"dailyCap": 550, "hourlyLimit": 500},
                       "plumbers": {"dailyCap": 550, "hourlyLimit": 500}})
mon = datetime(2026, 12, 7, 10, 0, tzinfo=LDN)
ok("Monday goes", b.claim("roofers", "one@contractor.com", mon).allowed)
for d, name in [(1, "Tuesday"), (2, "Wednesday"), (3, "Thursday")]:
    r = b.claim("roofers", "one@contractor.com", mon + timedelta(days=d))
    ok(f"{name} is refused", not r.allowed and r.reason == sb.TOO_SOON, r.reason)
r = b.claim("plumbers", "one@contractor.com", mon + timedelta(days=1))
ok("and a second domain cannot mail them either", not r.allowed, r.reason)
ok("someone else is unaffected",
   b.claim("roofers", "two@contractor.com", mon + timedelta(days=1)).allowed)
after = mon + timedelta(days=35)
ok("after the cooldown they may be mailed again",
   b.claim("roofers", "one@contractor.com", after).allowed)
b.close()

b, _ = budget(cooldownDays=0, globalDailyCap=550, providerDailyLimit=550,
              sendDays=[1, 2, 3, 4],
              senders={"roofers": {"dailyCap": 550, "hourlyLimit": 500}})
ok("cooldown 0 still blocks the same day",
   b.claim("roofers", "z@x.com", mon).allowed
   and not b.claim("roofers", "z@x.com", mon).allowed)
ok("but allows the next day",
   b.claim("roofers", "z@x.com", mon + timedelta(days=1)).allowed)
b.close()

# A failed send should not start a cooldown — nobody received anything.
b, _ = budget(cooldownDays=30, globalDailyCap=550, providerDailyLimit=550,
              sendDays=[1, 2, 3, 4],
              senders={"roofers": {"dailyCap": 550, "hourlyLimit": 500}})
c = b.claim("roofers", "bounced@x.com", mon)
b.mark_failed(c.id, "550 no such user")
ok("a failed send does not start a cooldown",
   b.claim("roofers", "bounced@x.com", mon + timedelta(days=1)).allowed)
b.close()


print("\n\033[1mOPTING OUT\033[0m")
b, _ = budget(globalDailyCap=550, providerDailyLimit=550,
              senders={"roofers": {"dailyCap": 550, "hourlyLimit": 500},
                       "plumbers": {"dailyCap": 550, "hourlyLimit": 500}})
ok("a new address is not suppressed", not b.is_suppressed("gone@x.com"))
ok("suppressing returns True the first time", b.suppress("gone@x.com", "replied STOP"))
ok("and False the second", not b.suppress("gone@x.com"))
r = b.claim("roofers", "gone@x.com", TUE)
ok("they are refused", not r.allowed)
ok("for the right reason", r.reason == sb.SUPPRESSED, r.reason)
ok("no other sender can reach them either",
   not b.claim("plumbers", "gone@x.com", TUE).allowed)
ok("case and spacing do not get around it",
   not b.claim("roofers", "  GONE@X.COM ", TUE).allowed)
ok("it consumed no allowance", b.today(TUE)["used"] == 0)

# Even in test mode, even if the address is on the test list.
b2, _ = budget(mode="test", testRecipients=["uj@example.com"],
               senders={"roofers": {"dailyCap": 10, "hourlyLimit": 10}})
b2.suppress("uj@example.com", "changed my mind")
r = b2.claim("roofers", "uj@example.com", TUE)
ok("opting out beats the test list too", not r.allowed and r.reason == sb.SUPPRESSED)
b2.close()

added = b.load_suppressions(["A@x.com", "b@x.com", "", "not-an-address",
                             "a@x.com", "  c@x.com  "])
ok("a bulk import counts only the new, valid, distinct ones", added == 3, f"got {added}")
ok("the imported ones are blocked", not b.claim("roofers", "c@x.com", TUE).allowed)
ok("the count is reported", b.suppressed_count() == 4, str(b.suppressed_count()))
ok("removing one lets them through again",
   b.unsuppress("gone@x.com") and b.claim("roofers", "gone@x.com", TUE).allowed)
ok("removing one that is not there is False", not b.unsuppress("never@x.com"))
ok("the tally shows how many are suppressed", b.today(TUE)["suppressed"] == 3)
b.close()


print("\n\033[1mOLDER DATABASE, NEWER CODE\033[0m")
# A file written before created_ts existed must still open.
path = tempfile.mktemp(suffix=".db")
old = sqlite3.connect(path)
old.executescript("""
  create table send_log (
    id integer primary key autoincrement, sender text not null,
    recipient text not null, status text not null, created_at text not null,
    local_day text not null, message_id text, error text);
  insert into send_log (sender, recipient, status, created_at, local_day)
    values ('roofers', 'old@x.com', 'sent', '2026-12-08T10:00:00+00:00', '2026-12-08');
""")
old.commit(); old.close()
b = sb.Budget(path, cfg(globalDailyCap=10))
ok("it opens without complaint", b.today(TUE)["used"] == 1)
ok("the old row counts for its day", b.today(TUE)["remaining"] == 9)
ok("and sending still works", b.claim("roofers", "new@x.com", TUE).allowed)
b.close(); os.unlink(path)


print("\n\033[1mWHAT THE PAGE CAN SHOW\033[0m")
b, _ = budget(globalDailyCap=200, providerDailyLimit=550, cooldownDays=14,
              senders={"roofers": {"dailyCap": 100, "hourlyLimit": 40}})
for i in range(7):
    b.mark_sent(b.claim("roofers", f"v{i}@x.com", TUE).id)
t = b.today(TUE)
ok("last hour is reported per sender", t["lastHour"]["roofers"] == 7, str(t["lastHour"]))
ok("so is the hourly limit", t["hourlyLimits"]["roofers"] == 40)
ok("and the cooldown", t["cooldownDays"] == 14)
b.close()

print("\n\033[1mA PROXY PER DOMAIN\033[0m")
b, _ = budget(globalDailyCap=50, senders={
    "roofers": {"dailyCap": 25, "hourlyLimit": 20},
    "glaziers": {"dailyCap": 25, "hourlyLimit": 20}})
NOW = 1798300000

ok("no proxy to begin with", b.proxy_for("roofers") is None)
ok("and nothing is listed as proxied", b.proxied_senders() == [])

b.set_proxy("roofers", "203.0.113.9", 1080, "bob", "s3cret", NOW)
got = b.proxy_for("roofers")
ok("it is saved", got["host"] == "203.0.113.9" and got["port"] == 1080)
ok("with the user name and password the sender needs",
   got["username"] == "bob" and got["secret"] == "s3cret")
ok("and it starts untested", got["tested_ok"] is False
   and got["tested_ts"] == 0)
ok("only that domain has one", b.proxied_senders() == ["roofers"])
ok("the other domain still sends direct",
   b.proxy_for("glaziers") is None)

shown = b.proxy_summary("roofers")
ok("the summary has no password in it at all",
   "secret" not in shown, str(sorted(shown)))
ok("but it does say one is set", shown["has_secret"] is True)
ok("and 's3cret' appears nowhere in it",
   "s3cret" not in repr(shown), repr(shown))

b.record_proxy_test("roofers", True, "203.0.113.9", "clean everywhere", NOW)
got = b.proxy_for("roofers")
ok("a test result is remembered", got["tested_ok"] is True
   and got["exit_ip"] == "203.0.113.9")
ok("along with what it said", got["note"] == "clean everywhere")

# The one that matters: changing the proxy must not keep the old tick.
b.set_proxy("roofers", "198.51.100.4", 1080, "bob", "s3cret", NOW + 60)
got = b.proxy_for("roofers")
ok("changing the proxy clears the old test result",
   got["tested_ok"] is False and got["tested_ts"] == 0,
   "a green tick from the previous proxy is worse than no tick")
ok("and the old exit address goes with it", got["exit_ip"] == "")
ok("the new host is in place", got["host"] == "198.51.100.4")

b.set_proxy("glaziers", "198.51.100.9", 9050, now_ts=NOW)
ok("a proxy with no credentials is allowed",
   b.proxy_for("glaziers")["username"] == "")
ok("and reports no password set",
   b.proxy_summary("glaziers")["has_secret"] is False)
ok("both are listed now", b.proxied_senders() == ["glaziers", "roofers"])

ok("clearing one says it did something", b.clear_proxy("roofers") is True)
ok("it is gone", b.proxy_for("roofers") is None)
ok("clearing it twice is not an error", b.clear_proxy("roofers") is False)
ok("the other is untouched", b.proxy_for("glaziers") is not None)
ok("the summary of a domain with no proxy is None",
   b.proxy_summary("roofers") is None)

# A proxy must not disturb anything about the sending rules.
ok("sending still works with a proxy set",
   b.claim("glaziers", "someone@x.com", TUE).allowed)
b.close()

print("\n\033[1mKNOWING THE BOUNCE RATE WITHOUT READING THE INBOX\033[0m")
b, _ = budget(globalDailyCap=500, senders={
    "roofers": {"dailyCap": 400, "hourlyLimit": 200},
    "glaziers": {"dailyCap": 100, "hourlyLimit": 50}})

ok("with nothing sent there is no rate to report",
   b.bounce_rate("roofers", TUE)["attempted"] == 0)
ok("and it is called quiet, not 0% or 100%",
   b.bounce_rate("roofers", TUE)["band"] == "quiet",
   "a rate from no sends is a lie either way")

for i in range(40):
    b.mark_sent(b.claim("roofers", f"r{i}@x.com", TUE).id)
r = b.bounce_rate("roofers", TUE)
ok("40 clean sends read as 0%", r["sent"] == 40 and r["pct"] == 0.0, str(r))
ok("and the band is ok", r["band"] == "ok")

got = b.record_bounces(["R3@X.com", " r7@x.com ", "r9@x.com"])
ok("pasted addresses are taken, however they are typed",
   got["added"] == 3, str(got))
ok("pasting the same ones again changes nothing",
   b.record_bounces(["r3@x.com"])["added"] == 0)
ok("rubbish in the paste is ignored, not stored",
   b.record_bounces(["", "not-an-address", "   "])["added"] == 0)

r = b.bounce_rate("roofers", TUE)
ok("the three now count against that domain", r["bounced"] == 3, str(r))
ok("and the rate is worked out from them", r["pct"] == 7.5, str(r))
ok("7.5% is in the stop band", r["band"] == "stop", str(r))

ok("they are suppressed too, so nothing writes to them again",
   b.is_suppressed("r3@x.com") and b.is_suppressed("r7@x.com"))
ok("and the queue will not offer them",
   b.claim("roofers", "r3@x.com", TUE).allowed is False)

print("\n  -- a bounce belongs to the domain that sent to it --")
for i in range(40):
    b.mark_sent(b.claim("glaziers", f"g{i}@x.com", TUE).id)
g = b.bounce_rate("glaziers", TUE)
ok("the other domain is untouched by them",
   g["bounced"] == 0 and g["pct"] == 0.0, str(g))
ok("while the first still shows its own",
   b.bounce_rate("roofers", TUE)["bounced"] == 3)

print("\n  -- the bands --")
for pct, attempted, want in ((0.0, 100, "ok"), (1.9, 100, "ok"),
                             (2.0, 100, "watch"), (4.9, 100, "watch"),
                             (5.0, 100, "stop"), (40.0, 100, "stop"),
                             (50.0, 29, "quiet"), (0.0, 29, "quiet")):
    ok("%.1f%% of %d -> %s" % (pct, attempted, want),
       b.bounce_band(pct, attempted) == want)
ok("under thirty sends is never coloured, however bad it looks",
   b.bounce_band(100.0, 10) == "quiet",
   "one dead address in ten is an anecdote, not a rate")
b.close()

print("\n\033[1mNOT EVERY FAILURE IS A BOUNCE\033[0m")
b, _ = budget(globalDailyCap=500, senders={
    "roofers": {"dailyCap": 400, "hourlyLimit": 200}})
for i in range(60):
    b.mark_sent(b.claim("roofers", f"ok{i}@x.com", TUE).id)

# The provider permanently refusing an address IS a bounce.
for i in range(3):
    b.mark_failed(b.claim("roofers", f"dead{i}@x.com", TUE).id,
                  "550 no such user", "smtp_refused")
r = b.bounce_rate("roofers", TUE)
ok("a permanent refusal counts", r["refused"] == 3, str(r))
ok("and moves the rate", r["pct"] > 0)

# None of these are.
b.mark_failed(b.claim("roofers", "p1@x.com", TUE).id,
              "proxy: the proxy closed the connection", "proxy_failed")
b.mark_failed(b.claim("roofers", "p2@x.com", TUE).id,
              "proxy: could not reach the proxy", "proxy_failed")
b.mark_failed(b.claim("roofers", "t1@x.com", TUE).id,
              "451 try again later", "smtp_unavailable")
b.mark_failed(b.claim("roofers", "m1@x.com", TUE).id,
              "not sent: no subject", "bad_message")

after = b.bounce_rate("roofers", TUE)
ok("a dead proxy is NOT counted as a bounce",
   after["refused"] == 3, str(after))
ok("nor a temporary 451", after["refused"] == 3)
ok("nor a message that would not build", after["refused"] == 3)
ok("the rate did not move at all for any of them",
   after["pct"] == r["pct"],
   "%s then %s — a proxy outage must not read as a dirty list"
   % (r["pct"], after["pct"]))
ok("but they are counted separately, not hidden",
   after["our_fault"] == 4, str(after))

# The one that would have mattered: four proxy failures in a row used
# to count as four bounces, which is enough to push a domain a whole
# band worse and send someone off cleaning a list that was fine.
ok("a proxy outage does not change the band at all",
   after["band"] == r["band"],
   "%s then %s" % (r["band"], after["band"]))
ok("and the attempted count still only counts real attempts",
   after["attempted"] == r["attempted"], str(after))

print("\n  -- an old ledger with no reason recorded --")
for i in range(2):
    cid = b.claim("roofers", f"old{i}@x.com", TUE).id
    b.mark_failed(cid, "who knows")          # reason defaults to ''
old = b.bounce_rate("roofers", TUE)
ok("failures with no reason are not assumed to be bounces",
   old["refused"] == 3, str(old))
ok("they land in the our-fault column instead",
   old["our_fault"] == 6, str(old))
b.close()

print("\n\033[1mEACH DOMAIN CAN KEEP ITS OWN HOURS\033[0m")
from datetime import datetime as _dt, timezone as _tz

def at(h, m=0):
    # A Tuesday, which is a sending day.
    return _dt(2026, 12, 29, h, m, tzinfo=_tz.utc)

b, _ = budget(globalDailyCap=100, senders={
    "wide":   {"dailyCap": 50, "hourlyLimit": 20},
    "narrow": {"dailyCap": 50, "hourlyLimit": 20,
               "windowStart": "12:00", "windowEnd": "14:00"}})

ok("a domain with no hours of its own uses the global ones",
   b.window_state(at(10), "wide")[0] is True)
ok("and is shut outside them", b.window_state(at(18), "wide")[0] is False)

ok("a domain with its own hours is shut before them",
   b.window_state(at(10), "narrow")[0] is False,
   "10:00 is inside the global window but outside 12:00-14:00")
ok("open inside them", b.window_state(at(13), "narrow")[0] is True)
ok("and shut after them", b.window_state(at(14, 1), "narrow")[0] is False)
ok("the reason names ITS window, not the global one",
   "12:00-14:00" in b.window_state(at(10), "narrow")[2],
   b.window_state(at(10), "narrow")[2])

ok("at 10:00 one domain is open and the other is not",
   b.window_state(at(10), "wide")[0] and not b.window_state(at(10), "narrow")[0])

print("\n  -- and the claim honours it, not just the page --")
ok("the narrow domain cannot claim at 10:00",
   b.claim("narrow", "a@x.com", at(10)).allowed is False)
ok("the wide one can", b.claim("wide", "b@x.com", at(10)).allowed is True)
ok("the narrow one can at 13:00",
   b.claim("narrow", "c@x.com", at(13)).allowed is True)
ok("and the refusal says it is the clock",
   b.claim("narrow", "d@x.com", at(10)).reason == sb.OUTSIDE_WINDOW)

print("\n  -- what the page says --")
ok("the words say when a domain has its own hours",
   "its own hours" in b.window_text_for("narrow"), b.window_text_for("narrow"))
ok("and stay quiet when it does not",
   "its own hours" not in b.window_text_for("wide"), b.window_text_for("wide"))
ok("asking with no domain still gives the global window",
   b.window_text_for("") == b.window_text(), b.window_text_for(""))
b.close()

print("\n  -- half a window is a mistake, caught at startup --")
for bad, why in (({"windowStart": "10:00"}, "only a start"),
                 ({"windowEnd": "15:00"}, "only an end"),
                 ({"windowStart": "15:00", "windowEnd": "10:00"}, "backwards"),
                 ({"windowStart": "25:00", "windowEnd": "26:00"}, "not a time")):
    entry = {"dailyCap": 5, "hourlyLimit": 5}
    entry.update(bad)
    try:
        bb, _ = budget(globalDailyCap=10, senders={"odd": entry})
        bb.close(); refused = False
    except sb.ConfigError:
        refused = True
    ok("refused: %s" % why, refused, "it accepted %s" % bad)

print(f"\n\033[1m{PASS} passed, {FAIL} failed\033[0m\n")
sys.exit(1 if FAIL else 0)

