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
UNKNOWN_SENDER = "unknown_sender"
CLOCK_WENT_BACK = "clock_went_back"

HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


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
        if start >= end:
            raise ConfigError(
                f"'windowStart' ({cfg['windowStart']}) must be before 'windowEnd' "
                f"({cfg['windowEnd']}). A window that wraps midnight would put one "
                "send on each side of the day boundary."
            )
        out["_start"], out["_end"] = start, end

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
                  error      text
                );

                -- Anyone who asked not to hear from us. Checked before
                -- everything else, and never cleared by a deploy.
                create table if not exists suppressed (
                  address  text primary key,
                  added_at text not null,
                  reason   text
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

                -- Partial, so a failed attempt frees the address to be
                -- tried again today while leaving the failure on record.
                create unique index if not exists send_log_once
                  on send_log (sender, recipient, local_day)
                  where status <> 'failed';
                """
            )

    # ── the clock ────────────────────────────────────────────────────

    def window_state(self, now: datetime) -> tuple[bool, str, str]:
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
        window = f"{self.cfg['windowStart']}-{self.cfg['windowEnd']}"

        if local.isoweekday() not in self.cfg["sendDays"]:
            return (False, NOT_A_SEND_DAY,
                    f"{local.strftime('%A')} is not a sending day")

        minute = local.hour * 60 + local.minute
        if not (self.cfg["_start"] <= minute < self.cfg["_end"]):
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

    # ── the claim ────────────────────────────────────────────────────

    def claim(self, sender: str, recipient: str, now: datetime) -> Claim:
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
        allowed, why, detail = self.window_state(now)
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
                cooldown = self.cfg["cooldownDays"]
                if cooldown > 0:
                    seen = self._db.execute(
                        "select created_at from send_log"
                        " where recipient = ? and status in ('sending', 'sent')"
                        "   and created_ts > ? limit 1",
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
                    " (sender, recipient, status, created_at, created_ts, local_day)"
                    " values (?, ?, 'sending', ?, ?, ?)",
                    (sender, recipient,
                     now.astimezone(timezone.utc).isoformat(), now_ts, day),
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

    def mark_failed(self, claim_id: int, error: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "update send_log set status = 'failed', error = ?"
                " where id = ? and status = 'sending'",
                (str(error)[:500], claim_id),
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

    def recent(self, limit: int = 25) -> list[dict[str, Any]]:
        """The newest rows, for the activity list. Read-only."""
        with self._lock:
            rows = self._db.execute(
                "select created_at, sender, recipient, status, error, message_id"
                " from send_log order by id desc limit ?", (limit,)).fetchall()
        return [{"at": r[0], "sender": r[1], "recipient": r[2], "status": r[3],
                 "error": r[4] or "", "message_id": r[5] or ""} for r in rows]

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

    def close(self) -> None:
        with self._lock:
            self._db.close()
