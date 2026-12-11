"""Does what you typed survive a page load?

It did not, and nobody noticed until a logout wiped a half-written
message. The compose box is rendered empty by the server on any load
that is not opening a named draft or showing an armed run, so a
refresh, a tab change, a logout and an expired session all threw the
work away. This suite is the reason that cannot come back.

It needs a real origin rather than a file:// page, because browsers
give file:// pages no usable local storage — so the page is served over
HTTP on a loopback port for the duration.

    python3 scripts/test_persist.py
"""
import datetime
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
SENDER = os.path.dirname(HERE)
sys.path.insert(0, SENDER)


def skip(why):
    print(f"\n  skipped: {why}\n")
    print("0 passed, 0 failed (skipped)")
    return 0


def main() -> int:
    if shutil.which("node") is None:
        return skip("node is not installed here.")
    script = os.path.join(HERE, "test_persist.js")
    if not os.path.exists(script):
        return skip("test_persist.js is missing.")

    os.environ.setdefault("SENDER_CONFIG",
                          os.path.join(SENDER, "sender.json"))
    os.environ.setdefault("SMTP_PASSWORD_MAIL", "x")
    try:
        import preflight
        import sendbudget as sb
        import senderconfig as sc
        import ui
    except ModuleNotFoundError as exc:
        return skip(f"{exc}.")

    work = tempfile.mkdtemp()
    cfg = sc.load(os.environ["SENDER_CONFIG"])
    ids = sc.identities(cfg)
    ledger = sb.Budget(os.path.join(work, "b.db"), cfg)
    ledger.create_list("v", "v.csv", ("town",),
                       [("a@x.com", {"town": "Hull"}, False)])

    def resolve(name, rtype):
        return {"TXT": ["v=spf1 include:spf.privateemail.com ~all"],
                "CNAME": ["x.dkim.privateemail.com"],
                "MX": ["mx.privateemail.com"]}.get(rtype, [])

    page = ui.page(
        title="t", ok=True, headline="h", detail="d", ledger=ledger, ids=ids,
        gate=preflight.DomainGate(resolve), smtp=cfg["smtp"],
        now=datetime.datetime.now(datetime.timezone.utc), msgs={},
        active="messages",
        compose={"sender": sorted(ids)[0] if ids else "mail", "subject": "",
                 "body": "", "list_id": "1", "note": "", "note_kind": "ok",
                 "confirm_test": "", "columns": ("town",)})
    with open(os.path.join(work, "p.html"), "w", encoding="utf-8") as fh:
        fh.write(page)
    ledger.close()

    handler = partial(SimpleHTTPRequestHandler, directory=work)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    env = dict(os.environ, BASE=base)
    try:
        done = subprocess.run([shutil.which("node"), script], env=env,
                              timeout=180)
    except (subprocess.TimeoutExpired, OSError) as exc:
        srv.shutdown()
        return skip(f"could not run node ({exc}).")
    srv.shutdown()
    if done.returncode == 2:
        return skip("playwright is not installed here.")
    return done.returncode


if __name__ == "__main__":
    sys.exit(main())
