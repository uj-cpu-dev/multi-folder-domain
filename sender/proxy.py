"""Sending through a SOCKS5 proxy, and proving one works before trusting it.

WHY THIS EXISTS
The only thing a proxy changes about an email is the address the
submission server writes into the Received header. That one line
matters: Spamhaus's PBL lists home and dynamic connections, and
SpamAssassin scores a PBL hit anywhere in the Received chain at
+3.558 against a spam threshold of 5.0. So a domain sending from a
residential line can lose two thirds of its margin before anyone
reads a word of the message. Putting a clean datacentre address in
that header is worth doing. Rotating addresses is not — see the
warning in check_proxy's docstring.

WHY THERE IS NO pip DEPENDENCY HERE
PySocks is the usual answer, and its `wrapmodule` works by patching
the socket module globally, which then also redirects anything else
in the process that happens to open a socket. For a program whose
whole job is deciding which address a message leaves from, action at
a distance is the wrong shape. SOCKS5 CONNECT is a short, frozen,
unencrypted handshake (RFC 1928, with RFC 1929 for the user and
password step), so it is written out here instead: about sixty
lines, no dependency in the image, and testable end to end against a
real server in the test suite rather than against a mock.

Python's own maintainers point the same way. smtplib has no proxy
support and the request for it was closed as third-party, with the
advice to override SMTP._get_socket — called a stable API, unchanged
since Python 2.6. That is exactly what mailer.py does with what this
module returns.
"""
from __future__ import annotations

import socket
import ssl
import struct

# RFC 1928
VERSION = 0x05
NO_AUTH = 0x00
USER_PASS = 0x02
NO_METHOD = 0xFF
CONNECT = 0x01
ADDR_IPV4 = 0x01
ADDR_NAME = 0x03
ADDR_IPV6 = 0x04

# The reply codes, in words. A proxy that says "connection refused"
# and a proxy that says "you are not allowed to reach that host" are
# very different problems, and "it did not work" helps with neither.
REPLIES = {
    0x00: "ok",
    0x01: "the proxy had a general failure",
    0x02: "the proxy is configured to forbid this connection",
    0x03: "the proxy could not reach the network",
    0x04: "the proxy could not reach the host",
    0x05: "the host refused the connection",
    0x06: "the connection timed out inside the proxy",
    0x07: "the proxy does not support this kind of connection",
    0x08: "the proxy does not support this kind of address",
}

DEFAULT_TIMEOUT = 20.0


class ProxyError(Exception):
    """Something about the proxy itself, said in words a person can act
    on. Never raised for a problem at the far end of a working proxy."""


# --------------------------------------------------------- the line

class Proxy:
    """One SOCKS5 proxy, as typed into the dashboard."""

    __slots__ = ("host", "port", "user", "password")

    def __init__(self, host, port, user="", password=""):
        self.host = host
        self.port = port
        self.user = user
        self.password = password

    @property
    def label(self) -> str:
        """Safe to show and safe to log: never the password."""
        who = " (user %s, password set)" % self.user if self.user else ""
        return "%s:%d%s" % (self.host, self.port, who)

    def __repr__(self):
        # So a stray repr in a log or a traceback cannot leak it either.
        return "<Proxy %s>" % self.label

    def as_row(self):
        return (self.host, self.port, self.user, self.password)


def parse(line: str) -> Proxy:
    """Read the one line a person pastes in.

        host:port
        host:port:user:password

    No defaults. A missing port is an error rather than 1080, because
    a proxy that silently went somewhere other than where you typed is
    worse than one that refused to start.
    """
    raw = (line or "").strip()
    if not raw:
        raise ProxyError("nothing was typed in.")
    if "://" in raw:
        scheme, _, rest = raw.partition("://")
        if scheme.lower() not in ("socks5", "socks5h", "socks"):
            raise ProxyError(
                "this only speaks SOCKS5, and that line says %r. Paste it "
                "as host:port or host:port:user:password." % scheme)
        raw = rest.strip("/")

    bits = raw.split(":")
    if len(bits) == 2:
        host, port_text = bits
        user = password = ""
    elif len(bits) == 4:
        host, port_text, user, password = bits
    elif len(bits) == 3:
        raise ProxyError(
            "that looks like host:port:user with no password. Give either "
            "host:port or host:port:user:password.")
    else:
        raise ProxyError(
            "expected host:port or host:port:user:password, not %d parts."
            % len(bits))

    host = host.strip()
    if not host:
        raise ProxyError("no host in that line.")
    try:
        port = int(port_text)
    except ValueError:
        raise ProxyError("%r is not a port number." % port_text) from None
    if not 1 <= port <= 65535:
        raise ProxyError("%d is not a port a proxy can listen on." % port)
    if user and len(user.encode()) > 255:
        raise ProxyError("that user name is too long for SOCKS5 (255 bytes).")
    if password and len(password.encode()) > 255:
        raise ProxyError("that password is too long for SOCKS5 (255 bytes).")
    return Proxy(host, port, user, password)


# --------------------------------------------------- the handshake

def _recv_exactly(sock, count, stage="its reply"):
    """SOCKS replies are fixed-length. A short read is a broken proxy,
    not something to paper over with a partial parse.

    `stage` matters more than it looks. A proxy that hangs up on the
    very first reply probably is not a SOCKS5 proxy. One that hangs up
    only when asked for a mail port is a perfectly good SOCKS5 proxy
    whose operator blocks mail — which is a completely different
    problem with a completely different answer, and telling someone
    their working proxy "may not be a SOCKS5 proxy at all" sends them
    off to debug the wrong thing.
    """
    chunks = []
    have = 0
    while have < count:
        piece = sock.recv(count - have)
        if not piece:
            raise ProxyError(
                "the proxy closed the connection during %s." % stage)
        chunks.append(piece)
        have += len(piece)
    return b"".join(chunks)


def open_through(proxy: Proxy, host: str, port: int,
                 timeout: float = DEFAULT_TIMEOUT) -> socket.socket:
    """A socket connected to host:port, by way of the proxy.

    The host name is sent to the proxy to resolve (SOCKS5's ADDR_NAME),
    not resolved here. That matters: resolving locally would leak which
    mail server is being contacted to the local resolver, and would use
    this machine's view of DNS rather than the proxy's.
    """
    try:
        sock = socket.create_connection((proxy.host, proxy.port),
                                        timeout=timeout)
    except OSError as exc:
        raise ProxyError("could not reach the proxy at %s:%d — %s"
                         % (proxy.host, proxy.port, exc)) from None

    try:
        sock.settimeout(timeout)
        methods = [USER_PASS, NO_AUTH] if proxy.user else [NO_AUTH]
        sock.sendall(bytes([VERSION, len(methods)] + methods))

        try:
            reply = _recv_exactly(sock, 2, "the opening handshake")
        except ProxyError:
            raise ProxyError(
                "the proxy closed the connection on the very first reply. "
                "It may not be a SOCKS5 proxy at all, or it may be "
                "refusing this machine's address.") from None
        if reply[0] != VERSION:
            raise ProxyError(
                "that is not a SOCKS5 proxy — it answered with version %d. "
                "A SOCKS4 or HTTP proxy will not work here." % reply[0])
        chosen = reply[1]
        if chosen == NO_METHOD:
            raise ProxyError(
                "the proxy refused every way of signing in that we offered."
                + (" It may need a user name and password."
                   if not proxy.user else
                   " It may not accept user name and password auth."))
        if chosen == USER_PASS:
            if not proxy.user:
                raise ProxyError(
                    "the proxy wants a user name and password, and none "
                    "was given. Paste it as host:port:user:password.")
            user = proxy.user.encode()
            secret = proxy.password.encode()
            sock.sendall(bytes([0x01, len(user)]) + user
                         + bytes([len(secret)]) + secret)
            auth = _recv_exactly(sock, 2, "the sign-in step")
            if auth[1] != 0x00:
                raise ProxyError(
                    "the proxy rejected that user name and password.")
        elif chosen != NO_AUTH:
            raise ProxyError(
                "the proxy asked for a way of signing in we do not speak "
                "(method %d)." % chosen)

        name = host.encode("idna") if host else b""
        if len(name) > 255:
            raise ProxyError("that host name is too long for SOCKS5.")
        sock.sendall(bytes([VERSION, CONNECT, 0x00, ADDR_NAME, len(name)])
                     + name + struct.pack("!H", port))

        try:
            head = _recv_exactly(
                sock, 4, "its answer about reaching %s:%d" % (host, port))
        except ProxyError:
            # The handshake worked and the sign-in worked; it hung up
            # only once it heard which port we wanted. That is how a
            # great many proxy providers block mail — they drop the
            # connection rather than returning a refusal code.
            extra = ""
            if port in (25, 465, 587, 2525):
                extra = (" Port %d is a mail port, and most proxy "
                         "providers block those. The proxy itself is "
                         "working: it will carry web traffic and not "
                         "mail, so it cannot be used for sending."
                         % port)
            raise ProxyError(
                "the proxy signed us in and then closed the connection "
                "when asked to reach %s:%d.%s" % (host, port, extra)
            ) from None
        if head[1] != 0x00:
            raise ProxyError(
                "the proxy would not connect to %s:%d — %s."
                % (host, port,
                   REPLIES.get(head[1], "it replied with code %d" % head[1])))
        kind = head[3]
        if kind == ADDR_IPV4:
            _recv_exactly(sock, 4 + 2, "its reply address")
        elif kind == ADDR_IPV6:
            _recv_exactly(sock, 16 + 2, "its reply address")
        elif kind == ADDR_NAME:
            length = _recv_exactly(sock, 1, "its reply address")[0]
            _recv_exactly(sock, length + 2, "its reply address")
        else:
            raise ProxyError(
                "the proxy answered with an address type we do not "
                "understand (%d)." % kind)
        return sock
    except ProxyError:
        sock.close()
        raise
    except (OSError, socket.timeout) as exc:
        sock.close()
        raise ProxyError("the proxy stopped answering partway through — %s"
                         % exc) from None
    except Exception:
        sock.close()
        raise


# ------------------------------------------------- what the lists say

# A DNSBL answers with an address, and NOT every address it can return
# means "listed". Spamhaus replies in 127.255.255.0/24 to say it
# refused the question. A check that treats any answer as a hit will
# report a clean address as blacklisted — which is a far worse wrong
# answer than missing a listing, because it sends you off delisting an
# address that was never listed.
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
    "127.255.255.254": "the query went through a public resolver such as "
                       "8.8.8.8, so Spamhaus refused to answer",
    "127.255.255.255": "too many queries from this resolver, so Spamhaus "
                       "refused to answer",
}
LISTS = (("zen.spamhaus.org", "Spamhaus"),
         ("bl.spamcop.net", "SpamCop"),
         ("b.barracudacentral.org", "Barracuda"))

LISTED = "listed"
CLEAN = "clean"
NO_ANSWER = "no answer"


def _refused(code: str) -> bool:
    return code in REFUSED_CODES or code.startswith("127.255.255.")


def blocklist_status(ip: str, lookup=None) -> list:
    """Ask each list about an address.

    Returns one dict per list: {list, state, codes, why}. `state` is
    one of listed / clean / no answer — never a bare boolean, because
    "it would not tell me" is a third answer and collapsing it into
    either of the other two is how a clean address gets reported as
    blacklisted.

    `lookup` is injected so the tests can answer with every code a
    real list can return, without a network.
    """
    lookup = lookup or socket.gethostbyname_ex
    if not ip:
        return []
    backwards = ".".join(reversed(ip.split(".")))
    out = []
    for zone, name in LISTS:
        entry = {"list": name, "zone": zone, "state": CLEAN,
                 "codes": [], "why": ""}
        try:
            codes = lookup("%s.%s" % (backwards, zone))[2]
        except socket.gaierror:
            out.append(entry)                       # not listed
            continue
        except Exception as exc:                               # noqa: BLE001
            entry["state"] = NO_ANSWER
            entry["why"] = type(exc).__name__
            out.append(entry)
            continue

        real = [c for c in codes if not _refused(c)]
        bad = [c for c in codes if _refused(c)]
        if real:
            entry["state"] = LISTED
            entry["codes"] = real
            entry["why"] = "; ".join(
                SPAMHAUS_CODES[c] for c in real if c in SPAMHAUS_CODES)
        elif bad:
            entry["state"] = NO_ANSWER
            entry["codes"] = bad
            entry["why"] = REFUSED_CODES.get(bad[0], "the query was refused")
        out.append(entry)
    return out


# ----------------------------------------------- is this proxy any good

WHOAMI_HOST = "api.ipify.org"
# A second opinion. One service answering oddly should not look like an
# answer, and two services disagreeing is itself worth reporting.
WHOAMI_ALT = "ifconfig.me"


def reverse_name(ip: str, lookup=None) -> str:
    """What the exit address calls itself.

    The most useful single clue about whether an address is a home
    line. Consumer ISPs name them plainly — res.spectrum.com,
    dynamic-ip, dsl, cable, broadband, pool — and those are exactly the
    addresses Spamhaus's PBL exists to list. A datacentre address is
    usually either unnamed or named after the host.
    """
    lookup = lookup or socket.gethostbyaddr
    if not ip:
        return ""
    try:
        return lookup(ip)[0]
    except Exception:                                          # noqa: BLE001
        return ""


HOMEISH = ("res.", "dynamic", "dyn.", "dhcp", "dsl", "cable", "broadband",
           "pool", "client", "customer", "pppoe", "cpe")


def looks_residential(name: str) -> bool:
    low = (name or "").lower()
    return any(bit in low for bit in HOMEISH)


def exit_ip(proxy: Proxy, timeout: float = DEFAULT_TIMEOUT,
            opener=None, host: str = WHOAMI_HOST, secure: bool = True) -> str:
    """The address the world sees when this proxy is used.

    Over TLS, not plain HTTP. This matters more than it first appears:
    the whole value of the answer is that it is trustworthy, and a
    plain-HTTP "what is my address" reply can be rewritten by anything
    in the path — a VPN client, a captive portal, an intercepting proxy
    on port 80. With TLS, the certificate is checked against the host
    name, so a forged answer cannot get through. `secure=False` exists
    only so the tests can use a plain stand-in server.

    Nothing private is sent: the request carries no credentials and the
    answer is a public fact about our own address.
    """
    opener = opener or open_through
    sock = opener(proxy, host, 443 if secure else 80, timeout)
    try:
        if secure:
            context = ssl.create_default_context()
            sock = context.wrap_socket(sock, server_hostname=host)
        sock.sendall(b"GET / HTTP/1.1\r\nHost: " + host.encode()
                     + b"\r\nUser-Agent: sender-proxy-check\r\n"
                     + b"Accept: text/plain\r\n"
                     + b"Connection: close\r\n\r\n")
        # Read a COMPLETE reply rather than waiting for the far end to
        # hang up. Connection: close was asked for, but a server that
        # ignores it would otherwise hold this open until the timeout,
        # and a proxy check that takes twenty seconds to say "fine" is
        # one nobody presses.
        data = b""
        need = None
        while len(data) < 8192:
            piece = sock.recv(4096)
            if not piece:
                break
            data += piece
            if need is None and b"\r\n\r\n" in data:
                head, _, body = data.partition(b"\r\n\r\n")
                for line in head.split(b"\r\n"):
                    if line.lower().startswith(b"content-length:"):
                        try:
                            need = int(line.split(b":", 1)[1])
                        except ValueError:
                            need = None
                        break
                else:
                    if body.strip():
                        break
            if need is not None:
                _, _, body = data.partition(b"\r\n\r\n")
                if len(body) >= need:
                    break
    except ssl.SSLError as exc:
        raise ProxyError(
            "the proxy connected, but the secure connection to %s could "
            "not be trusted — %s. Something in the path is interfering "
            "with it." % (host, exc)) from None
    except (OSError, socket.timeout) as exc:
        raise ProxyError("the proxy connected but the check did not "
                         "finish — %s" % exc) from None
    finally:
        try:
            sock.close()
        except OSError:
            pass

    text = data.decode("utf-8", "replace")
    status = text.split("\r\n", 1)[0]
    body = text.split("\r\n\r\n", 1)[-1].strip()
    for line in reversed(body.splitlines()):
        candidate = line.strip()
        if candidate.count(".") == 3 and all(
                part.isdigit() and len(part) <= 3
                for part in candidate.split(".")):
            return candidate
    raise ProxyError("the proxy worked, but %s answered with something "
                     "unexpected (%s): %r"
                     % (host, status[:40], body[:120]))


def smtp_reachable(proxy: Proxy, host: str, port: int,
                   timeout: float = DEFAULT_TIMEOUT, opener=None) -> str:
    """Can mail actually go through this proxy? Returns the greeting.

    This is the check that matters. A proxy can be alive, authenticate,
    and still be useless because its operator blocks port 587 — which
    most of them do, to stop exactly this. Finding that out here is the
    difference between knowing now and watching a day of sends fail.
    Nothing is sent: the server is greeted and dropped.
    """
    opener = opener or open_through
    sock = opener(proxy, host, port, timeout)
    try:
        data = b""
        while b"\r\n" not in data and len(data) < 1024:
            piece = sock.recv(1024)
            if not piece:
                break
            data += piece
    except (OSError, socket.timeout) as exc:
        raise ProxyError(
            "the proxy reached %s:%d but nothing answered — %s"
            % (host, port, exc)) from None
    finally:
        try:
            sock.sendall(b"QUIT\r\n")
        except OSError:
            pass
        try:
            sock.close()
        except OSError:
            pass

    greeting = data.decode("utf-8", "replace").strip().splitlines()
    first = greeting[0] if greeting else ""
    if not first.startswith("220"):
        raise ProxyError(
            "the proxy reached %s:%d, but what answered does not look "
            "like a mail server: %r" % (host, port, first[:120]))
    return first


def check_proxy(proxy: Proxy, smtp_host: str, smtp_port: int,
                timeout: float = DEFAULT_TIMEOUT, opener=None,
                lookup=None, secure: bool = True) -> dict:
    """Everything worth knowing before trusting a proxy with mail.

    The two questions are kept apart on purpose, because the common
    real-world answer is "yes to one, no to the other": a proxy that
    carries web traffic perfectly and refuses port 587, which is what
    most commercial providers do. Reporting that as one undifferentiated
    failure sends you off checking credentials that were never wrong.

    A WORD ON ROTATION. It is tempting to put a different proxy behind
    each domain and move them about. Resist moving them. The mailbox is
    authenticated at the far end, and one mailbox signing in from a
    rotating set of countries is the signature of a stolen password —
    the likely outcome is a suspended mailbox, not better placement.
    One clean address per domain, left alone, is the whole of the win.
    """
    result = {"proxy": proxy.label, "ok": False, "exit_ip": "",
              "exit_ip_alt": "", "exit_name": "", "exit_homeish": False,
              "web_ok": False, "mail_ok": False,
              "greeting": "", "lists": [], "error": "", "stage": "",
              "smtp": "%s:%d" % (smtp_host, smtp_port)}

    # 1. Does it carry traffic at all, and out of which address?
    try:
        result["exit_ip"] = exit_ip(proxy, timeout, opener,
                                    secure=secure)
        result["web_ok"] = True
        result["exit_name"] = reverse_name(result["exit_ip"])
        result["exit_homeish"] = looks_residential(result["exit_name"])
    except ProxyError as exc:
        result["stage"] = "web"
        result["error"] = str(exc)
        return result

    # A second service, so one odd answer cannot pass for the truth.
    try:
        result["exit_ip_alt"] = exit_ip(proxy, timeout, opener,
                                        host=WHOAMI_ALT, secure=secure)
    except ProxyError:
        pass                      # not fatal; the first answer stands

    # 2. The one that actually decides it: can mail go through?
    try:
        result["greeting"] = smtp_reachable(proxy, smtp_host, smtp_port,
                                            timeout, opener)
        result["mail_ok"] = True
    except ProxyError as exc:
        result["stage"] = "mail"
        result["error"] = str(exc)
        result["lists"] = blocklist_status(result["exit_ip"], lookup)
        return result

    result["lists"] = blocklist_status(result["exit_ip"], lookup)
    result["ok"] = True
    return result


def _list_words(result):
    """What the lists said, in words, or "" if nothing was asked."""
    rows = result.get("lists") or []
    if not rows:
        return ""
    listed = [e["list"] for e in rows if e["state"] == LISTED]
    unknown = [e["list"] for e in rows if e["state"] == NO_ANSWER]
    if listed:
        return "LISTED on " + ", ".join(listed)
    if unknown:
        return "clean, but " + ", ".join(unknown) + " would not answer"
    return "clean on every list"


def summarise(result: dict) -> str:
    """One line for the activity log and the top of the tab."""
    exit_bits = []
    if result.get("exit_name"):
        exit_bits.append("named %s" % result["exit_name"])
    if result.get("exit_homeish"):
        exit_bits.append("which reads like a HOME line, the very thing "
                         "the PBL lists")

    if result.get("ok"):
        bits = ["exit %s" % result["exit_ip"]]
        bits.extend(exit_bits)
        bits.append("mail server reachable")
        words = _list_words(result)
        if words:
            bits.append(words)
        if (result.get("exit_ip_alt")
                and result["exit_ip_alt"] != result["exit_ip"]):
            bits.append("WARNING: a second check said %s instead"
                        % result["exit_ip_alt"])
        return "; ".join(bits)

    if result.get("stage") == "mail" and result.get("web_ok"):
        # The common case. Say what the lists made of the exit address
        # too: if that address is listed, or looks like a home line,
        # then this proxy was never going to help even if its operator
        # had allowed port 587 — which saves hunting for another one.
        bits = ["carries web traffic (exit %s" % (result.get("exit_ip")
                                                  or "?")]
        bits[0] += ", %s" % ", ".join(exit_bits) if exit_bits else ""
        bits[0] += ") but NOT mail"
        words = _list_words(result)
        if words:
            bits.append("that exit address is %s" % words)
        bits.append(result.get("error") or "")
        return "; ".join(b for b in bits if b)
    return "not usable: %s" % (result.get("error") or "unknown")

# ------------------------------------------- where am I sending from

def direct_exit_ip(timeout: float = DEFAULT_TIMEOUT, opener=None) -> str:
    """This machine's own address, with no proxy in the way.

    Over TLS for the same reason exit_ip is: the answer is only worth
    having if nothing in the path could have rewritten it.
    """
    opener = opener or (lambda _p, host, port, t:
                        socket.create_connection((host, port), timeout=t))
    sock = opener(None, WHOAMI_HOST, 443, timeout)
    try:
        context = ssl.create_default_context()
        sock = context.wrap_socket(sock, server_hostname=WHOAMI_HOST)
        sock.sendall(b"GET / HTTP/1.1\r\nHost: " + WHOAMI_HOST.encode()
                     + b"\r\nConnection: close\r\n\r\n")
        data = b""
        while len(data) < 4096:
            piece = sock.recv(4096)
            if not piece:
                break
            data += piece
            if b"\r\n\r\n" in data and data.split(b"\r\n\r\n", 1)[1].strip():
                break
    except Exception as exc:                                   # noqa: BLE001
        raise ProxyError("could not work out this machine's address — %s"
                         % exc) from None
    finally:
        try:
            sock.close()
        except OSError:
            pass
    body = data.decode("utf-8", "replace").split("\r\n\r\n", 1)[-1].strip()
    for line in reversed(body.splitlines()):
        one = line.strip()
        if one.count(".") == 3 and all(b.isdigit() and len(b) <= 3
                                       for b in one.split(".")):
            return one
    raise ProxyError("the address service answered with something "
                     "unexpected: %r" % body[:120])


def where_am_i(timeout: float = DEFAULT_TIMEOUT, opener=None,
               lookup=None, ptr=None) -> dict:
    """Everything about the address THIS machine would send from.

    So the app can say where it is rather than the person having to
    remember a rule. The same answer wherever it runs: a laptop, a
    Raspberry Pi, a rented box, the EC2 instance.
    """
    out = {"ip": "", "name": "", "homeish": False, "lists": [],
           "ok": False, "error": "", "verdict": ""}
    try:
        out["ip"] = direct_exit_ip(timeout, opener)
    except ProxyError as exc:
        out["error"] = str(exc)
        out["verdict"] = "could not tell"
        return out
    out["name"] = reverse_name(out["ip"], ptr)
    out["homeish"] = looks_residential(out["name"])
    out["lists"] = blocklist_status(out["ip"], lookup)

    listed = [e for e in out["lists"] if e["state"] == LISTED]
    unknown = [e for e in out["lists"] if e["state"] == NO_ANSWER]
    if listed:
        why = "; ".join(e["why"] for e in listed if e["why"])
        out["verdict"] = ("LISTED on %s. Mail sent from here is scored "
                          "against that.%s"
                          % (", ".join(e["list"] for e in listed),
                             " " + why if why else ""))
    elif out["homeish"]:
        out["ok"] = True
        out["verdict"] = ("Not listed, but the name reads like a home "
                          "line. Those get listed without warning, so "
                          "check again before a big run.")
    elif unknown:
        out["ok"] = True
        out["verdict"] = ("Nothing against it, though %s would not "
                          "answer." % ", ".join(e["list"] for e in unknown))
    else:
        out["ok"] = True
        out["verdict"] = "Clean on every list. Fine to send from here."
    return out
