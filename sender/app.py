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

import boto3
from botocore.exceptions import BotoCoreError, ClientError

import listcheck
import mailer
import preflight
import sendbudget
import senderconfig
import ui

BUCKET = os.environ.get("S3_BUCKET", "").strip()
PORT = int(os.environ.get("PORT", "3000"))
MAX_UPLOAD = 10 * 1024 * 1024      # a 10MB CSV is about 200,000 rows
SHOW_ROWS = 50

_s3 = None
_budget = None
_budget_error = ""
_budget_lock = threading.Lock()
_ids = {}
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
                host, port = senderconfig.smtp_server(cfg)
                _smtp.update({"host": host, "port": port})
                if _budget.clamped_from is not None:
                    print(f"globalDailyCap {_budget.clamped_from} is above the "
                          f"provider ceiling; using "
                          f"{_budget.cfg['globalDailyCap']}", flush=True)
            except (senderconfig.ConfigFileError, sendbudget.ConfigError) as exc:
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


TEST_MESSAGE = mailer.Message(
    subject="Test from the sender",
    text=("This is a test message from the sender application.\n\n"
          "If you are reading it, the whole path works: the config, the "
          "daily ledger, the DNS check on the sending domain, and the "
          "connection to the provider.\n\n"
          "Nothing else has been sent to anybody."),
)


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


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "sender"

    def log_message(self, fmt, *args):
        print(fmt % args, flush=True)

    def _send(self, status, body, ctype="text/html; charset=utf-8"):
        raw = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path = self.path.split("?")[0].rstrip("/") or "/"
        ok, headline, detail = check_bucket()
        if path == "/health":
            ledger, why = budget()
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
        self._send(200 if ok else 503, ui.page(
            title="Sender", ok=ok, headline=headline, detail=detail,
            ledger=ledger, ids=_ids, gate=domain_gate(), smtp=_smtp,
            now=datetime.now(timezone.utc), active="dash"))

    def do_POST(self):
        if self.path.split("?")[0].rstrip("/") == "/send-test":
            self._send_test()
            return
        if self.path.split("?")[0].rstrip("/") != "/upload":
            self._send(404, "<!DOCTYPE html><title>Not found</title><p>Not here.</p>")
            return
        ok, headline, detail = check_bucket()

        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            self._page_with(ok, headline, detail, "No file came through.")
            return
        if length > MAX_UPLOAD:
            self._page_with(ok, headline, detail,
                            f"That file is {length / 1e6:.1f}MB. The limit here is "
                            f"{MAX_UPLOAD // 1024 // 1024}MB — split it and try again.")
            return

        body = self.rfile.read(length)
        name, data = first_file(self.headers.get("Content-Type", ""), body)
        if not data:
            self._page_with(ok, headline, detail, "That did not arrive as a file.")
            return

        rows, header, col, note = listcheck.read_rows(data)
        if col is None:
            self._page_with(ok, headline, detail, note or "No email column in that file.")
            return

        started = time.time()
        emails, unusable = listcheck.emails_from(rows, col)
        domains = sorted({e.split("@", 1)[1] for e in emails})
        verdicts = listcheck.check_domains(domains, s3() if ok else None, BUCKET)
        keep, drop, unsure = listcheck.summarise(emails, verdicts)
        stats = {"rows": len(rows), "addresses": len(emails),
                 "domains": len(domains), "unusable": unusable}
        col_name = header[col] if header and col < len(header) else f"column {col + 1}"

        self._send(200, ui.page(
            title="Sender", ok=ok, headline=headline, detail=detail,
            ledger=budget()[0], ids=_ids, gate=domain_gate(), smtp=_smtp,
            now=datetime.now(timezone.utc), active="lists",
            results=results_card(stats, keep, drop, unsure, header, col_name,
                                 note, time.time() - started)))

    def _send_test(self):
        ok, headline, detail = check_bucket()
        ledger, why = budget()
        if ledger is None:
            self._send(503, ui.page(
                title="Sender", ok=False,
                headline="Sending rules will not load", detail=why,
                ledger=None, ids={}, gate=None, smtp={},
                now=datetime.now(timezone.utc)))
            return

        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8", "replace") if length else ""
        form = urllib.parse.parse_qs(raw)
        sender = (form.get("sender") or [""])[0]
        to = (form.get("to") or [""])[0].strip().lower()

        # The recipient must be one the config already named. A posted
        # address that is not in testRecipients is refused here as well as
        # inside claim(), because a control that can mail a stranger is a
        # control somebody will eventually point somewhere else.
        if to not in ledger.cfg["testRecipients"]:
            self._send(400, ui.page(
                title="Sender", ok=ok, headline=headline, detail=detail,
                ledger=ledger, ids=_ids, gate=domain_gate(), smtp=_smtp,
                now=datetime.now(timezone.utc), active="send",
                send_note=f"{to!r} is not in testRecipients."))
            return

        post = mailer.Mailer(ledger, _ids, domain_gate(),
                             _smtp["host"], _smtp["port"])
        result = post.send_one(sender, to, TEST_MESSAGE,
                               datetime.now(timezone.utc))
        if result.sent:
            note = (f"Sent to {to}. Message-ID {result.message_id}. "
                    "It counts against today's allowance.")
        else:
            note = f"Not sent — {result.reason}: {result.detail}"
        print(f"send-test {sender} -> {to}: {result.reason} {result.detail}",
              flush=True)

        self._send(200 if result.sent else 400, ui.page(
            title="Sender", ok=ok, headline=headline, detail=detail,
            ledger=ledger, ids=_ids, gate=domain_gate(), smtp=_smtp,
            now=datetime.now(timezone.utc), active="send", send_note=note))

    def _page_with(self, ok, headline, detail, message):
        self._send(400, ui.page(
            title="Sender", ok=ok, headline=headline, detail=detail,
            ledger=budget()[0], ids=_ids, gate=domain_gate(), smtp=_smtp,
            now=datetime.now(timezone.utc), active="lists", list_note=message))


if __name__ == "__main__":
    print(f"sender listening on {PORT}, bucket={BUCKET or '(not set)'}", flush=True)
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()

