"""Reading a contact list and asking whether its domains can receive mail.

Kept apart from the web server so it can be tested without one.

THE RULE THAT MATTERS: a domain with no MX record is NOT automatically
undeliverable. RFC 5321 says that when there is no MX, the A record is
used instead. Treating "no MX" as dead would quietly throw away perfectly
good addresses, which on a list this size means throwing away work.
"""
import csv
import io
import json
import re
import time
from concurrent.futures import ThreadPoolExecutor

import dns.resolver

EMAIL_RE = re.compile(r"^[^@\s]+@([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}$")
HEADER_HINTS = ("email", "e-mail", "mail", "email_address", "contact")
CACHE_DAYS = 30


# ── the list ──────────────────────────────────────────────────────

def read_rows(raw: bytes):
    """-> (rows, header, email_column, note)

    Takes whatever CSV it is given. The email column is found by looking
    at the data rather than trusting the header, because a scraped file
    often has no header worth trusting.
    """
    text = raw.decode("utf-8", errors="replace").lstrip("﻿")
    if not text.strip():
        return [], [], None, "the file is empty"
    sample = text[:8192]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    rows = [r for r in csv.reader(io.StringIO(text), dialect) if any(c.strip() for c in r)]
    if not rows:
        return [], [], None, "no rows in the file"

    first = rows[0]
    looks_like_header = not any(EMAIL_RE.match(c.strip().lower()) for c in first)
    header = [c.strip() for c in first] if looks_like_header else []
    body = rows[1:] if looks_like_header else rows

    # Score every column by how many of its values are actually emails.
    width = max(len(r) for r in rows)
    best, best_hits = None, 0
    for i in range(width):
        hits = sum(1 for r in body if i < len(r) and EMAIL_RE.match(r[i].strip().lower()))
        if hits > best_hits:
            best, best_hits = i, hits
    if best is None:
        # Nothing looked like an email. Fall back to a promising header.
        for i, name in enumerate(header):
            if name.lower() in HEADER_HINTS:
                return body, header, i, "no valid emails found, guessing from the header"
        return body, header, None, "no column in this file contains email addresses"
    return body, header, best, ""


def emails_from(rows, col):
    """-> (unique good addresses in file order, how many were unusable)"""
    seen, out, bad = set(), [], 0
    for r in rows:
        value = r[col].strip().lower() if col < len(r) else ""
        if not value:
            bad += 1
            continue
        if not EMAIL_RE.match(value):
            bad += 1
            continue
        if value in seen:
            continue
        seen.add(value)
        out.append(value)
    return out, bad


# ── the domains ───────────────────────────────────────────────────

def _resolver():
    r = dns.resolver.Resolver()
    r.timeout = 3.0
    r.lifetime = 5.0
    return r


def live_domain(domain: str, resolver=None):
    """-> (verdict, detail). verdict is 'mx' | 'a' | 'dead' | 'unknown'.

    'unknown' is its own answer on purpose: a timeout is not a dead domain,
    and filtering one out would lose a good address for a network blip.
    """
    r = resolver or _resolver()
    try:
        answers = r.resolve(domain, "MX")
        hosts = sorted(str(a.exchange).rstrip(".") for a in answers)
        # A single "." exchange is the explicit null MX of RFC 7505: the
        # domain is saying it accepts no mail at all.
        if hosts == [""]:
            return "dead", "null MX — this domain accepts no mail"
        if hosts:
            return "mx", ", ".join(hosts[:2])
    except dns.resolver.NXDOMAIN:
        return "dead", "domain does not exist"
    except dns.resolver.NoAnswer:
        pass
    except (dns.resolver.NoNameservers, dns.resolver.LifetimeTimeout, dns.exception.Timeout):
        return "unknown", "no answer from DNS"
    except Exception as exc:
        return "unknown", type(exc).__name__
    try:
        r.resolve(domain, "A")
        return "a", "no MX, but an A record — mail still goes there"
    except dns.resolver.NXDOMAIN:
        return "dead", "domain does not exist"
    except dns.resolver.NoAnswer:
        return "dead", "no MX and no A record"
    except (dns.resolver.NoNameservers, dns.resolver.LifetimeTimeout, dns.exception.Timeout):
        return "unknown", "no answer from DNS"
    except Exception as exc:
        return "unknown", type(exc).__name__


def check_domains(domains, s3=None, bucket="", workers=20, resolver=None):
    """-> {domain: (verdict, detail)}, using the bucket as a cache.

    A domain is looked up once and remembered, because the next list will
    overlap heavily with this one. Only settled answers are cached —
    'unknown' is a question, not a result.
    """
    out, to_look_up = {}, []
    for d in domains:
        hit = _cache_get(s3, bucket, d)
        if hit:
            out[d] = hit
        else:
            to_look_up.append(d)

    if to_look_up:
        r = resolver or _resolver()
        with ThreadPoolExecutor(max_workers=workers) as pool:
            for d, res in zip(to_look_up, pool.map(lambda x: live_domain(x, r), to_look_up)):
                out[d] = res
                if res[0] != "unknown":
                    _cache_put(s3, bucket, d, res)
    return out


def _cache_get(s3, bucket, domain):
    if not s3 or not bucket:
        return None
    try:
        body = s3.get_object(Bucket=bucket, Key=f"mx/{domain}")["Body"].read()
        rec = json.loads(body)
        if time.time() - rec.get("at", 0) > CACHE_DAYS * 86400:
            return None
        return (rec["verdict"], rec["detail"])
    except Exception:
        return None


def _cache_put(s3, bucket, domain, res):
    if not s3 or not bucket:
        return
    try:
        s3.put_object(
            Bucket=bucket, Key=f"mx/{domain}",
            Body=json.dumps({"verdict": res[0], "detail": res[1],
                             "at": int(time.time())}).encode(),
            ContentType="application/json")
    except Exception:
        pass   # a cache that cannot be written is slow, not broken


def summarise(emails, verdicts):
    """-> (keep, drop, unsure) as lists of (email, verdict, detail)"""
    keep, drop, unsure = [], [], []
    for e in emails:
        d = e.split("@", 1)[1]
        verdict, detail = verdicts.get(d, ("unknown", "not checked"))
        row = (e, verdict, detail)
        (keep if verdict in ("mx", "a") else unsure if verdict == "unknown" else drop).append(row)
    return keep, drop, unsure
