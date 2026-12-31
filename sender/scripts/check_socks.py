"""Test one SOCKS5 proxy from the machine that would send through it.

    python3 scripts/check_socks.py host:port:user:password

Answers, separately, the two questions that get run together:

  1. Does it carry traffic at all, and out of which address?
  2. Will it carry MAIL? Most commercial proxies will not. They block
     port 587, and many do it by dropping the connection rather than
     refusing it politely, which reads like a broken proxy when it is
     a working proxy with a policy.

It also asks a second address service, because one service answering
oddly should not pass for an answer, and checks the exit address
against Spamhaus, SpamCop and Barracuda.

NOTHING IS SENT. The mail server is greeted and dropped; no password
for the mailbox is read and no message is built. Safe on the live box.

No defaults: the proxy must be given on the command line, and the mail
server is read from sender.json. A check that quietly tested something
other than what you typed would be worse than one that refused.
"""
from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import proxy as P                                             # noqa: E402

CONFIG = os.environ.get("SENDER_CONFIG") or os.path.join(HERE, "sender.json")


def head(text):
    print("\n" + text)
    print("-" * len(text))


def smtp_target():
    if not os.path.isfile(CONFIG):
        sys.exit("\n  %s is not there, so I do not know which mail server\n"
                 "  to test against. Run this from the sender folder.\n"
                 % CONFIG)
    with open(CONFIG, encoding="utf-8") as fh:
        cfg = json.load(fh)
    smtp = cfg.get("smtp") or {}
    if not smtp.get("host") or not smtp.get("port"):
        sys.exit("\n  sender.json has no smtp host and port.\n")
    return str(smtp["host"]), int(smtp["port"])


def main(argv) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0 if argv else 2
    try:
        px = P.parse(argv[0])
    except P.ProxyError as exc:
        sys.exit("\n  %s\n" % exc)

    host, port = smtp_target()
    print("\nTesting %s" % px.label)
    print("Nothing is sent. The mail server is greeted and dropped.")

    head("1. Does it carry traffic, and out of which address?")
    first = second = ""
    try:
        first = P.exit_ip(px)
        print("  %-18s %s" % (P.WHOAMI_HOST, first))
    except P.ProxyError as exc:
        print("  FAILED: %s" % exc)
        print("\n  It does not carry traffic at all, so there is nothing\n"
              "  further to test.")
        return 1
    try:
        second = P.exit_ip(px, host=P.WHOAMI_ALT)
        print("  %-18s %s" % (P.WHOAMI_ALT, second))
    except P.ProxyError as exc:
        print("  %-18s could not ask (%s)" % (P.WHOAMI_ALT, exc))

    name = P.reverse_name(first)
    if name:
        print("  %-18s %s" % ("reverse name", name))
        if P.looks_residential(name):
            print("\n  THAT READS LIKE A HOME LINE. Those are exactly what\n"
                  "  Spamhaus's PBL lists, so sending through this exit\n"
                  "  could be WORSE than sending direct, even if the\n"
                  "  provider allowed the port.")
    else:
        print("  %-18s (no reverse name, which is normal for a datacentre)"
              % "reverse name")

    if second and second != first:
        print("\n  THEY DISAGREE. Something in the path is rewriting the\n"
              "  answer, or the proxy is rotating between exits. Neither\n"
              "  is a good sign for mail.")
    else:
        print("\n  -> traffic leaves at %s" % first)
        if first == px.host:
            print("     which is the proxy's own address, as expected.")
        else:
            print("     NOTE: that is not the proxy's own address (%s).\n"
                  "     Normal for a provider with separate exit nodes;\n"
                  "     worth asking them about if you expected one IP."
                  % px.host)

    head("2. Will it carry mail?")
    print("  Reaching %s:%d through it." % (host, port))
    try:
        greeting = P.smtp_reachable(px, host, port)
        print("\n  It answered: %s" % greeting)
        print("\n  -> YES. Mail can go through this proxy.")
        mail_ok = True
    except P.ProxyError as exc:
        print("\n  %s" % exc)
        print("\n  -> NO. This proxy cannot be used for sending.")
        mail_ok = False

    head("3. Is that exit address on a blocklist?")
    refused = []
    for row in P.blocklist_status(first):
        if row["state"] == P.LISTED:
            print("  LISTED    %-12s %s" % (row["list"],
                                            ",".join(row["codes"])))
            if row["why"]:
                print("            %s" % row["why"])
        elif row["state"] == P.NO_ANSWER:
            print("  NO ANSWER %-12s %s" % (row["list"], row["why"]))
            refused.append(row["list"])
        else:
            print("  clean     %s" % row["list"])
    if refused:
        print("\n  %s would not answer. That is neither clean nor listed.\n"
              "  Spamhaus refuses queries from public resolvers such as\n"
              "  8.8.8.8. Use https://check.spamhaus.org/ for a real\n"
              "  answer on %s." % (", ".join(refused), first))

    head("What to do")
    if mail_ok:
        print("  Usable. Put it in the Network tab against one domain and\n"
              "  leave it there. Do not rotate it: one mailbox signing in\n"
              "  from a rotating set of countries is the signature of a\n"
              "  stolen password, and a suspended mailbox is the likely\n"
              "  outcome.")
    else:
        print("  Not usable for sending, however well it works otherwise.\n"
              "  Ask the provider directly whether they allow port %d.\n"
              "  Most do not, and the ones that do usually say so.\n"
              "\n  If every proxy you try blocks it, the better answer is\n"
              "  a clean sending box rather than a proxy: the address in\n"
              "  the Received header is all that was ever at stake."
              % port)
    return 0 if mail_ok else 1


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except KeyboardInterrupt:
        print("\nStopped.\n")
        sys.exit(130)
