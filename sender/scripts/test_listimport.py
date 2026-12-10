"""Vendor CSVs are not clean, so these tests are mostly dirty files.

The cases here are the ones that actually turn up: a file saved by Excel
on Windows, a column of addresses pasted out of a spreadsheet with no
header, an address written mid-sentence in a notes field, a row that
holds two contacts, and a header row that repeats a column name. Any of
those silently losing addresses would look like a short list rather than
a bug, which is why they are tested rather than assumed.

    python3 scripts/test_listimport.py
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SENDER = os.path.dirname(HERE)
sys.path.insert(0, SENDER)

import listimport as L                                        # noqa: E402

PASS = FAIL = 0


def ok(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  \033[32m✓\033[0m {name}")
    else:
        FAIL += 1
        print(f"  \033[31m✗ {name}\033[0m" + (f"  — {extra}" if extra else ""))


def addrs(data, name="t.csv"):
    return [f.address for f in L.scan(data, name).found]


print("\n\033[1mIT FINDS ADDRESSES WHEREVER THEY ARE\033[0m")
ok("a plain email column",
   addrs(b"name,email\nSam,sam@a.co.uk\n") == ["sam@a.co.uk"])
ok("a column called something else entirely",
   addrs(b"company,Contact Details\nAcme,pat@b.com\n") == ["pat@b.com"])
ok("an address written inside a sentence",
   addrs(b"company,notes\nAcme,\"ring first, or email jo@c.org\"\n")
   == ["jo@c.org"])
ok("two addresses in one row, both kept",
   addrs(b"a,b\nsam@d.com,pat@d.com\n") == ["sam@d.com", "pat@d.com"])
ok("a bare column with no header at all",
   addrs(b"sam@e.com\npat@e.com\n") == ["sam@e.com", "pat@e.com"])

s = L.scan(b"name,email\nSam,sam@a.co.uk\n")
ok("and it reports which column they came from",
   s.email_columns == ("email",), str(s.email_columns))

print("\n\033[1mFILES AS THEY ACTUALLY ARRIVE\033[0m")
ok("semicolons, as Excel writes in much of Europe",
   addrs("name;email\nJosé;jose@f.es\n".encode("utf-8")) == ["jose@f.es"])
ok("tabs", addrs(b"name\temail\nSam\tsam@g.com\n") == ["sam@g.com"])
ok("a utf-8 BOM, which Excel adds",
   addrs("﻿name,email\nSam,sam@h.com\n".encode("utf-8"))
   == ["sam@h.com"])
ok("cp1252 from Windows Excel",
   addrs("name,email\nR\xe9mi,remi@i.fr\n".encode("cp1252"))
   == ["remi@i.fr"])
ok("windows line endings",
   addrs(b"name,email\r\nSam,sam@j.com\r\n") == ["sam@j.com"])
ok("blank spacer rows are skipped",
   L.scan(b"name,email\n\nSam,sam@k.com\n\n").rows_read == 1)
ok("short rows do not crash it",
   addrs(b"a,b,c\nx,sam@l.com\n") == ["sam@l.com"])

s = L.scan("name,email\nR\xe9mi,remi@i.fr\n".encode("cp1252"))
ok("the encoding is reported", s.encoding == "cp1252", s.encoding)
ok("the accented name survives", "Rémi" in str(s.found[0].row), str(s.found[0].row))

print("\n\033[1mWHAT IT REFUSES\033[0m")
ok("a duplicate is counted once",
   addrs(b"e\nsam@m.com\nSAM@M.COM\n") == ["sam@m.com"])
ok("...and reported", L.scan(b"e\nsam@m.com\nsam@m.com\n").duplicates == 1)
ok("case and spacing are normalised",
   addrs(b"e\n  Sam.Jones@N.COM  \n") == ["sam.jones@n.com"])
ok("a trailing full stop is not part of the address",
   addrs(b"notes\n\"write to sam@o.com.\"\n") == ["sam@o.com"])
for bad in (b"e\nnot-an-address\n", b"e\nsam@\n", b"e\n@o.com\n",
            b"e\nsam@o\n", b"e\nsam@o.1\n", b"e\nsam..j@o.com\n"):
    ok(f"rejects {bad.decode().splitlines()[1]!r}", addrs(bad) == [],
       str(addrs(bad)))

print("\n\033[1mROLE ADDRESSES ARE HELD, NOT DROPPED\033[0m")
s = L.scan(b"e\nnoreply@p.com\nsam@p.com\nabuse@p.com\n")
ok("they are found", len(s.found) == 3, str(len(s.found)))
ok("but kept out of the sendable set",
   [f.address for f in s.usable] == ["sam@p.com"],
   str([f.address for f in s.usable]))
ok("and listed so they can be overruled",
   len(s.role_held) == 2, str(s.role_held))
ok("postmaster is one of them", L.scan(b"e\npostmaster@q.com\n").usable == [])
ok("a real person is not",
   len(L.scan(b"e\nadministrator@q.com\n").usable) == 1)

print("\n\033[1mTHE OTHER COLUMNS ARE KEPT\033[0m")
s = L.scan(b"company,town,trade,email\nAcme,Hull,roofing,sam@r.com\n")
ok("every column is stored against the address",
   s.found[0].row["town"] == "Hull"
   and s.found[0].row["trade"] == "roofing", str(s.found[0].row))
ok("and the column names are reported",
   s.columns == ("company", "town", "trade", "email"), str(s.columns))
ok("both addresses in a row share that row's columns",
   all(f.row["town"] == "Hull" for f in
       L.scan(b"town,a,b\nHull,x@s.com,y@s.com\n").found))
s = L.scan(b"email,name,email\nsam@t.com,Sam,sam2@t.com\n")
ok("a repeated header name does not swallow a column",
   len(s.columns) == 3 and len(set(s.columns)) == 3, str(s.columns))

print("\n\033[1mFILES THAT SHOULD BE REFUSED OUTRIGHT\033[0m")
try:
    L.scan(b"")
    ok("an empty file is refused", False, "it was accepted")
except L.ListError as exc:
    ok("an empty file is refused", "empty" in str(exc), str(exc))
try:
    L.scan(b"\x00\x01\x02\xff\xfe binary \x00")
    ok("a binary file does not crash it", True)
except L.ListError:
    ok("a binary file does not crash it", True)
except Exception as exc:                                   # noqa: BLE001
    ok("a binary file does not crash it", False, repr(exc))

print("\n\033[1mTHE REPORT ADDS UP\033[0m")
s = L.scan(b"e\nsam@u.com\npat@u.com\nsam@u.com\nnoreply@u.com\nrubbish\n")
rows = L.funnel(s, on_cooldown=1)
total = rows[-1]
ok("the last line is what will actually send",
   total[1] == "ready to send", str(total))
ok("and it is found minus every deduction",
   total[0] == len(s.usable) - 1, f"{total[0]} vs {len(s.usable) - 1}")
ok("every deduction says why",
   all(r[2] for r in rows[:-1]), str([r for r in rows if not r[2]]))
ok("a clean file shows no deduction lines",
   len(L.funnel(L.scan(b"e\na@v.com\n"))) == 3,
   str(L.funnel(L.scan(b"e\na@v.com\n"))))

print(f"\n\033[1m{PASS} passed, {FAIL} failed\033[0m")
sys.exit(1 if FAIL else 0)
