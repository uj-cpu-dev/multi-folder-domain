"""Can a half-filled template get out? It must not.

The one that matters: a field with no value and no fallback has to stop
the send. "Hello {{name}}," arriving in somebody's inbox is the single
most obvious sign of a machine, and it is a one-line mistake to make.
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SENDER = os.path.dirname(HERE)
sys.path.insert(0, SENDER)

import messages as M

PASS = FAIL = 0


def ok(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}" + (f"   {extra}" if extra else ""))


def bad(name, fn, needle=""):
    global PASS, FAIL
    try:
        fn()
    except M.MessageError as exc:
        if needle and needle.lower() not in str(exc).lower():
            FAIL += 1
            print(f"  FAIL {name}   wrong message: {exc}")
        else:
            PASS += 1
            print(f"  ok   {name}")
        return
    except Exception as exc:                                   # noqa: BLE001
        FAIL += 1
        print(f"  FAIL {name}   raised {type(exc).__name__}: {exc}")
        return
    FAIL += 1
    print(f"  FAIL {name}   it was accepted")


GOOD = """Subject: Quick question about roofing work in {{town}}

Hello {{name|there}},

I came across {{company}} while looking for roofers covering {{town}}.

Are you taking on new work at the moment?

UJ
"""

print("\n\033[1mREADING A FILE\033[0m")
m = M.parse("intro", GOOD)
ok("the subject comes off the first line",
   m.subject == "Quick question about roofing work in {{town}}", m.subject)
ok("the body is everything after it", m.text.startswith("Hello {{name|there}},"))
ok("the Subject line is not in the body", "Subject:" not in m.text)
ok("every field is found", set(m.fields) == {"town", "name", "company"},
   str(m.fields))
ok("a field with a fallback is optional", m.optional == frozenset({"name"}))
ok("the rest are required", set(m.required) == {"town", "company"},
   str(m.required))

ok("a blank line before Subject is tolerated",
   M.parse("x", "\n\n" + GOOD).subject.startswith("Quick question"))
ok("a byte-order mark is tolerated",
   M.parse("x", "﻿" + GOOD).subject.startswith("Quick question"))
ok("windows line endings are tolerated",
   M.parse("x", GOOD.replace("\n", "\r\n")).text.startswith("Hello"))
ok("lower-case 'subject:' works", M.parse("x", GOOD.replace("Subject:", "subject:")
                                          ).subject.startswith("Quick"))

print("\n\033[1mA FILE THAT IS WRONG STOPS THE DEPLOY\033[0m")
bad("an empty file", lambda: M.parse("x", "   \n  "), "empty")
bad("no Subject line", lambda: M.parse("x", "Hello there\n\nbody"), "first line")
bad("an empty subject", lambda: M.parse("x", "Subject:   \n\nbody"), "subject is empty")
bad("a subject with no body", lambda: M.parse("x", "Subject: Hi\n\n   "), "no body")
bad("a half-written field",
    lambda: M.parse("x", "Subject: Hi {{town\n\nbody"), "not part of a field")
bad("a field with a space in the name",
    lambda: M.parse("x", "Subject: Hi\n\nHello {{first name}}"),
    "not part of a field")

print("\n\033[1mFILLING IT IN\033[0m")
row = {"town": "Hull", "name": "Sam", "company": "Example Roofing"}
subject, body = m.render(row)
ok("the subject is filled", subject == "Quick question about roofing work in Hull",
   subject)
ok("the body is filled", "I came across Example Roofing" in body)
ok("and nothing is left over", "{{" not in subject and "{{" not in body)

subject, body = m.render({"town": "Hull", "name": "", "company": "Acme"})
ok("an empty cell uses the fallback", body.startswith("Hello there,"), body[:24])

ok("column names are matched without case",
   m.render({"Town": "Hull", "Name": "Sam", "COMPANY": "Acme"})[0].endswith("Hull"))
ok("surrounding whitespace in a cell is trimmed",
   m.render({"town": "  Hull  ", "name": "Sam", "company": "Acme"})[0]
   .endswith("Hull"))

print("\n\033[1mA MISSING FIELD STOPS THE SEND\033[0m")
# The whole point of the module.
bad("no company, no fallback, no send",
    lambda: m.render({"town": "Hull", "name": "Sam"}), "no value for")
bad("  and it names the field",
    lambda: m.render({"town": "Hull", "name": "Sam"}), "{{company}}")
bad("  an empty cell is the same as a missing one",
    lambda: m.render({"town": "Hull", "name": "Sam", "company": "   "}),
    "{{company}}")
bad("  several missing fields are all named",
    lambda: m.render({"name": "Sam"}), "{{company}}, {{town}}")
try:
    m.render({"name": "Sam"})
except M.MessageError as exc:
    ok("  and it suggests the fallback syntax", "|something}}" in str(exc), str(exc))

print("\n\033[1mFIELDS THAT COME FROM THE ADDRESS\033[0m")
addr = M.parse("a", "Subject: Hi\n\nWriting to {{email}} at {{domain}}.")
s2, b2 = addr.render(M.row_for("Sam@Example-Roofing.CO.UK"))
ok("email and domain are filled from the recipient",
   "sam@example-roofing.co.uk" in b2 and "example-roofing.co.uk" in b2, b2)
ok("and they are not counted as list columns", addr.required == (), str(addr.required))

print("\n\033[1mA FOLDER OF MESSAGES\033[0m")
d = tempfile.mkdtemp()
open(os.path.join(d, "intro.txt"), "w").write(GOOD)
open(os.path.join(d, "followup.txt"), "w").write(
    "Subject: Following up — {{company}}\n\nJust bumping this up.\n\nUJ\n")
open(os.path.join(d, "notes.md"), "w").write("not a message")
open(os.path.join(d, ".hidden.txt"), "w").write("Subject: x\n\ny")
loaded = M.load(d)
ok("both .txt files load", set(loaded) == {"intro", "followup"}, str(set(loaded)))
ok("other extensions are ignored", "notes" not in loaded)
ok("dotfiles are ignored", ".hidden" not in loaded)
bad("a folder that is not there", lambda: M.load(os.path.join(d, "nope")),
    "does not exist")
bad("a folder with no messages", lambda: M.load(tempfile.mkdtemp()), "no .txt")

# one bad file stops everything, rather than loading the rest quietly
open(os.path.join(d, "broken.txt"), "w").write("no subject here")
bad("one broken file stops the whole load", lambda: M.load(d), "first line")


print("\n\033[1mEVERY SENDER POINTS AT A REAL MESSAGE\033[0m")
class Who:
    def __init__(self, message):
        self.message = message

good = {"intro": loaded["intro"]}
M.check_senders(good, {"roxy": Who("intro")})
ok("a sender pointing at a real file is fine", True)
bad("a sender pointing at nothing",
    lambda: M.check_senders(good, {"roxy": Who("missing")}), "does not exist")
bad("  and it lists what does exist",
    lambda: M.check_senders(good, {"roxy": Who("missing")}), "intro")
bad("a sender with no message at all",
    lambda: M.check_senders(good, {"roxy": Who("")}), "has no 'message'")


print("\n\033[1mTHE TEST BUTTON HAS NO LIST BEHIND IT\033[0m")
m = M.parse("intro", "Subject: work in {{town}}\n\nHi {{name|there}}, "
                      "{{company}} covers {{town}}. {{email}} {{domain}}")
row = M.sample_row(m, "Sam@Example.CO.UK")
ok("the address still comes from the address",
   row["email"] == "sam@example.co.uk" and row["domain"] == "example.co.uk")
ok("every required field is filled, none left blank",
   row["town"] == "[town]" and row["company"] == "[company]")
ok("a field with a fallback is left to its fallback",
   "name" not in row)
subj, body = m.render(row)
ok("so the test send renders instead of refusing",
   subj == "work in [town]" and "[company] covers [town]" in body)
ok("and the fallback is what shows", "Hi there," in body)
ok("nothing unrendered survives", "{{" not in subj + body)
ok("a template needing no columns is untouched",
   M.sample_row(M.parse("p", "Subject: s\n\nhi {{email}}"),
                 "a@b.co") == {"email": "a@b.co", "domain": "b.co"})

print("\n\033[1mTHE FILES THAT ACTUALLY SHIP\033[0m")
shipped_dir = os.path.join(SENDER, "messages")
if os.path.isdir(shipped_dir):
    try:
        shipped = M.load(shipped_dir)
        ok(f"{len(shipped)} message file(s) parse", True)
        for name, msg in sorted(shipped.items()):
            ok(f"  {name}: subject is not empty", bool(msg.subject))
            ok(f"  {name}: body is not empty", bool(msg.text.strip()))
            # Every required field is a promise that the list will have a
            # column of that name. Worth seeing in the output.
            print(f"       needs {msg.required or '(nothing)'}"
                  f"  optional {tuple(sorted(msg.optional)) or '()'}")
    except M.MessageError as exc:
        ok("the shipped messages parse", False, str(exc))
else:
    ok("sender/messages/ exists", False, "the folder is missing")

print(f"\n\033[1m{PASS} passed, {FAIL} failed\033[0m\n")
sys.exit(1 if FAIL else 0)
