"""Sender — stage 3.

Upload a list, find out which of it can actually receive mail. Nothing
sends. Nothing is saved except the MX answers, which are kept so a domain
is only ever looked up once.

"/" still returns 503 when the bucket cannot be read, which is what turns
a broken deploy into an automatic rollback.
"""
import html
import json
import os
import socket
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from email.parser import BytesParser
from email.policy import default as email_policy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from messages import MessageError

import boto3
from botocore.exceptions import BotoCoreError, ClientError

import listimport
import maildoc
import mailer
import messages as msgfiles
import preflight
import proxy
import auth
import composeui
import runner
import sendbudget
import senderconfig
import ui

BUCKET = os.environ.get("S3_BUCKET", "").strip()

# Running away from the cloud: no S3, no Caddy, no domain, just the
# container and a port. Opt-in by name, because the bucket check is a
# real protection on the deployed box and must not be lost by accident
# — an unset variable has to keep meaning "something is wrong", not
# "never mind".
LOCAL = os.environ.get("SENDER_LOCAL", "").strip().lower() in (
    "1", "true", "yes", "on")
PORT = int(os.environ.get("PORT", "3000"))
# Every interface by default, which is what the server wants:
# Caddy talks to it over the container network. A local run
# sets this to 127.0.0.1 so the dashboard cannot be reached
# from anywhere but the machine it is running on.
BIND = os.environ.get("BIND", "0.0.0.0")
MAX_UPLOAD = 10 * 1024 * 1024      # a 10MB CSV is about 200,000 rows
SHOW_ROWS = 50

_s3 = None
_budget = None
_budget_error = ""
_budget_lock = threading.Lock()
_ids = {}
_msgs = {}
_smtp = {}
_gate = None
_gate_lock = threading.Lock()


def domain_gate():
    """One DomainGate for the process, so DNS is asked once per domain
    every fifteen minutes rather than once per page load."""
    global _gate
    with _gate_lock:
        if _gate is None:
            try:
                resolve = preflight.live_resolver(timeout=5.0)
            except Exception as exc:                      # noqa: BLE001
                # dnspython absent, or no resolver configured. Never raise
                # into a request handler: a gate that cannot look anything
                # up still refuses every domain, and the page says why
                # instead of returning a 500 with nothing in it.
                why = f"{type(exc).__name__}: {exc}"

                def resolve(name, rtype, _why=why):
                    raise preflight.LookupFailed(_why)
            _gate = preflight.DomainGate(resolve)
        return _gate


def budget():
    """The send ledger, opened once. -> (Budget | None, error string).

    Built on first use rather than at import so a bad sender.json becomes
    a 503 on "/" — which fails the compose healthcheck and makes deploy.py
    roll the release back — instead of a container that dies before it can
    say why.
    """
    global _budget, _budget_error
    with _budget_lock:
        if _budget is None and not _budget_error:
            try:
                cfg = senderconfig.load()
                _budget = sendbudget.Budget(senderconfig.ledger_path(), cfg)
                # Validated at startup, not at send time: a mistyped From
                # address should fail the deploy, not the first message.
                _ids.update(senderconfig.identities(cfg))
                # The message files are no longer what sends — the
                # armed message is. They are seeds: on first boot each
                # one becomes a saved draft, so nothing written before
                # is lost and there is something in the box to edit.
                # Already-saved drafts are never overwritten, or every
                # deploy would undo the editing done on the page.
                _msgs.update(msgfiles.load(
                    os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                 "messages")))
                msgfiles.check_senders(_msgs, _ids)
                for name, template in _msgs.items():
                    if _budget.draft(name) is None:
                        _budget.save_draft(
                            name, template.subject,
                            "".join(f"<p>{html.escape(line)}</p>"
                                    for line in template.text.split("\n\n")
                                    if line.strip()))
                host, port = senderconfig.smtp_server(cfg)
                _smtp.update({"host": host, "port": port})
                if _budget.clamped_from is not None:
                    print(f"globalDailyCap {_budget.clamped_from} is above the "
                          f"provider ceiling; using "
                          f"{_budget.cfg['globalDailyCap']}", flush=True)
            except (senderconfig.ConfigFileError, sendbudget.ConfigError,
                    msgfiles.MessageError) as exc:
                _budget_error = str(exc)
            except Exception as exc:                      # noqa: BLE001
                _budget_error = f"{type(exc).__name__}: {exc}"
        return _budget, _budget_error


def s3():
    global _s3
    if _s3 is None:
        _s3 = boto3.client("s3")
    return _s3


def check_bucket():
    """-> (ok, headline, detail). Every failure says what to do about it."""
    if LOCAL:
        # The bucket is only ever head_bucket'd — nothing in this app
        # reads or writes it. So off the deployed box there is nothing
        # to check and nothing missing.
        return (True, "Running locally",
                "No S3 and no domain. Sending rules, lists and the "
                "ledger all work the same; only the opt-out bucket "
                "check is skipped.")
    if not BUCKET:
        return (False, "No bucket configured",
                'S3_BUCKET is empty. Add "s3BucketName" to sender/site.json '
                "and push — deploy.py passes it in from there.")
    try:
        s3().head_bucket(Bucket=BUCKET)
        return (True, "Ready", f"{BUCKET} answered.")
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code", "?"))
        if code in ("404", "NoSuchBucket"):
            return (False, "No such bucket",
                    f"'{BUCKET}' does not exist. Check the name in "
                    "sender/site.json against the console.")
        if code in ("403", "AccessDenied"):
            return (False, "Not allowed to read it",
                    f"The role can reach S3 but is refused on '{BUCKET}'. "
                    "The policy needs s3:ListBucket and s3:GetObject.")
        if code in ("301", "PermanentRedirect"):
            return (False, "Wrong region", f"'{BUCKET}' is in another region.")
        return (False, f"S3 said {code}", str(exc)[:200])
    except (BotoCoreError, OSError) as exc:
        return (False, "Could not reach S3",
                f"{type(exc).__name__}. If this mentions credentials, the "
                "instance metadata hop limit is probably still 1 — a container "
                "cannot read the instance role at 1.")


# ── the page ──────────────────────────────────────────────────────

CSS = """
:root{--bg:#fbfbfa;--card:#fff;--ink:#1a1a18;--soft:#6b6b66;--line:#e6e6e2;
--good:#1f6f5c;--bad:#a33a2a;--warn:#8a6d1f;--tint:#f4f4f1}
@media(prefers-color-scheme:dark){:root{--bg:#141413;--card:#1c1c1a;--ink:#f0efea;
--soft:#9a9a93;--line:#2e2e2a;--good:#4ba88c;--bad:#e08370;--warn:#d6b65c;--tint:#232320}}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;background:var(--bg);color:var(--ink);
font:16px/1.6 ui-sans-serif,-apple-system,"Segoe UI",system-ui,sans-serif;
display:flex;justify-content:center;padding:24px}
main{width:100%;max-width:720px}
.card{background:var(--card);border:1px solid var(--line);border-radius:16px;
padding:28px;margin-bottom:20px}
h1{margin:0 0 4px;font-size:22px;letter-spacing:-.01em}
h2{margin:0 0 12px;font-size:15px;letter-spacing:.02em;text-transform:uppercase;
color:var(--soft)}
p{margin:0 0 14px;color:var(--soft)}
p.lead{color:var(--ink)}
.dot{display:inline-block;width:9px;height:9px;border-radius:50%;margin-right:9px;
vertical-align:middle}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:12px;
margin:0 0 20px}
.tile{background:var(--tint);border-radius:12px;padding:14px 16px}
.tile b{display:block;font-size:24px;line-height:1.2;letter-spacing:-.02em}
.tile span{font-size:12px;color:var(--soft)}
table{width:100%;border-collapse:collapse;font-size:14px}
th{text-align:left;font-weight:600;color:var(--soft);font-size:12px;
text-transform:uppercase;letter-spacing:.03em;padding:6px 8px;
border-bottom:1px solid var(--line)}
td{padding:7px 8px;border-bottom:1px solid var(--line);vertical-align:top}
tr:last-child td{border-bottom:0}
.tag{font-size:11px;padding:2px 7px;border-radius:999px;white-space:nowrap}
.t-keep{background:color-mix(in srgb,var(--good) 16%,transparent);color:var(--good)}
.t-drop{background:color-mix(in srgb,var(--bad) 16%,transparent);color:var(--bad)}
.t-unsure{background:color-mix(in srgb,var(--warn) 18%,transparent);color:var(--warn)}
code{background:color-mix(in srgb,var(--ink) 8%,transparent);padding:1px 5px;
border-radius:4px;font-size:.9em}
input[type=file]{display:block;margin:0 0 14px;font:inherit;color:var(--ink);
max-width:100%}
button{font:inherit;font-weight:600;padding:9px 18px;border-radius:9px;
border:1px solid var(--line);background:var(--ink);color:var(--bg);cursor:pointer}
button:disabled{opacity:.45;cursor:not-allowed}
a{color:inherit}
.muted{font-size:13px;color:var(--soft)}
ol{margin:0;padding-left:20px;color:var(--soft)} ol li{margin:5px 0}
ol li.done{color:var(--good)}
"""

STEPS = [
    ("Domain serving a page", True),
    ("Reads its bucket", True),
    ("Upload a list, see what survives", True),
    ("Send ten, to myself only", False),
    ("Fifty a day for a week", False),
    ("Grow to a thousand", False),
]


def shell(title, body):
    return (f"<!doctype html><html lang=en><head><meta charset=utf-8>"
            f"<meta name=viewport content='width=device-width, initial-scale=1'>"
            f"<meta name=robots content='noindex, nofollow'>"
            f"<title>{html.escape(title)}</title><style>{CSS}{senderconfig.BUDGET_CSS}</style></head>"
            f"<body><main>{body}</main></body></html>")


def steps_html():
    out = ["<ol>"]
    for label, done in STEPS:
        out.append(f"<li class='{'done' if done else ''}'>{html.escape(label)}</li>")
    out.append("</ol>")
    return "".join(out)


def status_card(ok, headline, detail):
    colour = "var(--good)" if ok else "var(--bad)"
    return (f"<div class=card><h1><span class=dot style='background:{colour}'></span>"
            f"{html.escape(headline)}</h1>"
            f"<p class=lead>{html.escape(detail)}</p>"
            f"<p class=muted>Nothing sends from here yet.</p>"
            f"{steps_html()}</div>")


def upload_card(message=""):
    warn = f"<p class=lead style='color:var(--bad)'>{html.escape(message)}</p>" if message else ""
    return ("<div class=card><h2>Check a list</h2>"
            f"{warn}"
            "<p>Upload a CSV. It finds the email column, tidies the addresses, "
            "and asks DNS which domains can actually receive mail. "
            "<b>Nothing is saved and nothing is sent.</b></p>"
            "<form method=post action=/upload enctype='multipart/form-data'>"
            "<input type=file name=file accept='.csv,text/csv,text/plain' required>"
            "<button type=submit>Check it</button></form></div>")



def send_card(ledger, message=""):
    """One button. Only ever to an address in testRecipients.

    Deliberately not a free-text box: the recipient comes from the config,
    so this control cannot be used to mail somebody who was never listed,
    whatever mode the application is in.
    """
    if ledger is None or not _ids:
        return ""
    recipients = sorted(ledger.cfg["testRecipients"])
    if not recipients:
        return ("<div class=card><h2>Send a test</h2><p>There are no "
                "addresses in 'testRecipients', so there is nobody to test "
                "with.</p></div>")

    def options(name, values):
        opts = "".join(f"<option value='{html.escape(v)}'>{html.escape(v)}"
                       "</option>" for v in values)
        return f"<select name={name}>{opts}</select>"

    # Escaped: a Message-ID is <...> and a DNS message can contain any
    # character, so an unescaped note silently disappears into a tag.
    note = f"<p class=lead>{html.escape(message)}</p>" if message else ""
    allowed, _why, detail = ledger.window_state(datetime.now(timezone.utc))
    shut = "" if allowed else (
        f"<p class=muted>{html.escape(detail)} — the button will be refused "
        "until the window opens.</p>")
    return ("<div class=card><h2>Send a test</h2>"
            f"{note}"
            "<p>One message, to an address from <code>testRecipients</code>. "
            "It goes through exactly the same checks as a real send and "
            "counts against today's allowance.</p>"
            f"{shut}"
            "<form method=post action=/send-test>"
            f"{options('sender', sorted(_ids))} "
            f"{options('to', recipients)} "
            "<button type=submit>Send one</button></form></div>")


def tile(value, label):
    return f"<div class=tile><b>{value:,}</b><span>{html.escape(label)}</span></div>"


def results_card(stats, keep, drop, unsure, header, col_name, note, seconds):
    # An "unsure" domain counts as worth sending to. A DNS timeout is a
    # question about the lookup, not an answer about the domain, and
    # dropping a contact over one would quietly lose real work.
    usable = len(keep) + len(unsure)
    tiles = "".join([
        tile(stats["rows"], "rows read"),
        tile(stats["addresses"], "addresses"),
        tile(len(drop), "cannot receive"),
        tile(usable, "worth sending to"),
    ])
    rows = []
    shown = (keep + unsure + drop)[:SHOW_ROWS]
    for email, verdict, detail in shown:
        cls = {"mx": "t-keep", "a": "t-keep", "unknown": "t-unsure"}.get(verdict, "t-drop")
        word = {"mx": "ok", "a": "ok, no MX", "unknown": "unsure"}.get(verdict, "dead")
        rows.append(f"<tr><td>{html.escape(email)}</td>"
                    f"<td><span class='tag {cls}'>{word}</span></td>"
                    f"<td class=muted>{html.escape(detail)}</td></tr>")
    more = (f"<p class=muted>Showing the first {SHOW_ROWS} of "
            f"{len(keep) + len(drop) + len(unsure):,}.</p>"
            if len(keep) + len(drop) + len(unsure) > SHOW_ROWS else "")
    unsure_note = (f"<p class=muted>{len(unsure):,} gave no answer from DNS and are "
                   "counted in above — a slow lookup is a question about the lookup, "
                   "not an answer about the domain.</p>"
                   if unsure else "")
    col_note = (f"<p class=muted>Read the column <code>{html.escape(col_name)}</code>. "
                f"{html.escape(note)}</p>" if col_name else "")
    return ("<div class=card><h1>"
            f"{usable:,} of {stats['addresses']:,} are worth sending to</h1>"
            f"<p class=lead>Checked {stats['domains']:,} domains in {seconds:.1f}s. "
            "Nothing was saved and nothing was sent.</p>"
            f"<div class=tiles>{tiles}</div>"
            f"{col_note}{unsure_note}"
            "<table><thead><tr><th>Address</th><th></th><th>Why</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table>{more}"
            "<p class=muted style='margin-top:18px'><a href='/'>Check another</a></p>"
            "</div>")


def first_file(content_type, body):
    """The uploaded file, out of a multipart body. Standard library only —
    `cgi` was removed in Python 3.13, so this does it with the email parser."""
    raw = (b"Content-Type: " + content_type.encode() +
           b"\r\nMIME-Version: 1.0\r\n\r\n" + body)
    msg = BytesParser(policy=email_policy).parsebytes(raw)
    if not msg.is_multipart():
        return None, None
    for part in msg.iter_parts():
        name = part.get_filename()
        if name:
            return name, part.get_payload(decode=True)
    return None, None


def first_field(content_type, body, want):
    """A plain text field out of the same multipart body."""
    raw = (b"Content-Type: " + content_type.encode() +
           b"\r\nMIME-Version: 1.0\r\n\r\n" + body)
    msg = BytesParser(policy=email_policy).parsebytes(raw)
    if not msg.is_multipart():
        return ""
    for part in msg.iter_parts():
        if part.get_filename():
            continue
        disp = part.get("Content-Disposition", "")
        if f'name="{want}"' in disp:
            payload = part.get_payload(decode=True) or b""
            return payload.decode("utf-8", "replace").strip()
    return ""


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "sender"

    def log_message(self, fmt, *args):
        print(fmt % args, flush=True)

    def _send(self, status, body, ctype="text/html; charset=utf-8",
              headers=()):
        raw = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for name, value in headers or ():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path = self.path.split("?")[0].rstrip("/") or "/"
        if path == "/login":
            return self._login_page()
        if path not in self.PUBLIC and not self._signed_in():
            return self._login_page()
        ok, headline, detail = check_bucket()
        if path == "/health":
            ledger, why = budget()
            # Public, because the container healthcheck and deploy.py's
            # rollback both read it without a cookie. So signed out it
            # says only whether the box is well — no sender addresses,
            # no bucket name, no DNS detail for someone scanning.
            if not self._signed_in():
                plain = {"ok": ok and not why}
                if LOCAL:
                    # Only on a local copy, which is bound to loopback:
                    # it lets scripts/run_local.py tell "this port is my
                    # own app" from "this port is something else" with
                    # one HTTP question, instead of lsof or netstat,
                    # which are not installed everywhere and answer
                    # differently on each platform. Never on the server.
                    plain["pid"] = os.getpid()
                self._send(200 if (ok and not why) else 503,
                           json.dumps(plain), "application/json")
                return
            payload = {"ok": ok and not why, "bucket": BUCKET,
                       "headline": headline, "detail": detail,
                       "config": "ok" if ledger is not None else why}
            if ledger is not None:
                payload["today"] = ledger.today(datetime.now(timezone.utc))
                allowed, code, text = ledger.window_state(
                    datetime.now(timezone.utc))
                payload["window"] = {"open": allowed, "why": code or "ok",
                                     "detail": text}
                payload["senders"] = {}
                for name, who in _ids.items():
                    entry = {"from": who.header, "domain": who.domain}
                    try:
                        check = domain_gate().check(who.domain)
                        entry["ready"] = check.ready
                        entry["dns"] = (check.summary() if not check.ready
                                        else f"MX, SPF, DKIM on "
                                             f"{check.dkim_selector}, DMARC")
                    except Exception as exc:              # noqa: BLE001
                        entry["ready"] = False
                        entry["dns"] = f"{type(exc).__name__}: {exc}"
                    payload["senders"][name] = entry
            self._send(200 if payload["ok"] else 503,
                       json.dumps(payload, default=str),
                       "application/json")
            return
        if path != "/":
            self._send(404, "<!DOCTYPE html><title>Not found</title><p>Not here.</p>")
            return
        ledger, why = budget()
        if ok and why:
            # The bucket is fine but the sending rules are not. Same 503,
            # same rollback — a container that cannot say how many messages
            # a day it is allowed has no business being the live one.
            ok, headline, detail = False, "Sending rules will not load", why
        # keep_blank_values, because an EMPTY value is how the URL says
        # "no domain". Without it parse_qs drops `domain=` entirely,
        # _scope sees no domain in the URL, falls back to the cookie,
        # and the way out of a domain leads straight back into it.
        query = urllib.parse.parse_qs(
            self.path.split("?", 1)[1] if "?" in self.path else "",
            keep_blank_values=True)
        tab = (query.get("tab") or ["dash"])[0]
        if tab == "inbox":
            tab = "suppressed"          # the tab was renamed; old links work
        if tab not in {"dash", "messages", "lists", "suppressed", "activity",
                       "network", "settings"}:
            tab = "dash"
        scope = self._scope(query)
        sender = scope or (query.get("sender") or [""])[0]
        subject = body = list_id = note = ""
        wanted = (query.get("draft") or [""])[0]
        if wanted and ledger is not None:
            found = ledger.draft(wanted)
            if found is None:
                note = f"There is no draft called {wanted!r}."
            else:
                subject, body = found["subject"], found["html"]
                note = f"Loaded {wanted!r}."
            tab = "messages"
        if ledger is not None:
            if sender not in _ids:
                sender = sorted(_ids)[0] if _ids else ""
            if not wanted:
                # Show what is armed, if anything, rather than a blank box.
                live = ledger.armed(sender, datetime.now(timezone.utc)) \
                    if sender else None
                if live:
                    subject, body = live["subject"], live["html"]
                    list_id = "" if live["list_id"] is None \
                        else str(live["list_id"])
        page = ui.page(
            local=LOCAL,
            title="Sender", ok=ok, headline=headline, detail=detail,
            ledger=ledger, ids=_ids, gate=domain_gate(), smtp=_smtp,
            msgs=_msgs, now=datetime.now(timezone.utc), active=tab,
            scope=scope,
            compose={"sender": sender, "subject": subject, "body": body,
                     "list_id": list_id, "note": note,
                     "columns": self._columns(ledger, list_id)})
        extra = ([("Set-Cookie", self._remember_scope(scope))]
                 if "domain" in query else [])
        self._send(200 if ok else 503, page, headers=extra)

    # ------------------------------------------------------------ login

    # Everything that is not in here needs a session. Listing what is
    # OPEN, rather than what is closed, means a route added later is
    # private by mistake rather than public by mistake.
    PUBLIC = frozenset({"/health", "/login"})

    def _secure(self) -> bool:
        """Mark the cookie Secure everywhere except plain local HTTP.

        Two ways to be local: Caddy says the request came in over http,
        or there is no Caddy at all and the browser asked for localhost
        directly. Without the second, a container run on a laptop sets
        a Secure cookie over http:// and some browsers refuse to keep
        it — you sign in, and land back on the sign-in page.
        """
        host = (self.headers.get("Host") or "").split(":")[0].strip().lower()
        if host in ("localhost", "127.0.0.1", "::1", "[::1]"):
            return False
        proto = (self.headers.get("X-Forwarded-Proto") or "").lower()
        return proto != "http"

    def _ip(self) -> str:
        return auth.client_ip(self.headers,
                              self.client_address[0] if self.client_address
                              else "")

    def _signed_in(self) -> bool:
        if auth.Credentials.from_env() is None:
            return False                 # no credentials means nobody
        ledger, _ = budget()
        if ledger is None:
            return False
        token = auth.token_from_cookies(self.headers.get("Cookie", ""))
        if not token:
            return False
        return ledger.session_live(auth.fingerprint(token),
                                   int(time.time()))

    def _login_page(self, note="", locked=0):
        # 200 even when signed out: the container healthcheck wgets "/"
        # and a redirect or a 401 there would read as an unhealthy
        # container and roll the release back. 503 is kept for the one
        # thing it has always meant — the config will not load.
        _, why = budget()
        self._send(503 if why else 200,
                   composeui.login_page(
                       note, locked,
                       configured=auth.Credentials.from_env() is not None,
                       local=LOCAL))

    def _do_login(self):
        ledger, why = budget()
        if ledger is None:
            return self._login_page()
        cred = auth.Credentials.from_env()
        if cred is None:
            return self._login_page()

        ip, now_ts = self._ip(), int(time.time())
        failures = ledger.recent_failures(ip, now_ts, auth.LOCKOUT_MINUTES)
        if failures >= auth.MAX_FAILURES:
            print(f"login locked out {ip}", flush=True)
            return self._login_page(locked=auth.LOCKOUT_MINUTES * 60)

        form = self._form()
        good = cred.check(form.get("username", ""), form.get("password", ""))
        ledger.record_login(ip, good, now_ts)
        if not good:
            left = auth.MAX_FAILURES - (failures + 1)
            print(f"login failed from {ip}, {left} left", flush=True)
            # One message for both wrong name and wrong password: saying
            # which was wrong confirms the other was right.
            return self._login_page(
                "That did not match." if left > 1 else
                "That did not match. One more attempt before this "
                "address is locked out for 15 minutes.")

        token = auth.new_token()
        ledger.start_session(auth.fingerprint(token), now_ts,
                             auth.SESSION_HOURS)
        print(f"login ok from {ip}", flush=True)
        self.send_response(303)
        self.send_header("Location", "/")
        self.send_header("Set-Cookie",
                         auth.cookie_header(token, secure=self._secure()))
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _do_logout(self):
        ledger, _ = budget()
        token = auth.token_from_cookies(self.headers.get("Cookie", ""))
        if ledger is not None and token:
            ledger.end_session(auth.fingerprint(token))
        self.send_response(303)
        self.send_header("Location", "/")
        self.send_header("Set-Cookie", auth.clear_cookie(self._secure()))
        self.send_header("Content-Length", "0")
        self.end_headers()

    # ------------------------------------------------------------ forms

    def _form(self) -> dict:
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0 or length > 4 * 1024 * 1024:
            return {}
        raw = self.rfile.read(length).decode("utf-8", "replace")
        return {k: v[0] for k, v in urllib.parse.parse_qs(raw).items()}

    SCOPE_COOKIE = "sender_domain"

    def _scope(self, query=None) -> str:
        """Which domain the page is showing, from the URL or last time.

        A query parameter alone would be lost the moment a tab is
        clicked, since the tabs switch client-side. A cookie alone
        could not be linked to. So the URL wins when it says anything,
        and otherwise the last choice is remembered.
        """
        if query and "domain" in query:
            want = (query.get("domain") or [""])[0].strip()
            return want if want in _ids else ""
        raw = self.headers.get("Cookie", "") or ""
        for part in raw.split(";"):
            name, _, value = part.strip().partition("=")
            if name == self.SCOPE_COOKIE:
                value = value.strip()
                return value if value in _ids else ""
        return ""

    def _remember_scope(self, scope: str):
        # Session-length, not persistent: it is a view preference, and
        # one that should not outlive the sign-in it was made under.
        return (f"{self.SCOPE_COOKIE}={scope}; Path=/; SameSite=Lax"
                + ("; Secure" if self._secure() else ""))

    def _columns(self, ledger, list_id):
        """What the Insert field menu offers: the chosen list's columns."""
        lists = ledger.lists() if ledger is not None else []
        for entry in lists:
            if str(entry["id"]) == str(list_id):
                return entry["columns"]
        return lists[0]["columns"] if lists else ()

    def _render(self, status=200, *, active="messages", sender="",
                subject="", body="", list_id="", note="", note_kind="ok",
                confirm_test="", funnel_rows=None, list_note="",
                scope=None):
        ok, headline, detail = check_bucket()
        ledger, why = budget()
        if ledger is None:
            self._send(503, ui.page(
                local=LOCAL,
                title="Sender", ok=False,
                headline="Sending rules will not load", detail=why,
                ledger=None, ids={}, gate=None, smtp={}, msgs={},
                now=datetime.now(timezone.utc)))
            return
        if ok and why:
            ok, headline, detail = False, "Sending rules will not load", why
        self._send(status, ui.page(
            local=LOCAL,
            title="Sender", ok=ok, headline=headline, detail=detail,
            ledger=ledger, ids=_ids, gate=domain_gate(), smtp=_smtp,
            msgs=_msgs, now=datetime.now(timezone.utc), active=active,
            list_note=list_note, funnel_rows=funnel_rows,
            scope=self._scope() if scope is None else scope,
            # The same note, shown on the bounce card when that is the
            # tab we are returning to. Otherwise the confirmation for a
            # paste lands on Compose, where nobody is looking.
            bounce_note=note if active in ("dash", "suppressed") else "",
            where=where_cached(),
            note_kind=note_kind,
            compose={"sender": sender or (sorted(_ids)[0] if _ids else ""),
                     "subject": subject, "body": body,
                     "list_id": list_id, "note": note,
                     "note_kind": note_kind, "confirm_test": confirm_test,
                     "columns": self._columns(ledger, list_id)}))

    def do_POST(self):
        path = self.path.split("?")[0].rstrip("/")
        if path == "/login":
            return self._do_login()
        if path == "/logout":
            return self._do_logout()
        if not self._signed_in():
            # Not the login page: a POST that quietly returned a page
            # would look to the browser as though it had worked.
            self._send(403, "<!DOCTYPE html><title>Signed out</title>"
                            "<p>Session has expired. "
                            "<a href=\"/\">Sign in</a> and try again.</p>")
            return
        if path == "/compose":
            return self._compose()
        if path == "/pause":
            return self._pause()
        if path == "/disarm":
            return self._disarm()
        if path == "/where":
            return self._where()
        if path == "/bounces":
            return self._bounces()
        if path == "/unsuppress":
            return self._unsuppress()
        if path == "/proxy":
            return self._proxy()
        if path == "/list-delete":
            return self._list_delete()
        if path == "/upload":
            return self._upload()
        if path == "/send-test":          # kept so an old tab still works
            return self._compose()
        self._send(404, "<!DOCTYPE html><title>Not found</title>"
                        "<p>Not here.</p>")

    # ----------------------------------------------------------- compose

    def _compose(self):
        ledger, why = budget()
        if ledger is None:
            return self._render()
        form = self._form()
        do = form.get("do", "")
        sender = form.get("sender", "")
        subject = (form.get("subject") or "").strip()
        list_id = (form.get("list_id") or "").strip()
        raw = form.get("html") or ""

        # Clean before anything else touches it. What is stored, what is
        # tested, what is scored and what is sent are all this one value,
        # so none of them can disagree with what the others saw.
        body, dropped = maildoc.clean(raw)
        note = ""
        if dropped:
            note = "Cleaned out of the paste: " + ", ".join(dropped) + ". "
            if "<style>" in dropped:
                # The only drop that changes how it LOOKS rather than
                # what it can do, so it gets its own sentence.
                note += ("A <style> block cannot travel in email — most "
                         "clients ignore it — so anything styled by a "
                         "class has lost its look. Put those styles in "
                         "style=\"...\" on the tags themselves. ")

        # The domain in view wins over the form. A posted sender that
        # disagrees with the page would arm a domain the person was not
        # looking at, and they would not find out until the mail went.
        scope = self._scope()
        if scope:
            sender = scope
        elif sender not in _ids:
            sender = sorted(_ids)[0] if _ids else ""

        def back(extra="", status=200, kind="ok", confirm=""):
            self._render(status, sender=sender, subject=subject, body=body,
                         list_id=list_id, note=note + extra,
                         note_kind=kind if status == 200 else "bad",
                         confirm_test=confirm)

        if do == "save":
            name = (subject or "untitled")[:60]
            try:
                ledger.save_draft(name, subject, body)
            except sendbudget.ConfigError as exc:
                return back(str(exc), 400, kind="bad")
            return back(f"Saved as {name!r}.")

        if do in ("test", "test-anyway"):
            now = datetime.now(timezone.utc)
            allowed, _why, detail = ledger.window_state(now)
            if not allowed and do != "test-anyway":
                # It still only reaches his own inbox, but it is a real
                # message on a day he said never to send on, so it is
                # asked for rather than assumed.
                return back(confirm=detail, status=200)
            recipients = sorted(ledger.cfg["testRecipients"])
            if not recipients:
                return back("There is no address in testRecipients to "
                            "send a test to.", 400, kind="bad")
            to = recipients[0]
            doc = maildoc.Document(subject=subject, html=body)
            try:
                subj, html, text = maildoc.render(
                    doc, maildoc.sample_row(doc, to))
            except MessageError as exc:
                return back(f"Not sent — {exc}", 400, kind="bad")
            post = mailer.Mailer(ledger, _ids, domain_gate(),
                                 _smtp["host"], _smtp["port"],
                                 connect_for=connect_for(ledger))
            result = post.send_one(
                sender, to,
                mailer.Message(subject=subj, text=text, html=html),
                datetime.now(timezone.utc), test_copy=True)
            print(f"test {sender} -> {to}: {result.reason} {result.detail}",
                  flush=True)
            if not result.sent:
                return back(f"Not sent — {result.reason}: {result.detail}",
                            400, kind="bad")
            # Only a test that actually left the building unlocks arming.
            ledger.record_test(sender, subject, body)
            return back(f"Sent to {to}. Look at it, then arm. "
                        "Editing anything after this locks arming again.")

        if do == "arm":
            try:
                ledger.arm(sender, datetime.now(timezone.utc), subject, body,
                           int(list_id) if list_id else None)
            except (sendbudget.ConfigError, ValueError) as exc:
                return back(f"Not armed — {exc}", 400, kind="bad")
            print(f"armed {sender} list={list_id or 'none'}", flush=True)
            return back("")

        return back()

    def _pause(self):
        ledger, _ = budget()
        if ledger is None:
            return self._render()
        form = self._form()
        sender = form.get("sender", "")
        want = form.get("paused", "1") == "1"
        ledger.set_paused(sender, datetime.now(timezone.utc), want)
        print(f"{'paused' if want else 'resumed'} {sender}", flush=True)
        self._render(note=("Paused. Nothing further goes out until you "
                           "resume." if want else
                           "Resumed. It picks up where it stopped, inside "
                           "the window."))

    def _disarm(self):
        ledger, _ = budget()
        if ledger is None:
            return self._render()
        sender = self._form().get("sender", "")
        ledger.disarm(sender, datetime.now(timezone.utc))
        print(f"disarmed {sender}", flush=True)
        self._render(note="Cancelled. Nothing further will go out today "
                          "until something is armed again.")

    def _where(self):
        """Look up this machine's sending address, on request."""
        where_from(force=True)
        got, _ = where_cached()
        return self._render(active="dash",
                            note_kind="ok" if got.get("ok") else "bad",
                            note="Sending address: %s"
                                 % (got.get("verdict") or "unknown"))

    # ----------------------------------------------------------- bounces

    def _bounces(self):
        """Record addresses you saw bounce. Suppresses and counts them.

        The one hand-operated way bounce information gets in, now that
        reading the mailbox is settled as something UJ does himself.
        """
        ledger, _ = budget()
        if ledger is None:
            return self._render(active="dash")
        raw = self._form().get("addresses", "")
        parts = [bit for chunk in raw.replace(",", "\n").splitlines()
                 for bit in [chunk.strip()] if bit]
        if not parts:
            return self._render(active="suppressed", note_kind="bad",
                                note="Nothing was pasted in, so nothing "
                                     "was recorded.")
        got = ledger.record_bounces(parts, int(time.time()))
        print("bounces recorded: %s" % got, flush=True)
        if not got["added"] and not got["already"]:
            return self._render(
                active="suppressed", note_kind="bad",
                note="None of those %d line(s) look like email addresses, "
                     "so nothing was recorded." % len(parts))
        bits = []
        if got["added"]:
            bits.append("%d suppressed and counted" % got["added"])
        if got["already"]:
            bits.append("%d were already on the list" % got["already"])
        skipped = len(parts) - got["seen"]
        if skipped > 0:
            bits.append("%d ignored as not addresses" % skipped)
        return self._render(active="suppressed",
                            note=" &middot; ".join(bits) + ".")

    def _unsuppress(self):
        """Put one address back. The way out of the one-way door."""
        ledger, _ = budget()
        if ledger is None:
            return self._render(active="suppressed")
        address = (self._form().get("address", "") or "").strip().lower()
        if not address:
            return self._render(active="suppressed", note_kind="bad",
                                note="No address was given.")
        if ledger.unsuppress(address):
            print("unsuppressed %s" % address, flush=True)
            return self._render(
                active="suppressed",
                note="%s is back in the queue for any list it is on."
                     % address)
        return self._render(active="suppressed", note_kind="bad",
                            note="%s was not on the list." % address)

    # ----------------------------------------------------------- network

    def _proxy(self):
        """Save, test or remove one domain's SOCKS5 proxy.

        Testing is done here rather than in the browser because the
        proxy has to be opened from the machine that will do the
        sending — an answer from anywhere else tells you nothing about
        whether mail can get out.
        """
        ledger, _ = budget()
        if ledger is None:
            return self._render(active="network")
        form = self._form()
        sender = form.get("sender", "")
        if sender not in _ids:
            return self._render(active="network", note_kind="bad",
                                note="That is not one of the sending "
                                     "domains.")
        what = form.get("do", "save")
        now_ts = int(time.time())

        if what == "clear":
            ledger.clear_proxy(sender)
            print(f"proxy removed for {sender}", flush=True)
            return self._render(active="network",
                                note="Removed. %s sends direct again, on "
                                     "this machine's own address."
                                     % _ids[sender].domain)

        typed = form.get("proxy", "")
        saved = ledger.proxy_for(sender)
        try:
            # A blank password box means "keep the one already saved",
            # because the page is never given the password back to put
            # in the box in the first place.
            if typed.count(":") == 3 and typed.endswith(":") and saved:
                typed = typed + saved.get("secret", "")
            want = proxy.parse(typed)
        except proxy.ProxyError as exc:
            return self._render(active="network", note_kind="bad",
                                note="That proxy line is not usable: %s"
                                     % exc)

        if what == "save":
            ledger.set_proxy(sender, want.host, want.port, want.user,
                             want.password, now_ts)
            print(f"proxy saved for {sender}: {want.label}", flush=True)
            return self._render(
                active="network",
                note="Saved for %s, and marked untested. Press Test it "
                     "before arming anything." % _ids[sender].domain)

        # Test. Saved first, so a proxy that fails its test is still
        # on the page to be corrected rather than lost.
        ledger.set_proxy(sender, want.host, want.port, want.user,
                         want.password, now_ts)
        try:
            result = proxy.check_proxy(want, _smtp["host"], _smtp["port"])
        except Exception as exc:                           # noqa: BLE001
            ledger.record_proxy_test(sender, False, "",
                                     "%s: %s" % (type(exc).__name__, exc),
                                     now_ts)
            return self._render(active="network", note_kind="bad",
                                note="The test could not finish: %s" % exc)

        note = proxy.summarise(result)
        ledger.record_proxy_test(sender, result["ok"], result["exit_ip"],
                                 note, now_ts)
        print(f"proxy test {sender}: {note}", flush=True)
        listed = [e["list"] for e in result.get("lists", [])
                  if e["state"] == proxy.LISTED]
        if not result["ok"]:
            return self._render(active="network", note_kind="bad",
                                note="Not usable: %s" % result["error"])
        if listed:
            return self._render(
                active="network", note_kind="bad",
                note="It works, but its address %s is LISTED on %s. "
                     "Sending through it would be worse than sending "
                     "direct." % (result["exit_ip"], ", ".join(listed)))
        return self._render(
            active="network",
            note="Working. %s, and %s answered through it."
                 % (note, _smtp["host"]))

    # ------------------------------------------------------------- lists

    def _list_delete(self):
        ledger, _ = budget()
        if ledger is None:
            return self._render()
        try:
            ledger.delete_list(int(self._form().get("id") or 0))
        except ValueError:
            pass
        self._render(active="lists")

    def _upload(self):
        ok, headline, detail = check_bucket()
        ledger, why = budget()
        if ledger is None:
            return self._render()

        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return self._render(400, active="lists",
                                list_note="No file came through.")
        if length > MAX_UPLOAD:
            return self._render(
                400, active="lists",
                list_note=f"That file is {length / 1e6:.1f}MB. The limit "
                          f"here is {MAX_UPLOAD // 1024 // 1024}MB — split "
                          "it and try again.")
        body = self.rfile.read(length)
        ctype = self.headers.get("Content-Type", "")
        name, data = first_file(ctype, body)
        given = first_field(ctype, body, "name") or name or "list"
        if not data:
            return self._render(400, active="lists",
                                list_note="That did not arrive as a file.")
        try:
            found = listimport.scan(data, name or "list.csv")
        except listimport.ListError as exc:
            return self._render(400, active="lists", list_note=str(exc))

        # Count what the ledger would refuse before storing anything, so
        # the report is about this list rather than about the file.
        now = datetime.now(timezone.utc)
        cutoff = int(now.timestamp()) - ledger.cfg["cooldownDays"] * 86400
        held = cold = 0
        for f in found.usable:
            if ledger.is_suppressed(f.address):
                held += 1
            elif ledger.contacted_since(f.address, cutoff):
                cold += 1

        ledger.create_list(
            given.strip()[:60] or "list", name,
            found.columns,
            [(f.address, f.row, f.role) for f in found.found])
        rows = listimport.funnel(found, on_cooldown=cold, suppressed=held)
        print(f"list {given!r}: {len(found.usable)} usable of "
              f"{found.rows_read} rows", flush=True)
        self._render(active="lists", funnel_rows=rows)


# Where this machine sends from, looked up at most once in a while.
# NEVER on a page load: three DNS lookups and a TLS round trip on every
# render would make the dashboard feel broken on a slow line, and the
# answer changes by the hour at most.
_where = {"checked": 0.0, "result": None}
_where_lock = threading.Lock()
WHERE_STALE = 6 * 3600


def where_from(force: bool = False):
    """The cached answer, or None if it has never been asked for."""
    with _where_lock:
        fresh = (_where["result"] is not None
                 and time.time() - _where["checked"] < WHERE_STALE)
        if fresh and not force:
            return _where["result"], _where["checked"]
    try:
        got = proxy.where_am_i()
    except Exception as exc:                                   # noqa: BLE001
        got = {"ip": "", "name": "", "homeish": False, "lists": [],
               "ok": False, "verdict": "could not tell",
               "error": "%s: %s" % (type(exc).__name__, exc)}
    with _where_lock:
        _where["result"], _where["checked"] = got, time.time()
        return got, _where["checked"]


def where_cached():
    """What we already know, without going near the network."""
    with _where_lock:
        return _where["result"], _where["checked"]


def connect_for(ledger):
    """Give Mailer a way to pick each domain's connection at send time.

    Read per send, not cached: a proxy saved or cleared in the Network
    tab has to take effect on the next message, not after a restart.
    The ledger read is a single indexed row, which is nothing beside
    an SMTP round trip.
    """
    def chooser(sender):
        try:
            saved = ledger.proxy_for(sender)
        except Exception as exc:                           # noqa: BLE001
            print(f"proxy lookup failed for {sender}: {exc!r}", flush=True)
            return None
        if not saved:
            return None                      # no proxy: send direct
        return mailer.proxied_connect(
            proxy.Proxy(saved["host"], saved["port"],
                        saved.get("username", ""), saved.get("secret", "")))
    return chooser


def start_runner():
    """The loop that sends what has been armed.

    It is started here rather than lazily so that the log says, once, on
    every boot, whether this container will send. RUNNER=off turns it
    into a read-only dashboard, which is what you want on a box you are
    only poking at.
    """
    if os.environ.get("RUNNER", "on").lower() == "off":
        print("runner: off (RUNNER=off)", flush=True)
        return None
    ledger, why = budget()
    if ledger is None:
        print(f"runner: not started, config will not load: {why}", flush=True)
        return None
    post = mailer.Mailer(ledger, _ids, domain_gate(),
                         _smtp["host"], _smtp["port"],
                         connect_for=connect_for(ledger))
    run = runner.Runner(ledger, post, sorted(_ids))
    run.start()
    print(f"runner: on, senders={sorted(_ids)}, mode={ledger.cfg['mode']}. "
          "Nothing sends until a message is armed.", flush=True)
    return run


if __name__ == "__main__":
    print(f"sender listening on {BIND}:{PORT}, "
          f"bucket={BUCKET or '(not set)'}", flush=True)
    start_runner()
    ThreadingHTTPServer((BIND, PORT), Handler).serve_forever()

