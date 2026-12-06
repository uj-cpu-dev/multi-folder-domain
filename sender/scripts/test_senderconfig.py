"""Does the shipped config load, and does the page tell the truth?

TWO KINDS OF TEST IN HERE, DELIBERATELY SEPARATE

  THE SHIPPED FILE is checked only against things that must be true of
  any config we would ever run: it parses, Budget accepts every value,
  it never sends Friday to Sunday, the cap is at or under the provider's
  ceiling. Nothing here asserts a particular hour or timezone, because
  raising the cap or moving the window is a thing you are meant to be
  able to do with one line and a push — and a suite that goes red on a
  legitimate edit is a suite that gets ignored, or worse, blocks a
  deploy for no reason.

  THE BEHAVIOUR is checked against FIXED below, a config written out in
  this file. Editing sender.json cannot touch those tests, so when one
  of them fails it is because the code broke.

The one that earns its keep is THE PAGE AND claim() CANNOT DISAGREE: it
walks a week in half-hours and checks the panel's verdict against the
real claim() for every one of them. A panel saying "inside the sending
window" while claim() refuses is worse than no panel.
"""
import json
import os
import sys
import tempfile
from datetime import datetime
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
SENDER = os.path.dirname(HERE)
sys.path.insert(0, SENDER)

import sendbudget as sb
import senderconfig as sc

PASS = FAIL = 0


def ok(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}" + (f"   {extra}" if extra else ""))


def tmpfile(text):
    fd, path = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w") as handle:
        handle.write(text)
    return path


# The config the behavioural tests use. Independent of what ships.
FIXED = {
    "timezone": "Europe/London",
    "sendDays": [1, 2, 3, 4],
    "windowStart": "09:00",
    "windowEnd": "17:00",
    "providerDailyLimit": 550,
    "globalDailyCap": 10,
    "cooldownDays": 30,
    "mode": "test",
    "testRecipients": ["me@example.com"],
    "senders": {"roofers": {"dailyCap": 10, "hourlyLimit": 100}},
}
ADDR = "me@example.com"
LDN = ZoneInfo("Europe/London")


def budget(cfg=None, **over):
    """A Budget on a throwaway database."""
    base = dict(cfg if cfg is not None else FIXED)
    base.update(over)
    return sb.Budget(os.path.join(tempfile.mkdtemp(), "b.db"), base)


# ── the file that actually ships ─────────────────────────────────────

print("\n\033[1mTHE FILE THAT ACTUALLY SHIPS\033[0m")
SHIPPED_PATH = os.path.join(SENDER, "sender.json")
try:
    SHIPPED = sc.load(SHIPPED_PATH)
    ok("sender.json parses", isinstance(SHIPPED, dict))
except sc.ConfigFileError as exc:
    ok("sender.json parses", False, str(exc))
    print("\n\033[1mcannot continue — the shipped config will not load\033[0m\n")
    sys.exit(1)

try:
    live = budget(SHIPPED)
    ok("and Budget accepts every value in it", True)
except sb.ConfigError as exc:
    ok("and Budget accepts every value in it", False, str(exc))
    print("\n\033[1mcannot continue — the shipped config is invalid\033[0m\n")
    sys.exit(1)

days = live.cfg["sendDays"]
ok(f"sends on {live.window_text()}", bool(days))
ok("and never Friday, Saturday or Sunday",
   not ({5, 6, 7} & set(days)), str(days))
ok(f"mode is {live.cfg['mode']!r}", live.cfg["mode"] in ("test", "live"))
ok("with at least one address reachable in test mode",
   len(live.cfg["testRecipients"]) >= 1)
ok(f"the daily cap is {live.cfg['globalDailyCap']}",
   live.cfg["globalDailyCap"] >= 1)
ok("at or under the provider ceiling, so nothing is being clamped",
   live.clamped_from is None,
   f"asked for {live.clamped_from}, ceiling {live.cfg['providerDailyLimit']}")
# A tripwire, not a preference. 550 is what Namecheap put in writing. If
# this fails, either they have raised it and this line should move, or
# someone raised our own ceiling without them saying so.
ok("the provider ceiling is still Namecheap's 550",
   live.cfg["providerDailyLimit"] == 550, str(live.cfg["providerDailyLimit"]))
ok("every sender has both a daily and an hourly limit",
   all(n in live.cfg["_hourly"] for n in live.cfg["_caps"]))
ok("the panel renders from it without raising",
   "<h2>Today</h2>" in sc.budget_card(live, datetime.now(LDN)))


# ── a file that is wrong ─────────────────────────────────────────────

print("\n\033[1mA FILE THAT IS WRONG STOPS THE CONTAINER\033[0m")
for label, text, needle in [
    ("not JSON",         "{nope}",               "not valid JSON"),
    ("a trailing comma", '{"timezone":"UTC",}',  "trailing comma"),
    ("a JSON list",      "[1,2,3]",              "must contain a JSON object"),
    ("a JSON string",    '"hello"',              "must contain a JSON object"),
]:
    path = tmpfile(text)
    try:
        sc.load(path)
        ok(f"{label} is refused", False, "it loaded")
    except sc.ConfigFileError as exc:
        ok(f"{label} is refused", True)
        ok("  and says why", needle in str(exc), str(exc))

try:
    sc.load(os.path.join(tempfile.mkdtemp(), "absent.json"))
    ok("a missing file is refused", False)
except sc.ConfigFileError as exc:
    ok("a missing file is refused", True)
    ok("  and names the path", "absent.json" in str(exc))
    ok("  and points at the Dockerfile", "Dockerfile" in str(exc))


print("\n\033[1mA KEY THAT MEANS NOTHING IS AN ERROR, NOT A SILENCE\033[0m")
# The one that would really happen: the per-sender key put at the top
# level, where it looks like it caps the day and does nothing whatever.
bad = dict(FIXED, dailyCap=10)
try:
    sc.load(tmpfile(json.dumps(bad)))
    ok("'dailyCap' at the top level is refused", False, "it loaded")
except sc.ConfigFileError as exc:
    ok("'dailyCap' at the top level is refused", True)
    ok("  and names the key", "'dailyCap'" in str(exc), str(exc))
    ok("  and says where it belongs", "'senders'" in str(exc))

try:
    sc.load(tmpfile(json.dumps(dict(FIXED, globalDailyCapp=500))))
    ok("a typo is refused", False)
except sc.ConfigFileError:
    ok("a typo is refused", True)

noted = dict(FIXED, _why="notes to a human live in keys starting with _")
ok("but a note is allowed through", "_why" in sc.load(tmpfile(json.dumps(noted))))
ok("and the note does not stop Budget either", budget(noted) is not None)


print("\n\033[1mNOTHING HAS A DEFAULT\033[0m")
for key in sorted(sc.KNOWN_KEYS):
    short = {k: v for k, v in FIXED.items() if k != key}
    try:
        budget(short)
        ok(f"without '{key}' it refuses to start", False, "it started")
    except sb.ConfigError:
        ok(f"without '{key}' it refuses to start", True)
    except Exception as exc:                       # noqa: BLE001
        ok(f"without '{key}' it refuses to start", False,
           f"{type(exc).__name__}: {exc}")

for field in ("dailyCap", "hourlyLimit"):
    stripped = {k: v for k, v in FIXED["senders"]["roofers"].items() if k != field}
    try:
        budget(senders={"roofers": stripped})
        ok(f"a sender without '{field}' refuses to start", False)
    except sb.ConfigError:
        ok(f"a sender without '{field}' refuses to start", True)

# And the file is the full set, not a subset someone trimmed.
ok("KNOWN_KEYS is exactly what the shipped file uses",
   {k for k in SHIPPED if not k.startswith("_")} <= sc.KNOWN_KEYS)


print("\n\033[1mTHE LEDGER PATH\033[0m")
saved = os.environ.get("DATA_DIR")
try:
    os.environ["DATA_DIR"] = "/data"
    ok("comes from DATA_DIR", sc.ledger_path() == "/data/sendbudget.db",
       sc.ledger_path())
    os.environ["DATA_DIR"] = ""
    try:
        sc.ledger_path()
        ok("and is refused when DATA_DIR is unset", False, "it returned a path")
    except sc.ConfigFileError as exc:
        ok("and is refused when DATA_DIR is unset", True)
        ok("  pointing at site.json", "site.json" in str(exc), str(exc))
finally:
    if saved is None:
        os.environ.pop("DATA_DIR", None)
    else:
        os.environ["DATA_DIR"] = saved


# ── behaviour, against FIXED ─────────────────────────────────────────

print("\n\033[1mTHE CLOCK, AS THE PAGE SEES IT\033[0m")
b = budget()
# December 2026: the 7th is a Monday.
for label, when, expected, code in [
    ("Monday 10:00",   datetime(2026, 12,  7, 10,  0, tzinfo=LDN), True,  None),
    ("Monday 09:00",   datetime(2026, 12,  7,  9,  0, tzinfo=LDN), True,  None),
    ("Monday 08:59",   datetime(2026, 12,  7,  8, 59, tzinfo=LDN), False, sb.OUTSIDE_WINDOW),
    ("Thursday 16:59", datetime(2026, 12, 10, 16, 59, tzinfo=LDN), True,  None),
    ("Thursday 17:00", datetime(2026, 12, 10, 17,  0, tzinfo=LDN), False, sb.OUTSIDE_WINDOW),
    ("Friday 10:00",   datetime(2026, 12, 11, 10,  0, tzinfo=LDN), False, sb.NOT_A_SEND_DAY),
    ("Saturday 10:00", datetime(2026, 12, 12, 10,  0, tzinfo=LDN), False, sb.NOT_A_SEND_DAY),
    ("Sunday 10:00",   datetime(2026, 12, 13, 10,  0, tzinfo=LDN), False, sb.NOT_A_SEND_DAY),
]:
    allowed, got, detail = b.window_state(when)
    ok(f"{label}: {'open' if expected else 'shut'}", allowed is expected, detail)
    if code is not None:
        ok(f"  reason is {code}", got == code, got)

try:
    b.window_state(datetime(2026, 12, 7, 10, 0))
    ok("a naive datetime is refused", False)
except ValueError:
    ok("a naive datetime is refused", True)


print("\n\033[1mTHE PAGE AND claim() CANNOT DISAGREE\033[0m")
# A whole week in half-hour steps. Where the panel says the window is
# shut, claim() must refuse for that same reason; where it says open,
# claim() must not refuse on time grounds.
TIME_CODES = {sb.NOT_A_SEND_DAY, sb.OUTSIDE_WINDOW}
mismatch = []
checked = 0
for day in range(7, 14):                            # Mon 7th to Sun 13th
    for half in range(48):
        when = datetime(2026, 12, day, half // 2, (half % 2) * 30, tzinfo=LDN)
        allowed, code, _ = b.window_state(when)
        # A fresh ledger each time, so a cap or the once-a-day rule cannot
        # be what refuses. This is only about the clock.
        verdict = budget().claim("roofers", ADDR, when)
        checked += 1
        if allowed and verdict.reason in TIME_CODES:
            mismatch.append((str(when), "panel open, claim refused",
                             verdict.reason))
        if not allowed and verdict.reason != code:
            mismatch.append((str(when), f"panel {code}", verdict.reason))
ok(f"all {checked} half-hours of a week agree", not mismatch, str(mismatch[:3]))

# Same again with a different timezone and window, so the agreement is
# not an accident of these particular numbers.
other = budget(timezone="America/New_York", windowStart="08:30",
               windowEnd="16:00", sendDays=[2, 4])
NY = ZoneInfo("America/New_York")
mismatch = []
for day in range(7, 14):
    for half in range(48):
        when = datetime(2026, 12, day, half // 2, (half % 2) * 30, tzinfo=NY)
        allowed, code, _ = other.window_state(when)
        verdict = budget(timezone="America/New_York", windowStart="08:30",
                         windowEnd="16:00", sendDays=[2, 4]
                         ).claim("roofers", ADDR, when)
        if allowed and verdict.reason in TIME_CODES:
            mismatch.append((str(when), "panel open, claim refused", verdict.reason))
        if not allowed and verdict.reason != code:
            mismatch.append((str(when), f"panel {code}", verdict.reason))
ok("and they agree on Tue/Thu 08:30-16:00 in New York too",
   not mismatch, str(mismatch[:3]))


print("\n\033[1mWHAT THE SCHEDULE READS AS\033[0m")
ok("a run of days is a range", b.window_text() == "Mon-Thu 09:00-17:00",
   b.window_text())
ok("a gap is spelled out",
   budget(sendDays=[1, 3, 5]).window_text() == "Mon, Wed, Fri 09:00-17:00",
   budget(sendDays=[1, 3, 5]).window_text())
ok("one day on its own",
   budget(sendDays=[2]).window_text() == "Tue 09:00-17:00")
ok("out of order in the file still reads as a range",
   budget(sendDays=[4, 2, 1, 3]).window_text() == "Mon-Thu 09:00-17:00")
ok("all seven days", budget(sendDays=[1, 2, 3, 4, 5, 6, 7]
                            ).window_text() == "Mon-Sun 09:00-17:00")


print("\n\033[1mTHE PANEL\033[0m")
MON = datetime(2026, 12, 7, 10, 0, tzinfo=LDN)
b = budget()
card = sc.budget_card(b, MON)
ok("it says nothing has gone yet", "<b>0</b><span>sent today" in card)
ok("it shows the sender", ">roofers<" in card)
ok("it shows the schedule", "Mon-Thu 09:00-17:00" in card)
ok("it shows the timezone", "Europe/London" in card)
ok("it shows the provider ceiling", "<b>550</b>" in card)
ok("it shows the cooldown", "30-day repeat cooldown" in card)
ok("it names the mode and how many addresses it can reach",
   "test mode, 1 address only" in card)
ok("it says the window is open", "Inside the sending window" in card)
ok("no clamp note when nothing is clamped", "above the provider" not in card)

claim = b.claim("roofers", ADDR, MON)
ok("the claim was allowed", claim.allowed, claim.detail)
b.mark_sent(claim.id, "<test@local>")
card = sc.budget_card(b, MON)
ok("the panel counts it", "<b>1</b><span>sent today" in card)
ok("and the remaining figure drops", "<b>9</b><span>left of 10" in card)
ok("and the sender row moves", "1 / 10" in card)
ok("and so does the last hour", "1 / 100" in card)

SAT = datetime(2026, 12, 12, 10, 0, tzinfo=LDN)
card = sc.budget_card(b, SAT)
ok("on Saturday it says it is not sending", "Not sending" in card)
ok("and why", "Saturday is not a sending day" in card)
ok("and Saturday's count is its own day", "<b>0</b><span>sent today" in card)


print("\n\033[1mEDGES THAT WOULD CRASH THE PAGE\033[0m")
b0 = budget(globalDailyCap=0)
ok("a cap of 0 does not divide by zero",
   "<b>0</b><span>left of 0" in sc.budget_card(b0, MON))
ok("and stops sending", not b0.claim("roofers", ADDR, MON).allowed)

over = budget(globalDailyCap=5000)
card = sc.budget_card(over, MON)
ok("a cap above the ceiling is clamped on the page",
   "<b>550</b><span>left of 550" in card)
ok("and the page says it was clamped", "above the provider" in card)
ok("naming the figure asked for", "5000" in card)

nasty = budget(senders={"<script>x</script>": {"dailyCap": 1, "hourlyLimit": 1}})
card = sc.budget_card(nasty, MON)
ok("a sender name is escaped, not rendered",
   "<script>x" not in card and "&lt;script&gt;" in card)

many = budget(senders={"a": {"dailyCap": 3, "hourlyLimit": 9},
                       "b": {"dailyCap": 4, "hourlyLimit": 9}})
card = sc.budget_card(many, MON)
ok("several senders each get a row", ">a<" in card and ">b<" in card)
ok("and their own limits", "0 / 3" in card and "0 / 4" in card)

live_mode = budget(mode="live")
ok("live mode says so plainly, with no mention of a test list",
   "&nbsp; live\n" in sc.budget_card(live_mode, MON)
   and "test mode" not in sc.budget_card(live_mode, MON))

failed = budget()
c = failed.claim("roofers", ADDR, MON)
failed.mark_failed(c.id, "smtp said no")
card = sc.budget_card(failed, MON)
ok("a failed attempt is shown as failed", "1 failed</span>" in card)
ok("and does not count against the day", "<b>0</b><span>sent today" in card)

print(f"\n\033[1m{PASS} passed, {FAIL} failed\033[0m\n")
sys.exit(1 if FAIL else 0)
