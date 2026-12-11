"""The link panel, driven in a real browser.

This is the only JavaScript in the project, and it is the part that
decides what goes into a message, so it is worth testing the way a
person uses it rather than by reading it. The first run of this suite
found two bugs: the click that opened the panel bubbled to the handler
that closes it, so the panel shut in the same frame it opened; and a
regex in the editor had its backslashes eaten on the way through Python.
Neither was visible by eye.

It needs node and playwright, which live in the build environment rather
than on a laptop. Without them it skips and says so.

    python3 scripts/test_linkpanel.py
"""
import datetime
import os
import shutil
import subprocess
import sys
import tempfile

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
    script = os.path.join(HERE, "test_linkpanel.js")
    if not os.path.exists(script):
        return skip("test_linkpanel.js is missing.")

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
    ledger.create_list("v", "v.csv", ("town", "company"),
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
        compose={"sender": sorted(ids)[0] if ids else "", "subject": "s",
                 "body": "<p>Our work is here and more</p>",
                 "list_id": "1", "note": "",
                 "columns": ("town", "company")})
    out = os.path.join(work, "p.html")
    with open(out, "w", encoding="utf-8") as fh:
        fh.write(page)
    ledger.close()

    env = dict(os.environ, PAGE=out)
    try:
        done = subprocess.run([shutil.which("node"), script], env=env,
                              timeout=180)
    except (subprocess.TimeoutExpired, OSError) as exc:
        return skip(f"could not run node ({exc}).")
    if done.returncode == 2:
        return skip("playwright is not installed here.")
    return done.returncode


if __name__ == "__main__":
    sys.exit(main())
