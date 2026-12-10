"""Reading a vendor CSV without assuming anything about its shape.

Lists arrive from directories, scrapers and spreadsheets people have
edited by hand. The header might say "Email", "E-mail", "Contact" or
nothing at all; the address might sit in a notes column next to a phone
number; the file might be cp1252 because it went through Excel on
Windows. So nothing here keys off a column name — every cell is scanned,
and whatever looks like an address is taken.

The other columns are kept alongside each address. Today only the
address is needed to send, but filtering a list down to "roofers in
Hull" later has to filter on something, and a column thrown away at
upload cannot be got back without re-uploading everything.

Nothing in here touches the database or decides what to send. It reads
bytes and reports what it found, so it can be tested on its own.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field

# Deliberately a little loose: it is better to catch an odd-looking
# address and let _valid() reject it than to miss a real one.
EMAIL = re.compile(
    r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~.-]+@[A-Za-z0-9](?:[A-Za-z0-9-]*"
    r"[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+")

# Addresses that belong to a system rather than a person. abuse@ is read
# by the people who maintain blocklists, and postmaster@ by the people
# who run the mail server — a cold pitch to either is how a domain gets
# itself reported.
ROLE = frozenset("""
    noreply no-reply donotreply do-not-reply postmaster abuse spam
    mailer-daemon mailerdaemon bounce bounces webmaster hostmaster
    root daemon unsubscribe
""".split())

# Tried in order. cp1252 before latin-1 because Excel writes it and it
# gets smart quotes right; latin-1 last because it never fails, which
# makes it a fallback rather than a detection.
ENCODINGS = ("utf-8-sig", "utf-8", "cp1252", "latin-1")

DELIM_NAME = {",": "comma", ";": "semicolon", "\t": "tab", "|": "pipe"}

MAX_ROWS = 200_000
MAX_LOCAL = 64
MAX_TOTAL = 254


class ListError(Exception):
    """The file could not be read at all."""


@dataclass(frozen=True)
class Found:
    address: str
    row: dict                      # the other columns, kept for filtering
    column: str                    # where in the row it was found
    role: bool = False


@dataclass
class Scan:
    name: str
    encoding: str = ""
    delimiter: str = ""
    rows_read: int = 0
    columns: tuple = ()
    found: list = field(default_factory=list)     # deduped, role included
    duplicates: int = 0
    invalid: int = 0
    truncated: bool = False
    email_columns: tuple = ()

    @property
    def role_held(self) -> list:
        return [f for f in self.found if f.role]

    @property
    def usable(self) -> list:
        """Everything a send could go to, before cooldown and suppression."""
        return [f for f in self.found if not f.role]


def _valid(address: str) -> bool:
    if address.count("@") != 1 or len(address) > MAX_TOTAL:
        return False
    local, _, domain = address.partition("@")
    if not local or not domain or len(local) > MAX_LOCAL:
        return False
    if ".." in address or local.startswith(".") or local.endswith("."):
        return False
    if "." not in domain or domain.startswith("-") or domain.endswith("-"):
        return False
    tld = domain.rsplit(".", 1)[1]
    # A numeric or single-letter tld is a parse artefact, not a domain.
    return len(tld) >= 2 and tld.isalpha()


def _clean(address: str) -> str:
    # Cells end up with trailing punctuation when an address is written
    # mid-sentence: "email us at sam@x.co.uk."
    return address.strip().strip(".,;:<>()[]'\"").lower()


def decode(data: bytes) -> tuple[str, str]:
    """The text, and which encoding read it."""
    if not data:
        raise ListError("that file is empty.")
    for enc in ENCODINGS:
        try:
            return data.decode(enc), enc
        except UnicodeDecodeError:
            continue
    raise ListError("that file is not text in any encoding I can read.")


def sniff(text: str) -> str:
    sample = text[:16384]
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        # Sniffer gives up on single-column files, which are common when
        # someone pastes a column of addresses out of a spreadsheet.
        counts = {d: sample.count(d) for d in (",", ";", "\t", "|")}
        best = max(counts, key=counts.get)
        return best if counts[best] else ","


def scan(data: bytes, name: str = "list.csv") -> Scan:
    """Read the file and report every address in it."""
    text, enc = decode(data)
    delim = sniff(text)
    out = Scan(name=name, encoding=enc, delimiter=delim)

    reader = csv.reader(io.StringIO(text, newline=""), delimiter=delim)
    try:
        rows = list(reader)
    except csv.Error as exc:
        raise ListError(f"that file would not parse as CSV: {exc}") from exc
    if not rows:
        raise ListError("that file has no rows.")

    # A header row is one that holds no address itself. Checking for
    # addresses is more reliable here than csv.Sniffer().has_header(),
    # which guesses from column types and gets single-column files wrong.
    first = rows[0]
    header_like = not any(EMAIL.search(c or "") for c in first)
    if header_like:
        headers = [(c or "").strip() or f"column{i + 1}"
                   for i, c in enumerate(first)]
        body = rows[1:]
    else:
        headers = [f"column{i + 1}" for i in range(len(first))]
        body = rows

    # Make the names unique, or a dict would silently lose a column.
    seen_names, headers_u = {}, []
    for h in headers:
        key = h.lower()
        seen_names[key] = seen_names.get(key, 0) + 1
        headers_u.append(h if seen_names[key] == 1
                         else f"{h} ({seen_names[key]})")
    out.columns = tuple(headers_u)

    if len(body) > MAX_ROWS:
        body = body[:MAX_ROWS]
        out.truncated = True

    seen, email_cols = set(), []
    for cells in body:
        if not any((c or "").strip() for c in cells):
            continue                               # a blank spacer row
        out.rows_read += 1
        row = {}
        for i, head in enumerate(headers_u):
            row[head] = (cells[i] if i < len(cells) else "") or ""
        for i, cell in enumerate(cells):
            col = headers_u[i] if i < len(headers_u) else f"column{i + 1}"
            for raw in EMAIL.findall(cell or ""):
                address = _clean(raw)
                if not _valid(address):
                    out.invalid += 1
                    continue
                if address in seen:
                    out.duplicates += 1
                    continue
                seen.add(address)
                if col not in email_cols:
                    email_cols.append(col)
                local = address.split("@", 1)[0]
                out.found.append(Found(address=address, row=row, column=col,
                                       role=local in ROLE))
    out.email_columns = tuple(email_cols)
    return out


def funnel(scan_result: Scan, on_cooldown: int = 0,
           suppressed: int = 0) -> list:
    """The report shown after an upload, as (count, label, note) rows.

    Every number a person is asked to trust should say where it came
    from, so each line carries its own explanation rather than leaving
    the arithmetic to be worked out from the difference between two
    other numbers.
    """
    s = scan_result
    sep = DELIM_NAME.get(s.delimiter, s.delimiter)
    rows = [(s.rows_read, "rows read",
             f"{s.encoding}, {sep} separated, both detected")]
    where = ", ".join(s.email_columns) if s.email_columns else "no column"
    rows.append((len(s.found), "addresses found", f"in: {where}"))
    if s.duplicates:
        rows.append((-s.duplicates, "duplicates",
                     "the same address more than once in the file"))
    if s.invalid:
        rows.append((-s.invalid, "did not look like addresses",
                     "kept out rather than guessed at"))
    if s.role_held:
        names = ", ".join(sorted({f.address.split("@")[0] + "@"
                                  for f in s.role_held})[:4])
        rows.append((-len(s.role_held), "role addresses held back",
                     f"{names} — these generate complaints. "
                     "Overrule it if you want them."))
    if suppressed:
        rows.append((-suppressed, "suppressed",
                     "bounced before, or asked not to hear from us"))
    if on_cooldown:
        rows.append((-on_cooldown, "contacted recently",
                     "inside your cooldown, already in sender.json"))
    ready = len(s.usable) - suppressed - on_cooldown
    rows.append((max(0, ready), "ready to send", ""))
    return rows
