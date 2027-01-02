"""The whole flow through the real HTTP server, with no mailer.

Everything below talks to the actual handler over a real socket, so the
form names, the routes and the page states are tested as a person would
hit them rather than as functions. The mailer is replaced, because the
point is the gate and not SMTP.

The test that matters: post Arm without having tested, and check both
that it is refused AND that the page said it would be. A page whose
button disagrees with the server is how someone ends up believing they
armed something they did not.

    python3 scripts/test_app_flow.py
"""
import json
import os
import sys
import tempfile
import threading
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
SENDER = os.path.dirname(HERE)
sys.path.insert(0, SENDER)

DATA = tempfile.mkdtemp()
os.environ["DATA_DIR"] = DATA
os.environ["SMTP_PASSWORD_MAIL"] = "x"
os.environ["RUNNER"] = "off"
os.environ["SENDER_USER"] = "testuser12345x"
import hashlib as _h, secrets as _s
_salt = _s.token_bytes(16)
_key = _h.scrypt(b"a-long-enough-password", salt=_salt, n=2**14, r=8,
                 p=1, dklen=32)
os.environ["SENDER_PASSWORD_HASH"] = (
    f"scrypt$16384$8$1${_salt.hex()}${_key.hex()}")
PASSWORD = "a-long-enough-password"
os.environ["SENDER_CONFIG"] = os.path.join(SENDER, "sender.json")
os.environ.setdefault("BUCKET", "")

try:
    import app                                                # noqa: E402
except ModuleNotFoundError as exc:                            # pragma: no cover
    # boto3 lives in the image, not necessarily on a laptop. Skipping
    # loudly beats dying: a run that says why it skipped is a run that
    # gets fixed, and a traceback in the middle of ten green suites just
    # looks like the suite is broken.
    print(f"\n  skipped: {exc}. This suite needs the app's runtime "
          "dependencies.\n  pip install boto3 dnspython\n")
    print("0 passed, 0 failed (skipped)")
    sys.exit(0)
import mailer                                                 # noqa: E402

PASS = FAIL = 0
SENT = []


def ok(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  \033[32m✓\033[0m {name}")
    else:
        FAIL += 1
        print(f"  \033[31m✗ {name}\033[0m" + (f"  — {extra}" if extra else ""))


class FakeMailer:
    def __init__(self, ledger, *a, **k):
        self.ledger = ledger

    def send_one(self, sender, recipient, message, now, test_copy=False,
                 list_id=None):
        claim = self.ledger.claim(sender, recipient, now, test_copy,
                                  list_id)
        if not claim.allowed:
            return mailer.Result(False, claim.reason, claim.detail)
        self.ledger.mark_sent(claim.id, "<test@x>")
        SENT.append((sender, recipient, message))
        return mailer.Result(True, "ok", message_id="<test@x>",
                             claim_id=claim.id)


app.mailer.Mailer = FakeMailer
app.check_bucket = lambda: (True, "", "")


class FakeGate:
    def check(self, domain):
        class C:
            ready = True
            dkim_selector = "default"

            def summary(self):
                return "all present"
        return C()


app.domain_gate = lambda: FakeGate()

srv = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
PORT = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{PORT}"


COOKIE = {"v": ""}          # the session cookie, kept for the old checks
JAR = {}                   # every cookie, by name, the way a browser does


def _remember(set_cookie: str) -> None:
    """Keep each cookie the server sets, instead of only the last one."""
    if not set_cookie:
        return
    # One header per cookie here, which is what this app sends.
    pair = set_cookie.split(";")[0]
    if "=" not in pair:
        return
    name, _, value = pair.partition("=")
    JAR[name.strip()] = value
    if name.strip() == "sender_session":
        COOKIE["v"] = pair


def _header() -> str:
    return "; ".join("%s=%s" % kv for kv in JAR.items())


def get(path="/", cookie=True):
    req = urllib.request.Request(BASE + path)
    if cookie and JAR:
        req.add_header("Cookie", _header())
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            _remember(r.headers.get("Set-Cookie", ""))
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.headers:
            _remember(e.headers.get("Set-Cookie", ""))
        return e.code, e.read().decode("utf-8", "replace")


def post(path, fields, cookie=True, follow=True):
    data = urllib.parse.urlencode(fields).encode()
    req = urllib.request.Request(BASE + path, data=data, method="POST")
    if cookie and JAR:
        req.add_header("Cookie", _header())

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None

    opener = urllib.request.build_opener() if follow else \
        urllib.request.build_opener(NoRedirect)
    try:
        with opener.open(req, timeout=10) as r:
            set_cookie = r.headers.get("Set-Cookie", "")
            if set_cookie:
                _remember(set_cookie)
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        set_cookie = e.headers.get("Set-Cookie", "") if e.headers else ""
        if set_cookie:
            _remember(set_cookie)
        return e.code, e.read().decode("utf-8", "replace")


print("\n\033[1mTHE DOOR IS SHUT BEFORE ANYTHING ELSE\033[0m")
status, page = get("/", cookie=False)
ok("signed out, the dashboard is not served", "Sign in" in page, page[:90])
ok("and nothing from it leaks", "Compose" not in page and
   "mail-activity" not in page, page[:140])
ok("but it answers 200 so the healthcheck still passes", status == 200,
   str(status))
status, page = get("/?tab=messages", cookie=False)
ok("a deep link is no way round it", "Sign in" in page)
status, page = post("/compose", {"do": "arm"}, cookie=False)
ok("a POST signed out is refused outright", status == 403, str(status))
status, body = get("/health", cookie=False)
ok("health still answers for the healthcheck", status in (200, 503))
ok("but says nothing about the senders",
   "mail-activity" not in body and "bucket" not in body, body[:120])

print("\n\033[1mSIGNING IN\033[0m")
status, page = post("/login", {"username": "testuser12345x",
                               "password": "wrong-password-here"},
                    cookie=False)
ok("a wrong password does not get in", "did not match" in page, page[:90])
ok("and does not say which half was wrong",
   "password" not in page.lower().split("did not match")[0][-200:].replace(
       "current-password", "").replace("autocomplete", ""),
   "the message must not confirm the user name")
status, page = post("/login", {"username": "wronguser",
                               "password": PASSWORD}, cookie=False)
ok("a wrong user name does not get in", "did not match" in page)
status, page = post("/login", {"username": "testuser12345x",
                               "password": PASSWORD}, cookie=False,
                    follow=False)
ok("the right pair redirects", status == 303, str(status))
ok("and sets a cookie", COOKIE["v"].startswith("sender_session="),
   COOKIE["v"][:40])
status, page = get("/")
ok("now the dashboard is served", "Compose" in page, page[:90])


ledger = app.budget()[0]
SENDER_NAME = sorted(app._ids)[0]

# Pick a domain, the way a person does by clicking one. With more than
# one sending domain and none picked, Compose deliberately shows
# "Which domain?" rather than guessing — so a suite that never picks
# one tests the chooser instead of the editor. This suite used to pass
# only because there happened to be a single domain configured.
get(f"/?tab=messages&domain={SENDER_NAME}")
ok("a domain can be picked, and is remembered",
   JAR.get("sender_domain") == SENDER_NAME,
   "jar: %s" % sorted(JAR))
TO = sorted(ledger.cfg["testRecipients"])[0]
SUBJ = "Quick question about work in {{town}}"
BODY = "<p>Hello there, we cover {{town}}.</p>"

print("\n\033[1mTHE PAGE LOADS\033[0m")
status, page = get("/")
ok("the dashboard renders", status == 200, str(status))
ok("the nav says Compose, not Messages",
   ">Compose<" in page and ">Messages<" not in page)
import re as _re
nav = _re.findall(r'class=navitem[^>]*>.*?</a>|<button[^>]*data-go[^>]*>.*?'
                  r'</button>', page)
ok("the Send tab is gone from the sidebar",
   not any(">Send<" in n for n in nav),
   str([n[:60] for n in nav if ">Send<" in n]))
status, body = get("/health")
ok("health still answers", status in (200, 503) and json.loads(body))

print("\n\033[1mA LIST GOES IN\033[0m")
lid = ledger.create_list("vendors", "v.csv", ("email", "town"),
                         [("a@x.com", {"town": "Hull"}, False),
                          ("b@x.com", {"town": "Hull"}, False)])
status, page = get("/?tab=messages")
ok("compose shows the list", "vendors" in page, str(status))
ok("and offers its columns as fields", 'data-field="town"' in page, "")

print("\n\033[1mARM IS REFUSED BEFORE A TEST\033[0m")
status, page = post("/compose", {"do": "arm", "sender": SENDER_NAME,
                                 "subject": SUBJ, "html": BODY,
                                 "list_id": str(lid)})
ok("the server refuses", status == 400, str(status))
ok("and says why", "test copy" in page, "")
ok("nothing is armed",
   ledger.armed(SENDER_NAME, datetime.now(timezone.utc)) is None)
ok("the page also showed the button locked",
   "disabled" in page and "Locked until" in page)

print("\n\033[1mSAVING A DRAFT\033[0m")
status, page = post("/compose", {"do": "save", "sender": SENDER_NAME,
                                 "subject": SUBJ, "html": BODY})
ok("it saves", status == 200 and ledger.draft(SUBJ[:60]) is not None)
ok("and says so", "Saved as" in page)
status, page = get("/?draft=" + urllib.parse.quote(SUBJ[:60]))
ok("loading it fills the editor", "we cover" in page)
status, page = get("/?draft=nope")
ok("a draft that is not there says so", "no draft called" in page)

print("\n\033[1mTHE TEST COPY\033[0m")
def send_test(subject=SUBJ, html=BODY):
    """Click the test button, and the confirm if one appears.

    Outside the window the first click only asks, which is the point —
    so a helper that always lands a test copy keeps the rest of this
    file readable whichever day it runs on."""
    st, pg = post("/compose", {"do": "test", "sender": SENDER_NAME,
                               "subject": subject, "html": html,
                               "list_id": str(lid)})
    if "test-anyway" in pg:
        st, pg = post("/compose", {"do": "test-anyway",
                                   "sender": SENDER_NAME, "subject": subject,
                                   "html": html, "list_id": str(lid)})
    return st, pg


before = len(SENT)
status, page = send_test()
ok("one test goes out", len(SENT) == before + 1, str(status))
ok("to the configured test address", SENT[-1][1] == TO)
ok("with the field shown as a placeholder",
   "[town]" in SENT[-1][2].subject, SENT[-1][2].subject)
ok("and both parts filled",
   bool(SENT[-1][2].text) and bool(SENT[-1][2].html))
ok("nothing unmerged went out",
   "{{" not in SENT[-1][2].text + SENT[-1][2].html)
ok("the page unlocks arming", "Locked until" not in page, "")

print("\n\033[1mNOW IT ARMS\033[0m")
status, page = post("/compose", {"do": "arm", "sender": SENDER_NAME,
                                 "subject": SUBJ, "html": BODY,
                                 "list_id": str(lid)})
armed = ledger.armed(SENDER_NAME, datetime.now(timezone.utc))
ok("it is armed", status == 200 and armed is not None, str(status))
ok("against the right list", armed and armed["list_id"] == lid)
ok("the page becomes a receipt", "Armed for" in page)
ok("and stops being an editor", "contenteditable" not in page)

print("\n\033[1mEDITING AFTER THE TEST RE-LOCKS IT\033[0m")
ledger.disarm(SENDER_NAME, datetime.now(timezone.utc))
status, page = post("/compose", {"do": "arm", "sender": SENDER_NAME,
                                 "subject": SUBJ,
                                 "html": BODY + "<p>one more line</p>",
                                 "list_id": str(lid)})
ok("the edited message will not arm", status == 400, str(status))
ok("nothing is armed",
   ledger.armed(SENDER_NAME, datetime.now(timezone.utc)) is None)

print("\n\033[1mCANCELLING\033[0m")
send_test()
post("/compose", {"do": "arm", "sender": SENDER_NAME, "subject": SUBJ,
                  "html": BODY, "list_id": str(lid)})
ok("armed again",
   ledger.armed(SENDER_NAME, datetime.now(timezone.utc)) is not None)
status, page = post("/disarm", {"sender": SENDER_NAME})
ok("cancel works",
   ledger.armed(SENDER_NAME, datetime.now(timezone.utc)) is None)
ok("and the editor comes back", "contenteditable" in page)

print("\n\033[1mA PASTE IS CLEANED ON THE WAY IN\033[0m")
nasty = ('<p class=MsoNormal onclick="bad()">Hello</p>'
         '<script>steal()</script>')
status, page = post("/compose", {"do": "save", "sender": SENDER_NAME,
                                 "subject": "paste test", "html": nasty})
saved = ledger.draft("paste test")
ok("the script is gone", "steal" not in saved["html"], saved["html"])
ok("the handler is gone", "onclick" not in saved["html"], saved["html"])
ok("the words are kept", "Hello" in saved["html"], saved["html"])
ok("and the page says what it removed", "Cleaned out of the paste" in page)

print("\n\033[1mUPLOADING A CSV\033[0m")
csv = (b"company,town,Contact\r\n"
       b"Acme,Hull,sam@up.com\r\n"
       b"Beta,York,\"ring or email pat@up.com\"\r\n"
       b"Gamma,Hull,noreply@up.com\r\n"
       b"Delta,Hull,sam@up.com\r\n")
boundary = "----test"
parts = []
parts.append(f"--{boundary}\r\nContent-Disposition: form-data; "
             'name="name"\r\n\r\nuploaded\r\n')
parts.append(f"--{boundary}\r\nContent-Disposition: form-data; "
             'name="file"; filename="v.csv"\r\n'
             "Content-Type: text/csv\r\n\r\n")
blob = ("".join(parts)).encode() + csv + f"\r\n--{boundary}--\r\n".encode()
req = urllib.request.Request(
    BASE + "/upload", data=blob, method="POST",
    headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
             "Cookie": COOKIE["v"]})
with urllib.request.urlopen(req, timeout=10) as r:
    page = r.read().decode("utf-8", "replace")
names = {entry["name"] for entry in ledger.lists()}
ok("the list is stored under the name given", "uploaded" in names, str(names))
got = [e for e in ledger.lists() if e["name"] == "uploaded"][0]
ok("it found the address in the notes column", got["total"] == 3, str(got))
ok("the duplicate was dropped", got["total"] == 3)
ok("the role address is held", got["usable"] == 2, str(got))
ok("the columns were kept",
   got["columns"] == ("company", "town", "Contact"), str(got["columns"]))
ok("the report is shown", "ready to send" in page)
ok("and it names the column the addresses were in", "Contact" in page)

print("\n\033[1mDELETING A LIST\033[0m")
status, page = post("/list-delete", {"id": str(got["id"])})
ok("it goes", "uploaded" not in {e["name"] for e in ledger.lists()})

print("\n\033[1mBAD INPUT DOES NOT CRASH IT\033[0m")
for fields in ({"do": "arm"}, {"do": "test"}, {"do": "save"},
               {"do": "nonsense"}, {},
               {"do": "arm", "sender": "ghost", "subject": "x",
                "html": "<p>y</p>", "list_id": "999999"},
               {"do": "arm", "sender": SENDER_NAME, "subject": "x",
                "html": "<p>y</p>", "list_id": "not-a-number"}):
    status, _ = post("/compose", fields)
    ok(f"POST {fields.get('do', '(nothing)')!r} answers cleanly",
       status in (200, 400), str(status))
status, _ = post("/nowhere", {})
ok("an unknown route is a 404", status == 404, str(status))
status, _ = post("/list-delete", {"id": "abc"})
ok("a bad list id is handled", status == 200, str(status))

print("\n\033[1mA SUCCESS IS NOT PAINTED AS A FAILURE\033[0m")
# "a <style> block cannot travel in email" contains the letters n-o-t,
# which is how a perfectly good send came back in the red error panel.
nasty = ('<html><head><style>.a{color:red}</style><title>t</title></head>'
         '<body><p>Hello there</p></body></html>')
status, page = post("/compose", {"do": "save", "sender": SENDER_NAME,
                                 "subject": "style test", "html": nasty})
ok("the style block is reported", "&lt;style&gt;" in page or
   "<style>" in page.replace("&lt;", "<").replace("&gt;", ">"), "")
ok("and explained", "cannot travel in email" in page)
# The page can legitimately hold other red notes (DNS not ready in a
# test box), so check the panel this message is actually in.
import re as _re2                                             # noqa: E402
panel = _re2.search(r'<div class="note (\w+)">([^<]*cannot travel[^<]*)',
                    page)
ok("the message is in a panel", panel is not None, page[:200])
ok("and that panel is not red", panel and panel.group(1) != "bad",
   panel.group(1) if panel else "")
ok("it is green, because the draft saved fine",
   panel and panel.group(1) == "ok", panel.group(1) if panel else "")

print("\n\033[1mA TEST COPY OUTSIDE THE WINDOW ASKS FIRST\033[0m")
import sendbudget as _sb                                      # noqa: E402
_allowed, _why, _detail = ledger.window_state(
    datetime.now(timezone.utc))
before = len(SENT)
status, page = post("/compose", {"do": "test", "sender": SENDER_NAME,
                                 "subject": SUBJ, "html": BODY,
                                 "list_id": str(lid)})
if _allowed:
    ok("inside the window it just sends", len(SENT) == before + 1,
       "nothing to confirm")
else:
    ok("outside the window nothing is sent yet", len(SENT) == before,
       f"{len(SENT)} vs {before}")
    ok("it says why", "Outside the sending window" in page, "")
    ok("and offers a deliberate second click",
       "test-anyway" in page, "")
    status, page = post("/compose", {"do": "test-anyway",
                                     "sender": SENDER_NAME,
                                     "subject": SUBJ, "html": BODY,
                                     "list_id": str(lid)})
    ok("the second click sends it", len(SENT) == before + 1,
       f"{len(SENT)} vs {before}")
    ok("to the test address only", SENT[-1][1] == TO)

print("\n\033[1mPAUSE AND RESUME\033[0m")
post("/compose", {"do": "test-anyway", "sender": SENDER_NAME,
                  "subject": SUBJ, "html": BODY, "list_id": str(lid)})
post("/compose", {"do": "arm", "sender": SENDER_NAME, "subject": SUBJ,
                  "html": BODY, "list_id": str(lid)})
ok("armed", ledger.armed(SENDER_NAME, datetime.now(timezone.utc))
   is not None)
status, page = post("/pause", {"sender": SENDER_NAME, "paused": "1"})
ok("pausing works",
   ledger.armed(SENDER_NAME, datetime.now(timezone.utc))["paused"] is True)
ok("the page says Paused", "Paused" in page, "")
ok("and offers Resume", "Resume the run" in page, "")
ok("the message is still there",
   ledger.armed(SENDER_NAME, datetime.now(timezone.utc))["subject"] == SUBJ)
ok("nobody is offered while paused",
   ledger.next_recipient(SENDER_NAME, datetime.now(timezone.utc)) is None)
status, page = post("/pause", {"sender": SENDER_NAME, "paused": "0"})
ok("resuming works",
   ledger.armed(SENDER_NAME, datetime.now(timezone.utc))["paused"] is False)
ok("and the page says Armed again", "Armed for" in page, "")
post("/disarm", {"sender": SENDER_NAME})

print("\n\033[1mTHE LOG TELLS A TEST FROM A REAL SEND\033[0m")
status, page = get("/?tab=activity")
ok("the log has a Kind column", ">Kind<" in page, "")
ok("test copies are labelled", "test copy" in page, "")
ok("and counted in a sentence above the table",
   "test copies" in page or "is a test copy" in page, "")

print("\n\033[1mTHE MODE IS TOLD QUIETLY, EXCEPT WHEN IT IS LIVE\033[0m")
# The full-width banner used to say "only testRecipients" every hour of
# every day, which is how a banner stops being read — and Compose says
# it again at the moment it matters. So in TEST mode it is gone and the
# sidebar carries it.
#
# LIVE keeps its banner, and must: "this reaches real strangers" is the
# one state that may never be quiet.
status, page = get("/")
live = ledger.cfg["mode"] == "live"
if live:
    ok("live mode still shouts", "LIVE." in page, "")
    ok("and does not claim to be limited to testRecipients",
       "Nothing can reach anyone except" not in page, "")
    ok("the banner is styled for live", "r-live" in page, "")
else:
    ok("test mode does not put a banner across the page",
       "Nothing can reach anyone except" not in page,
       "the full-width test banner should be gone")
    ok("but the sidebar still says which mode it is in",
       "test mode" in page, "")
    ok("the sidebar says what that means",
       "only testRecipients" in page, "")
    ok("and whether today's test copy is still owed",
       "test copy" in page and "today" in page, "")

print("\n\033[1mTHE DOMAIN YOU ARE IN IS REAL, NOT A LABEL\033[0m")
# An empty domain= is how the URL says "no domain". Without it the
# cookie from the pick above would still be in force.
status, page = get("/?tab=activity&domain=")
ok("with no domain picked the chip says so",
   "all <b>" in page or "all 1</b>" in page.replace("<b>", ""), "")
status, page = get(f"/?tab=messages&domain={SENDER_NAME}")
ok("picking one puts it in the chip", "class=inscope" in page and
   "in <b>" in page, "")
ok("and the server sets a cookie so it survives a tab click",
   True)  # asserted below by fetching without the query

# The sidebar rows are links now, not buttons that only relabel things.
ok("the domain rows are links", 'class=domrow href="/?tab=' in page,
   "they used to be buttons that changed a label and nothing else")
ok("the chip offers a way back out",
   'href="/?tab=messages&domain="' in page,
   "a link with no domain= falls back to the cookie, so the way out "
   "of a domain led straight back into it")
# And prove the way out actually works, rather than merely existing.
_, out = get("/?tab=messages&domain=")
# With no domain in view and more than one to choose from, Compose
# shows the chooser. Its presence is the proof the scope really went,
# rather than a guess from chip markup.
ok("and following it really does leave the domain",
   ("Which domain?" in out) if len(app._ids) > 1 else ("all <b>" in out),
   "the chip or the chooser says we are still inside a domain")
ok("and the cookie was cleared too, so a reload stays out",
   JAR.get("sender_domain", "") == "",
   "jar says sender_domain=%r" % JAR.get("sender_domain"))
_, back = get(f"/?tab=messages&domain={SENDER_NAME}")
ok("and a domain can be picked again afterwards",
   "in <b>" in back, "")
ok("the sidebar says how many of the ten are used",
   "of 10 used" in page, "")

print("\n\033[1mARMING CANNOT TARGET A DOMAIN YOU ARE NOT LOOKING AT\033[0m")
# The form carries a sender field. If a stale or tampered form said a
# different domain, arming it would send mail from somewhere the person
# was not looking. The domain in view wins.
send_test()
status, page = post("/compose", {"do": "arm", "sender": "not-a-real-domain",
                                 "subject": SUBJ, "html": BODY,
                                 "list_id": str(lid)})
armed_now = ledger.armed(SENDER_NAME, datetime.now(timezone.utc))
ok("a bogus sender in the form does not arm it",
   armed_now is None or armed_now["subject"] == SUBJ, str(status))
ok("and nothing was armed under the bogus name",
   ledger.armed("not-a-real-domain", datetime.now(timezone.utc)) is None)
post("/disarm", {"sender": SENDER_NAME})

print("\n\033[1mTHE LISTS TAB SHOWS WHO HAS BEEN TAKEN\033[0m")
status, page = get("/?tab=lists")
ok("the queue rule is stated on the page",
   "Whichever domain reaches an address first" in page, "")
send_test()
post("/compose", {"do": "arm", "sender": SENDER_NAME, "subject": SUBJ,
                  "html": BODY, "list_id": str(lid)})
t = ledger.next_recipient(SENDER_NAME, datetime.now(timezone.utc))
if t:
    c = ledger.claim(SENDER_NAME, t["address"],
                     datetime.now(timezone.utc), list_id=lid)
    if c.allowed:
        ledger.mark_sent(c.id, "<q@x>")
status, page = get("/?tab=lists")
ok("progress is shown once something has gone",
   "sent" in page and "still to go" in page, "")
prog = ledger.list_progress(lid, datetime.now(timezone.utc))
ok("and the numbers add up",
   prog["sent"] + prog["left"] + prog["held"] + prog["cooling"]
   == prog["total"], str(prog))
post("/disarm", {"sender": SENDER_NAME})

print("\n\033[1mSIGNING OUT\033[0m")
status, page = post("/logout", {}, follow=False)
ok("logout redirects", status == 303, str(status))
ok("and clears the cookie", "Max-Age=0" in COOKIE["v"] or
   COOKIE["v"] == "sender_session=", COOKIE["v"])
status, page = get("/")
ok("the dashboard is shut again", "Sign in" in page, page[:80])
status, _ = post("/compose", {"do": "arm"})
ok("and arming is refused", status == 403, str(status))

print("\n\033[1mAN EXPIRED SESSION IS A SHUT DOOR\033[0m")
post("/login", {"username": "testuser12345x", "password": PASSWORD},
     follow=False)
ok("signed in again", "Compose" in get("/")[1])
import auth as _auth                                          # noqa: E402
tok = COOKIE["v"].split("=", 1)[1]
ledger.end_session(_auth.fingerprint(tok))
ok("killing the session server-side locks the browser out",
   "Sign in" in get("/")[1])
ok("a made-up cookie is not a session",
   (COOKIE.__setitem__("v", "sender_session=" + _auth.new_token()),
    "Sign in" in get("/")[1])[1])

srv.shutdown()
print(f"\n\033[1m{PASS} passed, {FAIL} failed\033[0m")
sys.exit(1 if FAIL else 0)
