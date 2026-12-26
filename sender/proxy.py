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

def _recv_exactly(sock, count):
    """SOCKS replies are fixed-length. A short read is a broken proxy,
    not something to paper over with a partial parse."""
    chunks = []
    have = 0
    while have < count:
        piece = sock.recv(count - have)
        if not piece:
            raise ProxyError(
                "the proxy closed the connection in the middle of its "
                "reply. It may not be a SOCKS5 proxy at all.")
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

        reply = _recv_exactly(sock, 2)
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
            auth = _recv_exactly(sock, 2)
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

        head = _recv_exactly(sock, 4)
        if head[1] != 0x00:
            raise ProxyError(
                "the proxy would not connect to %s:%d — %s."
                % (host, port,
                   REPLIES.get(head[1], "it replied with code %d" % head[1])))
        kind = head[3]
        if kind == ADDR_IPV4:
            _recv_exactly(sock, 4 + 2)
        elif kind == ADDR_IPV6:
            _recv_exactly(sock, 16 + 2)
        elif kind == ADDR_NAME:
            length = _recv_exactly(sock, 1)[0]
            _recv_exactly(sock, length + 2)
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


def exit_ip(proxy: Proxy, timeout: float = DEFAULT_TIMEOUT,
            opener=None) -> str:
    """The address the world sees when this proxy is used.

    A plain HTTP GET through the tunnel rather than https, because the
    answer is a public fact about our own address and the alternative
    is carrying a TLS handshake through a socket this module has only
    just opened. Nothing private is sent.
    """
    opener = opener or open_through
    sock = opener(proxy, WHOAMI_HOST, 80, timeout)
    try:
        sock.sendall(b"GET / HTTP/1.1\r\nHost: " + WHOAMI_HOST.encode()
                     + b"\r\nUser-Agent: sender-proxy-check\r\n"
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
                    # No length given. The answer is one short line, so
                    # a complete line of body is the whole of it.
                    if body.strip():
                        break
            if need is not None:
                _, _, body = data.partition(b"\r\n\r\n")
                if len(body) >= need:
                    break
    except (OSError, socket.timeout) as exc:
        raise ProxyError("the proxy connected but the check did not "
                         "finish — %s" % exc) from None
    finally:
        try:
            sock.close()
        except OSError:
            pass

    text = data.decode("utf-8", "replace")
    body = text.split("\r\n\r\n", 1)[-1].strip()
    # Chunked replies put a length on the first line.
    for line in reversed(body.splitlines()):
        candidate = line.strip()
        if candidate.count(".") == 3 and all(
                part.isdigit() and len(part) <= 3
                for part in candidate.split(".")):
            return candidate
    raise ProxyError("the proxy worked, but the address service answered "
                     "with something unexpected: %r" % body[:120])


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
                lookup=None) -> dict:
    """Everything worth knowing before trusting a proxy with mail.

    A WORD ON ROTATION. It is tempting to put a different proxy behind
    each domain and move them about. Resist moving them. The mailbox
    is authenticated at the far end, and one mailbox signing in from a
    rotating set of countries is the signature of a stolen password —
    the likely outcome is a suspended mailbox, not better placement.
    One clean address per domain, left alone, is the whole of the win.
    """
    result = {"proxy": proxy.label, "ok": False, "exit_ip": "",
              "greeting": "", "lists": [], "error": "",
              "smtp": "%s:%d" % (smtp_host, smtp_port)}
    try:
        result["exit_ip"] = exit_ip(proxy, timeout, opener)
    except ProxyError as exc:
        result["error"] = str(exc)
        return result
    try:
        result["greeting"] = smtp_reachable(proxy, smtp_host, smtp_port,
                                            timeout, opener)
    except ProxyError as exc:
        result["error"] = str(exc)
        return result
    result["lists"] = blocklist_status(result["exit_ip"], lookup)
    result["ok"] = True
    return result


def summarise(result: dict) -> str:
    """One line for the activity log and the top of the tab."""
    if not result.get("ok"):
        return "not usable: %s" % (result.get("error") or "unknown")
    listed = [e["list"] for e in result.get("lists", [])
              if e["state"] == LISTED]
    unknown = [e["list"] for e in result.get("lists", [])
               if e["state"] == NO_ANSWER]
    bits = ["exit %s" % result["exit_ip"], "mail server reachable"]
    if listed:
        bits.append("LISTED on " + ", ".join(listed))
    elif unknown:
        bits.append("clean, but " + ", ".join(unknown) + " would not answer")
    else:
        bits.append("clean on every list")
    return "; ".join(bits)
