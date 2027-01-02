"""The thing that must never be wrong: how many messages may go out today.

Namecheap's answer for Private Email was "mass mailing shouldn't cross 550
a day". Everything here exists so that number cannot be crossed by a
restart, a crash, two requests arriving at once, a clock change, a retry,
or a typo in the config.

HOW IT WORKS

A row is written to send_log BEFORE the SMTP call, inside one transaction
that also does the counting. That transaction is the only place a send is
authorised. Nothing sends without a row, so the row count IS the day's
tally and there is no separate counter to drift.

  claim()       -> may I send to this person, from this domain, now?
                   Writes 'sending' and returns an id, or refuses and
                   says why.
  mark_sent()   -> it went
  mark_failed() -> it did not; the slot is released for a retry

WHAT COUNTS

'sending' and 'sent' count against the day. 'failed' does not, because a
message the SMTP server rejected was never accepted by the provider, and
because a failure you cannot retry is a contact silently lost.

A crash between claim() and mark_*() leaves a row at 'sending' forever.
That row keeps counting for the rest of that local day, so a crash makes
you send FEWER messages than allowed, never more. That asymmetry is
deliberate: under-sending is a delay, over-sending is a conversation with
your provider.

THE DAY

local_day is computed once, at claim time, in the configured timezone, and
stored. Counting is then a string comparison with no timezone arithmetic,
and changing the timezone later cannot retroactively move yesterday's
messages into a different day.

WHAT THIS STILL DOES NOT DEFEND

Changing 'timezone' partway through a day redefines where the day boundary
is, so the new day may show a fresh allowance. Change it overnight.

Losing the database file loses the day's tally. It lives in a named Docker
volume, so a container rebuild keeps it; replacing the instance does not.

NO DEFAULTS

Every setting must be present and valid or the Budget refuses to be
constructed. A missing timezone silently meaning UTC is how you end up
sending on a Sunday night in July.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

try:
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
except ImportError as exc:                                  # pragma: no cover
    raise RuntimeError(
        "zoneinfo is missing. This needs Python 3.9 or newer."
    ) from exc


class ConfigError(ValueError):
    """The config is wrong. Raised at startup, never mid-send."""


# Refusal reasons. Strings rather than an enum so they can go straight
# into a log line or a page without translation.
OK = "ok"
NOT_A_SEND_DAY = "not_a_send_day"
OUTSIDE_WINDOW = "outside_window"
GLOBAL_CAP = "global_cap"
SENDER_CAP = "sender_cap"
PROVIDER_LIMIT = "provider_limit"
ALREADY_SENT = "already_sent_today"
HOURLY_LIMIT = "hourly_limit"
TOO_SOON = "too_soon"
SUPPRESSED = "opted_out"
NOT_A_TEST_RECIPIENT = "not_a_test_recipient"
ALREADY_ON_LIST = "already_taken_from_this_list"
UNKNOWN_SENDER = "unknown_sender"
CLOCK_WENT_BACK = "clock_went_back"

HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


# The one rule about who is still available on a list, written once.
# next_recipient, remaining and ready_count all answer the same
# question, so they have to ask it the same way: a count that
# disagrees with what the runner actually does is its own bug, and a
# quiet one.
#
# Two separate exclusions, deliberately:
#   the QUEUE  — anyone already taken off THIS list, by any sender,
#                ever. This is what lets several domains share one CSV.
#   the COOLDOWN — anyone written to recently from anywhere at all,
#                which protects a person who appears on two lists.
AVAILABLE = (
    "   and m.role = 0"
    "   and m.address not in (select address from suppressed)"
    "   and not exists (select 1 from send_log s"
    "                    where s.recipient = m.address and s.list_id = ?"
    "                      and s.kind = 'run' and s.status <> 'failed')"
    "   and not exists (select 1 from send_log s"
    "                    where s.recipient = m.address and s.kind = 'run'"
    "                      and s.status <> 'failed' and s.created_ts > ?)")


@dataclass(frozen=True)
class Claim:
    """The answer to 'may I send'. id is None whenever allowed is False."""
    allowed: bool
    reason: str
    id: int | None = None
    detail: str = ""


def _require(cfg: dict[str, Any], key: str) -> Any:
    if key not in cfg:
        raise ConfigError(
            f"'{key}' is missing from the sender config. Nothing here has a "
            f"default — a guessed value decides who gets email and when."
        )
    return cfg[key]


def _minutes(value: str, field: str) -> int:
    if not isinstance(value, str) or not HHMM.match(value):
        raise ConfigError(f"'{field}' must look like 09:00, got {value!r}.")
    hh, mm = value.split(":")
    return int(hh) * 60 + int(mm)


class Budget:
    def __init__(self, db_path: str, cfg: dict[str, Any]):
        self.cfg = self._validate(cfg)
        self.tz = self.cfg["_tz"]
        # One connection, guarded by a lock. The HTTP server is threaded and
        # a scheduler thread sends alongside it, so two claims can genuinely
        # race. WAL plus a busy timeout plus BEGIN IMMEDIATE makes the claim
        # serialise instead of interleaving.
        self._lock = threading.Lock()
        self._db = sqlite3.connect(db_path, check_same_thread=False, timeout=30)
        self._db.execute("pragma journal_mode=WAL")
        self._db.execute("pragma synchronous=FULL")
        self._db.execute("pragma busy_timeout=30000")
        self._migrate()

    # ── config ───────────────────────────────────────────────────────

    @staticmethod
    def _validate(cfg: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(cfg, dict):
            raise ConfigError("the sender config must be a JSON object.")
        out = dict(cfg)

        tz_name = _require(cfg, "timezone")
        if not isinstance(tz_name, str) or not tz_name.strip():
            raise ConfigError("'timezone' must be an IANA name like Europe/London.")
        try:
            out["_tz"] = ZoneInfo(tz_name)
        except ZoneInfoNotFoundError as exc:
            # In a slim container this usually means the tzdata package is
            # absent rather than the name being wrong, and the error alone
            # does not say so.
            raise ConfigError(
                f"timezone {tz_name!r} could not be loaded ({exc}). If the name "
                "is right, the image is missing the timezone database — add "
                "'tzdata' to the Dockerfile."
            ) from exc
        except (ValueError, KeyError) as exc:
            raise ConfigError(f"timezone {tz_name!r} is not a valid IANA name.") from exc

        days = _require(cfg, "sendDays")
        if (not isinstance(days, list) or not days
                or not all(isinstance(d, int) and 1 <= d <= 7 for d in days)):
            raise ConfigError(
                "'sendDays' must be a non-empty list of 1-7, Monday is 1. "
                "Mon-Thu is [1, 2, 3, 4]."
            )
        out["sendDays"] = sorted(set(days))

        start = _minutes(_require(cfg, "windowStart"), "windowStart")
        end = _minutes(_require(cfg, "windowEnd"), "windowEnd")
        # Per-sender hours, when a domain wants its own. Validated here
        # rather than at send time: a typo in one domain's hours should
        # stop the container at startup like every other config mistake,
        # not go unnoticed until that domain's first send of the day.
        own_windows: dict = {}
        for name, entry in (cfg.get("senders") or {}).items():
            has_start = "windowStart" in (entry or {})
            has_end = "windowEnd" in (entry or {})
            if not has_start and not has_end:
                continue
            if has_start != has_end:
                raise ConfigError(
                    f"sender {name!r} has only one of 'windowStart' and "
                    "'windowEnd'. Give both, or neither and it uses the "
                    f"global {cfg['windowStart']}-{cfg['windowEnd']}.")
            own_start = _minutes(entry["windowStart"],
                                 f"{name}.windowStart")
            own_end = _minutes(entry["windowEnd"], f"{name}.windowEnd")
            if own_start >= own_end:
                raise ConfigError(
                    f"sender {name!r}: 'windowStart' ({entry['windowStart']}) "
                    f"must be before 'windowEnd' ({entry['windowEnd']}). A "
                    "window that wraps midnight would put one day's sending "
                    "into two.")
            # Kept here, NOT written back into the sender entry. The
            # entry is part of the config dict that senderconfig
            # validates, and it refuses keys it does not recognise —
            # so stashing _start there made every sender vanish the
            # moment a Budget had been built. The page still rendered,
            # which is what made it nasty.
            own_windows[name] = (own_start, own_end,
                                 "%s-%s" % (entry["windowStart"],
                                            entry["windowEnd"]))
        if start >= end:
            raise ConfigError(
                f"'windowStart' ({cfg['windowStart']}) must be before 'windowEnd' "
                f"({cfg['windowEnd']}). A window that wraps midnight would put one "
                "send on each side of the day boundary."
            )
        out["_start"], out["_end"] = start, end
        # Carried at the TOP level, where a leading underscore is
        # already tolerated, rather than inside each sender entry
        # where senderconfig rejects unknown keys.
        out["_own_windows"] = own_windows

        for key in ("providerDailyLimit", "globalDailyCap"):
            value = _require(cfg, key)
            if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                raise ConfigError(f"'{key}' must be a whole number of messages.")
            out[key] = value

        mode = _require(cfg, "mode")
        if mode not in ("test", "live"):
            raise ConfigError("'mode' must be exactly \"test\" or \"live\".")

        recipients = _require(cfg, "testRecipients")
        if not isinstance(recipients, list) or not all(isinstance(r, str) for r in recipients):
            raise ConfigError("'testRecipients' must be a list of addresses.")
        cleaned = [r.strip().lower() for r in recipients if r.strip()]
        if mode == "test" and not cleaned:
            raise ConfigError(
                "'mode' is \"test\" but 'testRecipients' is empty, so nothing "
                "could ever send. Add your own address."
            )
        out["testRecipients"] = set(cleaned)

        senders = _require(cfg, "senders")
        if not isinstance(senders, dict) or not senders:
            raise ConfigError("'senders' must be an object with at least one sender in it.")
        caps: dict[str, int] = {}
        hourly: dict[str, int] = {}
        for name, entry in senders.items():
            if not isinstance(entry, dict):
                raise ConfigError(f"sender {name!r} must be an object.")
            for field in ("dailyCap", "hourlyLimit"):
                if field not in entry:
                    raise ConfigError(
                        f"sender {name!r} needs a {field!r}. The provider has a "
                        "daily figure and an hourly one, and a day's worth sent "
                        "in ten minutes breaks the hourly one."
                    )
                value = entry[field]
                if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                    raise ConfigError(f"{field!r} for {name!r} must be a whole number.")
            caps[name] = entry["dailyCap"]
            hourly[name] = entry["hourlyLimit"]
        out["_caps"] = caps
        out["_hourly"] = hourly

        cooldown = _require(cfg, "cooldownDays")
        if not isinstance(cooldown, int) or isinstance(cooldown, bool) or cooldown < 0:
            raise ConfigError(
                "'cooldownDays' must be a whole number of days. It is how long "
                "before the same address may be mailed again, by any sender. "
                "0 means only the same-day rule applies."
            )
        out["cooldownDays"] = cooldown

        # The ceiling is not a suggestion. A config asking for more than the
        # provider allows is clamped here rather than at send time, so the
        # clamp is visible at startup instead of in the middle of a batch.
        ceiling = out["providerDailyLimit"]
        if out["globalDailyCap"] > ceiling:
            out["_clamped"] = out["globalDailyCap"]
            out["globalDailyCap"] = ceiling
        else:
            out["_clamped"] = None
        return out

    @property
    def clamped_from(self) -> int | None:
        """What globalDailyCap was reduced from, if it was. For the log."""
        return self.cfg["_clamped"]

    # ── schema ───────────────────────────────────────────────────────

    def _migrate(self) -> None:
        """Tables, then missing columns, then indexes — in that order.

        An index cannot be built on a column that is not there yet, so a
        database written by an earlier build has to be widened before the
        indexes are created. Getting this the wrong way round means the
        new code refuses to open an old file.
        """
        with self._db:
            # 1. tables
            self._db.executescript(
                """
                create table if not exists send_log (
                  id         integer primary key autoincrement,
                  sender     text not null,
                  recipient  text not null,
                  status     text not null
                             check (status in ('sending', 'sent', 'failed')),
                  created_at text not null,    -- ISO8601, always UTC
                  created_ts integer not null default 0,
                  local_day  text not null,
                  message_id text,
                  error      text,
                  -- 'run' is a message to someone on a list. 'test' is a
                  -- copy to one of our own addresses. They are counted
                  -- the same way and limited differently.
                  kind       text not null default 'run',
                  -- Which list this address was taken from. Null for a
                  -- test copy and for anything sent before lists
                  -- existed. It is what makes one CSV a queue that
                  -- several domains can draw from without collisions.
                  list_id    integer
                );

                -- Anyone who asked not to hear from us. Checked before
                -- everything else, and never cleared by a deploy.
                create table if not exists suppressed (
                  address  text primary key,
                  added_at text not null,
                  reason   text
                );
                
                -- A saved message. Editing one is a button on the page,
                -- not a deploy, so these live here rather than in git.
                create table if not exists drafts (
                  name       text primary key,
                  subject    text not null,
                  html       text not null,
                  updated_at text not null
                );

                -- An uploaded list. 'columns' is the JSON header row, so
                -- a filter built later knows what it may filter on.
                create table if not exists lists (
                  id         integer primary key autoincrement,
                  name       text not null unique,
                  source     text,
                  columns    text not null default '[]',
                  created_at text not null
                );

                -- One row per address, carrying the rest of its CSV row.
                create table if not exists list_members (
                  list_id  integer not null,
                  address  text not null,
                  row      text not null default '{}',
                  role     integer not null default 0,
                  primary key (list_id, address)
                );

                -- A test copy that actually went out. Arming checks for
                -- one of these against the exact text being armed.
                create table if not exists tested (
                  sender      text not null,
                  fingerprint text not null,
                  sent_at     text not null,
                  primary key (sender, fingerprint)
                );

                -- A logged-in browser. The token itself is NOT here —
                -- only its SHA-256 — so a copy of this file is not a set
                -- of working sessions.
                create table if not exists sessions (
                  fp         text primary key,
                  created_ts integer not null,
                  expires_ts integer not null
                );

                -- Failed logins, for the lockout. Successes are written
                -- too so the page can say when you last got in.
                create table if not exists logins (
                  id   integer primary key autoincrement,
                  ip   text not null,
                  at   integer not null,
                  ok   integer not null
                );

                -- THE GATE. No row here for a sender and a day means
                -- that sender sends nothing that day. Not a setting that
                -- could be left on by accident — the absence of a row is
                -- the absence of anything to send.
                create table if not exists armed (
                  sender    text not null,
                  local_day text not null,
                  subject   text not null,
                  html      text not null,
                  list_id   integer,
                  armed_at  text not null,
                  paused    integer not null default 0,
                  primary key (sender, local_day)
                );

                -- One SOCKS5 proxy per sending domain, typed into the
                -- dashboard rather than deployed, so a proxy can be
                -- swapped without a release. The password is kept in
                -- plain text here: the file is mode 600 inside a
                -- volume the app owns, and anything that can read it
                -- can already read the mailbox password out of the
                -- process environment, so encrypting it here would
                -- only look like protection. It is never rendered
                -- back to the page and never written to the log.
                create table if not exists proxies (
                  sender      text primary key,
                  host        text not null,
                  port        integer not null,
                  username    text not null default '',
                  secret      text not null default '',
                  tested_ts   integer not null default 0,
                  tested_ok   integer not null default 0,
                  exit_ip     text not null default '',
                  note        text not null default '',
                  updated_ts  integer not null
                );
"""
            )

            # 2. columns an older file may not have. 0 means "long ago",
            #    which is the right answer for both the rolling hour and
            #    the cooldown.
            cols = {r[1] for r in self._db.execute("pragma table_info(send_log)")}
            if "created_ts" not in cols:
                self._db.execute(
                    "alter table send_log"
                    " add column created_ts integer not null default 0")
            if "kind" not in cols:
                self._db.execute(
                    "alter table send_log"
                    " add column kind text not null default 'run'")
            if "list_id" not in cols:
                self._db.execute(
                    "alter table send_log add column list_id integer")
            if "reason" not in cols:
                # Why a send failed, not just that it did. Without this
                # every failure looks alike, and a proxy outage or a
                # provider having a bad minute counts towards the
                # bounce rate exactly like a dead address — which
                # points at the list when the list was never the
                # problem. Old rows get '', which counts as nothing.
                self._db.execute(
                    "alter table send_log"
                    " add column reason text not null default ''")
            acols = {r[1] for r in self._db.execute("pragma table_info(armed)")}
            if acols and "paused" not in acols:
                self._db.execute(
                    "alter table armed"
                    " add column paused integer not null default 0")

            # 3. indexes, now that every column they name exists
            self._db.executescript(
                """
                create index if not exists send_log_day
                  on send_log (local_day, sender);
                -- The rolling hour and the cooldown are range scans over
                -- time rather than over the day string.
                create index if not exists send_log_recent
                  on send_log (sender, created_ts);
                create index if not exists send_log_recipient
                  on send_log (recipient, created_ts);
                -- The queue question, asked once per message per
                -- domain: has anyone already taken this address off
                -- this list?
                create index if not exists send_log_list
                  on send_log (list_id, recipient);

                -- Partial, so a failed attempt frees the address to be
                -- tried again today while leaving the failure on record.
                -- Superseded: it did not know about test copies, and so
                -- allowed only one of them per address per day.
                drop index if exists send_log_once;
                create unique index if not exists send_log_once_run
                  on send_log (sender, recipient, local_day)
                  where status <> 'failed' and kind = 'run';
                """
            )

    # ── the clock ────────────────────────────────────────────────────

    def sender_window(self, sender: str = "") -> tuple:
        """This domain's hours, or the global ones. (start, end, text)."""
        own = (self.cfg.get("_own_windows") or {}).get(sender or "")
        if own:
            return own
        return (self.cfg["_start"], self.cfg["_end"],
                "%s-%s" % (self.cfg["windowStart"], self.cfg["windowEnd"]))

    def window_state(self, now: datetime,
                     sender: str = "") -> tuple[bool, str, str]:
        """Does the clock allow a send right now, and if not, why not.

        -> (allowed, code, detail)

        claim() asks this, and so does the status page. One piece of code
        answering both is the point: a page that says "ready" while claim()
        refuses, or the reverse, is worse than no page at all, and two
        copies of the same weekday arithmetic is exactly how that happens.

        The clock only. Caps, opt-outs, the test list and the cooldown stay
        inside claim(), which is still the only thing that authorises a
        send. A True here means "it is a working hour", never "go".
        """
        # A naive datetime would be read as the machine's local time, which
        # in a container is UTC — a silent guess at the one input that
        # decides which day a message lands on. Make the caller say.
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError(
                "a timezone-aware datetime is needed here. Pass "
                "datetime.now(timezone.utc); a naive one would be read as the "
                "machine's clock and could land on the wrong day."
            )

        local = now.astimezone(self.tz)
        start, end, window = self.sender_window(sender)

        if local.isoweekday() not in self.cfg["sendDays"]:
            return (False, NOT_A_SEND_DAY,
                    f"{local.strftime('%A')} is not a sending day")

        minute = local.hour * 60 + local.minute
        if not (start <= minute < end):
            return (False, OUTSIDE_WINDOW,
                    f"{local.strftime('%H:%M')} is outside {window}")

        return (True, OK, f"{local.strftime('%A %H:%M')}, inside {window}")

    def window_text(self) -> str:
        """The configured schedule, in words, for the page."""
        names = {1: "Mon", 2: "Tue", 3: "Wed", 4: "Thu",
                 5: "Fri", 6: "Sat", 7: "Sun"}
        days = self.cfg["sendDays"]
        # A run of consecutive days reads as Mon-Thu rather than a list.
        if len(days) > 1 and days == list(range(days[0], days[-1] + 1)):
            spell = f"{names[days[0]]}-{names[days[-1]]}"
        else:
            spell = ", ".join(names[d] for d in days)
        return f"{spell} {self.cfg['windowStart']}-{self.cfg['windowEnd']}"

    def window_text_for(self, sender: str = "") -> str:
        """The same, for one domain, saying so when it differs."""
        names = {1: "Mon", 2: "Tue", 3: "Wed", 4: "Thu",
                 5: "Fri", 6: "Sat", 7: "Sun"}
        days = self.cfg["sendDays"]
        if len(days) > 1 and days == list(range(days[0], days[-1] + 1)):
            spell = f"{names[days[0]]}-{names[days[-1]]}"
        else:
            spell = ", ".join(names[d] for d in days)
        _s, _e, window = self.sender_window(sender)
        own = (_s, _e) != (self.cfg["_start"], self.cfg["_end"])
        return f"{spell} {window}" + (" (its own hours)" if own else "")

    # ── the claim ────────────────────────────────────────────────────

    def claim(self, sender: str, recipient: str, now: datetime,
              test_copy: bool = False, list_id: int | None = None) -> Claim:
        """The only place a send is authorised.

        Everything is decided inside one IMMEDIATE transaction, so two
        threads cannot both read 549 and both decide to send.
        """
        recipient = (recipient or "").strip().lower()
        if not recipient:
            return Claim(False, NOT_A_TEST_RECIPIENT, detail="no recipient given")

        caps = self.cfg["_caps"]
        if sender not in caps:
            return Claim(False, UNKNOWN_SENDER,
                         detail=f"{sender!r} is not in 'senders'")

        # Someone who asked not to hear from us does not hear from us, in
        # any mode, from any sender, ever. First check, before the test
        # list, before the clock, before the caps.
        with self._lock:
            opted_out = self._db.execute(
                "select 1 from suppressed where address = ?", (recipient,)
            ).fetchone() is not None
        if opted_out:
            return Claim(False, SUPPRESSED, detail="that address has opted out")

        # In test mode there is no code path to anyone but the listed
        # addresses. This sits inside claim() rather than above it so it
        # cannot be stepped around by a caller that forgets.
        if self.cfg["mode"] == "test" and recipient not in self.cfg["testRecipients"]:
            return Claim(False, NOT_A_TEST_RECIPIENT,
                         detail="mode is \"test\" and that address is not in testRecipients")

        # The clock. Asked through window_state so the status page and this
        # cannot disagree — see the note on that method.
        #
        # A test copy to an address the config already names may go
        # outside the clock and the sending days. That is deliberate —
        # waiting until Monday to look at your own message is absurd —
        # but it is NOT automatic. The caller has to ask for it, every
        # time, and the page only asks on a click that says so. The
        # earlier version granted it silently, which put Friday rows in
        # the ledger that read exactly like real sends.
        #
        # It is gated twice: the recipient must be in testRecipients, and
        # the caller must pass test_copy. A stranger gets the window back
        # whatever the caller claims.
        own = test_copy and recipient in self.cfg["testRecipients"]
        if not own:
            allowed, why, detail = self.window_state(now, sender)
            if not allowed:
                return Claim(False, why, detail=detail)

        local = now.astimezone(self.tz)
        day = local.strftime("%Y-%m-%d")

        with self._lock:
            try:
                self._db.execute("begin immediate")

                # If the clock jumps backwards — a bad NTP correction, a
                # restored snapshot — a claim dated before the newest day on
                # record would be counted against an allowance that is
                # already spent, and hand out a second one. Refuse instead.
                newest = self._db.execute(
                    "select max(local_day) from send_log").fetchone()[0]
                if newest is not None and day < newest:
                    self._db.rollback()
                    return Claim(False, CLOCK_WENT_BACK,
                                 detail=f"this send is dated {day} but {newest} is "
                                        "already on the record — the clock looks wrong")

                total, mine = self._counts(day, sender)

                if total >= self.cfg["providerDailyLimit"]:
                    self._db.rollback()
                    return Claim(False, PROVIDER_LIMIT,
                                 detail=f"{total} sent today, the provider limit is "
                                        f"{self.cfg['providerDailyLimit']}")
                if total >= self.cfg["globalDailyCap"]:
                    self._db.rollback()
                    return Claim(False, GLOBAL_CAP,
                                 detail=f"{total} sent today across all senders, "
                                        f"cap is {self.cfg['globalDailyCap']}")
                if mine >= caps[sender]:
                    self._db.rollback()
                    return Claim(False, SENDER_CAP,
                                 detail=f"{mine} sent today from {sender}, "
                                        f"its cap is {caps[sender]}")

                # The provider's other number. A day's allowance sent in ten
                # minutes breaks the hourly one even though the daily one is
                # untouched, so this is measured over a rolling 60 minutes
                # rather than a clock hour — a clock hour would let you send
                # the limit at 10:59 and again at 11:01.
                now_ts = int(now.timestamp())
                per_hour = self.cfg["_hourly"][sender]
                recent = self._db.execute(
                    "select count(*) from send_log"
                    " where sender = ? and status in ('sending', 'sent')"
                    "   and created_ts > ?",
                    (sender, now_ts - 3600),
                ).fetchone()[0]
                if recent >= per_hour:
                    self._db.rollback()
                    return Claim(False, HOURLY_LIMIT,
                                 detail=f"{recent} sent from {sender} in the last "
                                        f"hour, the limit is {per_hour}")

                # Not twice in a week, from any domain. The same-day index
                # below would not stop Monday-Tuesday-Wednesday-Thursday to
                # the same person, which is how a list gets burned.
                # ONE ADDRESS, ONE MESSAGE, WHICHEVER DOMAIN GETS
                # THERE FIRST. A shared CSV is a queue: once any sender
                # has taken an address off it, it is gone for all of
                # them, permanently.
                #
                # This used to be a side effect of the cooldown check
                # below, which meant setting cooldownDays to 0 — an
                # edit that looks like it is about something else —
                # quietly let every domain mail everybody. It is its
                # own rule now, inside the same transaction, so two
                # senders cannot both be told yes for one address.
                if list_id is not None and not own:
                    taken = self._db.execute(
                        "select sender, created_at from send_log"
                        " where recipient = ? and list_id = ?"
                        "   and kind = 'run' and status <> 'failed'"
                        " limit 1",
                        (recipient, int(list_id))).fetchone()
                    if taken is not None:
                        self._db.rollback()
                        return Claim(
                            False, ALREADY_ON_LIST,
                            detail=f"{taken[0]} already sent to this address "
                                   f"from this list (at {taken[1]})")

                cooldown = 0 if own else self.cfg["cooldownDays"]
                if cooldown > 0:
                    seen = self._db.execute(
                        "select created_at from send_log"
                        " where recipient = ? and status in ('sending', 'sent')"
                        "   and kind = 'run' and created_ts > ? limit 1",
                        (recipient, now_ts - cooldown * 86400),
                    ).fetchone()
                    if seen is not None:
                        self._db.rollback()
                        return Claim(False, TOO_SOON,
                                     detail=f"already mailed within {cooldown} day(s) "
                                            f"(at {seen[0]})")

                # UTC, explicitly. astimezone() with no argument would use
                # whatever the machine thinks local time is, which is one
                # more thing that could quietly differ between here and the
                # server.
                cur = self._db.execute(
                    "insert into send_log"
                    " (sender, recipient, status, created_at, created_ts,"
                    "  local_day, kind, list_id)"
                    " values (?, ?, 'sending', ?, ?, ?, ?, ?)",
                    (sender, recipient,
                     now.astimezone(timezone.utc).isoformat(), now_ts, day,
                     "test" if own else "run",
                     None if list_id is None else int(list_id)),
                )
                self._db.commit()
                return Claim(True, OK, id=int(cur.lastrowid))

            except sqlite3.IntegrityError:
                # The unique index fired: this address already has a live row
                # for today from this sender.
                self._db.rollback()
                return Claim(False, ALREADY_SENT,
                             detail="already has a message today from this sender")
            except Exception:
                self._db.rollback()
                raise

    def _counts(self, day: str, sender: str) -> tuple[int, int]:
        """Today's live rows: everything, and this sender's. Failed rows do
        not count — the provider never accepted them."""
        row = self._db.execute(
            "select"
            "  count(*),"
            "  sum(case when sender = ? then 1 else 0 end)"
            " from send_log"
            " where local_day = ? and status in ('sending', 'sent')",
            (sender, day),
        ).fetchone()
        # sum() over no rows is NULL, which is not 0 and will not compare.
        return int(row[0] or 0), int(row[1] or 0)

    # ── outcomes ─────────────────────────────────────────────────────

    def mark_sent(self, claim_id: int, message_id: str = "") -> None:
        with self._lock, self._db:
            self._db.execute(
                "update send_log set status = 'sent', message_id = ?"
                " where id = ? and status = 'sending'",
                (message_id or None, claim_id),
            )

    def mark_failed(self, claim_id: int, error: str,
                    reason: str = "") -> None:
        """Record a failure, and what kind it was.

        `reason` is one of mailer's codes. It matters because only one
        of them — the provider permanently refusing an address — says
        anything about the list. A proxy that died and a message that
        would not build are our problems, not the recipient's, and
        counting them as bounces would send someone off cleaning a
        list that was fine.
        """
        with self._lock, self._db:
            self._db.execute(
                "update send_log set status = 'failed', error = ?,"
                "       reason = ?"
                " where id = ? and status = 'sending'",
                (str(error)[:500], str(reason or "")[:40], claim_id),
            )

    # ── reading ──────────────────────────────────────────────────────

    def today(self, now: datetime) -> dict[str, Any]:
        """What the dashboard shows. Read-only."""
        day = now.astimezone(self.tz).strftime("%Y-%m-%d")
        with self._lock:
            rows = self._db.execute(
                "select sender, status, count(*) from send_log"
                " where local_day = ? group by sender, status",
                (day,),
            ).fetchall()
        per: dict[str, dict[str, int]] = {}
        live = 0
        for sender, status, n in rows:
            per.setdefault(sender, {"sending": 0, "sent": 0, "failed": 0})[status] = n
            if status in ("sending", "sent"):
                live += n
        allowance = min(self.cfg["globalDailyCap"], self.cfg["providerDailyLimit"])
        cutoff = int(now.timestamp()) - 3600
        with self._lock:
            hourly_rows = self._db.execute(
                "select sender, count(*) from send_log"
                " where status in ('sending', 'sent') and created_ts > ?"
                " group by sender",
                (cutoff,),
            ).fetchall()
        last_hour = {s: n for s, n in hourly_rows}
        return {
            "day": day,
            "used": live,
            "allowance": allowance,
            "remaining": max(0, allowance - live),
            "providerDailyLimit": self.cfg["providerDailyLimit"],
            "bySender": per,
            "lastHour": last_hour,
            "hourlyLimits": dict(self.cfg["_hourly"]),
            "cooldownDays": self.cfg["cooldownDays"],
            "suppressed": self.suppressed_count(),
        }

    def history(self, now: datetime, days: int = 30) -> list[dict[str, Any]]:
        """One row per calendar day, oldest first, including empty days.

        The dashboard draws this. An empty day has to be present as a zero
        rather than missing, or a quiet week looks like a short month.
        """
        local = now.astimezone(self.tz)
        rows = {}
        with self._lock:
            for day, status, n in self._db.execute(
                "select local_day, status, count(*) from send_log"
                " group by local_day, status"
            ).fetchall():
                slot = rows.setdefault(day, {"sent": 0, "failed": 0})
                if status in ("sending", "sent"):
                    slot["sent"] += n
                else:
                    slot["failed"] += n
        out = []
        for back in range(days - 1, -1, -1):
            d = (local - timedelta(days=back)).strftime("%Y-%m-%d")
            got = rows.get(d, {"sent": 0, "failed": 0})
            out.append({"day": d,
                        "weekday": (local - timedelta(days=back)).isoweekday(),
                        "sent": got["sent"], "failed": got["failed"]})
        return out

    def recent(self, limit: int = 25,
               sender: str | None = None) -> list[dict[str, Any]]:
        """The newest rows, for the activity list. Read-only.

        With a sender, only that domain's rows — so the log says the
        same thing the rest of the page is scoped to.
        """
        where = " where sender = ?" if sender else ""
        args = ([sender, limit] if sender else [limit])
        with self._lock:
            rows = self._db.execute(
                "select created_at, sender, recipient, status, error,"
                "       message_id, kind"
                " from send_log" + where +
                " order by id desc limit ?", args).fetchall()
        return [{"at": r[0], "sender": r[1], "recipient": r[2], "status": r[3],
                 "error": r[4] or "", "message_id": r[5] or "",
                 "kind": r[6] or "run"} for r in rows]

    # ── the opt-out list ─────────────────────────────────────────────

    def suppress(self, address: str, reason: str = "") -> bool:
        """Never mail this address again. Returns False if it was already on."""
        address = (address or "").strip().lower()
        if not address:
            return False
        with self._lock, self._db:
            cur = self._db.execute(
                "insert into suppressed (address, added_at, reason) values (?, ?, ?)"
                " on conflict (address) do nothing",
                (address, datetime.now(timezone.utc).isoformat(), reason or None),
            )
        return (cur.rowcount or 0) > 0

    def unsuppress(self, address: str) -> bool:
        with self._lock, self._db:
            cur = self._db.execute(
                "delete from suppressed where address = ?",
                ((address or "").strip().lower(),),
            )
        return (cur.rowcount or 0) > 0

    def is_suppressed(self, address: str) -> bool:
        with self._lock:
            return self._db.execute(
                "select 1 from suppressed where address = ?",
                ((address or "").strip().lower(),),
            ).fetchone() is not None

    def load_suppressions(self, addresses, reason: str = "imported") -> int:
        """Add many at once — from the opt-out bucket, say.

        Only ever adds. An address that has been removed from the source
        is NOT un-suppressed here: someone who opted out stays opted out
        even if a file loses them.
        """
        added = 0
        with self._lock, self._db:
            stamp = datetime.now(timezone.utc).isoformat()
            for raw in addresses:
                value = (str(raw) or "").strip().lower()
                if not value or "@" not in value:
                    continue
                cur = self._db.execute(
                    "insert into suppressed (address, added_at, reason) values (?, ?, ?)"
                    " on conflict (address) do nothing",
                    (value, stamp, reason or None),
                )
                added += (cur.rowcount or 0)
        return added

    def suppressed_count(self) -> int:
        with self._lock:
            return int(self._db.execute("select count(*) from suppressed").fetchone()[0])

    # ------------------------------------------------------------ drafts

    def save_draft(self, name: str, subject: str, html: str) -> None:
        name = (name or "").strip()
        if not name:
            raise ConfigError("a draft needs a name.")
        with self._lock, self._db:
            self._db.execute(
                "insert into drafts (name, subject, html, updated_at)"
                " values (?, ?, ?, ?)"
                " on conflict(name) do update set"
                "   subject = excluded.subject, html = excluded.html,"
                "   updated_at = excluded.updated_at",
                (name, subject or "", html or "",
                 datetime.now(timezone.utc).isoformat()))

    def drafts(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "select name, subject, html, updated_at from drafts"
                " order by updated_at desc").fetchall()
        return [{"name": r[0], "subject": r[1], "html": r[2],
                 "updated_at": r[3]} for r in rows]

    def draft(self, name: str) -> dict[str, Any] | None:
        with self._lock:
            r = self._db.execute(
                "select name, subject, html, updated_at from drafts"
                " where name = ?", ((name or "").strip(),)).fetchone()
        return None if r is None else {"name": r[0], "subject": r[1],
                                       "html": r[2], "updated_at": r[3]}

    def delete_draft(self, name: str) -> bool:
        with self._lock, self._db:
            cur = self._db.execute("delete from drafts where name = ?",
                                   ((name or "").strip(),))
        return cur.rowcount > 0

    # ------------------------------------------------------------- lists

    def create_list(self, name: str, source: str, columns, members) -> int:
        """members: an iterable of (address, row dict, is_role)."""
        name = (name or "").strip()
        if not name:
            raise ConfigError("a list needs a name.")
        with self._lock, self._db:
            cur = self._db.execute(
                "insert into lists (name, source, columns, created_at)"
                " values (?, ?, ?, ?)"
                " on conflict(name) do update set"
                "   source = excluded.source, columns = excluded.columns,"
                "   created_at = excluded.created_at",
                (name, source or "", json.dumps(list(columns)),
                 datetime.now(timezone.utc).isoformat()))
            row = self._db.execute("select id from lists where name = ?",
                                   (name,)).fetchone()
            list_id = int(row[0])
            # Replacing a list by the same name replaces its members too,
            # otherwise a re-upload silently merges two different files.
            self._db.execute("delete from list_members where list_id = ?",
                             (list_id,))
            self._db.executemany(
                "insert or ignore into list_members"
                " (list_id, address, row, role) values (?, ?, ?, ?)",
                [(list_id, a, json.dumps(r), 1 if role else 0)
                 for a, r, role in members])
        return list_id

    def lists(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "select l.id, l.name, l.source, l.columns, l.created_at,"
                "       count(m.address),"
                "       sum(case when m.role = 0 then 1 else 0 end)"
                "  from lists l left join list_members m on m.list_id = l.id"
                " group by l.id order by l.created_at desc").fetchall()
        out = []
        for r in rows:
            try:
                cols = tuple(json.loads(r[3]))
            except (ValueError, TypeError):
                cols = ()
            out.append({"id": int(r[0]), "name": r[1], "source": r[2],
                        "columns": cols, "created_at": r[4],
                        "total": int(r[5] or 0), "usable": int(r[6] or 0)})
        return out

    def list_progress(self, list_id, now: datetime) -> dict:
        """Who has been taken off this list, and by which domain.

        Derived from the send log rather than kept as a column on each
        row. A column would be a second write that can disagree with
        the first: if the send lands and the mark fails you contact
        someone twice, and if the mark lands and the send fails you
        skip them for good. There is one record of what was sent, so
        there is one answer here.
        """
        try:
            list_id = int(list_id)
        except (TypeError, ValueError):
            return {"total": 0, "sent": 0, "left": 0, "held": 0,
                    "by": {}, "cooling": 0}
        cutoff = int(now.timestamp()) - self.cfg["cooldownDays"] * 86400
        with self._lock:
            total, held = self._db.execute(
                "select count(*), sum(case when role = 1 then 1 else 0 end)"
                " from list_members where list_id = ?",
                (list_id,)).fetchone()
            rows = self._db.execute(
                "select s.sender, count(distinct s.recipient)"
                "  from send_log s"
                "  join list_members m on m.address = s.recipient"
                "                     and m.list_id = s.list_id"
                " where s.list_id = ? and s.kind = 'run'"
                "   and s.status <> 'failed'"
                " group by s.sender", (list_id,)).fetchall()
            left = self._db.execute(
                "select count(*) from list_members m"
                " where m.list_id = ?" + AVAILABLE,
                (list_id, list_id, cutoff)).fetchone()[0]
        by = {r[0]: int(r[1]) for r in rows}
        total, held = int(total or 0), int(held or 0)
        sent = sum(by.values())
        return {"total": total, "sent": sent, "left": int(left or 0),
                "held": held, "by": by,
                # Not sent, not held, not available: waiting out the
                # cooldown from some other list.
                "cooling": max(0, total - held - sent - int(left or 0))}

    def delete_list(self, list_id: int) -> bool:
        with self._lock, self._db:
            self._db.execute("delete from list_members where list_id = ?",
                             (int(list_id),))
            cur = self._db.execute("delete from lists where id = ?",
                                   (int(list_id),))
        return cur.rowcount > 0

    # --------------------------------------------------------- the gate

    @staticmethod
    def fingerprint(subject: str, html: str) -> str:
        """Identifies the exact text, so editing after a test re-locks it.

        This is the whole point of testing: if the fingerprint did not
        change when the message changed, you could test one message and
        arm a different one.
        """
        body = (subject or "") + "\n\x00\n" + (html or "")
        return hashlib.sha256(body.encode("utf-8")).hexdigest()

    def record_test(self, sender: str, subject: str, html: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "insert or replace into tested"
                " (sender, fingerprint, sent_at) values (?, ?, ?)",
                (sender, self.fingerprint(subject, html),
                 datetime.now(timezone.utc).isoformat()))

    def tested(self, sender: str, subject: str, html: str) -> str | None:
        with self._lock:
            r = self._db.execute(
                "select sent_at from tested"
                " where sender = ? and fingerprint = ?",
                (sender, self.fingerprint(subject, html))).fetchone()
        return None if r is None else r[0]

    def arm(self, sender: str, now: datetime, subject: str, html: str,
            list_id: int | None) -> None:
        """Commit a message to a day. Refuses what has not been tested."""
        if not (subject or "").strip():
            raise ConfigError("a message needs a subject.")
        if not (html or "").strip():
            raise ConfigError("a message needs a body.")
        if self.tested(sender, subject, html) is None:
            raise ConfigError(
                "that exact message has not been sent as a test copy yet. "
                "Send one, look at it, then arm.")
        day = now.astimezone(self.tz).strftime("%Y-%m-%d")
        with self._lock, self._db:
            self._db.execute(
                "insert into armed"
                " (sender, local_day, subject, html, list_id, armed_at)"
                " values (?, ?, ?, ?, ?, ?)"
                " on conflict(sender, local_day) do update set"
                "   subject = excluded.subject, html = excluded.html,"
                "   list_id = excluded.list_id, armed_at = excluded.armed_at",
                (sender, day, subject, html,
                 None if list_id is None else int(list_id),
                 now.astimezone(timezone.utc).isoformat()))

    def armed(self, sender: str, now: datetime) -> dict[str, Any] | None:
        """What this sender is committed to today, or None.

        None is the answer that matters: it is what makes an unattended
        run send nothing.
        """
        day = now.astimezone(self.tz).strftime("%Y-%m-%d")
        with self._lock:
            r = self._db.execute(
                "select subject, html, list_id, armed_at, paused from armed"
                " where sender = ? and local_day = ?",
                (sender, day)).fetchone()
        if r is None:
            return None
        return {"subject": r[0], "html": r[1],
                "list_id": None if r[2] is None else int(r[2]),
                "armed_at": r[3], "day": day, "paused": bool(r[4])}

    # ----------------------------------------------------- proxies

    def tested_today(self, sender: str, now: datetime) -> bool:
        """Has a test copy gone out for this domain today?

        Not the same question as "are we in test mode". One is a setting
        in sender.json; this is a task, and it is the one worth a line
        on the page, because it changes during the day and the setting
        does not.
        """
        day = now.astimezone(self.tz).strftime("%Y-%m-%d")
        row = self._db.execute(
            "select 1 from send_log where sender = ? and kind = 'test'"
            "   and status = 'sent' and local_day = ? limit 1",
            (sender, day)).fetchone()
        return row is not None

    def list_suppressed(self, limit: int = 500) -> list:
        """Everyone who will never be written to again, newest first.

        With a way to see them, because the paste box is otherwise a
        one-way door: one wrong address and a real vendor is silently
        dropped from every list, for ever, with nothing to show for it.
        """
        return [{"address": r[0], "added_at": r[1] or "",
                 "reason": r[2] or ""}
                for r in self._db.execute(
                    "select address, added_at, reason from suppressed"
                    " order by added_at desc, address limit ?",
                    (max(1, int(limit)),))]

    # ------------------------------------------------- bounces

    def record_bounces(self, addresses, now_ts: int = 0) -> dict:
        """Mark addresses you saw bounce in the mailbox.

        Nothing reads the inbox — that is deliberate, and UJ handles
        replies himself. But a bounce rate nobody can see is a domain
        burning quietly, so this is the one hand-operated way in: paste
        what bounced, and from then on those addresses are suppressed
        AND countable.

        Suppression is global, as it already was: an address that is
        dead is dead whichever domain wrote to it. The RATE is worked
        out per domain, because reputation is.
        """
        wanted = []
        for raw in addresses or ():
            one = (raw or "").strip().lower()
            if one and "@" in one:
                wanted.append(one)
        if not wanted:
            return {"added": 0, "already": 0, "seen": 0}

        stamp = datetime.fromtimestamp(int(now_ts) or 0, timezone.utc) \
            .isoformat() if now_ts else datetime.now(timezone.utc).isoformat()
        added = already = 0
        with self._lock, self._db:
            for address in wanted:
                cur = self._db.execute(
                    "insert or ignore into suppressed (address, added_at,"
                    " reason) values (?, ?, 'bounce')", (address, stamp))
                if cur.rowcount:
                    added += 1
                else:
                    already += 1
        return {"added": added, "already": already, "seen": len(wanted)}

    def bounce_rate(self, sender: str, now: datetime,
                    days: int = 30) -> dict:
        """How many of this domain's recent sends are known to have failed.

        Two sources, both already in the ledger and neither needing an
        inbox reader:

          refused   the provider said no while we were still connected.
                    Already recorded as a failed send.
          bounced   an address this domain wrote to that has since been
                    marked as a bounce by hand.

        'known' is the honest word. Without reading the mailbox this is
        a floor, not a total — so the page says so rather than dressing
        a floor up as a rate.
        """
        since = int(now.timestamp()) - max(1, int(days)) * 86400
        sent = int(self._db.execute(
            "select count(*) from send_log"
            " where sender = ? and kind = 'run' and status = 'sent'"
            "   and created_ts > ?", (sender, since)).fetchone()[0] or 0)
        # ONLY a permanent refusal by the provider. Not a proxy that
        # died, not a temporary 4xx, not a message that would not
        # build — none of those are the recipient's fault and none of
        # them mean the list is dirty.
        refused = int(self._db.execute(
            "select count(*) from send_log"
            " where sender = ? and kind = 'run' and status = 'failed'"
            "   and reason = 'smtp_refused' and created_ts > ?",
            (sender, since)).fetchone()[0] or 0)
        # Counted and shown apart, so a run of these reads as "something
        # of ours is broken" rather than "the list is bad".
        our_fault = int(self._db.execute(
            "select count(*) from send_log"
            " where sender = ? and kind = 'run' and status = 'failed'"
            "   and reason <> 'smtp_refused' and created_ts > ?",
            (sender, since)).fetchone()[0] or 0)
        bounced = int(self._db.execute(
            "select count(distinct s.recipient) from send_log s"
            "  join suppressed u on u.address = s.recipient"
            " where s.sender = ? and s.kind = 'run' and s.status = 'sent'"
            "   and s.created_ts > ? and u.reason = 'bounce'",
            (sender, since)).fetchone()[0] or 0)

        attempted = sent + refused
        bad = refused + bounced
        pct = (100.0 * bad / attempted) if attempted else 0.0
        return {"sender": sender, "days": int(days), "sent": sent,
                "refused": refused, "bounced": bounced,
                "our_fault": our_fault,
                "attempted": attempted, "bad": bad, "pct": round(pct, 1),
                "band": self.bounce_band(pct, attempted)}

    @staticmethod
    def bounce_band(pct: float, attempted: int) -> str:
        """ok / watch / stop, and 'quiet' when there is not enough to judge.

        Thirty sends is not a rate, it is an anecdote: one bounce in
        twenty reads as 5% and means nothing. Saying 'quiet' is more
        honest than colouring a card red over one dead address.
        """
        if attempted < 30:
            return "quiet"
        if pct >= 5.0:
            return "stop"
        if pct >= 2.0:
            return "watch"
        return "ok"

    def set_proxy(self, sender: str, host: str, port: int,
                  username: str = "", secret: str = "",
                  now_ts: int = 0) -> None:
        """Save the proxy for one sending domain.

        Saving CLEARS the test result. A proxy that has been changed
        has not been tested, and showing a green tick from the previous
        one is how a domain ends up sending through something nobody
        checked.
        """
        with self._lock, self._db:
            self._db.execute(
                "insert into proxies"
                " (sender, host, port, username, secret, tested_ts,"
                "  tested_ok, exit_ip, note, updated_ts)"
                " values (?, ?, ?, ?, ?, 0, 0, '', '', ?)"
                " on conflict(sender) do update set"
                "  host = excluded.host, port = excluded.port,"
                "  username = excluded.username, secret = excluded.secret,"
                "  tested_ts = 0, tested_ok = 0, exit_ip = '', note = '',"
                "  updated_ts = excluded.updated_ts",
                (sender, host, int(port), username, secret, int(now_ts)))

    def clear_proxy(self, sender: str) -> bool:
        """Back to sending direct."""
        with self._lock, self._db:
            cur = self._db.execute("delete from proxies where sender = ?",
                                   (sender,))
        return cur.rowcount > 0

    def proxy_for(self, sender: str) -> "dict | None":
        """Everything about one domain's proxy, secret included.

        Only the sending path and the test should ask for this. Use
        proxy_summary for anything that reaches a page.
        """
        row = self._db.execute(
            "select host, port, username, secret, tested_ts, tested_ok,"
            "       exit_ip, note, updated_ts"
            "  from proxies where sender = ?", (sender,)).fetchone()
        if not row:
            return None
        return {"sender": sender, "host": row[0], "port": row[1],
                "username": row[2], "secret": row[3],
                "tested_ts": row[4], "tested_ok": bool(row[5]),
                "exit_ip": row[6], "note": row[7], "updated_ts": row[8]}

    def proxy_summary(self, sender: str) -> "dict | None":
        """The same, with the password removed rather than masked.

        Removed, not starred out: a template that is handed the real
        value will sooner or later print it.
        """
        got = self.proxy_for(sender)
        if got is None:
            return None
        got.pop("secret", None)
        got["has_secret"] = bool(
            self._db.execute("select length(secret) > 0 from proxies"
                             " where sender = ?", (sender,)).fetchone()[0])
        return got

    def record_proxy_test(self, sender: str, ok: bool, exit_ip: str,
                          note: str, now_ts: int) -> None:
        with self._lock, self._db:
            self._db.execute(
                "update proxies set tested_ts = ?, tested_ok = ?,"
                "       exit_ip = ?, note = ? where sender = ?",
                (int(now_ts), 1 if ok else 0, exit_ip or "",
                 (note or "")[:400], sender))

    def proxied_senders(self) -> list:
        """Which domains have a proxy at all."""
        return [r[0] for r in self._db.execute(
            "select sender from proxies order by sender")]

    def set_paused(self, sender: str, now: datetime, paused: bool) -> bool:
        """Hold a run without throwing it away.

        Cancelling loses the message and the arm; pausing keeps both, so
        a run can be stopped the moment something looks wrong and
        restarted without retyping or re-testing.
        """
        day = now.astimezone(self.tz).strftime("%Y-%m-%d")
        with self._lock, self._db:
            cur = self._db.execute(
                "update armed set paused = ?"
                " where sender = ? and local_day = ?",
                (1 if paused else 0, sender, day))
        return cur.rowcount > 0

    def disarm(self, sender: str, now: datetime) -> bool:
        day = now.astimezone(self.tz).strftime("%Y-%m-%d")
        with self._lock, self._db:
            cur = self._db.execute(
                "delete from armed where sender = ? and local_day = ?",
                (sender, day))
        return cur.rowcount > 0

    def next_recipient(self, sender: str, now: datetime) -> dict | None:
        """The next address the armed list offers, or None.

        Only ever called after armed() returned something. Skips role
        addresses, anyone suppressed, and anyone inside the cooldown —
        claim() checks those too, so this is about not wasting the pass
        rather than about safety.
        """
        info = self.armed(sender, now)
        if info is None or info["list_id"] is None or info["paused"]:
            return None
        cutoff = int(now.timestamp()) - self.cfg["cooldownDays"] * 86400
        lid = info["list_id"]
        with self._lock:
            r = self._db.execute(
                "select m.address, m.row from list_members m"
                " where m.list_id = ?" + AVAILABLE +
                " order by m.rowid limit 1",
                (lid, lid, cutoff)).fetchone()
        if r is None:
            return None
        try:
            row = json.loads(r[1])
        except (ValueError, TypeError):
            row = {}
        return {"address": r[0], "row": row}

    def remaining(self, sender: str, now: datetime) -> int:
        """How many of the armed list have not been reached yet."""
        info = self.armed(sender, now)
        if info is None or info["list_id"] is None:
            return 0
        cutoff = int(now.timestamp()) - self.cfg["cooldownDays"] * 86400
        lid = info["list_id"]
        with self._lock:
            r = self._db.execute(
                "select count(*) from list_members m"
                " where m.list_id = ?" + AVAILABLE, (lid, lid, cutoff)
            ).fetchone()
        return int(r[0] or 0)

    def ready_count(self, list_id, now: datetime) -> int:
        """How many a list would send to right now.

        Separate from remaining(), which answers the same question about
        whatever is armed. Before anything is armed there is no armed
        list, and showing 0 there would say the list was empty when it
        is not.
        """
        if list_id in (None, ""):
            return 0
        try:
            list_id = int(list_id)
        except (TypeError, ValueError):
            return 0
        cutoff = int(now.timestamp()) - self.cfg["cooldownDays"] * 86400
        with self._lock:
            r = self._db.execute(
                "select count(*) from list_members m"
                " where m.list_id = ?" + AVAILABLE,
                (list_id, list_id, cutoff)).fetchone()
        return int(r[0] or 0)

    # ----------------------------------------------------------- login

    def start_session(self, fp: str, now_ts: int, hours: int) -> None:
        with self._lock, self._db:
            self._db.execute("delete from sessions where expires_ts <= ?",
                             (int(now_ts),))
            self._db.execute(
                "insert or replace into sessions"
                " (fp, created_ts, expires_ts) values (?, ?, ?)",
                (fp, int(now_ts), int(now_ts) + int(hours) * 3600))

    def session_live(self, fp: str, now_ts: int) -> bool:
        if not fp:
            return False
        with self._lock:
            r = self._db.execute(
                "select 1 from sessions where fp = ? and expires_ts > ?",
                (fp, int(now_ts))).fetchone()
        return r is not None

    def end_session(self, fp: str) -> None:
        with self._lock, self._db:
            self._db.execute("delete from sessions where fp = ?", (fp,))

    def end_all_sessions(self) -> int:
        """Used when the password changes: every browser is logged out."""
        with self._lock, self._db:
            cur = self._db.execute("delete from sessions")
        return cur.rowcount

    def record_login(self, ip: str, ok: bool, now_ts: int) -> None:
        with self._lock, self._db:
            self._db.execute(
                "insert into logins (ip, at, ok) values (?, ?, ?)",
                (ip or "unknown", int(now_ts), 1 if ok else 0))
            # Keep a week. This is a lockout counter, not an audit log.
            self._db.execute("delete from logins where at < ?",
                             (int(now_ts) - 7 * 86400,))

    def recent_failures(self, ip: str, now_ts: int,
                        window_minutes: int) -> int:
        """Failures since the last success, inside the window.

        Counting since the last success matters: without it, five wrong
        attempts spread over a week would lock out the real person who
        has been getting in fine the whole time.
        """
        cutoff = int(now_ts) - window_minutes * 60
        with self._lock:
            last_ok = self._db.execute(
                "select max(at) from logins where ip = ? and ok = 1",
                (ip or "unknown",)).fetchone()[0] or 0
            r = self._db.execute(
                "select count(*) from logins"
                " where ip = ? and ok = 0 and at > ? and at > ?",
                (ip or "unknown", cutoff, last_ok)).fetchone()
        return int(r[0] or 0)

    def contacted_since(self, address: str, cutoff_ts: int) -> bool:
        """Has this address been written to since cutoff_ts?"""
        with self._lock:
            r = self._db.execute(
                "select 1 from send_log where recipient = ?"
                "   and status <> 'failed' and created_ts > ? limit 1",
                ((address or "").strip().lower(), int(cutoff_ts))).fetchone()
        return r is not None

    def close(self) -> None:
        with self._lock:
            self._db.close()
