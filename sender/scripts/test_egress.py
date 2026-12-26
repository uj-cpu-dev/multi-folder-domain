"""The blocklist reader, against the answers a DNSBL really gives.

This exists because of one bug: a DNSBL answers with an address, and
not every address it can return means "listed". Spamhaus replies in
127.255.255.0/24 to say it REFUSED the question, and treating that as
a hit reported a clean address as blacklisted. A false alarm about
your own sending IP is about the worst wrong answer this tool could
give, so the code table is tested rather than trusted.

    python3 scripts/test_egress.py
"""
import importlib.util
import io
import os
import socket
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "check_egress.py")

PASS = FAIL = 0


def ok(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print("  \033[32m\u2713\033[0m %s" % name)
    else:
        FAIL += 1
        print("  \033[31m\u2717 %s\033[0m%s"
              % (name, "  \u2014 %s" % extra if extra else ""))


def load():
    spec = importlib.util.spec_from_file_location("egress", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_with(mod, answers):
    """Run blocklists() with gethostbyname_ex faked, and capture it."""
    real = socket.gethostbyname_ex

    def fake(name):
        for suffix, result in answers.items():
            if name.endswith(suffix):
                if result is None:
                    raise socket.gaierror(-2, "Name or service not known")
                return (name, [], result)
        raise socket.gaierror(-2, "Name or service not known")

    out = io.StringIO()
    stdout = sys.stdout
    socket.gethostbyname_ex = fake
    sys.stdout = out
    try:
        mod.blocklists("154.58.156.54")
    finally:
        socket.gethostbyname_ex = real
        sys.stdout = stdout
    return out.getvalue()


def main() -> int:
    mod = load()

    print("\n\033[1mA REFUSED QUERY IS NOT A LISTING\033[0m")
    text = run_with(mod, {"zen.spamhaus.org": ["127.255.255.254"]})
    ok("127.255.255.254 is not reported as LISTED", "LISTED" not in text,
       text.strip()[:200])
    ok("it is reported as no answer at all", "NO ANSWER" in text, "")
    ok("and it names the public resolver as the cause",
       "PUBLIC OR OPEN RESOLVER" in text, "")
    ok("it says plainly this is neither clean nor listed",
       'not "clean"' in text and 'not "listed"' in text, "")
    ok("it offers the web lookup that always works",
       "check.spamhaus.org" in text, "")
    ok("and the free query service for a sending box",
       "spamhaus.com/free-trial" in text or "dq.spamhaus.net" in text, "")

    for code in ("127.255.255.252", "127.255.255.255"):
        text = run_with(mod, {"zen.spamhaus.org": [code]})
        ok("%s is not a listing either" % code, "LISTED" not in text,
           text.strip()[:120])

    print("\n\033[1mA REAL LISTING IS STILL REPORTED\033[0m")
    for code, word in (("127.0.0.2", "SBL"), ("127.0.0.4", "XBL"),
                       ("127.0.0.10", "PBL"), ("127.0.0.11", "PBL")):
        text = run_with(mod, {"zen.spamhaus.org": [code]})
        ok("%s is reported as LISTED" % code, "LISTED" in text,
           text.strip()[:120])
        ok("  and explained as %s" % word, word in text, text.strip()[:160])

    text = run_with(mod, {"bl.spamcop.net": ["127.0.0.2"]})
    ok("a listing on another list is reported too", "LISTED" in text, "")

    print("\n\033[1mNOTHING THERE IS CLEAN\033[0m")
    text = run_with(mod, {})
    ok("no answer from any list reads as clean",
       text.count("clean") == 3 and "LISTED" not in text, text.strip()[:200])
    ok("and it does not cry wolf about resolvers",
       "IMPORTANT" not in text, "")

    print("\n\033[1mBOTH AT ONCE\033[0m")
    text = run_with(mod, {"zen.spamhaus.org": ["127.0.0.10"],
                          "bl.spamcop.net": ["127.255.255.254"]})
    ok("a real listing and a refusal are told apart",
       "LISTED" in text and "NO ANSWER" in text, text.strip()[:250])

    print("\n\033[1mIT STILL SENDS NOTHING\033[0m")
    src = io.open(SCRIPT, encoding="utf-8").read()
    ok("no sendmail, no send_message, no login",
       not any(w in src for w in ("sendmail(", "send_message(", ".login(")),
       "it must stay safe to run against the live box")
    ok("the mail server is read from sender.json, never guessed",
       "smtp_target" in src and "no default" in src.lower(), "")

    print("\n\033[1m%d passed, %d failed\033[0m" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
