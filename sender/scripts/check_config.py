"""Read sender.json the way the container will, and say what is wrong.

    python3 scripts/check_config.py

Exits 0 if the app would start, and non-zero with the actual reason if
it would not. Reads nothing else, changes nothing, needs no network and
no passwords.

WHY THIS EXISTS
A bad sender.json does not announce itself. The app loads, serves
pages, and answers 503 on "/" because the sending rules will not
parse. The container healthcheck wgets "/", gets a 503, never goes
healthy, and deploy.py rolls the release back — correctly, but all you
see at the end of it is:

    deploy containers failed on the instance (Failed).

which says nothing about sender.json at all. Thirty seconds of this
script instead of a failed deploy, an S3 upload and a rollback.

Run it before every deploy, and in the workflow before anything is
uploaded.
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

CONFIG = os.environ.get("SENDER_CONFIG") or os.path.join(HERE, "sender.json")
MESSAGES = os.path.join(HERE, "messages")


def say(msg):
    print("  %s" % msg)


def good(msg):
    print("  OK %s" % msg)


def bad(msg):
    print("  XX %s" % msg)


def main() -> int:
    print("\nReading %s" % CONFIG)
    if not os.path.isfile(CONFIG):
        bad("that file is not there. Run this from the sender folder.")
        return 2

    try:
        import senderconfig
    except ModuleNotFoundError as exc:
        bad("the app will not import here — %s." % exc)
        say("pip install boto3 dnspython, or use the local virtual "
            "environment:")
        say("  .local-venv/bin/python scripts/check_config.py")
        return 2

    os.environ.setdefault("SENDER_CONFIG", CONFIG)

    # 1. Does the file parse, and are the global rules sane?
    try:
        cfg = senderconfig.load()
    except Exception as exc:                                   # noqa: BLE001
        bad("sender.json will not load.")
        print("\n  %s\n" % exc)
        return 1
    good("sender.json parses")
    good("mode is %r, global daily cap %s"
         % (cfg.get("mode"), cfg.get("globalDailyCap")))

    # 2. Build the ledger FIRST, in the order the app does.
    #
    # This order is not cosmetic. Budget validates the config, and a
    # bug once had it writing its own keys into each sender entry —
    # after which identities() refused them and the app ran with no
    # senders at all. This script passed anyway, because it used to
    # call identities() on a config no Budget had touched. A check
    # that does not start the app the way the app starts is a check
    # that can tell you everything is fine while it is not.
    try:
        import sendbudget
        probe = sendbudget.Budget(":memory:", cfg)
        probe.close()
    except Exception as exc:                                   # noqa: BLE001
        bad("the sending rules will not load into the ledger.")
        print("\n  %s\n" % exc)
        return 1
    good("the ledger accepts them")

    # 3. Every sender still fully described, after that.
    try:
        ids = senderconfig.identities(cfg)
    except Exception as exc:                                   # noqa: BLE001
        bad("the senders will not load, so the app would answer 503 on "
            "'/' and the deploy would roll back.")
        print("\n  %s\n" % exc)
        return 1
    good("%d sender%s: %s" % (len(ids), "" if len(ids) == 1 else "s",
                              ", ".join(sorted(ids))))

    # 4. Each sender's message file really exists. identities() checks
    #    that the NAME is text; it cannot know whether the file is
    #    there, and a missing one only shows up when a send is armed.
    problems = 0
    try:
        import messages as msgfiles
        pool = msgfiles.load(MESSAGES)
    except Exception as exc:                                   # noqa: BLE001
        bad("the messages folder will not load — %s" % exc)
        return 1
    good("messages/ holds: %s" % ", ".join(sorted(pool)))

    for name in sorted(ids):
        wanted = (cfg.get("senders", {}).get(name, {}) or {}).get("message")
        if not wanted:
            bad("sender %r names no message file" % name)
            problems += 1
        elif wanted not in pool:
            bad("sender %r wants message %r, and messages/%s.txt is not "
                "there" % (name, wanted, wanted))
            say("    there is: %s" % ", ".join(sorted(pool)))
            problems += 1
        else:
            good("sender %r -> messages/%s.txt" % (name, wanted))

    # 5. Which passwords the box will need. Named, never read.
    print("\n  Secrets the deployed box needs (names only):")
    for name in sorted(ids):
        env = (cfg.get("senders", {}).get(name, {}) or {}).get("passwordEnv")
        here = "set here" if (os.environ.get(env or "")
                              or os.environ.get("%s_B64" % env)) else "not set here"
        say("    %-28s for %s  (%s)" % (env, ids[name].domain, here))
    say("  'not set here' is fine on your laptop. It is NOT fine as a")
    say("  repository secret: a sender whose password is missing cannot")
    say("  send, and says so only when you arm it.")

    if problems:
        print("\n  %d problem%s. The deploy would fail.\n"
              % (problems, "" if problems == 1 else "s"))
        return 1
    print("\n  Everything the container reads at startup is in order.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
