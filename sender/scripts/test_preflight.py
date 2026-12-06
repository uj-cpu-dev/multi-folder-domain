"""Can a half-configured domain get a message out? It must not."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import preflight as pf

PASS = FAIL = 0


def ok(name, cond, extra=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}" + (f"   {extra}" if extra else ""))


KEY = "p=" + "M" * 200


def zone(mx=True, spf=1, dkim="privateemail", dmarc=True, spf_text=None,
         dkim_key=KEY, rua=True, null_mx=False):
    """A fake DNS zone for one domain, built from what is and isn't there."""
    d = "example.com"
    records = {}
    if null_mx:
        records[(d, "MX")] = ["0 ."]
    elif mx:
        records[(d, "MX")] = ["10 mx1.privateemail.com.", "10 mx2.privateemail.com."]
    else:
        records[(d, "MX")] = []

    text = spf_text or "v=spf1 include:spf.privateemail.com ~all"
    records[(d, "TXT")] = ([text] * spf) + ["google-site-verification=abc"]

    for sel in pf.DKIM_SELECTORS:
        records[(f"{sel}._domainkey.{d}", "TXT")] = (
            [f"v=DKIM1; k=rsa; {dkim_key}"] if sel == dkim else []
        )

    rec = "v=DMARC1; p=none" + ("; rua=mailto:me@example.com" if rua else "")
    records[(f"_dmarc.{d}", "TXT")] = [rec] if dmarc else []

    def resolve(name, rtype):
        return list(records.get((name.rstrip("."), rtype), []))

    return resolve


print("\n\033[1mA DOMAIN THAT IS SET UP\033[0m")
c = pf.check_domain("example.com", zone())
ok("it is ready", c.ready, c.summary())
ok("MX found", c.mx)
ok("SPF found", c.spf)
ok("DKIM found", c.dkim)
ok("DMARC found", c.dmarc)
ok("and it names the selector", c.dkim_selector == "privateemail", c.dkim_selector)
ok("no problems", c.problems == (), str(c.problems))
ok("no warnings", c.warnings == (), str(c.warnings))
ok("the summary reads plainly", "is set up to send" in c.summary(), c.summary())


print("\n\033[1mroxyapples.com AS IT ACTUALLY IS TODAY\033[0m")
# MX and SPF, no DKIM, no DMARC — the real answer from the DNS check.
c = pf.check_domain("example.com", zone(dkim=None, dmarc=False))
ok("it is NOT ready", not c.ready)
ok("it says DKIM is missing", any("DKIM" in p for p in c.problems), str(c.problems))
ok("it says DMARC is missing", any("DMARC" in p for p in c.problems))
ok("but it does not complain about MX", not any("MX" in p for p in c.problems))
ok("or about SPF", not any("SPF" in p for p in c.problems))
ok("the summary lists both", c.summary().count(";") == 1, c.summary())


print("\n\033[1mEACH RECORD MISSING ON ITS OWN\033[0m")
for label, kwargs, word in [
    ("no MX",          dict(mx=False),      "MX"),
    ("a null MX",      dict(null_mx=True),  "null MX"),
    ("no SPF",         dict(spf=0),         "SPF"),
    ("two SPF records", dict(spf=2),        "SPF"),
    ("no DKIM",        dict(dkim=None),     "DKIM"),
    ("no DMARC",       dict(dmarc=False),   "DMARC"),
]:
    c = pf.check_domain("example.com", zone(**kwargs))
    ok(f"{label} stops it", not c.ready)
    ok(f"  and says so", any(word.lower() in p.lower() for p in c.problems),
       str(c.problems))


print("\n\033[1mTHINGS THAT LOOK RIGHT AND ARE NOT\033[0m")
c = pf.check_domain("example.com", zone(dkim_key="p="))
ok("a DKIM record with an empty key is not DKIM", not c.dkim)
ok("and it says the key is unusable",
   any("usable key" in p for p in c.problems), str(c.problems))

c = pf.check_domain("example.com", zone(dkim_key="p=" + "M" * 10))
ok("a key too short to be real is rejected", not c.dkim)

c = pf.check_domain("example.com", zone(dkim="default"))
ok("an older subscription on the 'default' selector is found", c.dkim)
ok("and the selector is reported", c.dkim_selector == "default")

c = pf.check_domain("example.com", zone(spf_text="v=spf1 include:_spf.google.com ~all"))
ok("SPF that omits the provider still counts as present", c.spf)
ok("but it warns", any("privateemail" in w for w in c.warnings), str(c.warnings))
ok("and a warning does not block sending", c.ready)

c = pf.check_domain("example.com", zone(rua=False))
ok("DMARC with no rua is accepted", c.dmarc and c.ready)
ok("with a warning", any("rua" in w for w in c.warnings))

ok("a blank domain is refused", not pf.check_domain("", zone()).ready)
ok("something that is not a domain is refused",
   not pf.check_domain("roxyapples", zone()).ready)


print("\n\033[1mA LONG DKIM KEY, SPLIT THE WAY DNS SPLITS IT\033[0m")
# A real key comes back as several quoted strings inside one record.
split = '"v=DKIM1; k=rsa; p=MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEA" "xyz' \
        + "M" * 180 + '"'
def split_zone(name, rtype):
    base = zone()(name, rtype)
    if name.rstrip(".").startswith("privateemail._domainkey"):
        return [split]
    return base
c = pf.check_domain("example.com", split_zone)
ok("a chunked key is joined back together", c.dkim, str(c.problems))
ok("so the domain is ready", c.ready)


print("\n\033[1mWHEN DNS ITSELF CANNOT ANSWER\033[0m")
def broken(name, rtype):
    raise pf.LookupFailed("timed out")

clock = [1000.0]
gate = pf.DomainGate(zone(), now=lambda: clock[0], ttl=60, grace=3600)
ok("a good domain passes the gate", gate.ready("example.com"))

gate._resolve = broken
clock[0] += 61                      # past the ttl, so it must re-check
ok("a DNS blip does not stop a domain that was fine a minute ago",
   gate.ready("example.com"))
c = gate.check("example.com")
ok("but it says it is working from the last good check",
   any("last good check" in w for w in c.warnings), str(c.warnings))

clock[0] += 4000                    # past the grace window
ok("after the grace window it fails closed", not gate.ready("example.com"))
c = gate.check("example.com")
ok("and says why", any("no recent good check" in p for p in c.problems),
   str(c.problems))

# A domain that was never good gets no grace at all.
gate2 = pf.DomainGate(broken, now=lambda: clock[0])
ok("a domain we never verified is never allowed", not gate2.ready("new.com"))


print("\n\033[1mTHE RECORD BEING REMOVED IS NOT A BLIP\033[0m")
clock = [1000.0]
state = {"dkim": "privateemail"}
def changing(name, rtype):
    return zone(dkim=state["dkim"])(name, rtype)

gate = pf.DomainGate(changing, now=lambda: clock[0], ttl=60, grace=3600)
ok("ready while the record is there", gate.ready("example.com"))
state["dkim"] = None                # somebody deletes it
ok("still ready inside the ttl (not re-checked yet)", gate.ready("example.com"))
clock[0] += 61
ok("NOT ready once it re-checks", not gate.ready("example.com"))
ok("a deleted record is not covered by the grace window",
   not gate.ready("example.com"))
ok("and it names what went", any("DKIM" in p for p in gate.check("example.com").problems))


print("\n\033[1mTHE CACHE\033[0m")
calls = []
def counting(name, rtype):
    calls.append(name)
    return zone()(name, rtype)

clock = [1000.0]
gate = pf.DomainGate(counting, now=lambda: clock[0], ttl=900)
gate.ready("example.com")
first = len(calls)
for _ in range(50):
    gate.ready("example.com")
ok("50 more sends cost no extra lookups", len(calls) == first, f"{len(calls)} vs {first}")
clock[0] += 901
gate.ready("example.com")
ok("it does re-check once the ttl passes", len(calls) > first)
before = len(calls)
gate.check("example.com", force=True)
ok("and force re-checks straight away", len(calls) > before)
gate.forget("example.com")
before = len(calls)
gate.ready("example.com")
ok("forgetting a domain makes the next check real", len(calls) > before)


print("\n\033[1mCHANGING THE DOMAIN IN THE CONFIG\033[0m")
# The whole point: swap the line, and an unprepared domain cannot send.
zones = {
    "roxyapples.com": zone(dkim=None, dmarc=False),
    "properdomain.com": zone(),
}
def multi(name, rtype):
    bare = name.rstrip(".")
    for d, z in zones.items():
        if bare == d or bare.endswith("." + d):
            return z(bare.replace(d, "example.com"), rtype)
    return []

gate = pf.DomainGate(multi)
ok("today's domain cannot send", not gate.ready("roxyapples.com"))
ok("and says exactly what to add",
   len(gate.check("roxyapples.com").problems) == 2,
   str(gate.check("roxyapples.com").problems))
ok("a properly set up one can", gate.ready("properdomain.com"))
ok("switching to an unprepared domain blocks sending, it does not guess",
   not gate.ready("neverheardof.com"))

print("\n\033[1mA RESOLVER THAT SAYS NO TO EVERYTHING\033[0m")
# A container with broken DNS answers NXDOMAIN for every name. That looks
# identical to a domain with no records, and the advice is opposite.
def nothing(name, rtype):
    return []

c = pf.check_domain("roxyapples.com", nothing)
ok("it is not ready", not c.ready)
ok("it does not claim four records are missing", len(c.problems) == 1, str(c.problems))
ok("it says nothing resolves", "nothing at all resolves" in c.problems[0])
ok("and warns the machine's DNS may be the problem",
   "DNS works" in c.problems[0], c.problems[0])
ok("it does not tell you to go and add DKIM",
   "Namecheap" not in c.problems[0] and "add TXT" not in c.problems[0])

# But a domain that genuinely resolves and is genuinely missing records
# must still get the specific advice.
def resolves_but_bare(name, rtype):
    if rtype == "NS" and name.rstrip(".") == "example.com":
        return ["ns1.registrar-servers.com."]
    return []

c = pf.check_domain("example.com", resolves_but_bare)
ok("a real domain with no mail records gets the specific list",
   len(c.problems) == 4, str(c.problems))
ok("including DKIM", any("DKIM" in p for p in c.problems))
ok("including SPF", any("SPF" in p for p in c.problems))

# And the half-configured real case is untouched by any of this.
c = pf.check_domain("example.com", zone(dkim=None, dmarc=False))
ok("MX and SPF present still gives the two specific problems",
   len(c.problems) == 2, str(c.problems))

print(f"\n\033[1m{PASS} passed, {FAIL} failed\033[0m\n")
sys.exit(1 if FAIL else 0)
