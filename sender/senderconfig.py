"""Where the sending rules come from, and how they look on the page.

ONE FILE, ONE LINE TO CHANGE

sender/sender.json holds every number that decides who gets email and
when. It ships inside the image, so changing it is a commit and a push
and the pipeline does the rest — there is nothing to edit on the box and
nothing to remember to restart.

NOTHING HERE HAS A DEFAULT

A missing key stops the container. That is deliberate and it is not
defensive programming for its own sake: a default for 'globalDailyCap'
is a guess at how many strangers get email tomorrow, and a default for
'timezone' is a guess at which hours count as working hours. The one
thing with a default is the path to the file itself.

An unknown key stops it too. 'dailyCap' at the top level looks like it
limits the day and does nothing at all, because the real key is
'globalDailyCap' and the per-sender one lives inside 'senders'. Silently
ignoring it is how a cap of 10 becomes a cap of 550.

HOW A FAILURE SHOWS UP

load() raises. app.py lets that reach the page, "/" answers 503, the
compose healthcheck fails, and deploy.py puts the previous release back
on its own. A broken config is a failed deploy rather than a container
that came up and started sending on the wrong days.

THE VALUES THEMSELVES ARE NOT CHECKED HERE

Budget._validate does that, and it is the thing that enforces them at
send time. Checking them twice, in two places, means two sets of rules
to keep in step. This module checks the file: that it exists, that it
is JSON, that it is an object, and that every key in it is a key that
means something.
"""

from __future__ import annotations

import base64
import binascii
import html
import json
import os
import re
from dataclasses import dataclass
from datetime import datetime
from email.utils import formataddr
from typing import Any

# Every key sender.json may contain. Not a schema — Budget owns the
# meanings. This exists so a typo is an error instead of a silence.
KNOWN_KEYS = frozenset({
    "smtp",
    "timezone",
    "sendDays",
    "windowStart",
    "windowEnd",
    "providerDailyLimit",
    "globalDailyCap",
    "cooldownDays",
    "mode",
    "testRecipients",
    "senders",
})

# Every key a sender entry may contain. Same reason as KNOWN_KEYS: a
# mistyped 'mailbox' must be an error, not an address nobody notices is
# wrong until mail goes out from it.
SENDER_KEYS = frozenset({
    "domain", "mailbox", "fromName", "passwordEnv", "dailyCap", "hourlyLimit",
    "message", "windowStart", "windowEnd",
})

# Inside the image. Overridable for tests and for running it locally.
DEFAULT_PATH = "/app/sender.json"

# A domain label: letters, digits, hyphens, at least one dot, no spaces
# and no @. Deliberately not a full RFC check — it only has to catch the
# things a person actually types by mistake.
_DOMAIN = re.compile(r"^(?!-)[a-z0-9-]{1,63}(?<!-)(\.(?!-)[a-z0-9-]{1,63}(?<!-))+$")
_MAILBOX = re.compile(r"^[A-Za-z0-9!#$%&'*+/=?^_`{|}~.-]{1,64}$")
_ENVVAR = re.compile(r"^[A-Z][A-Z0-9_]*$")


class ConfigFileError(Exception):
    """The file is missing, unreadable, or not shaped like a config."""


def config_path() -> str:
    return (os.environ.get("SENDER_CONFIG") or "").strip() or DEFAULT_PATH


def ledger_path() -> str:
    """Where the send log lives.

    DATA_DIR is the named volume deploy.py mounts, so the ledger outlives
    `docker compose up --build`. Without it the log would sit in the
    container's writable layer and every deploy would hand the day a
    fresh allowance.
    """
    data_dir = (os.environ.get("DATA_DIR") or "").strip()
    if not data_dir:
        raise ConfigFileError(
            "DATA_DIR is not set, so there is nowhere durable to keep the "
            'send log. Add "dataDir": "/data" to sender/site.json — deploy.py '
            "turns that into a named volume and passes the path in."
        )
    return os.path.join(data_dir, "sendbudget.db")


def load(path: str | None = None) -> dict[str, Any]:
    """Read sender.json. Raises ConfigFileError with something actionable."""
    path = path or config_path()

    try:
        with open(path, "r", encoding="utf-8") as handle:
            raw = handle.read()
    except FileNotFoundError:
        raise ConfigFileError(
            f"{path} is not there. sender.json ships inside the image — if "
            "this is the deployed container, the Dockerfile is not copying "
            "it in."
        ) from None
    except OSError as exc:
        raise ConfigFileError(f"{path} could not be read: {exc}") from exc

    try:
        cfg = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ConfigFileError(
            f"{path} is not valid JSON: {exc.msg} at line {exc.lineno}, "
            f"column {exc.colno}. A trailing comma after the last entry is "
            "the usual one."
        ) from exc

    if not isinstance(cfg, dict):
        raise ConfigFileError(
            f"{path} must contain a JSON object, not a "
            f"{type(cfg).__name__}."
        )

    # Keys starting with _ are notes to a human and are passed through.
    unknown = sorted(k for k in cfg if k not in KNOWN_KEYS and not k.startswith("_"))
    if unknown:
        raise ConfigFileError(
            f"{path} has {'a key' if len(unknown) == 1 else 'keys'} that mean "
            f"nothing here: {', '.join(repr(k) for k in unknown)}. Allowed: "
            f"{', '.join(sorted(KNOWN_KEYS))}. Per-sender limits go inside "
            "'senders', not at the top level."
        )

    return cfg


# ── who a message comes from ─────────────────────────────────────────


@dataclass(frozen=True)
class Identity:
    """One sender's name on the envelope.

    The whole point of 'domain' being its own field: change that one line
    and the From address, the SMTP username and the DNS records that get
    checked all move together. There is no second place that still says
    the old domain.
    """
    name: str
    domain: str
    mailbox: str
    from_name: str
    password_env: str
    message: str = ""

    @property
    def address(self) -> str:
        return f"{self.mailbox}@{self.domain}"

    @property
    def header(self) -> str:
        """What goes in the From: header."""
        return formataddr((self.from_name, self.address))

    @property
    def username(self) -> str:
        """Namecheap authenticates as the full address, not the local part."""
        return self.address

    def password(self) -> str:
        """Read at send time, never held. Raises if the secret is absent.

        Two spellings, both of the same secret:

          SMTP_PASSWORD_X       the password itself, for running this by
                                hand with the variable exported
          SMTP_PASSWORD_X_B64   base64, which is how deploy.py passes it

        The second exists because a password can contain any character at
        all, and no quoting style in a compose .env file survives every
        one of them. Base64 is letters, digits, + / and =, so nothing in
        the chain can misread it. It is not secrecy — anyone who can read
        the file can decode it — it is only about surviving the trip.
        """
        value = os.environ.get(self.password_env, "")
        if not value:
            encoded = os.environ.get(f"{self.password_env}_B64", "")
            if encoded:
                try:
                    value = base64.b64decode(encoded, validate=True).decode()
                except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
                    raise ConfigFileError(
                        f"${self.password_env}_B64 is not valid base64 "
                        f"({exc}). deploy.py writes it; if it has been edited "
                        f"on the server by hand, redeploy instead."
                    ) from exc
        if not value:
            raise ConfigFileError(
                f"sender {self.name!r} needs the password in "
                f"${self.password_env} (or ${self.password_env}_B64), and "
                "both are empty. Add it as a repository secret named "
                f"{self.password_env} — deploy.py passes it through on the "
                "next deploy."
            )
        return value


def _suggest_env(base: str, domain: str) -> str:
    """A legal variable name built from a domain. Hyphens are not legal in
    one, and suggesting a name the validator would then reject is worse
    than suggesting nothing."""
    label = re.sub(r"[^A-Za-z0-9]+", "_", domain.split(".")[0]).strip("_")
    return f"{base.rstrip('_')}_{label.upper()}" if label else f"{base}_1"


def _text(entry: dict, field: str, name: str) -> str:
    if field not in entry:
        raise ConfigFileError(
            f"sender {name!r} has no {field!r}. Nothing here is guessed: a "
            "made-up value decides who gets email, from whom, or what it "
            "says."
        )
    value = entry[field]
    if not isinstance(value, str) or not value.strip():
        raise ConfigFileError(f"{field!r} for sender {name!r} must be text.")
    return value.strip()


# Ten is a working limit, not a technical one: past that the shared
# provider ceiling means each domain gets so few a day that none of them
# warms up properly, and the page stops being readable at a glance.
MAX_SENDERS = 10


def identities(cfg: dict[str, Any]) -> dict[str, Identity]:
    """Who each sender is. Raises ConfigFileError on anything unclear.

    Budget validates the same 'senders' block for its caps; this validates
    it for the envelope. They look at different fields, so neither can
    contradict the other.
    """
    senders = cfg.get("senders")
    if not isinstance(senders, dict) or not senders:
        raise ConfigFileError("'senders' must be an object with at least one "
                              "sender in it.")
    if len(senders) > MAX_SENDERS:
        # Refusing to start fails the healthcheck and rolls the release
        # back, which is the right outcome: the alternative is picking
        # ten of them on your behalf and leaving the rest quietly not
        # sending, with nothing on the page to say which.
        extra = ", ".join(sorted(senders)[MAX_SENDERS:])
        raise ConfigFileError(
            f"'senders' lists {len(senders)} domains and the limit is "
            f"{MAX_SENDERS}. Nothing is guessed here — remove some, or "
            f"raise MAX_SENDERS deliberately. Over the limit: {extra}.")

    out: dict[str, Identity] = {}
    for name, entry in senders.items():
        if not isinstance(entry, dict):
            raise ConfigFileError(f"sender {name!r} must be an object.")

        unknown = sorted(k for k in entry if k not in SENDER_KEYS)
        if unknown:
            raise ConfigFileError(
                f"sender {name!r} has {'a key' if len(unknown) == 1 else 'keys'} "
                f"that mean nothing: {', '.join(repr(k) for k in unknown)}. "
                f"Allowed: {', '.join(sorted(SENDER_KEYS))}."
            )

        domain = _text(entry, "domain", name).lower().rstrip(".")
        if domain.startswith("@") or "@" in domain:
            raise ConfigFileError(
                f"'domain' for sender {name!r} is the domain on its own "
                f"({domain.split('@')[-1]!r}), not an address. The part before "
                "the @ goes in 'mailbox'."
            )
        if not _DOMAIN.match(domain):
            raise ConfigFileError(
                f"'domain' for sender {name!r} does not look like a domain: "
                f"{domain!r}."
            )

        mailbox = _text(entry, "mailbox", name)
        if "@" in mailbox:
            raise ConfigFileError(
                f"'mailbox' for sender {name!r} is just the part before the @ "
                f"— {mailbox.split('@')[0]!r}, not {mailbox!r}."
            )
        if not _MAILBOX.match(mailbox):
            raise ConfigFileError(
                f"'mailbox' for sender {name!r} has characters that will not "
                f"survive an email address: {mailbox!r}."
            )

        from_name = _text(entry, "fromName", name)
        # A newline in a display name is header injection, and this string
        # goes straight into a From: header.
        if any(c in from_name for c in "\r\n"):
            raise ConfigFileError(
                f"'fromName' for sender {name!r} cannot contain a line break."
            )

        password_env = _text(entry, "passwordEnv", name)
        if not _ENVVAR.match(password_env):
            raise ConfigFileError(
                f"'passwordEnv' for sender {name!r} is the NAME of an "
                f"environment variable, like SMTP_PASSWORD — not the password "
                f"itself, and not {password_env!r}."
            )

        message = _text(entry, "message", name)
        if message.endswith(".txt"):
            raise ConfigFileError(
                f"'message' for sender {name!r} is the file's name without "
                f"the extension — {message[:-4]!r}, not {message!r}.")

        out[name] = Identity(name=name, domain=domain, mailbox=mailbox,
                             from_name=from_name, password_env=password_env,
                             message=message)

    # Two senders on the SAME domain may share a secret — that is one
    # mailbox used under two sets of caps, which is a real thing to want.
    # Two senders on DIFFERENT domains sharing one is always a mistake:
    # separate mailboxes have separate passwords, so one of them would
    # fail to authenticate. Catching it here makes it a failed deploy
    # with a clear message rather than a puzzling SMTP error later.
    by_env: dict[str, set[str]] = {}
    for who in out.values():
        by_env.setdefault(who.password_env, set()).add(who.domain)
    for env, domains in sorted(by_env.items()):
        if len(domains) > 1:
            users = sorted(n for n, w in out.items() if w.password_env == env)
            raise ConfigFileError(
                f"{', '.join(repr(u) for u in users)} all read the password "
                f"from ${env}, but they send from different domains "
                f"({', '.join(sorted(domains))}). Each mailbox has its own "
                f"password, so give each one its own variable — "
                f"{_suggest_env(env, sorted(domains)[0])} and so on."
            )
    return out


def smtp_server(cfg: dict[str, Any]) -> tuple[str, int]:
    """Host and port for the submission server. No defaults."""
    block = cfg.get("smtp")
    if not isinstance(block, dict):
        raise ConfigFileError(
            "'smtp' is missing. It needs a 'host' and a 'port', for example "
            '{"host": "mail.privateemail.com", "port": 587}.'
        )
    unknown = sorted(k for k in block if k not in ("host", "port"))
    if unknown:
        raise ConfigFileError(
            f"'smtp' has {', '.join(repr(k) for k in unknown)}, which mean "
            "nothing here. Only 'host' and 'port'."
        )
    host = block.get("host")
    if not isinstance(host, str) or not host.strip():
        raise ConfigFileError("'smtp.host' must be a hostname.")
    port = block.get("port")
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise ConfigFileError("'smtp.port' must be a port number, usually 587.")
    return host.strip(), port


# ── the page ─────────────────────────────────────────────────────────


def _bar(used: int, allowance: int) -> str:
    # An allowance of 0 is a legitimate way to stop all sending without
    # editing anything else, so it must not divide by zero.
    pct = 0 if allowance <= 0 else min(100, round(used * 100 / allowance))
    full = " class=full" if allowance > 0 and used >= allowance else ""
    return f'<div class=bar><span{full} style="width:{pct}%"></span></div>'


# The page already has a look — cards, tiles, tables. The panel borrows it
# rather than bringing its own, so this is only what the page has no word
# for: the progress bar, and right-aligned numbers in the table.
BUDGET_CSS = """
.budget td+td,.budget th+th{text-align:right}
.budget .bar{height:6px;border-radius:3px;overflow:hidden;
  background:var(--tint);margin:0 0 20px}
.budget .bar span{display:block;height:100%;background:var(--good)}
.budget .bar span.full{background:var(--bad)}
.budget .state{margin:0 0 16px}
.budget .state b{font-weight:600;color:var(--ink)}
.budget td.addr,.budget td.why{color:var(--soft);font-size:13px}
.budget td.why{text-align:right}
"""


def _tile(value, label: str) -> str:
    value = f"{value:,}" if isinstance(value, int) else html.escape(str(value))
    return f"<div class=tile><b>{value}</b><span>{html.escape(label)}</span></div>"


def domain_lines(ids: dict, gate) -> str:
    """One line per distinct sending domain, saying if it may send.

    This is the answer to "is the new domain set up yet" without anyone
    running dig: the container can resolve, so it reports what it sees.
    A domain that is not ready cannot send, so showing it here is not
    decoration — it is the reason nothing is going out.
    """
    if not ids or gate is None:
        return ""
    rows = []
    for domain in sorted({i.domain for i in ids.values()}):
        try:
            check = gate.check(domain)
        except Exception as exc:                          # noqa: BLE001
            rows.append(
                f'<tr><td>{html.escape(domain)}</td>'
                f'<td><span class="tag t-unsure">cannot check</span></td>'
                f'<td class=why>{html.escape(str(exc)[:160])}</td></tr>')
            continue
        if check.ready:
            extra = "; ".join(check.warnings)
            rows.append(
                f'<tr><td>{html.escape(domain)}</td>'
                f'<td><span class="tag t-keep">ready</span></td>'
                f'<td class=why>MX, SPF, DKIM on '
                f'{html.escape(check.dkim_selector)}, DMARC'
                + (f' &nbsp;· {html.escape(extra)}' if extra else "")
                + '</td></tr>')
        else:
            rows.append(
                f'<tr><td>{html.escape(domain)}</td>'
                f'<td><span class="tag t-drop">cannot send</span></td>'
                f'<td class=why>{html.escape("; ".join(check.problems))}</td></tr>')
    return ("<table style='margin-top:18px'><tr><th>Sending domain</th>"
            "<th></th><th></th></tr>" + "".join(rows) + "</table>")


def budget_card(budget, now: datetime, ids: dict | None = None,
                gate=None) -> str:
    """The panel. Reads; never writes, never claims.

    Everything on it comes from Budget — the same object the sender asks
    for permission — so the page cannot describe a different set of rules
    from the one in force.
    """
    today = budget.today(now)
    allowed, _code, detail = budget.window_state(now)
    cfg = budget.cfg
    ids = ids or {}

    # Amber, not red, when the window is shut. A Saturday is not a fault.
    tag = "t-keep" if allowed else "t-unsure"
    state = "Inside the sending window" if allowed else "Not sending"

    rows = []
    for name in sorted(cfg["_caps"]):
        counts = today["bySender"].get(name, {})
        used = counts.get("sent", 0) + counts.get("sending", 0)
        failed = counts.get("failed", 0)
        who = ids.get(name)
        rows.append(
            "<tr><td>{name}{failed}</td><td class=addr>{addr}</td>"
            "<td>{used} / {cap}</td><td>{hour} / {hourly}</td></tr>".format(
                name=html.escape(name),
                failed=('<span class="tag t-drop" style="margin-left:8px">'
                        f"{failed} failed</span>" if failed else ""),
                addr=html.escape(who.address) if who else "&mdash;",
                used=used, cap=cfg["_caps"][name],
                hour=today["lastHour"].get(name, 0),
                hourly=today["hourlyLimits"][name],
            )
        )

    n = len(cfg["testRecipients"])
    mode = (f"test mode, {n} address{'es' if n != 1 else ''} only"
            if cfg["mode"] == "test" else "live")

    clamp = ""
    if budget.clamped_from is not None:
        clamp = (f'<p class=muted style="color:var(--bad)">sender.json asks for '
                 f"{budget.clamped_from} a day, above the provider's "
                 f"{today['providerDailyLimit']}. Using {today['allowance']}.</p>")

    return f"""<div class="card budget">
<h2>Today</h2>
<p class=state><span class="tag {tag}">{state}</span>
&nbsp; <b>{html.escape(detail)}</b></p>
<div class=tiles>
{_tile(today['used'], 'sent today')}
{_tile(today['remaining'], f"left of {today['allowance']}")}
{_tile(today['providerDailyLimit'], 'provider ceiling')}
{_tile(today['suppressed'], 'opted out')}
</div>
{_bar(today['used'], today['allowance'])}
<table><tr><th>Sender</th><th>From</th><th>Today</th><th>Last hour</th></tr>
{''.join(rows)}</table>
{domain_lines(ids, gate)}
<p class=muted style="margin:16px 0 0">
{html.escape(budget.window_text())} {html.escape(cfg['timezone'])}
&nbsp;·&nbsp; {html.escape(mode)}
&nbsp;·&nbsp; {today['cooldownDays']}-day repeat cooldown
&nbsp;·&nbsp; ledger day {html.escape(today['day'])}</p>
{clamp}
</div>"""
