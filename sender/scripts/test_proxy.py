"""The SOCKS5 client, against a real SOCKS5 server.

Not a mock. A mock of a protocol only proves you agree with yourself
about it, and the failures that matter here are the ones where a real
proxy says something slightly different from what you assumed: a
SOCKS4 server answering version 4, an auth step refused, port 587
blocked by the proxy operator. So a small SOCKS5 server runs in a
thread and the client talks to it over a real socket.

It also covers the blocklist reader, because a refused Spamhaus query
looks exactly like a listing to anything that treats a DNS answer as
a yes — and reporting a clean sending address as blacklisted is the
worst wrong answer this tool can give.

    python3 scripts/test_proxy.py
"""
import os
import socket
import struct
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
SENDER = os.path.dirname(HERE)
sys.path.insert(0, SENDER)

import proxy as P                                             # noqa: E402

if os.name == "nt":
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                                      # noqa: BLE001
            pass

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


# ------------------------------------------------- a SOCKS5 server

class Socks5Server(threading.Thread):
    """Enough of RFC 1928 to be worth testing against.

    Options are the things a real proxy out there actually does:
      want_auth    demand a user name and password
      creds        the pair it will accept
      reply        the CONNECT reply code to send back
      version      answer with a different SOCKS version
      cut_after    close the connection after N bytes have been read
      blocked_port refuse CONNECT to one port, as proxy operators do to 587
      echo         bytes to send once the tunnel is open
    """

    daemon = True

    def __init__(self, want_auth=False, creds=("u", "p"), reply=0x00,
                 version=P.VERSION, cut_after=None, blocked_port=None,
                 echo=b""):
        super().__init__()
        self.want_auth = want_auth
        self.creds = creds
        self.reply = reply
        self.version = version
        self.cut_after = cut_after
        self.blocked_port = blocked_port
        self.echo = echo
        self.asked_for = None
        self.saw_user = None
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self.stop = False

    def proxy(self, user="", password=""):
        return P.Proxy("127.0.0.1", self.port, user, password)

    def run(self):
        while not self.stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            try:
                self.serve(conn)
            except Exception:                                  # noqa: BLE001
                pass
            finally:
                try:
                    conn.close()
                except OSError:
                    pass

    def _read(self, conn, n):
        data = b""
        while len(data) < n:
            piece = conn.recv(n - len(data))
            if not piece:
                raise OSError("closed")
            data += piece
        return data

    def serve(self, conn):
        conn.settimeout(10)
        head = self._read(conn, 2)
        count = head[1]
        methods = self._read(conn, count)
        if self.cut_after == "greeting":
            return

        if self.want_auth:
            if P.USER_PASS not in methods:
                conn.sendall(bytes([self.version, P.NO_METHOD]))
                return
            conn.sendall(bytes([self.version, P.USER_PASS]))
            if self.version != P.VERSION:
                return
            self._read(conn, 1)
            ulen = self._read(conn, 1)[0]
            user = self._read(conn, ulen).decode()
            plen = self._read(conn, 1)[0]
            password = self._read(conn, plen).decode()
            self.saw_user = user
            good = (user, password) == self.creds
            conn.sendall(bytes([0x01, 0x00 if good else 0x01]))
            if not good:
                return
        else:
            conn.sendall(bytes([self.version, P.NO_AUTH]))
            if self.version != P.VERSION:
                return

        req = self._read(conn, 4)
        kind = req[3]
        if kind == P.ADDR_NAME:
            length = self._read(conn, 1)[0]
            host = self._read(conn, length).decode()
        else:
            host = socket.inet_ntoa(self._read(conn, 4))
        port = struct.unpack("!H", self._read(conn, 2))[0]
        self.asked_for = (host, port)

        code = self.reply
        if self.blocked_port and port == self.blocked_port:
            code = 0x02                                   # not allowed
        conn.sendall(bytes([P.VERSION, code, 0x00, P.ADDR_IPV4])
                     + socket.inet_aton("127.0.0.1")
                     + struct.pack("!H", 1080))
        if code != 0x00:
            return
        if self.cut_after == "connect":
            return
        if self.echo:
            conn.sendall(self.echo)
        try:
            while True:
                if not conn.recv(1024):
                    return
        except OSError:
            return

    def shutdown(self):
        self.stop = True
        try:
            self.sock.close()
        except OSError:
            pass


def main() -> int:
    print("\n\033[1mREADING THE LINE YOU PASTE\033[0m")
    good = P.parse("203.0.113.9:1080")
    ok("host:port", good.host == "203.0.113.9" and good.port == 1080, "")
    full = P.parse("203.0.113.9:1080:bob:s3cret")
    ok("host:port:user:password",
       (full.host, full.port, full.user, full.password)
       == ("203.0.113.9", 1080, "bob", "s3cret"), "")
    ok("a socks5:// prefix is accepted",
       P.parse("socks5://203.0.113.9:1080").port == 1080, "")
    ok("surrounding space is ignored",
       P.parse("  203.0.113.9:1080  ").port == 1080, "")

    for line, why in (
            ("", "nothing typed"),
            ("203.0.113.9", "no port"),
            ("203.0.113.9:1080:bob", "user with no password"),
            ("203.0.113.9:notaport", "port is not a number"),
            ("203.0.113.9:0", "port 0"),
            ("203.0.113.9:70000", "port too high"),
            (":1080", "no host"),
            ("http://203.0.113.9:8080", "an HTTP proxy, not SOCKS5"),
            ("a:b:c:d:e", "too many parts")):
        try:
            P.parse(line)
            refused = False
        except P.ProxyError:
            refused = True
        ok("refused: %s" % why, refused, "it accepted %r" % line)

    ok("no default port is invented",
       "1080" not in P.parse.__doc__ or "No defaults" in P.parse.__doc__,
       "a proxy that silently went elsewhere is worse than one that stops")
    ok("the password is never in the label",
       "s3cret" not in full.label and "password set" in full.label,
       full.label)
    ok("nor in a repr, so a traceback cannot leak it",
       "s3cret" not in repr(full), repr(full))

    print("\n\033[1mTHE HANDSHAKE, AGAINST A REAL SERVER\033[0m")
    plain = Socks5Server(echo=b"220 mail.example.com ESMTP\r\n")
    plain.start()
    try:
        sock = P.open_through(plain.proxy(), "mail.privateemail.com", 587)
        sock.close()
        ok("it connects with no authentication", True, "")
        ok("and asks the proxy for the host by name, not by resolving it",
           plain.asked_for == ("mail.privateemail.com", 587),
           "%s — resolving locally leaks the lookup" % (plain.asked_for,))
        greeting = P.smtp_reachable(plain.proxy(), "mail.privateemail.com",
                                    587)
        ok("it reads the mail server's greeting back",
           greeting.startswith("220"), greeting)
    finally:
        plain.shutdown()

    authed = Socks5Server(want_auth=True, creds=("bob", "s3cret"),
                          echo=b"220 ok\r\n")
    authed.start()
    try:
        sock = P.open_through(authed.proxy("bob", "s3cret"), "example.com",
                              587)
        sock.close()
        ok("it signs in with a user name and password", True, "")
        ok("and sends the user name the proxy expected",
           authed.saw_user == "bob", authed.saw_user)

        try:
            P.open_through(authed.proxy("bob", "wrong"), "example.com", 587)
            said = ""
        except P.ProxyError as exc:
            said = str(exc)
        ok("a wrong password is reported as a wrong password",
           "rejected" in said and "user name and password" in said, said)

        try:
            P.open_through(authed.proxy(), "example.com", 587)
            said = ""
        except P.ProxyError as exc:
            said = str(exc)
        ok("a proxy that needs credentials says so when given none",
           "user name and password" in said, said)
    finally:
        authed.shutdown()

    print("\n\033[1mWHEN THE PROXY SAYS NO\033[0m")
    for code, expect in ((0x02, "forbid"), (0x03, "network"),
                         (0x04, "host"), (0x05, "refused"),
                         (0x06, "timed out")):
        server = Socks5Server(reply=code)
        server.start()
        try:
            try:
                P.open_through(server.proxy(), "example.com", 587)
                said = ""
            except P.ProxyError as exc:
                said = str(exc)
            ok("reply %#04x is explained (%s)" % (code, expect),
               expect in said, said)
        finally:
            server.shutdown()

    blocked = Socks5Server(blocked_port=587)
    blocked.start()
    try:
        try:
            P.smtp_reachable(blocked.proxy(), "mail.privateemail.com", 587)
            said = ""
        except P.ProxyError as exc:
            said = str(exc)
        ok("a proxy that blocks port 587 is caught before any send",
           "forbid" in said,
           "most proxy operators block 587; better to know now")
    finally:
        blocked.shutdown()

    wrong_version = Socks5Server(version=0x04)
    wrong_version.start()
    try:
        try:
            P.open_through(wrong_version.proxy(), "example.com", 587)
            said = ""
        except P.ProxyError as exc:
            said = str(exc)
        ok("a SOCKS4 proxy is named as the problem",
           "not a SOCKS5 proxy" in said and "SOCKS4" in said, said)
    finally:
        wrong_version.shutdown()

    for where in ("greeting", "connect"):
        cut = Socks5Server(cut_after=where)
        cut.start()
        try:
            try:
                P.smtp_reachable(cut.proxy(), "example.com", 587)
                said = ""
            except P.ProxyError as exc:
                said = str(exc)
            ok("a proxy that hangs up during the %s is reported" % where,
               bool(said), "it returned instead of raising")
        finally:
            cut.shutdown()

    dead = P.Proxy("127.0.0.1", 1)
    try:
        P.open_through(dead, "example.com", 587, timeout=3)
        said = ""
    except P.ProxyError as exc:
        said = str(exc)
    ok("a proxy that is not there at all is reported plainly",
       "could not reach the proxy" in said, said)

    print("\n\033[1mNOTHING IS SENT BY THE CHECK\033[0m")
    src = open(os.path.join(SENDER, "proxy.py"), encoding="utf-8").read()
    ok("this module never imports smtplib or sends anything",
       "import smtplib" not in src and "sendmail(" not in src
       and ".login(" not in src,
       "the check greets and drops; sending lives in mailer.py")
    ok("the check sends QUIT rather than a message",
       b"QUIT" in src.encode(), "")

    print("\n\033[1mA REFUSED BLOCKLIST QUERY IS NOT A LISTING\033[0m")

    def answers(mapping):
        def lookup(name):
            for suffix, codes in mapping.items():
                if name.endswith(suffix):
                    if codes is None:
                        raise socket.gaierror(-2, "not known")
                    return (name, [], codes)
            raise socket.gaierror(-2, "not known")
        return lookup

    rows = P.blocklist_status("203.0.113.9", answers(
        {"zen.spamhaus.org": ["127.255.255.254"]}))
    zen = [r for r in rows if r["zone"] == "zen.spamhaus.org"][0]
    ok("127.255.255.254 is 'no answer', not 'listed'",
       zen["state"] == P.NO_ANSWER, zen)
    ok("and the reason names the public resolver",
       "public resolver" in zen["why"], zen["why"])
    for code in ("127.255.255.252", "127.255.255.255"):
        rows = P.blocklist_status("203.0.113.9",
                                  answers({"zen.spamhaus.org": [code]}))
        state = [r for r in rows if r["zone"] == "zen.spamhaus.org"][0]
        ok("%s is not a listing either" % code,
           state["state"] == P.NO_ANSWER, state)

    for code, word in (("127.0.0.2", "SBL"), ("127.0.0.4", "XBL"),
                       ("127.0.0.10", "PBL"), ("127.0.0.11", "PBL")):
        rows = P.blocklist_status("203.0.113.9",
                                  answers({"zen.spamhaus.org": [code]}))
        state = [r for r in rows if r["zone"] == "zen.spamhaus.org"][0]
        ok("%s is listed, and explained as %s" % (code, word),
           state["state"] == P.LISTED and word in state["why"], state)

    rows = P.blocklist_status("203.0.113.9", answers({}))
    ok("nothing anywhere reads as clean on all three",
       all(r["state"] == P.CLEAN for r in rows) and len(rows) == 3, rows)

    rows = P.blocklist_status("203.0.113.9", answers(
        {"zen.spamhaus.org": ["127.0.0.10"],
         "bl.spamcop.net": ["127.255.255.254"]}))
    states = {r["list"]: r["state"] for r in rows}
    ok("a real listing and a refusal are told apart in one run",
       states["Spamhaus"] == P.LISTED
       and states["SpamCop"] == P.NO_ANSWER
       and states["Barracuda"] == P.CLEAN, states)

    print("\n\033[1mTHE ONE-LINE SUMMARY\033[0m")
    ok("a broken proxy summarises as not usable",
       "not usable" in P.summarise({"ok": False, "error": "nope"}), "")
    said = P.summarise({"ok": True, "exit_ip": "203.0.113.9", "lists": [
        {"list": "Spamhaus", "state": P.LISTED, "why": "PBL"}]})
    ok("a listed exit address is shouted about", "LISTED" in said, said)
    said = P.summarise({"ok": True, "exit_ip": "203.0.113.9", "lists": [
        {"list": "Spamhaus", "state": P.CLEAN, "why": ""}]})
    ok("a clean one says so", "clean" in said and "203.0.113.9" in said,
       said)
    said = P.summarise({"ok": True, "exit_ip": "203.0.113.9", "lists": [
        {"list": "Spamhaus", "state": P.NO_ANSWER, "why": "refused"}]})
    ok("and 'would not answer' is not dressed up as clean",
       "would not answer" in said, said)

    print("\n\033[1mSENDING THROUGH IT, AND NEVER AROUND IT\033[0m")
    import mailer

    carrier = Socks5Server(echo=b"220 mail.example.com ESMTP ready\r\n")
    carrier.start()
    try:
        connect = mailer.proxied_connect(carrier.proxy(), timeout=10)
        server = connect("mail.privateemail.com", 587)
        ok("smtplib really does connect through the proxy",
           server.sock is not None, "")
        ok("and the proxy was asked for the mail server by name",
           carrier.asked_for == ("mail.privateemail.com", 587),
           str(carrier.asked_for))
        try:
            server.close()
        except Exception:                                      # noqa: BLE001
            pass
    finally:
        carrier.shutdown()

    # The important one. A dead proxy must NOT become "provider busy,
    # try again later", because that is what would retry it direct.
    gone = P.Proxy("127.0.0.1", 1)
    connect = mailer.proxied_connect(gone, timeout=3)
    try:
        connect("mail.privateemail.com", 587)
        raised = None
    except mailer.ProxyFailed as exc:
        raised = exc
    except Exception as exc:                                   # noqa: BLE001
        raised = exc
    ok("a dead proxy raises ProxyFailed, not a plain SendFailed",
       isinstance(raised, mailer.ProxyFailed), type(raised).__name__)
    ok("and it is marked permanent, so nothing retries it direct",
       getattr(raised, "permanent", False) is True,
       "a retry would put the machine's own address in real mail")
    ok("ProxyFailed is still a SendFailed, so existing handling works",
       isinstance(raised, mailer.SendFailed), "")
    ok("there is a reason code of its own for the log",
       mailer.PROXY_FAILED == "proxy_failed", "")

    blocked587 = Socks5Server(blocked_port=587)
    blocked587.start()
    try:
        connect = mailer.proxied_connect(blocked587.proxy(), timeout=10)
        try:
            connect("mail.privateemail.com", 587)
            said = ""
        except mailer.ProxyFailed as exc:
            said = str(exc)
        ok("a proxy blocking 587 fails the send rather than bypassing it",
           "forbid" in said, said)
    finally:
        blocked587.shutdown()

    ok("a domain with no proxy connects exactly as before",
       "if via is None" in open(os.path.join(SENDER, "mailer.py"),
                                encoding="utf-8").read(),
       "no proxy must mean no change at all")

    msrc = open(os.path.join(SENDER, "mailer.py"), encoding="utf-8").read()
    ok("deliver lets a proxy fault through untouched",
       "except ProxyFailed:" in msrc and "raise\n" in msrc,
       "wrapping it as 'try later' is what causes a direct retry")
    ok("the override is the one Python's maintainers point at",
       "_get_socket" in msrc, "")

    print("\n\033[1mTHE WHOLE CHECK, ON A PROXY THAT WORKS\033[0m")

    class Working(Socks5Server):
        """Answers differently depending on what was asked for, so one
        server can stand in for both the address service and the mail
        server — which is what check_proxy opens in turn."""

        def serve(self, conn):
            import struct as _s
            conn.settimeout(10)
            head = self._read(conn, 2)
            self._read(conn, head[1])
            conn.sendall(bytes([P.VERSION, P.NO_AUTH]))
            req = self._read(conn, 4)
            length = self._read(conn, 1)[0]
            host = self._read(conn, length).decode()
            port = _s.unpack("!H", self._read(conn, 2))[0]
            self.asked_for = (host, port)
            conn.sendall(bytes([P.VERSION, 0, 0, P.ADDR_IPV4])
                         + socket.inet_aton("127.0.0.1") + _s.pack("!H", 1))
            if port == 80:
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: text/plain"
                             b"\r\nConnection: close\r\n\r\n"
                             b"198.51.100.77")
                return                       # a real one closes here
            else:
                conn.sendall(b"220 mail.privateemail.com ESMTP ready\r\n")
            try:
                while conn.recv(1024):
                    pass
            except OSError:
                return

    fine = Working()
    fine.start()
    try:
        clean = P.blocklist_status
        result = P.check_proxy(fine.proxy(), "mail.privateemail.com", 587,
                              timeout=10, secure=False,
                              lookup=lambda n: (_ for _ in ()).throw(
                                  socket.gaierror(-2, "not known")))
        ok("the whole check passes on a working proxy", result["ok"],
           result.get("error"))
        ok("it reads back the address the world would see",
           result["exit_ip"] == "198.51.100.77", result["exit_ip"])
        ok("it reaches the mail server through the proxy and reads 220",
           result["greeting"].startswith("220"), result["greeting"])
        ok("and it checked that address against all three lists",
           len(result["lists"]) == 3, result["lists"])
        said = P.summarise(result)
        ok("the one-line summary names the exit address",
           "198.51.100.77" in said, said)
        ok("and says it is clean on every list",
           "clean on every list" in said, said)
        ok("the proxy label in the result has no password in it",
           "s3cret" not in said, said)
    finally:
        fine.shutdown()

    # A proxy that is alive but blocks 587 must fail the WHOLE check,
    # not pass because its address looked fine.
    class HalfWorking(Working):
        def serve(self, conn):
            import struct as _s
            conn.settimeout(10)
            head = self._read(conn, 2)
            self._read(conn, head[1])
            conn.sendall(bytes([P.VERSION, P.NO_AUTH]))
            self._read(conn, 4)
            length = self._read(conn, 1)[0]
            host = self._read(conn, length).decode()
            port = _s.unpack("!H", self._read(conn, 2))[0]
            self.asked_for = (host, port)
            if port != 80:
                conn.sendall(bytes([P.VERSION, 0x02, 0, P.ADDR_IPV4])
                             + socket.inet_aton("127.0.0.1")
                             + _s.pack("!H", 1))
                return
            conn.sendall(bytes([P.VERSION, 0, 0, P.ADDR_IPV4])
                         + socket.inet_aton("127.0.0.1") + _s.pack("!H", 1))
            conn.sendall(b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n"
                         b"198.51.100.77")
            return
            try:
                while conn.recv(1024):
                    pass
            except OSError:
                return

    half = HalfWorking()
    half.start()
    try:
        result = P.check_proxy(half.proxy(), "mail.privateemail.com", 587,
                              timeout=10, secure=False)
        ok("a proxy with a clean address but no port 587 still FAILS",
           not result["ok"],
           "this is the common case and the one worth catching")
        ok("and the reason names the refusal",
           "forbid" in result["error"], result["error"])
        ok("it is summarised as web-yes mail-no, not as a flat failure",
           "NOT mail" in P.summarise(result), P.summarise(result))
        ok("and the exit address survives into the summary",
           "198.51.100.77" in P.summarise(result), P.summarise(result))
    finally:
        half.shutdown()

    print("\n\033[1mTHE ADDRESS CHECK CANNOT BE FORGED\033[0m")
    import inspect
    sig = inspect.signature(P.exit_ip)
    ok("asking for the exit address is secure by default",
       sig.parameters["secure"].default is True,
       "a plain-HTTP 'what is my address' reply can be rewritten in "
       "transit by a VPN client or a captive portal")
    ok("and it goes to port 443 when secure",
       "443 if secure else 80" in src, "")
    ok("the certificate is checked against the host name",
       "server_hostname=host" in src,
       "without this the TLS proves nothing")
    ok("a TLS failure is reported as interference, not as a dead proxy",
       "not be trusted" in src and "interfering" in src, "")
    ok("a second service is asked as a cross-check",
       "WHOAMI_ALT" in src, "")
    ok("and two services disagreeing is reported, not averaged",
       "a second check said" in src, "")

    print("\n\033[1mWEB AND MAIL ARE JUDGED SEPARATELY\033[0m")
    said = P.summarise({"ok": False, "stage": "mail", "web_ok": True,
                        "exit_ip": "198.51.100.77",
                        "error": "closed the connection when asked to "
                                 "reach mail.privateemail.com:587"})
    ok("a proxy that carries web but not mail is described as exactly that",
       "carries web traffic" in said and "NOT mail" in said, said)
    ok("and the exit address is still reported",
       "198.51.100.77" in said, said)
    said = P.summarise({"ok": False, "stage": "web", "web_ok": False,
                        "error": "could not reach the proxy"})
    ok("a proxy that carries nothing is not usable",
       said.startswith("not usable"), said)
    said = P.summarise({"ok": True, "exit_ip": "198.51.100.77",
                        "exit_ip_alt": "203.0.113.1", "lists": []})
    ok("two services disagreeing raises a warning",
       "WARNING" in said and "203.0.113.1" in said, said)

    print("\n\033[1mA MAIL PORT HANGUP IS NAMED PROPERLY\033[0m")

    class DropsOnMail(Socks5Server):
        """Signs you in, then hangs up when it hears the port. This is
        how a great many providers block mail, and it is what UJ's
        proxy did."""

        def serve(self, conn):
            conn.settimeout(10)
            head = self._read(conn, 2)
            self._read(conn, head[1])
            conn.sendall(bytes([P.VERSION, P.NO_AUTH]))
            self._read(conn, 4)
            length = self._read(conn, 1)[0]
            self._read(conn, length)
            self._read(conn, 2)
            return                     # hang up, no reply at all

    drops = DropsOnMail()
    drops.start()
    try:
        try:
            P.open_through(drops.proxy(), "mail.privateemail.com", 587)
            said = ""
        except P.ProxyError as exc:
            said = str(exc)
        ok("it is NOT called 'may not be a SOCKS5 proxy at all'",
           "may not be a SOCKS5 proxy" not in said,
           "it signed us in, so it plainly is one")
        ok("it says the sign-in worked and the port did not",
           "signed us in" in said, said)
        ok("and names the port that was refused", "587" in said, said)
        ok("and explains that providers block mail ports",
           "mail port" in said and "block" in said, said)
    finally:
        drops.shutdown()

    hangs_first = Socks5Server(cut_after="greeting")
    hangs_first.start()
    try:
        try:
            P.open_through(hangs_first.proxy(), "example.com", 587)
            said = ""
        except P.ProxyError as exc:
            said = str(exc)
        ok("a hangup on the FIRST reply still says it may not be SOCKS5",
           "may not be a SOCKS5 proxy" in said, said)
    finally:
        hangs_first.shutdown()

    print("\n\033[1mIS THE EXIT ADDRESS A HOME LINE?\033[0m")
    for name, expect in (
            ("cpe-67-241-33-144.res.spectrum.com", True),
            ("host-1-2-3-4.dynamic.example.net", True),
            ("adsl-pool-5-6-7-8.isp.co.uk", True),
            ("static.123.45.67.89.clients.your-server.de", True),
            ("mail.privateemail.com", False),
            ("ec2-1-2-3-4.compute-1.amazonaws.com", False),
            ("", False)):
        ok("%r -> %s" % (name or "(no name)",
                         "home line" if expect else "not a home line"),
           P.looks_residential(name) is expect, name)

    ok("a reverse lookup that fails is not fatal",
       P.reverse_name("203.0.113.9",
                      lookup=lambda ip: (_ for _ in ()).throw(
                          socket.herror("no name"))) == "", "")
    ok("and one that works is returned",
       P.reverse_name("203.0.113.9",
                      lookup=lambda ip: ("host.example.com", [], [ip]))
       == "host.example.com", "")

    print("\n\033[1mTHE SUMMARY SAYS WHAT THE LISTS FOUND, EITHER WAY\033[0m")
    said = P.summarise({
        "ok": False, "stage": "mail", "web_ok": True,
        "exit_ip": "67.241.33.144",
        "exit_name": "cpe-67-241-33-144.res.spectrum.com",
        "exit_homeish": True,
        "lists": [{"list": "Spamhaus", "state": P.LISTED, "why": "PBL"}],
        "error": "closed the connection when asked to reach :587"})
    ok("a mail-blocked proxy still reports the blocklist verdict",
       "LISTED on Spamhaus" in said, said)
    ok("and warns the exit reads like a home line",
       "HOME line" in said, said)
    ok("and still says mail does not go through it",
       "NOT mail" in said, said)

    said = P.summarise({
        "ok": False, "stage": "mail", "web_ok": True,
        "exit_ip": "198.51.100.5", "exit_name": "", "exit_homeish": False,
        "lists": [{"list": "Spamhaus", "state": P.CLEAN, "why": ""},
                  {"list": "SpamCop", "state": P.CLEAN, "why": ""},
                  {"list": "Barracuda", "state": P.CLEAN, "why": ""}],
        "error": "blocked"})
    ok("a clean exit on a mail-blocked proxy says so too",
       "clean on every list" in said, said)
    ok("which tells you it is worth asking the provider about 465",
       "NOT mail" in said and "clean" in said, said)

    print("\n\033[1mWHERE AM I SENDING FROM\033[0m")

    def fake_where(ip, name, codes=None):
        return P.where_am_i(
            opener=lambda _p, h, prt, t: (_ for _ in ()).throw(
                OSError("no network")) if ip is None else None,
            lookup=lambda q: (q, [], codes[q.split(".", 4)[-1]])
            if codes and q.split(".", 4)[-1] in codes
            else (_ for _ in ()).throw(socket.gaierror(-2, "x")),
            ptr=lambda _ip: (name, [], [ip]) if name else (_ for _ in ()).throw(
                socket.herror("none")))

    saved = P.direct_exit_ip
    try:
        P.direct_exit_ip = lambda *a, **k: "3.232.80.106"
        got = fake_where("3.232.80.106",
                         "ec2-3-232-80-106.compute-1.amazonaws.com")
        ok("a clean datacentre address is fine to send from",
           got["ok"] and "Fine to send from here" in got["verdict"], got)
        ok("and it is not mistaken for a home line",
           got["homeish"] is False, got["name"])

        got = fake_where("86.12.3.4", "cpe-86-12-3-4.res.example.net")
        ok("a home-looking address is flagged even when not listed",
           got["homeish"] and "home line" in got["verdict"], got["verdict"])

        got = fake_where("86.12.3.4", "cpe-86-12-3-4.res.example.net",
                         {"zen.spamhaus.org": ["127.0.0.10"]})
        ok("a listed address is not called fine",
           not got["ok"] and "LISTED" in got["verdict"], got["verdict"])
        ok("and the verdict names the list",
           "Spamhaus" in got["verdict"], got["verdict"])
        ok("and explains the PBL in words",
           "home or dynamic" in got["verdict"], got["verdict"])

        got = fake_where("1.2.3.4", "", {"zen.spamhaus.org":
                                         ["127.255.255.254"]})
        ok("a refused lookup is not dressed up as clean",
           "would not answer" in got["verdict"], got["verdict"])
        ok("but it does not block sending either",
           got["ok"] is True, got)

        P.direct_exit_ip = lambda *a, **k: (_ for _ in ()).throw(
            P.ProxyError("no route out"))
        got = P.where_am_i()
        ok("no network at all says so plainly, and does not crash",
           got["verdict"] == "could not tell" and "no route out" in
           got["error"], got)
    finally:
        P.direct_exit_ip = saved

    print("\n\033[1m%d passed, %d failed\033[0m" % (PASS, FAIL))
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
