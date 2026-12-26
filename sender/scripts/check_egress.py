"""What IP will my email actually appear to come from?

    python3 scripts/check_egress.py

Three questions that are easy to run together and are not the same
question at all:

  1. What IP does THIS MACHINE go out as?
  2. What IP does the mail submission server see when this app
     connects to it? That is the one stamped into the Received
     header of every message you send.
  3. Is that IP on a blocklist?

A VPN or SOCKS proxy set up INSIDE a browser changes question 1 for
the browser and nothing else. The dashboard is only a web page; the
mail is sent by this Python process, over its own connection, using
this machine's routing table. The browser is not involved and cannot
be. A whole-device VPN is different: that moves this process too, and
this script will show it.

NOTHING IS SENT. The server is greeted and the connection closed.
EHLO comes before AUTH, so no password is needed and no message is
built. Safe to run on the live box at any time.
"""
from __future__ import annotations

import json
import os
import re
import smtplib
import socket
import sys
import urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG = os.environ.get("SENDER_CONFIG") or os.path.join(HERE, "sender.json")

# Asked over https so the answer comes back from outside this machine.
# Several, because one of them being down should not look like an
# answer.
WHOAMI = ("https://api.ipify.org", "https://ifconfig.me/ip",
          "https://icanhazip.com")

LISTS = (("zen.spamhaus.org", "Spamhaus ZEN"),
         ("bl.spamcop.net", "SpamCop"),
         ("b.barracudacentral.org", "Barracuda"))

# A DNSBL answers with an address, and NOT every address it can return
# means "listed". Spamhaus replies in 127.255.255.0/24 to say it
# refused the question — and a script that treats any answer as a hit
# reports a clean address as blacklisted. This one did exactly that
# once; hence the table.
SPAMHAUS_CODES = {
    "127.0.0.2":  "SBL — a known spam source",
    "127.0.0.3":  "SBL CSS — a snowshoe or low-reputation source",
    "127.0.0.4":  "XBL — an exploited or compromised machine",
    "127.0.0.5":  "XBL — an exploited or compromised machine",
    "127.0.0.6":  "XBL — an exploited or compromised machine",
    "127.0.0.7":  "XBL — an exploited or compromised machine",
    "127.0.0.9":  "SBL DROP — a hijacked or criminal netblock",
    "127.0.0.10": "PBL — a line the ISP says should not send mail "
                  "directly (home or dynamic)",
    "127.0.0.11": "PBL — a line the ISP says should not send mail "
                  "directly (home or dynamic)",
}
REFUSED_CODES = {
    "127.255.255.252": "the query was malformed",
    "127.255.255.254": "the query came through a PUBLIC OR OPEN RESOLVER, "
                       "so Spamhaus refused to answer",
    "127.255.255.255": "too many queries from this resolver, so Spamhaus "
                       "refused to answer",
}

IPV4 = re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b")


def head(text):
    print("\n" + text)
    print("-" * len(text))


def smtp_target():
    """Host and port from sender.json. No default: guessing which mail
    server you use would make every answer below meaningless."""
    if not os.path.isfile(CONFIG):
        sys.exit("\n  %s is not there, so I do not know which mail server\n"
                 "  you send through. Run this from the sender folder.\n"
                 % CONFIG)
    try:
        with open(CONFIG, encoding="utf-8") as fh:
            cfg = json.load(fh)
    except (OSError, ValueError) as exc:
        sys.exit("\n  %s could not be read: %s\n" % (CONFIG, exc))
    smtp = cfg.get("smtp") or {}
    host, port = smtp.get("host"), smtp.get("port")
    if not host or not port:
        sys.exit("\n  sender.json has no smtp host and port, so there is\n"
                 "  nothing to test against.\n")
    return str(host), int(port)


def egress_ip():
    head("1. What IP does this machine go out as?")
    found = {}
    for url in WHOAMI:
        try:
            with urllib.request.urlopen(url, timeout=10) as r:
                text = r.read(100).decode("utf-8", "replace").strip()
        except Exception as exc:                               # noqa: BLE001
            print("  %-26s could not ask (%s)" % (url, type(exc).__name__))
            continue
        match = IPV4.search(text)
        if match:
            found[match.group(0)] = found.get(match.group(0), 0) + 1
            print("  %-26s %s" % (url, match.group(0)))
    if not found:
        print("\n  None of them answered. This machine may have no direct\n"
              "  route out, or only a proxy. Without this the rest is\n"
              "  guesswork.")
        return ""
    best = sorted(found.items(), key=lambda kv: -kv[1])[0][0]
    if len(found) > 1:
        print("\n  They disagree (%s). Something is rewriting the route —\n"
              "  a proxy, or a VPN coming up and down." % ", ".join(found))
    print("\n  -> this machine: %s" % best)
    return best


def smtp_sees(host, port):
    head("2. What IP does the mail server see? (the one in your headers)")
    print("  Greeting %s:%d — no login, no message, nothing sent."
          % (host, port))
    try:
        server = smtplib.SMTP(timeout=20)
        gcode, greeting = server.connect(host, port)
        print("\n  It greeted us with:")
        print("    %s %s" % (gcode, (greeting.decode("utf-8", "replace")
                                     if isinstance(greeting, bytes)
                                     else greeting)))
    except (OSError, smtplib.SMTPException) as exc:
        print("\n  Could not reach it: %s: %s" % (type(exc).__name__, exc))
        print("  If this machine blocks outbound 587, the app cannot send\n"
              "  from here either — which is itself worth knowing.")
        return ""
    try:
        code, raw = server.ehlo(socket.getfqdn() or "localhost")
        text = raw.decode("utf-8", "replace") if isinstance(raw, bytes) \
            else str(raw)
        print("\n  EHLO replied %s:" % code)
        for line in text.splitlines():
            print("    %s" % line)
        seen = IPV4.findall(text)
        # Many submission servers echo the client address back in the
        # first line of the EHLO reply ("Hello [1.2.3.4]"). When they
        # do, that is not an estimate: it is the address the server
        # will write into the Received header.
        if seen:
            print("\n  -> the server named this address: %s" % seen[0])
            return seen[0]
        print("\n  -> it did not echo an address back. Not all of them do;\n"
              "     it does not mean your address is hidden. The Received\n"
              "     header in a message you have already received is the\n"
              "     place to look.")
        return ""
    finally:
        try:
            server.quit()
        except Exception:                                      # noqa: BLE001
            pass


def blocklists(ip):
    head("3. Is that IP on a blocklist?")
    if not ip:
        print("  No address established, so nothing to look up.")
        return
    print("  Checking %s\n" % ip)
    backwards = ".".join(reversed(ip.split(".")))
    refused = []
    for zone, label in LISTS:
        try:
            hits = socket.gethostbyname_ex("%s.%s" % (backwards, zone))[2]
        except socket.gaierror:
            print("  clean     %s" % zone)
            continue
        except Exception as exc:                               # noqa: BLE001
            print("  ?         %-24s %s" % (zone, type(exc).__name__))
            continue

        bad = [h for h in hits if h in REFUSED_CODES
               or h.startswith("127.255.255.")]
        real = [h for h in hits if h not in REFUSED_CODES
                and not h.startswith("127.255.255.")]

        if real:
            print("  LISTED    %-24s %s" % (zone, ",".join(real)))
            for code in real:
                meaning = SPAMHAUS_CODES.get(code)
                if meaning and "spamhaus" in zone:
                    print("            %s" % meaning)
            if "spamhaus" in zone:
                print("            Delist or check: "
                      "https://check.spamhaus.org/")
        if bad:
            why = REFUSED_CODES.get(bad[0], "the query was refused")
            print("  NO ANSWER %-24s %s" % (zone, bad[0]))
            print("            %s" % why)
            refused.append(zone)
        if not real and not bad:
            print("  clean     %s" % zone)

    if refused:
        print(("""
  ---------------------------------------------------------------
  IMPORTANT: %s did not tell you anything.
  That is not "clean" and it is not "listed" — the question was
  refused, because this machine resolves DNS through a public
  resolver such as 8.8.8.8 or 1.1.1.1. Spamhaus does not answer
  those.

  To get a real answer, any one of these:

    * the web lookup, which always works:
        https://check.spamhaus.org/

    * point this machine at its ISP's resolver, or its own, and
      run this again

    * Spamhaus's free Data Query Service — a personal key, and
      queries go to <key>.zen.dq.spamhaus.net instead. Free at
      low volume, and the right answer for a sending box:
        https://www.spamhaus.com/free-trial/
  ---------------------------------------------------------------""")
              % ", ".join(refused))


def main() -> int:
    host, port = smtp_target()
    print("\nNothing is sent by this. The server is greeted and dropped.")
    mine = egress_ip()
    theirs = smtp_sees(host, port)
    blocklists(theirs or mine)

    head("What this tells you")
    print("""  The mail does NOT come from your browser. The dashboard is a
  page served on 127.0.0.1, which never leaves this machine; the
  message is handed to %s by this
  Python process over its own connection.

  So to check whether a VPN is in the path at all:

    open  https://api.ipify.org  in the browser you use for the
    dashboard, and compare what it shows with the address above.

    different  -> the VPN is inside the browser only. Your mail is
                  unaffected by it, and goes out as the address above.
    the same   -> it is a whole-device VPN, so this process goes
                  through it too, and that exit address is what lands
                  in your headers. Check it against the lists.

  Run this on the box that actually sends, not only on your laptop.
  That is the address recipients will judge.""" % host)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        print("\nStopped.\n")
        sys.exit(130)
