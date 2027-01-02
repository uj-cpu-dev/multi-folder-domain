# Sender

A small tool for sending a few careful emails a day to contractors and
vendors, from domains you own, without burning those domains.

It is a dashboard you sign in to. You write a message, send yourself a
copy, and only then can you arm it for a real list. Nothing goes out
that you have not personally armed that day, for that domain.

---

## The shape of it in one picture

```
you ──► dashboard ──► the ledger ──► the runner ──► Namecheap ──► recipient
        (a web page)   (sqlite)      (one thread)    (SMTP 587)

        write          every send     sends one      your message
        test           and refusal    at a time,     goes out from
        arm            written here   inside the     your domain
                       and never      allowed hours
                       deleted
```

**The ledger is the brain.** Every send, every refusal, every opt-out
lives in one SQLite file and is never deleted. Caps, cooldowns, the
queue and the bounce rate are all just questions asked of it. That is
why two copies of the app cannot double-send, and why the numbers on
the page always match what actually happened.

---

## The one rule worth knowing

**Nothing sends until you arm it.** Write → send yourself a test copy →
arm. Per domain, per day. The arm expires at midnight. If anything looks
wrong you press Pause and the run stops mid-way, keeping its place.

On top of that: Monday to Thursday only, inside set hours, a daily cap,
an hourly cap, and nobody hears from you twice inside thirty days.

---

## Running it

### On your own machine

One command. No Docker, no AWS, no domain, no certificates.

```bash
cd sender
python3 scripts/run_local.py native
```

On Windows, double-click `scripts\run-native.cmd`, or:

```
py scripts\run_local.py native
```

It makes its own Python environment in `sender/.local-venv`, installs
the two things the app needs, checks `sender.json`, starts the app,
signs in to it to prove it really works, and prints where to go.

**The first run shows you a sign-in in a box and waits for you to save
it.** That is local only — it has nothing to do with the deployed one,
and nothing here can read the server's.

```
python3 scripts/run_local.py native           start it, and prove it works
python3 scripts/run_local.py native signin    show the sign-in again
python3 scripts/run_local.py native status    is it up, and on what
python3 scripts/run_local.py native logs      follow the log
python3 scripts/run_local.py native stop      stop it
python3 scripts/run_local.py native stopall   stop every copy
python3 scripts/run_local.py native unlock    clear a 5-attempt lockout
python3 scripts/run_local.py native clean     remove everything it made
```

Then open **http://127.0.0.1:3000** in a browser *on that machine*. It
binds to loopback only, so nothing else on the network can reach it.

**Port already busy?** It sorts itself out. If the thing on the port is
another copy of this app, it stops that one and takes the port back. If
it is something else, it moves up to the next free port and says so.
Name a port yourself with `PORT=3100` and it will never quietly use a
different one — it stops and tells you what is there.

### In a container, the way the server does

```bash
cd sender
python3 scripts/run_local.py
```

Same subcommands, minus `native`. Needs Docker or Podman. Useful for
checking the image builds; not needed day to day.

> On Windows a Linux container needs WSL2 or Hyper-V, which needs
> nested virtualisation, which most rented Windows boxes do not have.
> That is what `native` is for.

### On the box

You do not run anything. Push to `main` and the pipeline does it:

```bash
git add -A && git commit -m "..." && git push
```

The workflow checks `sender.json` first, uploads, builds the container
on the EC2 instance and points Caddy at it. If the container does not
come up healthy, the release **rolls itself back** and the logs are
fetched for you automatically.

Check `sender.json` before you push, and save yourself a round trip:

```bash
python3 sender/scripts/check_config.py
```

---

## Where the passwords come from

There are **two different passwords** and they are easy to confuse.

### 1. The sign-in — getting into the dashboard

| | user name | password |
|---|---|---|
| **locally** | made for you on first run, shown in a box | same |
| **on the box** | `SENDER_USER` repository secret | `SENDER_PASSWORD_HASH` repository secret |

Locally it is generated and saved to `sender/.local-credentials.json`
(git-ignored). `native signin` prints it again whenever you need it.

For the deployed one, make the pair on your own machine:

```bash
python3 sender/scripts/make_password.py
```

You type a password; it prints a random user name and a one-way scramble
of what you typed. **The password itself never leaves your machine** —
the server can check a password without ever being able to read one.
Paste the two values into the repository secrets.

### 2. The mailbox password — actually sending

Each domain names an environment variable in `sender.json`. Never the
password, only its **name**:

```json
"mail": {
  "domain": "mail-activity.com",
  "mailbox": "info",
  "passwordEnv": "SMTP_PASSWORD_MAIL"
}
```

**On the box:** add a repository secret called `SMTP_PASSWORD_MAIL`.
`sender/site.json` says `"secretEnv": ["SMTP_PASSWORD_*", ...]`, so any
secret matching that pattern is forwarded — **adding a domain never
means editing the workflow**. On the way through, `deploy.py` base64
encodes it and hands the container `SMTP_PASSWORD_MAIL_B64`, because a
password with a quote or a `$` in it does not survive a compose file
otherwise. The app reads either form.

**Locally:** there is no mailbox password, on purpose. The local copy
says *"no SMTP password, so nothing can actually send"* and it means it:
it can do everything except hand a message to the mail server. If you
want one real test copy to yourself:

```bash
SMTP_PASSWORD_MAIL='…' python3 scripts/run_local.py native
```

I would do that on your own machine, not on a rented one, and for a
single copy to yourself rather than a list.

---

## The settings file

`sender/sender.json` holds every number that decides who gets email and
when. No key has a default — remove one and the container refuses to
start, which fails the healthcheck and rolls the release back. That is
deliberate: a missing rule must never quietly become a guess.

```json
{
  "timezone": "Europe/London",
  "sendDays": [1, 2, 3, 4],          // Monday is 1. Mon-Thu, never Fri-Sun
  "windowStart": "09:00",            // the default hours …
  "windowEnd": "17:00",
  "providerDailyLimit": 550,         // Namecheap's written ceiling
  "globalDailyCap": 10,              // what you actually send, all domains
  "cooldownDays": 30,                // nobody hears from you twice inside this
  "mode": "test",                    // "test" reaches only testRecipients
  "testRecipients": ["you@example.com"],
  "smtp": { "host": "mail.privateemail.com", "port": 587 },

  "senders": {
    "mail": {
      "domain": "mail-activity.com",
      "mailbox": "info",             // so the From is info@mail-activity.com
      "fromName": "Your Name",
      "passwordEnv": "SMTP_PASSWORD_MAIL",
      "dailyCap": 10,
      "hourlyLimit": 100,
      "message": "intro",            // messages/intro.txt
      "windowStart": "10:00",        // optional: this domain's own hours
      "windowEnd": "15:00"
    }
  }
}
```

**Adding a domain** is this block, a matching `SMTP_PASSWORD_…` secret,
a `messages/<name>.txt`, and DNS. Up to ten at once.

**`windowStart` / `windowEnd` inside a sender** are optional. Leave them
out and that domain uses the global hours. Give one without the other,
or a backwards pair, and the container stops at startup rather than
sending at the wrong time.

**Messages** live in `sender/messages/<name>.txt` and start with a
`Subject:` line. `{{town}}`, `{{name|there}}` and friends are filled
from the CSV.

---

## What the tabs do

**Dashboard** — what went today, what is left, and two cards worth
reading:

- **Sending from** — the address *this* machine sends from, its reverse
  name, and what Spamhaus, SpamCop and Barracuda make of it. Run the app
  on a laptop, a Raspberry Pi, a rented box or the server, and it tells
  you whether that address is fine to send from. Looked up on request
  and cached, never on a page load.
- **Bounce rate** — per domain. Honest about being a *floor*: it counts
  what the provider refused mid-connection plus what you have recorded
  by hand. A send that failed because a proxy died or the provider was
  briefly busy is **not** counted — that is our problem, not the
  recipient's, and counting it would point at the list when the list was
  fine. Green under 2%, amber over, red over 5%, and nothing coloured
  under thirty sends because that is an anecdote, not a rate.

**Compose** — write the message, see what a spam filter is likely to
react to, send yourself a test copy, arm it.

**Lists** — upload a CSV. It finds the email column, shows what it
found, and tells you how many are new, on cooldown, or suppressed. One
list can be shared by several domains and behaves as a queue: whoever
takes an address, the others skip it.

**Network** — one SOCKS5 proxy per domain, if you ever need one. Testing
it opens the proxy, reads back the address the world sees **over TLS**,
checks it against the blocklists, and then reaches the mail server
through it. Most proxy providers block port 587, so that last check is
the one that matters. A proxy that dies mid-run **pauses that domain**
and is never retried on the direct route.

**Suppressed** — everyone who will never be written to again, and the
box where you paste bounces you saw in your mailbox. They are suppressed
at once and start counting towards the bounce rate. **Remove** puts one
back, because a mistyped address should not silently drop a real vendor
for ever.

**Activity** — every send and every refusal, newest first, with test
copies marked as such.

**Settings** — the DNS checks per domain: MX, SPF, DKIM, DMARC. A domain
missing any of them is refused before a message is even built.

---

## Deliberately not here

**Nothing reads your mailbox.** Replies, bounces and complaints arrive
in the sending mailbox and a person reads them — you. That is a choice,
not an omission. The Suppressed tab is how what you find gets back in.

**No IP rotation.** Mail is handed to Namecheap, which delivers it from
*their* addresses. Your machine's address appears only in the `Received:`
header. Rotating it does not change who delivers, and one mailbox
signing in from a rotating set of countries is the pattern a provider
reads as a stolen password.

---

## Checking things

```bash
python3 scripts/check_config.py   # would the container start? what is wrong?
python3 scripts/check_egress.py   # what address will mail leave from, is it listed
python3 scripts/check_socks.py H:P:U:P   # is this proxy any good, will it carry 587
python3 scripts/make_password.py  # make a sign-in for the deployed copy
```

None of them send anything. `check_egress` and `check_socks` greet the
mail server and drop the connection.

---

## Tests

```bash
cd sender
for t in scripts/test_*.py; do python3 "$t"; done
```

Around 1,350 checks. They need `boto3` and `dnspython`; the local
environment has them, so this works too:

```bash
for t in scripts/test_*.py; do .local-venv/bin/python "$t"; done
```

`test_native.py` is the slow one — it really makes the environment,
really starts the app and really signs in to it.

---

## When something goes wrong

**The deploy failed with "deploy containers failed on the instance".**
Run `python3 sender/scripts/check_config.py`. A bad `sender.json` makes
the app answer 503, which fails the healthcheck, which rolls the release
back — and the message you get never mentions `sender.json`. The
pipeline checks this before uploading now, but the local check is
faster.

**Cannot sign in to the local copy.** It has its own sign-in, not the
server's. `python3 scripts/run_local.py native signin` prints it. Five
wrong attempts locks the address out for fifteen minutes; `native
unlock` clears that without changing the password.

**A domain is paused and you did not pause it.** Its proxy stopped
working. Check the Network tab, fix or remove the proxy, then resume.

**The dashboard says a domain cannot send.** Settings will say which DNS
record is missing, or that its mailbox password is not set.
