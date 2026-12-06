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

import html
import json
import os
from datetime import datetime
from typing import Any

# Every key sender.json may contain. Not a schema — Budget owns the
# meanings. This exists so a typo is an error instead of a silence.
KNOWN_KEYS = frozenset({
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

# Inside the image. Overridable for tests and for running it locally.
DEFAULT_PATH = "/app/sender.json"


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


# ── the page ─────────────────────────────────────────────────────────


def _bar(used: int, allowance: int) -> str:
    # An allowance of 0 is a legitimate way to stop all sending without
    # editing anything else, so it must not divide by zero.
    pct = 0 if allowance <= 0 else min(100, round(used * 100 / allowance))
    tone = "bad" if allowance > 0 and used >= allowance else "good"
    return (f'<div class="bar"><span class="{tone}" style="width:{pct}%">'
            "</span></div>")


BUDGET_CSS = """
.budget{margin-top:24px;padding-top:20px;
  border-top:1px solid var(--line,#e6e6e2)}
.budget h2{margin:0 0 2px;font-size:13px;font-weight:600;
  letter-spacing:.04em;text-transform:uppercase;color:var(--soft,#6b6b66)}
.budget .gate{margin:10px 0 2px;font-size:17px}
.budget .gate b{font-weight:600}
.budget .gate.no b{color:var(--bad,#a33a2a)}
.budget .gate.yes b{color:var(--good,#1f6f5c)}
.budget .why{margin:0 0 16px;font-size:13px;color:var(--soft,#6b6b66)}
.budget .count{font-size:15px;margin:0 0 6px}
.budget .bar{height:6px;border-radius:3px;overflow:hidden;
  background:color-mix(in srgb,var(--ink,#1a1a18) 10%,transparent)}
.budget .bar span{display:block;height:100%}
.budget .bar .good{background:var(--good,#1f6f5c)}
.budget .bar .bad{background:var(--bad,#a33a2a)}
.budget table{width:100%;border-collapse:collapse;margin:18px 0 0;
  font-size:13px}
.budget th{text-align:left;font-weight:500;color:var(--soft,#6b6b66);
  padding:0 0 6px}
.budget td{padding:6px 0;border-top:1px solid var(--line,#e6e6e2)}
.budget td+td,.budget th+th{text-align:right}
.budget dl{display:grid;grid-template-columns:auto auto;gap:4px 14px;
  margin:18px 0 0;font-size:13px;color:var(--soft,#6b6b66)}
.budget dd{margin:0;text-align:right;color:var(--ink,#1a1a18)}
.budget .note{margin:14px 0 0;font-size:13px;color:var(--bad,#a33a2a)}
"""


def budget_card(budget, now: datetime) -> str:
    """The panel. Reads; never writes, never claims.

    Everything on it comes from Budget — the same object the sender asks
    for permission — so the page cannot describe a different set of rules
    from the one in force.
    """
    today = budget.today(now)
    allowed, _code, detail = budget.window_state(now)
    cfg = budget.cfg

    rows = []
    for name in sorted(cfg["_caps"]):
        counts = today["bySender"].get(name, {})
        used = counts.get("sent", 0) + counts.get("sending", 0)
        failed = counts.get("failed", 0)
        rows.append(
            "<tr><td>{name}{failed}</td><td>{used} / {cap}</td>"
            "<td>{hour} / {hourly}</td></tr>".format(
                name=html.escape(name),
                failed=(f' <span style="opacity:.6">({failed} failed)</span>'
                        if failed else ""),
                used=used,
                cap=cfg["_caps"][name],
                hour=today["lastHour"].get(name, 0),
                hourly=today["hourlyLimits"][name],
            )
        )

    mode = cfg["mode"]
    if mode == "test":
        n = len(cfg["testRecipients"])
        mode_text = f"test — {n} address{'es' if n != 1 else ''} only"
    else:
        mode_text = "live"

    clamp = ""
    if budget.clamped_from is not None:
        clamp = (
            f'<p class="note">The daily cap in sender.json asks for '
            f"{budget.clamped_from}, which is above the provider's "
            f"{today['providerDailyLimit']}. Using "
            f"{today['allowance']}.</p>"
        )

    return f"""<section class="budget">
<h2>Today</h2>
<p class="gate {'yes' if allowed else 'no'}">
<b>{'Inside the sending window' if allowed else 'Not sending'}</b></p>
<p class="why">{html.escape(detail)}</p>
<p class="count">{today['used']} of {today['allowance']} sent
<span style="color:var(--soft,#6b6b66)">
&nbsp;·&nbsp;{today['remaining']} left today</span></p>
{_bar(today['used'], today['allowance'])}
<table><tr><th>Sender</th><th>Today</th><th>Last hour</th></tr>
{''.join(rows)}</table>
<dl>
<dt>Schedule</dt><dd>{html.escape(budget.window_text())}</dd>
<dt>Timezone</dt><dd>{html.escape(cfg['timezone'])}</dd>
<dt>Mode</dt><dd>{html.escape(mode_text)}</dd>
<dt>Provider ceiling</dt><dd>{today['providerDailyLimit']} a day</dd>
<dt>Repeat cooldown</dt><dd>{today['cooldownDays']} days</dd>
<dt>Opted out</dt><dd>{today['suppressed']}</dd>
<dt>Ledger day</dt><dd>{html.escape(today['day'])}</dd>
</dl>
{clamp}
</section>"""
