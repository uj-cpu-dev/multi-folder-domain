"""The scorer only earns its place if its numbers mean something.

Two properties matter more than any individual weight. First, it must
never block: whatever it finds, it returns a score and the caller is
free to send. Second, it must be ordered correctly — a tracking pixel
has to cost more than an extra font, or the panel teaches the wrong
lesson. Those are the things tested here, rather than the exact
arithmetic, which is judgement and will be tuned.

    python3 scripts/test_mailscore.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SENDER = os.path.dirname(HERE)
sys.path.insert(0, SENDER)

import mailscore as S                                         # noqa: E402

PASS = FAIL = 0


def ok(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  \033[32m✓\033[0m {name}")
    else:
        FAIL += 1
        print(f"  \033[31m✗ {name}\033[0m" + (f"  — {extra}" if extra else ""))


PLAIN_H = ("<p>Hello there,</p><p>I came across your company while looking "
           "for trades covering Hull. Are you taking on new work at the "
           "moment? If so I will send over the details.</p><p>UJ</p>")
PLAIN_T = ("Hello there,\n\nI came across your company while looking for "
           "trades covering Hull. Are you taking on new work at the moment? "
           "If so I will send over the details.\n\nUJ")


def sc(subject="Quick question about work in Hull", html=PLAIN_H,
       text=PLAIN_T):
    return S.score(subject, html, text)


print("\n\033[1mA PLAIN MESSAGE SCORES WELL\033[0m")
base = sc()
ok("a plain text-only message is near full marks", base.value >= 95,
   str(base.value))
ok("and reads as good", base.kind == "good", base.kind)
ok("every check carries a reason", all(c.note for c in base.checks))
ok("the good ones cost nothing",
   all(c.cost == 0 for c in base.checks if c.kind == "good"))

print("\n\033[1mIT NEVER BLOCKS\033[0m")
worst = S.score("FREE MONEY!!! ACT NOW!!!",
                '<p style="background-color:#ff0;font-family:Comic Sans;'
                'font-size:40px">hi</p>'
                '<img src="https://t.co/p.gif" width="1" height="1">'
                '<a href="https://bit.ly/x">a</a>'
                '<a href="https://bit.ly/y">b</a>'
                '<a href="https://bit.ly/z">c</a>', "hi")
ok("the worst message still returns a score", isinstance(worst.value, int))
ok("it never goes below zero", worst.value >= 0, str(worst.value))
ok("and it is scored badly", worst.kind == "bad", str(worst.value))
ok("it says the pixel is a pixel",
   any("invisible" in c.title for c in worst.checks),
   str([c.title for c in worst.checks]))
ok("it names the shortener",
   any("bit.ly" in c.title or "t.co" in c.title for c in worst.checks),
   str([c.title for c in worst.checks]))
ok("nothing raises", S.score("", "", "").value >= 0)
ok("None-ish input does not crash", S.score(None, None, None).value >= 0)

print("\n\033[1mTHE ORDERING IS THE POINT\033[0m")
pixel = sc(html=PLAIN_H + '<img src="https://x/p.gif" width="1" height="1">')
extra_font = sc(html=PLAIN_H.replace("<p>Hello",
                                     '<p style="font-family:Georgia">Hello'))
ok("a tracking pixel costs more than an extra font",
   pixel.value < extra_font.value,
   f"pixel {pixel.value} vs font {extra_font.value}")

remote = sc(html=PLAIN_H + '<img src="https://x/logo.png" width="300">')
attached = sc(html=PLAIN_H + '<img src="cid:logo" width="300">')
ok("a remote image costs more than an attached one",
   remote.value < attached.value,
   f"remote {remote.value} vs attached {attached.value}")

shortened = sc(html=PLAIN_H + '<a href="https://bit.ly/x">x</a>')
full = sc(html=PLAIN_H + '<a href="https://www.linkedin.com/in/uj">x</a>')
ok("a shortener costs more than the full address",
   shortened.value < full.value,
   f"short {shortened.value} vs full {full.value}")
ok("one real link costs nothing at all", full.value == base.value,
   f"{full.value} vs {base.value}")

print("\n\033[1mTHE THINGS UJ ASKED FOR ARE NOT PUNISHED\033[0m")
ok("a LinkedIn link is free",
   sc(html=PLAIN_H + '<a href="https://www.linkedin.com/in/uj">my '
      'LinkedIn</a>').value == base.value)
ok("bold and italic are free",
   sc(html=PLAIN_H.replace("UJ", "<b>UJ</b> <i>here</i>")).value
   == base.value)
ok("a bulleted list is free",
   sc(html=PLAIN_H + "<ul><li>roofing</li><li>guttering</li></ul>").value
   == base.value)
ok("two links are still free",
   sc(html=PLAIN_H + '<a href="https://a.com">a</a>'
      '<a href="https://b.com">b</a>').value == base.value)
ok("the third link starts to cost",
   sc(html=PLAIN_H + '<a href="https://a.com">a</a>'
      '<a href="https://b.com">b</a>'
      '<a href="https://c.com">c</a>').value < base.value)

print("\n\033[1mINDIVIDUAL CHECKS\033[0m")
ok("a missing text part is the worst single thing",
   S.score("x", PLAIN_H, "").value < 75, str(S.score("x", PLAIN_H, "").value))
ok("a shouting subject is caught",
   sc(subject="URGENT REPLY NEEDED NOW").value < base.value)
ok("a normal subject with one capital word is not",
   sc(subject="Quick question about work in HULL").value == base.value)
ok("two exclamation marks are caught",
   sc(subject="Hello! Are you free!").value < base.value)
ok("one is fine", sc(subject="Quick question about Hull work!").value
   == base.value)
ok("a background colour is caught",
   sc(html='<p style="background-color:#ffee00">' + PLAIN_H + "</p>").value
   < base.value)
ok("transparent is not a background colour",
   sc(html='<p style="background-color:transparent">' + PLAIN_H
      + "</p>").value == base.value)
ok("a very short body is flagged",
   S.score("hi", "<p>click here</p>", "click here").value < base.value)
ok("a long subject is flagged",
   sc(subject="x" * 90).value < base.value)

print("\n\033[1mTHE SCORE AND THE CHECKS AGREE\033[0m")
for case in (base, pixel, worst, remote, shortened):
    expected = max(0, min(100, 100 - sum(c.cost for c in case.checks)))
    ok(f"score {case.value} is exactly its deductions", case.value == expected,
       f"{case.value} vs {expected}")

print(f"\n\033[1m{PASS} passed, {FAIL} failed\033[0m")
sys.exit(1 if FAIL else 0)
