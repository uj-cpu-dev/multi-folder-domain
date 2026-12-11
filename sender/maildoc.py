"""What you typed in the box, turned into something safe to send.

Three jobs, in order.

CLEAN. The compose box is a contenteditable div, so whatever is on the
clipboard can land in it. Pasting from Word brings `mso-` properties and
`<o:p>` tags; pasting from a web page can bring scripts, iframes and
event handlers. All of it would go out signed with our own DKIM key, so
none of it is trusted: the parser keeps a named set of tags, attributes
and CSS properties and drops everything else, including the contents of
anything that could execute.

This is a whitelist on purpose. A blacklist of "dangerous" tags is one
new HTML feature away from being wrong, and the cost of being wrong here
is a signed message we did not write.

TEXT. Every message goes out as both parts. A client that shows the text
part must still see the links, so `<a href=X>Y</a>` becomes `Y (X)` —
and just `X` when the two are the same, because "https://x (https://x)"
reads like a mistake.

MERGE. {{column}} is replaced from the row. Values going into the HTML
part are escaped; a company called "Smith & Sons" would otherwise put a
bare ampersand in the markup, and one called "<Ltd>" would put a tag.
"""
from __future__ import annotations

import html as _html
import re
from dataclasses import dataclass
from html.parser import HTMLParser

from messages import FIELD, MessageError

# ---------------------------------------------------------------- policy

# Tags that survive. Anything else is unwrapped (its text is kept) or,
# for the four below, dropped with everything inside it.
KEEP = frozenset("""
    p br div span b strong i em u s strike del ins sub sup
    a ul ol li blockquote h1 h2 h3 h4 h5 h6 hr img font center
    table thead tbody tr td th caption
""".split())

# Dropped along with their contents. Unwrapping these would spill code
# into the message body as visible text.
DROP_WHOLE = frozenset({"script", "style", "head", "title", "noscript",
                        "iframe", "object", "embed", "applet", "form",
                        "input", "select", "textarea", "button", "svg"})

VOID = frozenset({"br", "hr", "img"})

ATTRS = {
    "a": {"href", "title"},
    "img": {"src", "alt", "width", "height"},
    "font": {"color", "face", "size"},
    "td": {"colspan", "rowspan", "align", "valign", "width"},
    "th": {"colspan", "rowspan", "align", "valign", "width"},
    "tr": {"align", "valign"},
    "table": {"align", "width", "cellpadding", "cellspacing", "border"},
}
# Allowed on anything that survives.
ATTRS_ANY = {"style", "dir"}

# CSS properties an email client will actually honour. Layout properties
# (position, float, flex, grid) are left out because they do not work in
# Outlook and silently rearrange the message when they half-work.
CSS_OK = frozenset("""
    color background-color font-family font-size font-weight font-style
    text-decoration text-align line-height letter-spacing
    margin margin-top margin-bottom margin-left margin-right
    padding padding-top padding-bottom padding-left padding-right
    border border-top border-bottom border-left border-right
    border-color border-width border-style border-radius
    width max-width height vertical-align white-space
""".split())

# url() smuggles a remote fetch into a style; expression() is old IE
# script. Neither has a legitimate use in what we send.
CSS_BAD = re.compile(r"url\s*\(|expression\s*\(|javascript:|@import|/\*",
                     re.I)
SAFE_URL = re.compile(r"^(https?:|mailto:|cid:|tel:)", re.I)

FONT_SIZE = {"1": "10px", "2": "13px", "3": "15px",
             "4": "18px", "5": "24px", "6": "32px", "7": "48px"}


def _style(raw: str) -> str:
    """Keep the declarations an email client honours, drop the rest."""
    out = []
    for part in (raw or "").split(";"):
        if ":" not in part:
            continue
        prop, _, value = part.partition(":")
        prop, value = prop.strip().lower(), value.strip()
        if not value or prop not in CSS_OK or CSS_BAD.search(part):
            continue
        out.append(f"{prop}:{value}")
    return ";".join(out)


class _Clean(HTMLParser):
    """Rebuild the document from only what is allowed."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.open = []          # tags we emitted and must close
        self.skip = 0           # depth inside a DROP_WHOLE element
        self.dropped = set()

    # -- helpers --
    def _attrs(self, tag, attrs):
        allowed = ATTRS.get(tag, set()) | ATTRS_ANY
        keep, styles = [], []
        for name, value in attrs:
            name = (name or "").lower()
            value = value or ""
            # on*, mso-*, class, id and anything unlisted goes.
            if name not in allowed:
                continue
            if name in ("href", "src"):
                if not SAFE_URL.match(value.strip()):
                    self.dropped.add("a link that was not http, mailto or "
                                     "an attached image")
                    continue
            if name == "style":
                s = _style(value)
                if s:
                    styles.append(s)
                continue
            keep.append((name, value))

        # <font> is what contenteditable still emits; turn it into the
        # inline styles that email clients read.
        if tag == "font":
            for name, value in list(keep):
                if name == "color":
                    styles.append(f"color:{value}")
                elif name == "face":
                    styles.append(f"font-family:{value}")
                elif name == "size":
                    styles.append(f"font-size:"
                                  f"{FONT_SIZE.get(value.strip(), '15px')}")
            keep = []

        if styles:
            keep.append(("style", ";".join(styles)))
        return keep

    # -- parser hooks --
    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if self.skip:
            if tag in DROP_WHOLE:
                self.skip += 1
                # Named even though it is nested, because a <style>
                # block inside <head> is the one drop that silently
                # changes how the message looks.
                self.dropped.add(f"<{tag}>")
            return
        if tag in DROP_WHOLE:
            self.skip = 1
            self.dropped.add(f"<{tag}>")
            return
        if tag not in KEEP:
            # Unwrap: the tag goes, its text stays.
            if tag not in ("html", "body", "o:p", "meta", "link"):
                self.dropped.add(f"<{tag}>")
            return
        emit = "span" if tag == "font" else tag
        pairs = self._attrs(tag, attrs)
        bits = "".join(f' {n}="{_html.escape(v, quote=True)}"'
                       for n, v in pairs)
        if tag in VOID:
            self.out.append(f"<{emit}{bits}>")
        else:
            self.out.append(f"<{emit}{bits}>")
            self.open.append(emit)

    def handle_startendtag(self, tag, attrs):
        if tag.lower() in VOID:
            self.handle_starttag(tag, attrs)
        else:
            self.handle_starttag(tag, attrs)
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if self.skip:
            if tag in DROP_WHOLE:
                self.skip -= 1
            return
        if tag in VOID or tag not in KEEP:
            return
        emit = "span" if tag == "font" else tag
        if emit in self.open:
            # Close anything left hanging inside it, so a stray <b> in
            # the paste cannot bold the rest of the message.
            while self.open:
                last = self.open.pop()
                self.out.append(f"</{last}>")
                if last == emit:
                    break

    def handle_data(self, data):
        if not self.skip:
            self.out.append(_html.escape(data, quote=False))

    def handle_comment(self, data):
        return                      # Word puts conditional markup here

    def close_all(self) -> str:
        while self.open:
            self.out.append(f"</{self.open.pop()}>")
        return "".join(self.out)


def clean(raw: str) -> tuple[str, list[str]]:
    """Return email-safe HTML, and a note of what was taken out."""
    p = _Clean()
    p.feed(raw or "")
    p.close()
    out = p.close_all()
    out = re.sub(r"[ \t]+", " ", out)
    out = re.sub(r"(<br>\s*){3,}", "<br><br>", out)
    return out.strip(), sorted(p.dropped)


# ------------------------------------------------------------ plain text

BLOCK = frozenset({"p", "div", "h1", "h2", "h3", "h4", "h5", "h6",
                   "blockquote", "tr", "table", "ul", "ol", "li"})


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.buf = []
        self.href = None
        self.link_text = []
        self.counters = []          # one per nested <ol>
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in DROP_WHOLE:
            self.skip += 1
            return
        if self.skip:
            return
        a = dict((k.lower(), v or "") for k, v in attrs)
        if tag == "br":
            self.buf.append("\n")
        elif tag == "hr":
            self.buf.append("\n---\n")
        elif tag == "img":
            alt = a.get("alt", "").strip()
            if alt:
                self.buf.append(f"[{alt}]")
        elif tag == "a":
            self.href = a.get("href", "").strip()
            self.link_text = []
        elif tag == "ol":
            self.counters.append(0)
            self.buf.append("\n")
        elif tag == "ul":
            self.counters.append(None)
            self.buf.append("\n")
        elif tag == "li":
            self.buf.append("\n")
            if self.counters and self.counters[-1] is not None:
                self.counters[-1] += 1
                self.buf.append(f"{self.counters[-1]}. ")
            else:
                self.buf.append("- ")
        elif tag in BLOCK:
            self.buf.append("\n\n")

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in DROP_WHOLE:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        if tag == "a":
            text = "".join(self.link_text).strip()
            href = (self.href or "").strip()
            self.href = None
            if not href:
                self.buf.append(text)
                return
            bare = href[7:] if href.startswith("mailto:") else href
            # "https://x (https://x)" reads as a mistake, so say it once.
            if not text or text == href or text == bare:
                self.buf.append(bare)
            else:
                self.buf.append(f"{text} ({href})")
            return
        if tag in ("ul", "ol"):
            if self.counters:
                self.counters.pop()
            self.buf.append("\n")
        elif tag in BLOCK:
            self.buf.append("\n\n")

    def handle_data(self, data):
        if self.skip:
            return
        if self.href is not None:
            self.link_text.append(data)
        else:
            self.buf.append(data)


def to_text(html_in: str) -> str:
    """The plain-text half of the message."""
    p = _Text()
    p.feed(html_in or "")
    p.close()
    out = "".join(p.buf)
    out = re.sub(r"[ \t]+", " ", out)
    out = re.sub(r" *\n *", "\n", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return out.strip()


# ---------------------------------------------------------------- merge

@dataclass(frozen=True)
class Document:
    """A message as it is stored: subject and body, before merging."""
    subject: str
    html: str

    @property
    def text(self) -> str:
        return to_text(self.html)

    @property
    def fields(self) -> tuple[str, ...]:
        seen = []
        for m in FIELD.finditer(self.subject + " " + self.html):
            name = m.group(1).lower()
            if name not in seen:
                seen.append(name)
        return tuple(seen)

    @property
    def optional(self) -> frozenset:
        return frozenset(m.group(1).lower()
                         for m in FIELD.finditer(self.subject + " " + self.html)
                         if m.group(2) is not None)

    @property
    def required(self) -> tuple[str, ...]:
        skip = {"email", "domain"}
        return tuple(f for f in self.fields
                     if f not in self.optional and f not in skip)


def _fill(template: str, row: dict, escape: bool) -> tuple[str, list[str]]:
    missing = []

    def one(m):
        name = m.group(1).lower()
        fallback = m.group(2)
        value = (row.get(name) or "").strip()
        if not value:
            if fallback is None:
                missing.append(name)
                return m.group(0)
            value = fallback.strip()
        return _html.escape(value, quote=False) if escape else value

    return FIELD.sub(one, template), missing


def sample_row(doc: Document, recipient: str) -> dict:
    """A row for the test copy, which has no CSV line behind it.

    Required fields are filled with their own name in brackets, which is
    unmistakable in an inbox. Nothing is invented that could read as a
    real company or town.
    """
    recipient = (recipient or "").strip().lower()
    row = {"email": recipient,
           "domain": recipient.split("@", 1)[1] if "@" in recipient else ""}
    for name in doc.required:
        row[name] = "[" + name + "]"
    return row


def render(doc: Document, row: dict) -> tuple[str, str, str]:
    """subject, html, text — or refuse, naming the fields that were empty.

    The HTML part is merged with escaping and the text part without, so a
    company called "Smith & Sons" is correct in both rather than correct
    in one and broken in the other.
    """
    subject, m1 = _fill(doc.subject, row, escape=False)
    body_html, m2 = _fill(doc.html, row, escape=True)
    missing = sorted(set(m1) | set(m2))
    if missing:
        names = ", ".join("{{" + n + "}}" for n in missing)
        raise MessageError(
            f"no value for {names}. Either the list has no such column, or "
            "the cell is empty and the field has no fallback — write "
            "{{" + missing[0] + "|something}} if an empty one is "
            "acceptable.")
    return subject.strip(), body_html, to_text(body_html)
