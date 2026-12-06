"""Is this domain fit to send from?

The point of this module is one line in the config.

Change a sender's domain to one you just bought, and the very next check
notices it has no DKIM and no DMARC, refuses to send from it, and says
exactly which records are missing. You cannot quietly burn a new domain
by forgetting a DNS record, because nothing will go out until the record
is there.

WHAT IT LOOKS FOR

  MX      somewhere to receive replies and bounces. A null MX (a single
          dot, RFC 7505) means the domain accepts no mail at all.
  SPF     exactly one record. Two is not "extra safe" — receivers treat
          more than one v=spf1 as a permanent error and the check fails,
          which is worse than having none.
  DKIM    a key on one of the selectors the provider uses. Namecheap
          Private Email uses 'privateemail' for subscriptions from June
          2026 and 'default' before that, so both are tried.
  DMARC   a policy, so the other two are actually enforced and you get
          reports rather than guessing.

FAIL CLOSED, BUT NOT ON A BLIP

A domain that checks out is cached, so this does not run per message.
When a refresh fails — DNS timeout, a resolver having a bad minute — the
last good answer keeps being used for a grace period rather than halting
a run over a hiccup. Past that, it fails closed: no answer means no
sending. A removed DKIM record stops the sending; a slow resolver does
not.

NO NETWORK IN THE TESTS

Every lookup goes through a `resolve` callable. The real one wraps
dnspython; the tests pass a dictionary. That is the only way to test
"the DKIM record was deleted" without deleting a DKIM record.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable, Iterable

# Selectors in the order they are tried. Namecheap renamed theirs in
# June 2026; an older subscription still answers on 'default'.
DKIM_SELECTORS = ("privateemail", "default")

# How long a good answer is trusted before being checked again, and how
# long a good answer survives when the check itself cannot be made.
TTL_SECONDS = 15 * 60
GRACE_SECONDS = 6 * 60 * 60

Resolve = Callable[[str, str], list[str]]


class LookupFailed(Exception):
    """DNS could not answer. Different from 'the record is not there'."""


@dataclass(frozen=True)
class Check:
    domain: str
    mx: bool = False
    spf: bool = False
    dkim: bool = False
    dmarc: bool = False
    dkim_selector: str = ""
    problems: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    checked_at: float = 0.0

    @property
    def ready(self) -> bool:
        """All four present. Warnings do not stop a send; problems do."""
        return self.mx and self.spf and self.dkim and self.dmarc

    def summary(self) -> str:
        if self.ready:
            extra = f" ({len(self.warnings)} warning)" if self.warnings else ""
            return f"{self.domain} is set up to send{extra}"
        return f"{self.domain} is not ready: " + "; ".join(self.problems)


def _txt(resolve: Resolve, name: str) -> list[str]:
    """TXT records, with the quoting and chunking that DNS adds removed.

    A long DKIM key is split into 255-character strings inside one
    record. Joined without a separator, which is what a receiver does.
    """
    out: list[str] = []
    for raw in resolve(name, "TXT"):
        value = raw.strip()
        if value.startswith('"') and value.endswith('"'):
            # "part one" "part two" -> part onepart two
            parts = [p for p in value.split('"') if p.strip() not in ("", " ")]
            value = "".join(parts)
        out.append(value)
    return out


def check_domain(domain: str, resolve: Resolve) -> Check:
    """Look the domain up. Raises LookupFailed only if DNS itself failed."""
    domain = (domain or "").strip().lower().rstrip(".")
    if not domain or "." not in domain:
        return Check(domain=domain, problems=("that is not a domain name",))

    problems: list[str] = []
    warnings: list[str] = []

    # ── MX ───────────────────────────────────────────────────────────
    try:
        mx_records = [r.strip() for r in resolve(domain, "MX") if r.strip()]
    except LookupFailed:
        raise
    except Exception as exc:
        raise LookupFailed(f"MX lookup for {domain}: {exc}") from exc

    # "0 ." is RFC 7505's way of saying this domain accepts no mail.
    null_mx = any(r.split()[-1].rstrip(".") == "" for r in mx_records if r.split())
    has_mx = bool(mx_records) and not null_mx
    if null_mx:
        problems.append("a null MX says this domain accepts no mail at all")
    elif not mx_records:
        problems.append("no MX, so replies and bounces have nowhere to go")

    # ── SPF ──────────────────────────────────────────────────────────
    try:
        root_txt = _txt(resolve, domain)
    except Exception as exc:
        raise LookupFailed(f"TXT lookup for {domain}: {exc}") from exc

    spf_records = [t for t in root_txt if t.lower().startswith("v=spf1")]
    has_spf = len(spf_records) == 1
    if not spf_records:
        problems.append("no SPF record")
    elif len(spf_records) > 1:
        problems.append(
            f"{len(spf_records)} SPF records — receivers treat more than one "
            "as a permanent error, so merge them into one"
        )
    elif "privateemail" not in spf_records[0].lower():
        warnings.append(
            "the SPF record does not mention privateemail, so mail sent "
            "through Namecheap may fail SPF"
        )

    # ── DKIM ─────────────────────────────────────────────────────────
    has_dkim = False
    selector = ""
    for candidate in DKIM_SELECTORS:
        try:
            records = _txt(resolve, f"{candidate}._domainkey.{domain}")
        except Exception:
            # One selector failing to resolve is normal — it is how "not
            # this one" looks. Only a root lookup failure is fatal.
            continue
        for record in records:
            lowered = record.lower()
            if "v=dkim1" not in lowered:
                continue
            key = ""
            for part in record.split(";"):
                part = part.strip()
                if part.lower().startswith("p="):
                    key = part[2:].strip()
            if len(key) >= 40:
                has_dkim, selector = True, candidate
                break
            problems.append(
                f"the DKIM record on '{candidate}' has no usable key in it"
            )
        if has_dkim:
            break
    if not has_dkim and not any("DKIM" in p for p in problems):
        problems.append(
            "no DKIM on " + " or ".join(f"'{s}'" for s in DKIM_SELECTORS)
        )

    # ── DMARC ────────────────────────────────────────────────────────
    try:
        dmarc_txt = _txt(resolve, f"_dmarc.{domain}")
    except Exception:
        dmarc_txt = []
    dmarc_records = [t for t in dmarc_txt if t.lower().startswith("v=dmarc1")]
    has_dmarc = bool(dmarc_records)
    if not has_dmarc:
        problems.append("no DMARC record")
    elif "rua=" not in dmarc_records[0].lower():
        warnings.append("DMARC has no rua= address, so you never see the reports")

    # Everything missing at once usually means the lookups are not working
    # rather than that four records were each forgotten. A resolver that
    # answers NXDOMAIN to everything — a broken container, a captive
    # network — looks exactly like a domain with no records, and sending
    # someone off to add DKIM when their DNS is down wastes an afternoon.
    #
    # The apex having no NS records is the tell. It is not conclusive for a
    # subdomain, where delegation sits at the parent, so the wording covers
    # both rather than picking one and being confidently wrong.
    if not (has_mx or has_spf or has_dkim or has_dmarc):
        try:
            delegated = bool([r for r in resolve(domain, "NS") if r.strip()])
        except Exception:
            delegated = False
        if not delegated:
            return Check(
                domain=domain,
                problems=(
                    f"nothing at all resolves for {domain} — no MX, SPF, DKIM, "
                    "DMARC or NS. Either the domain does not resolve from here "
                    "(check this machine's DNS works at all) or it has no "
                    "records yet. Do not start adding records until a lookup "
                    "for something you know exists succeeds.",
                ),
                checked_at=time.time(),
            )

    return Check(
        domain=domain,
        mx=has_mx,
        spf=has_spf,
        dkim=has_dkim,
        dmarc=has_dmarc,
        dkim_selector=selector,
        problems=tuple(problems),
        warnings=tuple(warnings),
        checked_at=time.time(),
    )


@dataclass
class _Entry:
    check: Check                # what a read returns right now
    fetched_at: float = 0.0     # by the GATE's clock, not the wall clock
    good_at: float = 0.0        # when it was last READY, for the grace window
    last_good: Check | None = None   # never augmented, so warnings cannot stack


class DomainGate:
    """Caches checks so this does not run once per message.

    gate.ready(domain) is the question the send loop asks. It is True
    only when the domain has all four records, or had them recently and
    DNS is temporarily unreachable.
    """

    def __init__(self, resolve: Resolve, now: Callable[[], float] = time.time,
                 ttl: int = TTL_SECONDS, grace: int = GRACE_SECONDS):
        self._resolve = resolve
        self._now = now
        self._ttl = ttl
        self._grace = grace
        self._cache: dict[str, _Entry] = {}

    def check(self, domain: str, force: bool = False) -> Check:
        domain = (domain or "").strip().lower().rstrip(".")
        now = self._now()
        entry = self._cache.get(domain)

        # Against the gate's own clock. check.checked_at comes from
        # time.time() inside check_domain, so comparing the two would mix
        # two clocks — which is exactly the kind of silent mismatch that
        # makes a cache look like it is expiring when it never does.
        if entry and not force and now - entry.fetched_at < self._ttl:
            return entry.check

        try:
            fresh = check_domain(domain, self._resolve)
        except LookupFailed as exc:
            # Could not ask. Keep a recent good answer rather than halting a
            # run over one bad minute; past the grace window, fail closed.
            #
            # Whatever we decide is CACHED, so a second read a moment later
            # says the same thing. Returning the warning once and the plain
            # old answer afterwards would hide the fact that DNS is down.
            # It is always built from last_good, never from the previous
            # augmented copy, so the warning cannot stack up.
            good = entry.last_good if entry else None
            if good is not None and entry.good_at and now - entry.good_at < self._grace:
                answer = Check(
                    domain=good.domain, mx=good.mx, spf=good.spf, dkim=good.dkim,
                    dmarc=good.dmarc, dkim_selector=good.dkim_selector,
                    problems=good.problems,
                    warnings=good.warnings + (f"DNS did not answer ({exc}); "
                                              "using the last good check",),
                    checked_at=good.checked_at,
                )
            else:
                answer = Check(
                    domain=domain,
                    problems=(f"DNS did not answer, and there is no recent good "
                              f"check to fall back on ({exc})",),
                    checked_at=time.time(),
                )
            self._cache[domain] = _Entry(
                check=answer,
                fetched_at=now,             # do not hammer a dead resolver
                good_at=entry.good_at if entry else 0.0,
                last_good=good,
            )
            return answer

        self._cache[domain] = _Entry(
            check=fresh,
            fetched_at=now,
            good_at=now if fresh.ready else (entry.good_at if entry else 0.0),
            last_good=fresh if fresh.ready else (entry.last_good if entry else None),
        )
        return fresh

    def ready(self, domain: str) -> bool:
        return self.check(domain).ready

    def forget(self, domain: str) -> None:
        self._cache.pop((domain or "").strip().lower().rstrip("."), None)


def live_resolver(timeout: float = 5.0, nameservers: Iterable[str] | None = None) -> Resolve:
    """The real one. Imported lazily so the tests never need dnspython."""
    import dns.resolver                                    # noqa: PLC0415

    resolver = dns.resolver.Resolver()
    if nameservers:
        resolver.nameservers = list(nameservers)
    resolver.lifetime = timeout
    resolver.timeout = timeout

    def resolve(name: str, rtype: str) -> list[str]:
        try:
            answers = resolver.resolve(name, rtype)
        except (dns.resolver.NXDOMAIN, dns.resolver.NoAnswer):
            return []                      # the record is simply not there
        except Exception as exc:           # timeout, SERVFAIL, no nameservers
            raise LookupFailed(f"{rtype} {name}: {type(exc).__name__}") from exc
        return [r.to_text() for r in answers]

    return resolve
