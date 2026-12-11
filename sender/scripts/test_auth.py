"""The lock, tested from the outside.

The test that matters most is the first one: with no credentials set,
nobody gets in. A missing environment variable is the single most likely
way this goes wrong in a deploy, and the wrong answer — treating absent
config as "no lock needed" — would leave the Arm button on the open
internet while every other test still passed.

After that it is the dull but load-bearing properties: the token is
never stored, a session actually expires, guessing gets throttled, and a
wrong username costs the same time as a wrong password.

    python3 scripts/test_auth.py
"""
import os
import sys
import tempfile
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

HERE = os.path.dirname(os.path.abspath(__file__))
SENDER = os.path.dirname(HERE)
sys.path.insert(0, SENDER)

import auth                                                   # noqa: E402
import sendbudget as sb                                       # noqa: E402

PASS = FAIL = 0
LDN = ZoneInfo("Europe/London")
NOW = int(datetime(2026, 12, 14, 10, 0, tzinfo=LDN).timestamp())

CFG = {
    "timezone": "Europe/London", "sendDays": [1, 2, 3, 4],
    "windowStart": "09:00", "windowEnd": "17:00",
    "providerDailyLimit": 550, "globalDailyCap": 10, "cooldownDays": 30,
    "mode": "test", "testRecipients": ["me@example.com"],
    "senders": {"mail": {"domain": "example.com", "mailbox": "info",
                         "fromName": "UJ", "passwordEnv": "SMTP_PASSWORD",
                         "dailyCap": 10, "hourlyLimit": 100,
                         "message": "intro"}},
    "smtp": {"host": "mail.privateemail.com", "port": 587},
}

GOOD = "a-long-enough-password"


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


print("\n\033[1mNO CREDENTIALS MEANS NOBODY, NOT EVERYBODY\033[0m")
for var in (auth.USER_ENV, auth.HASH_ENV):
    os.environ.pop(var, None)
ok("with nothing set there are no credentials",
   auth.Credentials.from_env() is None)
os.environ[auth.USER_ENV] = "someuser"
ok("with only a user name, still none",
   auth.Credentials.from_env() is None)
os.environ.pop(auth.USER_ENV)
os.environ[auth.HASH_ENV] = auth.hash_password(GOOD)
ok("with only a hash, still none", auth.Credentials.from_env() is None)
os.environ[auth.USER_ENV] = "   "
ok("a blank user name does not count", auth.Credentials.from_env() is None)

print("\n\033[1mTHE SPELLING THE SECRETS ACTUALLY ARRIVE IN\033[0m")
# deploy.py base64-encodes every secret and suffixes the name with _B64,
# because a compose .env file cannot carry arbitrary characters safely.
# The plain spelling never reaches the container, so a reader that only
# knows it reports "not configured" and locks the owner out — which is
# precisely what shipped the first time.
import base64 as _b64                                         # noqa: E402

for var in (auth.USER_ENV, auth.HASH_ENV):
    os.environ.pop(var, None)
    os.environ.pop(var + "_B64", None)
_h = auth.hash_password(GOOD)
os.environ[auth.USER_ENV + "_B64"] = _b64.b64encode(b"kjh3mn2x9qwe4r").decode()
os.environ[auth.HASH_ENV + "_B64"] = _b64.b64encode(_h.encode()).decode()
c = auth.Credentials.from_env()
ok("the _B64 spelling is read", c is not None, "this is the only spelling "
   "that reaches the container")
ok("and it decodes to the right user", c and c.username == "kjh3mn2x9qwe4r")
ok("and the password still verifies", c and c.check("kjh3mn2x9qwe4r", GOOD))

os.environ[auth.USER_ENV] = "plainuser1234x"
ok("the plain spelling wins when both are set",
   auth.Credentials.from_env().username == "plainuser1234x",
   "so running it by hand with exports still works")
os.environ.pop(auth.USER_ENV)

os.environ[auth.USER_ENV + "_B64"] = "!!!not base64!!!"
ok("a garbled value denies rather than admits",
   auth.Credentials.from_env() is None)
os.environ[auth.USER_ENV + "_B64"] = _b64.b64encode(b"   ").decode()
ok("a whitespace-only value is not a user name",
   auth.Credentials.from_env() is None)
for var in (auth.USER_ENV, auth.HASH_ENV):
    os.environ.pop(var, None)
    os.environ.pop(var + "_B64", None)

print("\n\033[1mTHE PASSWORD CHECK\033[0m")
stored = auth.hash_password(GOOD)
ok("the right password verifies", auth.verify_password(stored, GOOD))
ok("a wrong one does not", not auth.verify_password(stored, "wrong-password"))
ok("an empty one does not", not auth.verify_password(stored, ""))
ok("None does not", not auth.verify_password(stored, None))
ok("the hash is salted — same password, different hash",
   auth.hash_password(GOOD) != auth.hash_password(GOOD))
ok("the password itself is nowhere in the hash", GOOD not in stored)
for junk in ("", "nonsense", "scrypt$x$y$z$q$w", "md5$1$2$3$4$5",
             "scrypt$16384$8$1$zz$zz", None):
    ok(f"a damaged stored hash is a no, not a crash: {junk!r}",
       not auth.verify_password(junk, GOOD))
try:
    auth.hash_password("short")
    ok("a short password is refused", False, "it was accepted")
except auth.AuthError as exc:
    ok("a short password is refused", "12 characters" in str(exc))

print("\n\033[1mUSERNAME AND PASSWORD TOGETHER\033[0m")
os.environ[auth.USER_ENV] = "kjh3mn2x9qwe4r"
os.environ[auth.HASH_ENV] = stored
cred = auth.Credentials.from_env()
ok("both right gets in", cred.check("kjh3mn2x9qwe4r", GOOD))
ok("wrong password does not", not cred.check("kjh3mn2x9qwe4r", "nope"))
ok("wrong username does not", not cred.check("admin", GOOD))
ok("both wrong does not", not cred.check("admin", "nope"))
ok("surrounding spaces in the name are forgiven",
   cred.check("  kjh3mn2x9qwe4r  ", GOOD))
ok("but not in the password", not cred.check("kjh3mn2x9qwe4r", " " + GOOD))

# A wrong name must not answer faster than a wrong password, or the
# timing says when the name has been found.
def elapsed(user, password, rounds=3):
    start = time.perf_counter()
    for _ in range(rounds):
        cred.check(user, password)
    return time.perf_counter() - start


bad_name = elapsed("definitely-not-it", GOOD)
bad_pass = elapsed("kjh3mn2x9qwe4r", "definitely-not-it")
ratio = max(bad_name, bad_pass) / max(1e-9, min(bad_name, bad_pass))
ok("a wrong name costs the same as a wrong password", ratio < 3,
   f"ratio {ratio:.2f} ({bad_name:.3f}s vs {bad_pass:.3f}s)")

print("\n\033[1mTHE TOKEN IS NEVER STORED\033[0m")
token = auth.new_token()
fp = auth.fingerprint(token)
ok("a token is long", len(token) >= 40, str(len(token)))
ok("two tokens differ", auth.new_token() != auth.new_token())
ok("the fingerprint is not the token", fp != token)
ok("the same token always fingerprints the same",
   auth.fingerprint(token) == fp)

b = ledger()
b.start_session(fp, NOW, auth.SESSION_HOURS)
ok("the session is live", b.session_live(fp, NOW))
ok("the raw token is not what the database checks",
   not b.session_live(token, NOW))
with b._db as db:                                             # noqa: SLF001
    rows = db.execute("select fp from sessions").fetchall()
ok("and the token is nowhere in the table",
   all(token not in str(r[0]) for r in rows), str(rows))

print("\n\033[1mSESSIONS EXPIRE\033[0m")
ok("live within the window", b.session_live(fp, NOW + 23 * 3600))
ok("dead after 24 hours", not b.session_live(fp, NOW + 25 * 3600))
ok("an unknown fingerprint is never live",
   not b.session_live(auth.fingerprint("made up"), NOW))
ok("an empty fingerprint is never live", not b.session_live("", NOW))
b.end_session(fp)
ok("logging out kills it", not b.session_live(fp, NOW))

f2, f3 = auth.fingerprint("a"), auth.fingerprint("b")
b.start_session(f2, NOW, 24)
b.start_session(f3, NOW, 24)
ok("two browsers can be logged in at once",
   b.session_live(f2, NOW) and b.session_live(f3, NOW))
ok("changing the password logs both out",
   (b.end_all_sessions(), not b.session_live(f2, NOW)
    and not b.session_live(f3, NOW))[1])

b2 = ledger()
old = auth.fingerprint("old")
b2.start_session(old, NOW - 100 * 3600, 24)
b2.start_session(auth.fingerprint("new"), NOW, 24)
ok("starting a session sweeps up expired ones",
   not b2.session_live(old, NOW))

print("\n\033[1mGUESSING GETS THROTTLED\033[0m")
b = ledger()
IP = "81.2.3.4"
ok("a fresh address has no failures", b.recent_failures(IP, NOW, 15) == 0)
for i in range(3):
    b.record_login(IP, False, NOW)
ok("three failures are counted", b.recent_failures(IP, NOW, 15) == 3)
ok("another address is unaffected",
   b.recent_failures("9.9.9.9", NOW, 15) == 0)
ok("failures outside the window do not count",
   b.recent_failures(IP, NOW + 20 * 60, 15) == 0)
b.record_login(IP, True, NOW + 1)
ok("getting in clears the count", b.recent_failures(IP, NOW + 2, 15) == 0,
   "otherwise old typos lock out the person who keeps getting in fine")
b.record_login(IP, False, NOW + 3)
ok("and counting starts again after that",
   b.recent_failures(IP, NOW + 4, 15) == 1)

print("\n\033[1mTHE COOKIE\033[0m")
header = auth.cookie_header("abc123")
for flag in ("HttpOnly", "Secure", "SameSite=Lax", "Path=/"):
    ok(f"the cookie sets {flag}", flag in header, header)
ok("it carries the token", "sender_session=abc123" in header)
ok("it expires in 24 hours", "Max-Age=86400" in header, header)
ok("logging out sends an empty, immediately expired cookie",
   "Max-Age=0" in auth.clear_cookie())
ok("the token is read back out",
   auth.token_from_cookies("other=1; sender_session=xyz; third=2") == "xyz")
ok("other cookies are ignored",
   auth.token_from_cookies("other=1; third=2") == "")
ok("no cookie header at all is fine", auth.token_from_cookies("") == "")
ok("and None is fine", auth.token_from_cookies(None) == "")

print("\n\033[1mWHO IS BEING RATE LIMITED\033[0m")


class H(dict):
    def get(self, k, d=None):
        return dict.get(self, k, d)


ok("the forwarded address is used",
   auth.client_ip(H({"X-Forwarded-For": "81.2.3.4"}), "127.0.0.1")
   == "81.2.3.4")
ok("the first of a chain is used",
   auth.client_ip(H({"X-Forwarded-For": "81.2.3.4, 10.0.0.1"}), "x")
   == "81.2.3.4")
ok("a missing header falls back to the socket",
   auth.client_ip(H({}), "127.0.0.1") == "127.0.0.1")
ok("a junk header falls back rather than being trusted",
   auth.client_ip(H({"X-Forwarded-For": "not an ip; drop table"}),
                  "127.0.0.1") == "127.0.0.1")

print("\n\033[1mTHE RANDOM USERNAME\033[0m")
names = {auth.random_username() for _ in range(200)}
ok("200 of them are 200 different ones", len(names) == 200)
ok("they are a sensible length", all(len(n) == 14 for n in names))
ok("no characters that get misread",
   all(c not in n for n in names for c in "l10oO"),
   "l, 1, 0, o are left out so a written-down name can be typed back")

print(f"\n\033[1m{PASS} passed, {FAIL} failed\033[0m")
sys.exit(1 if FAIL else 0)
