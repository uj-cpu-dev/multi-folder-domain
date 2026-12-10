"""The sanitiser decides what gets signed with our DKIM key.

Most of this file is adversarial on purpose. The compose box accepts a
paste, a paste can carry anything, and whatever survives goes out under
our own domain's signature. So the tests below are less "does it format
nicely" and more "what happens when someone pastes a page that is trying
something". A whitelist that quietly lets one thing through is worth no
more than no whitelist at all.

    python3 scripts/test_maildoc.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SENDER = os.path.dirname(HERE)
sys.path.insert(0, SENDER)

import maildoc as M                                           # noqa: E402
from messages import MessageError                             # noqa: E402

PASS = FAIL = 0


def ok(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  \033[32m✓\033[0m {name}")
    else:
        FAIL += 1
        print(f"  \033[31m✗ {name}\033[0m" + (f"  — {extra}" if extra else ""))


def gone(name, raw, needle):
    html, _ = M.clean(raw)
    ok(name, needle.lower() not in html.lower(), html[:90])


print("\n\033[1mNOTHING THAT COULD EXECUTE SURVIVES\033[0m")
gone("a script tag", "<p>hi</p><script>alert(1)</script>", "alert")
gone("...including its contents",
     "<script>var x=1</script>", "var x")
gone("an onclick", '<p onclick="alert(1)">hi</p>', "onclick")
gone("an onerror on an image",
     '<img src="https://x/y.png" onerror="alert(1)">', "onerror")
gone("a javascript: href", '<a href="javascript:alert(1)">x</a>',
     "javascript")
gone("a data: href", '<a href="data:text/html,<b>x">x</a>', "data:")
gone("an iframe", '<iframe src="https://evil"></iframe>', "iframe")
gone("an embedded object", '<object data="x.swf"></object>', "object")
gone("a form", '<form action="https://evil"><input name=p></form>', "form")
gone("a style block", "<style>body{display:none}</style><p>hi</p>",
     "display:none")
gone("url() inside a style",
     '<p style="background:url(https://evil/pixel.gif)">hi</p>', "url(")
gone("an IE expression",
     '<p style="width:expression(alert(1))">hi</p>', "expression")
gone("an @import", '<p style="@import url(x)">hi</p>', "import")
gone("an svg", '<svg><script>alert(1)</script></svg>', "alert")

html, dropped = M.clean("<p>hi</p><script>alert(1)</script>")
ok("the text around it is kept", "hi" in html, html)
ok("and it says what it took out", any("script" in d for d in dropped),
   str(dropped))

print("\n\033[1mWHAT A PASTE FROM WORD DRAGS IN\033[0m")
word = ('<p class=MsoNormal style="mso-margin-top-alt:auto;color:#333">'
        '<o:p></o:p><span lang=EN-GB>Hello</span></p>')
html, _ = M.clean(word)
ok("mso properties go", "mso-" not in html, html)
ok("the o:p tag goes", "o:p" not in html, html)
ok("class goes", "MsoNormal" not in html, html)
ok("lang goes", "lang=" not in html, html)
ok("the colour it set is kept", "color:#333" in html, html)
ok("and so are the words", "Hello" in html, html)

print("\n\033[1mSTRUCTURE IS REPAIRED, NOT TRUSTED\033[0m")
html, _ = M.clean("<p>one<b>two")
ok("an unclosed tag is closed", html.count("<b>") == html.count("</b>") == 1
   and html.endswith("</p>"), html)
html, _ = M.clean("stray </b> here")
ok("a stray closing tag is ignored", "</b>" not in html, html)
html, _ = M.clean("<p>a<div>b</div>c</p>")
ok("a block inside a paragraph still balances",
   html.count("<div>") == html.count("</div>"), html)
html, _ = M.clean("<b>bold <i>both</b> italic</i>")
ok("crossed tags do not leak formatting onward",
   html.count("<b>") == html.count("</b>"), html)

print("\n\033[1mESCAPING\033[0m")
html, _ = M.clean("<p>Smith & Sons</p>")
ok("a bare ampersand is escaped", "&amp;" in html, html)
html, _ = M.clean("<p>5 < 6 and 7 > 6</p>")
ok("bare angle brackets are escaped",
   "&lt;" in html and "&gt;" in html, html)
html, _ = M.clean('<a href="https://x/?a=1&b=2">x</a>')
ok("an ampersand in a URL is escaped", "&amp;b=2" in html, html)

print("\n\033[1mWHAT IS ALLOWED THROUGH\033[0m")
html, _ = M.clean('<a href="https://www.linkedin.com/in/uj">my LinkedIn</a>')
ok("an https link", 'href="https://www.linkedin.com/in/uj"' in html, html)
html, _ = M.clean('<a href="mailto:info@mail-activity.com">mail me</a>')
ok("a mailto link", "mailto:info@" in html, html)
html, _ = M.clean('<img src="cid:logo1" alt="logo">')
ok("an attached image", "cid:logo1" in html, html)
html, _ = M.clean('<p style="color:#c00;font-size:18px;'
                  'background-color:#ffe">x</p>')
ok("the colours and sizes you chose",
   all(s in html for s in ("color:#c00", "font-size:18px",
                           "background-color:#ffe")), html)
html, _ = M.clean('<p style="position:fixed;color:red">x</p>')
ok("but not layout properties that break in Outlook",
   "position" not in html and "color:red" in html, html)
html, _ = M.clean('<font color="#ff0000" face="Georgia" size="5">big</font>')
ok("a <font> tag becomes inline styles",
   "color:#ff0000" in html and "Georgia" in html
   and "font-size:24px" in html and "<font" not in html, html)
html, _ = M.clean("<ul><li>a</li><li>b</li></ul><ol><li>c</li></ol>")
ok("lists", "<ul>" in html and "<ol>" in html, html)

print("\n\033[1mTHE PLAIN-TEXT HALF\033[0m")
t = M.to_text('<p>See <a href="https://example.com/x">our work</a> here.</p>')
ok("a link keeps its address", "our work (https://example.com/x)" in t, t)
t = M.to_text('<a href="https://example.com">https://example.com</a>')
ok("but is not said twice when they match", t == "https://example.com", t)
t = M.to_text('<a href="mailto:a@b.co">a@b.co</a>')
ok("a mailto reads as the address", t == "a@b.co", t)
t = M.to_text("<p>one</p><p>two</p>")
ok("paragraphs become blank lines", t == "one\n\ntwo", repr(t))
t = M.to_text("line<br>break")
ok("a br is one newline", t == "line\nbreak", repr(t))
t = M.to_text("<ul><li>a</li><li>b</li></ul>")
ok("a bulleted list", "- a" in t and "- b" in t, repr(t))
t = M.to_text("<ol><li>first</li><li>second</li></ol>")
ok("a numbered list counts", "1. first" in t and "2. second" in t, repr(t))
t = M.to_text("<p>a</p>" * 6)
ok("never more than one blank line", "\n\n\n" not in t, repr(t))
t = M.to_text('<p>hi</p><script>alert(1)</script>')
ok("script contents never reach the text part", "alert" not in t, t)
t = M.to_text('<img src="x" alt="our van">')
ok("an image becomes its alt text", t == "[our van]", t)
t = M.to_text('<img src="x">')
ok("and nothing at all without one", t == "", repr(t))
t = M.to_text("<p>Smith &amp; Sons</p>")
ok("entities are decoded, not left raw", t == "Smith & Sons", t)

print("\n\033[1mMERGING\033[0m")
d = M.Document(subject="work in {{town}}",
               html="<p>Hi {{name|there}}, {{company}} covers {{town}}.</p>")
ok("it finds the fields",
   set(d.fields) == {"town", "name", "company"}, str(d.fields))
ok("it knows which may be empty", d.optional == frozenset({"name"}),
   str(d.optional))
ok("and which may not",
   set(d.required) == {"town", "company"}, str(d.required))

subj, h, t = M.render(d, {"town": "Hull", "company": "Smith & Sons"})
ok("the subject merges", subj == "work in Hull", subj)
ok("the fallback is used when a cell is empty", "Hi there," in h, h)
ok("the HTML half escapes the ampersand", "Smith &amp; Sons" in h, h)
ok("the text half does not", "Smith & Sons" in t, t)

subj, h, t = M.render(d, {"town": "Hull", "company": "<script>x</script>"})
ok("a value that looks like a tag cannot become one",
   "<script>" not in h and "&lt;script&gt;" in h, h)

try:
    M.render(d, {"town": "Hull"})
    ok("an empty required field stops the send", False, "it was accepted")
except MessageError as exc:
    ok("an empty required field stops the send", "{{company}}" in str(exc),
       str(exc))
try:
    M.render(d, {"town": "Hull", "company": "   "})
    ok("whitespace does not count as a value", False, "it was accepted")
except MessageError:
    ok("whitespace does not count as a value", True)

print("\n\033[1mROUND TRIP\033[0m")
raw = ('<div class=x onclick="bad()"><font face="Arial">Hello '
       '<b>there</b></font><script>bad()</script>'
       '<p>See <a href="https://www.linkedin.com/in/uj">my LinkedIn</a>.</p>'
       '</div>')
h, dropped = M.clean(raw)
d = M.Document(subject="hi", html=h)
subj, out_h, out_t = M.render(d, {})
ok("nothing executable survived the whole trip",
   not any(s in out_h.lower() for s in ("script", "onclick", "bad()")), out_h)
ok("the words survived", "Hello" in out_t and "there" in out_t, out_t)
ok("the link survived in both parts",
   "linkedin.com/in/uj" in out_h and "linkedin.com/in/uj" in out_t,
   out_t)

print(f"\n\033[1m{PASS} passed, {FAIL} failed\033[0m")
sys.exit(1 if FAIL else 0)
