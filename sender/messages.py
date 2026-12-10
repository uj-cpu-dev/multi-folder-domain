"""What a message says, kept in a file instead of in the code.

ONE FILE PER MESSAGE

sender/messages/<name>.txt, written the way an email is written:

    Subject: Quick question about roofing work in {{town}}

    Hello {{name|there}},

    I came across {{company}} while looking for roofers covering {{town}}.

    UJ

A Subject line, a blank line, then the body. Not JSON: a body inside JSON
is a wall of \\n and nobody edits it twice. A plain file also diffs
properly, so a change to wording reads as a change to wording.

A sender points at one by name in sender.json, so each domain has its
own, and swapping a domain swaps its message with it.

FIELDS

{{column}}            taken from the CSV row, and required
{{column|there}}      falls back to "there" when that cell is empty

A field with no column and no fallback stops the send and says which one.
Nothing ever goes out reading "Hello {{name}}" — that is the whole reason
rendering is strict rather than best-effort.

Two fields are always available because they come from the address
itself rather than the list: {{email}} and {{domain}}.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field as dc_field

FIELD = re.compile(r"\{\{\s*([a-z0-9_]+)\s*(?:\|([^}]*))?\}\}", re.I)
ALWAYS = ("email", "domain")


class MessageError(Exception):
    """The file is missing, malformed, or asks for something unfillable."""


@dataclass(frozen=True)
class Message:
    name: str
    subject: str
    text: str
    fields: tuple[str, ...] = ()          # every field used, in order seen
    optional: frozenset = dc_field(default_factory=frozenset)   # has a fallback

    @property
    def required(self) -> tuple[str, ...]:
        """Fields that must come from the row. The ones that can stop a send."""
        return tuple(f for f in self.fields
                     if f not in self.optional and f not in ALWAYS)

    def render(self, row: dict) -> tuple[str, str]:
        """-> (subject, body). Raises MessageError naming what is missing."""
        lower = {str(k).strip().lower(): ("" if v is None else str(v).strip())
                 for k, v in (row or {}).items()}
        missing: list[str] = []

        def fill(m):
            key = m.group(1).lower()
            fallback = m.group(2)
            value = lower.get(key, "")
            if value:
                return value
            if fallback is not None:
                return fallback.strip()
            missing.append(key)
            return ""

        subject = FIELD.sub(fill, self.subject)
        body = FIELD.sub(fill, self.text)
        if missing:
            uniq = sorted(set(missing))
            raise MessageError(
                f"{self.name}: no value for "
                + ", ".join("{{" + u + "}}" for u in uniq)
                + ". Either the list has no such column, or the cell is empty "
                "and the field has no fallback — write {{"
                + uniq[0] + "|something}} if an empty one is acceptable.")
        return subject.strip(), body.strip()


def parse(name: str, raw: str) -> Message:
    """One file's text into a Message. Raises MessageError, never guesses."""
    text = raw.replace("\r\n", "\n").replace("\r", "\n").lstrip("﻿")
    lines = text.split("\n")

    # Skip blank lines before the Subject so a stray newline at the top of
    # the file is not an error anybody has to think about.
    start = 0
    while start < len(lines) and not lines[start].strip():
        start += 1
    if start >= len(lines):
        raise MessageError(f"{name}: the file is empty.")
    head = lines[start]
    if not head.lower().startswith("subject:"):
        raise MessageError(
            f"{name}: the first line must be the subject, written "
            f"'Subject: ...'. It currently reads {head[:48]!r}.")
    subject = head.split(":", 1)[1].strip()
    if not subject:
        raise MessageError(f"{name}: the subject is empty. A message with no "
                           "subject looks like spam to a filter.")

    body = "\n".join(lines[start + 1:]).strip("\n")
    if not body.strip():
        raise MessageError(f"{name}: there is a subject but no body.")

    whole = subject + "\n" + body
    # Take the valid fields out, then anything brace-shaped still standing
    # was meant to be one and is not. Matching "a broken field" directly is
    # the kind of regex that quietly rejects the correct ones too.
    leftover = FIELD.sub("", whole)
    at = max(leftover.find("{{"), leftover.find("}}"))
    if at >= 0:
        near = leftover[max(0, at - 18):at + 22].replace("\n", " ")
        raise MessageError(
            f"{name}: {near.strip()!r} has a {{{{ or a }}}} that is not part "
            "of a field. A field is {{column}} or {{column|fallback}} — "
            "letters, digits and underscores only.")

    seen: list[str] = []
    optional: set[str] = set()
    for m in FIELD.finditer(whole):
        key = m.group(1).lower()
        if key not in seen:
            seen.append(key)
        if m.group(2) is not None:
            optional.add(key)
    return Message(name=name, subject=subject, text=body,
                   fields=tuple(seen), optional=frozenset(optional))


def load(directory: str) -> dict[str, Message]:
    """Every .txt in the folder, by name without the extension."""
    if not os.path.isdir(directory):
        raise MessageError(
            f"{directory} does not exist. Messages live in sender/messages/ "
            "and ship inside the image; if this is the deployed container, "
            "the Dockerfile is not copying the folder in.")
    out: dict[str, Message] = {}
    for entry in sorted(os.listdir(directory)):
        if not entry.endswith(".txt") or entry.startswith("."):
            continue
        name = entry[:-4]
        path = os.path.join(directory, entry)
        try:
            with open(path, "r", encoding="utf-8") as handle:
                raw = handle.read()
        except OSError as exc:
            raise MessageError(f"{path} could not be read: {exc}") from exc
        out[name] = parse(name, raw)
    if not out:
        raise MessageError(f"{directory} holds no .txt files, so there is "
                           "nothing any sender could point at.")
    return out


def check_senders(messages: dict, identities: dict) -> None:
    """Every sender names a message that exists. Raises at startup, not later."""
    for sender, who in sorted(identities.items()):
        wanted = getattr(who, "message", "")
        if not wanted:
            raise MessageError(
                f"sender {sender!r} has no 'message'. Give it the name of a "
                f"file in sender/messages/, without the .txt.")
        if wanted not in messages:
            have = ", ".join(sorted(messages)) or "none"
            raise MessageError(
                f"sender {sender!r} points at message {wanted!r}, which does "
                f"not exist. Files present: {have}.")


def row_for(recipient: str) -> dict:
    """The fields that come from the address rather than from a list."""
    recipient = (recipient or "").strip().lower()
    return {"email": recipient,
            "domain": recipient.split("@", 1)[1] if "@" in recipient else ""}


def sample_row(message: "Message", recipient: str) -> dict:
    """A row for the test button, which has no list behind it.

    The real send gets its columns from the CSV. The test send gets an
    address typed into a box, so every other field would be missing and
    render() would refuse — correctly, for a real send. Here that refusal
    is not useful: the point of the button is to see the message arrive.
    So each required field is filled with its own name in brackets, which
    is unmistakable in an inbox. No field is ever left blank and nothing
    is invented that could read as real.
    """
    row = row_for(recipient)
    for name in message.required:
        row[name] = "[" + name + "]"
    return row
