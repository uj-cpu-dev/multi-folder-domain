"""What a spam filter is likely to react to, counted and priced.

This never blocks a send. It exists because the alternative to showing
the trade-off is hiding it, and hiding it means the first time anyone
finds out that six fonts and a background colour cost them was nine
weeks later when the replies stopped — by which point the domain has a
reputation and the cause is unrecoverable.

So every check names a real, countable thing in the message, says what
it costs, and says why. A score is a prompt to think, not a verdict: a
message at 55 that says the right thing to the right list beats a
message at 100 that says nothing.

The weights are judgement, not arithmetic from a filter's source — no
public filter publishes its weights, and they differ between providers.
They are ordered to match what is consistently reported to matter for
cold outreach from a young domain: anything that looks like tracking
first, then visual weight, then link count.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

SHORTENERS = frozenset("""
    bit.ly tinyurl.com goo.gl t.co ow.ly buff.ly is.gd rb.gy cutt.ly
    shorturl.at rebrand.ly lnkd.in tiny.cc s.id bl.ink snip.ly
""".split())

HREF = re.compile(r'href\s*=\s*"([^"]*)"', re.I)
IMG = re.compile(r"<img\b[^>]*>", re.I)
ATTR = re.compile(r'(\w[\w-]*)\s*=\s*"([^"]*)"')
FONT_FAMILY = re.compile(r"font-family\s*:\s*([^;\"']+)", re.I)
FONT_SIZE = re.compile(r"font-size\s*:\s*([^;\"']+)", re.I)
BACKGROUND = re.compile(r"background(?:-color)?\s*:\s*([^;\"']+)", re.I)


@dataclass(frozen=True)
class Check:
    kind: str          # "good" | "warn" | "bad"
    title: str
    note: str
    cost: int = 0


@dataclass(frozen=True)
class Score:
    value: int
    checks: tuple

    @property
    def kind(self) -> str:
        return "good" if self.value >= 80 else (
            "warn" if self.value >= 55 else "bad")


def _host(url: str) -> str:
    m = re.match(r"https?://([^/:?#]+)", url.strip(), re.I)
    return (m.group(1).lower().lstrip("www.") if m else "").lower()


def _plural(n, one, many=None):
    return one if n == 1 else (many or one + "s")


def score(subject: str, html: str, text: str) -> Score:
    checks, lost = [], 0

    def hit(kind, title, note, cost=0):
        nonlocal lost
        lost += cost
        checks.append(Check(kind, title, note, cost))

    # ---- the two parts ----
    if not (text or "").strip():
        hit("bad", "No plain-text part",
            "A message with only an HTML part is one of the strongest "
            "signals there is. This should never happen here.", 30)
    else:
        hit("good", "Text and HTML parts match",
            "Both are sent. Clients that strip HTML still get your words.")

    # ---- anything that looks like tracking ----
    imgs = IMG.findall(html or "")
    remote, tiny, attached = [], 0, 0
    for tag in imgs:
        attrs = dict((k.lower(), v) for k, v in ATTR.findall(tag))
        src = attrs.get("src", "")
        w = attrs.get("width", "")
        h = attrs.get("height", "")
        small = all(v.strip().rstrip("px").isdigit() and int(
            v.strip().rstrip("px")) <= 2 for v in (w, h) if v.strip())
        if (w or h) and small:
            tiny += 1
        elif src.lower().startswith("cid:"):
            attached += 1
        elif src.lower().startswith("http"):
            remote.append(_host(src))

    if tiny:
        hit("bad", f"{tiny} invisible {_plural(tiny, 'image')}",
            "An image a pixel or two across is a read receipt. It is the "
            "clearest tracking signal a filter can find.", 25)
    if remote:
        hit("warn", f"{len(remote)} {_plural(len(remote), 'image')} "
            "loaded from the web",
            "A remote image tells the sender when it was opened, so "
            "filters treat it as tracking. Attach it instead.", 12)
    if attached:
        hit("warn", f"{attached} attached {_plural(attached, 'image')}",
            "Sent with the message rather than fetched, so it does not "
            "look like a tracker. Most inboxes still hide it until "
            "clicked.", min(12, 4 * attached))
    if not imgs:
        hit("good", "No tracking pixel", "Nothing invisible is loaded.")

    # ---- visual weight ----
    fonts = {f.strip().strip("'\"").lower()
             for f in FONT_FAMILY.findall(html or "")}
    sizes = {s.strip().lower() for s in FONT_SIZE.findall(html or "")}
    if len(fonts) > 1 or len(sizes) > 2:
        cost = min(10, 4 * max(0, len(fonts) - 1)) \
            + min(9, 3 * max(0, len(sizes) - 2))
        hit("warn",
            f"{len(fonts) or 1} {_plural(len(fonts) or 1, 'font')}, "
            f"{len(sizes) or 1} {_plural(len(sizes) or 1, 'size')}",
            "Plain mail from a person rarely has this. Costs a few "
            "points.", cost)
    else:
        hit("good", "Typography is plain",
            "One font, one or two sizes — the way a person writes.")

    backs = BACKGROUND.findall(html or "")
    backs = [b for b in backs
             if b.strip().lower() not in ("transparent", "none", "inherit")]
    if backs:
        hit("bad",
            f"Background colour on {len(backs)} "
            f"{_plural(len(backs), 'block')}",
            "The heaviest formatting signal here — it is what marketing "
            "templates do and personal mail does not.",
            min(12, 5 * len(backs)))

    # ---- links ----
    links = [h for h in HREF.findall(html or "")
             if h.strip().lower().startswith("http")]
    short = sorted({_host(h) for h in links if _host(h) in SHORTENERS})
    if short:
        hit("bad", f"Shortened {_plural(len(short), 'link')}: "
            + ", ".join(short),
            "A shortener hides where the link goes, so filters score it "
            "as if it were hiding something. Use the full address.", 15)
    n = len(links)
    if n == 0:
        hit("good", "No links", "Nothing to click, nothing to score.")
    elif n <= 2:
        hit("good", f"Link count: {n}",
            "Under the three that start to hurt.")
    else:
        hit("warn", f"Link count: {n}",
            "Past two, each one costs more than the last.",
            min(18, 6 * (n - 2)))

    # ---- the subject ----
    subj = (subject or "").strip()
    letters = [c for c in subj if c.isalpha()]
    if letters and sum(c.isupper() for c in letters) / len(letters) > 0.6:
        hit("bad", "The subject is mostly capitals",
            "Shouting is scored as shouting.", 10)
    if subj.count("!") > 1:
        hit("warn", "More than one exclamation mark in the subject",
            "Two is a newsletter. One is a person.", 6)
    if len(subj) > 78:
        hit("warn", f"Subject is {len(subj)} characters",
            "Phones cut it around 40. Nothing past that is read.", 3)

    # ---- is there anything to read ----
    body = (text or "").strip()
    if body and len(body) < 120:
        hit("warn", f"Only {len(body)} characters of text",
            "A very short body with a link in it is the shape of a "
            "phishing message.", 8)

    return Score(max(0, min(100, 100 - lost)), tuple(checks))
