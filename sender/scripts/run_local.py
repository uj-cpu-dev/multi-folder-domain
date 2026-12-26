"""Run the sender on this machine, with nothing else behind it.

TWO WAYS TO RUN IT

  In a container (what the server does):

    python3 scripts/run_local.py            start it, and prove it works
    python3 scripts/run_local.py verify     prove it again, no restart
    python3 scripts/run_local.py status     is it up, and on what
    python3 scripts/run_local.py logs       follow the log
    python3 scripts/run_local.py stop       stop it, keep the data
    python3 scripts/run_local.py signin     show the sign-in again
    python3 scripts/run_local.py clean      remove container, image, data

  Straight on this machine, no container at all — add `native`:

    python3 scripts/run_local.py native
    python3 scripts/run_local.py native verify
    python3 scripts/run_local.py native status
    python3 scripts/run_local.py native logs
    python3 scripts/run_local.py native stop        stop the one running
    PORT=3001 ... native stop                      stop the one on a port
    python3 scripts/run_local.py native stopall    stop every one of them
    python3 scripts/run_local.py native signin
    python3 scripts/run_local.py native unlock
    python3 scripts/run_local.py native clean

On Windows use `py scripts\\run_local.py native`, or just double-click
`scripts\\run-native.cmd`.

WHY NATIVE EXISTS
A container on Windows needs WSL2 or Hyper-V, which needs nested
virtualisation, which most rented Windows boxes do not have. Native
mode needs none of it: Python and nothing else. It makes its own
virtual environment in sender/.local-venv so the machine's Python is
left alone, and it never touches the server or its secrets.

THE SIGN-IN
The first run makes a random user name and password, shows them in a
box and waits for you to save them. They are kept in
sender/.local-credentials.json and reused every run after that, so the
same details always work. Lost them? `signin` prints them again.
They are local-only: not the server's, and nothing here can read the
server's. Five wrong passwords locks the address out for a quarter of
an hour; `native unlock` clears that without changing the password.

WHAT EACH WAY NEEDS
  container   Docker or Podman, and this Python (standard library only)
  native      Python 3.9+ and a network for one pip install, once

No AWS, no domain, no Caddy, no TLS either way. If the domain goes
away, or the EC2 box does, this still runs, and everything except
actual delivery works exactly as it does on the server.

WHY PYTHON AND NOT SHELL
This was a bash script first, and bash does not travel. On Windows it
needs Git Bash, and Git Bash silently rewrites the one argument that
matters: `-v name:/data` becomes `-v name:C:/Program Files/Git/data`,
so the ledger quietly lands somewhere else and nothing says so. Here
the runtime is invoked with a list of arguments and no shell, so
nothing is reinterpreted on any platform.

    PORT=3100   insist on this port; it stops if that one is taken
                (leave it unset and it finds a free port by itself,
                 stopping any copy of its own that is in the way)
    RUNNER=on   let it send in the background (needs SMTP too)
"""
from __future__ import annotations

import http.cookiejar
import json
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

NAME = "sender-local"
IMAGE = "sender-local:latest"
VOLUME = "sender-local-data"
HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CREDS = os.path.join(HERE, ".local-credentials.json")
PORT = int(os.environ.get("PORT", "3000"))
BASE = "http://127.0.0.1:%d" % PORT
# Whether PORT was YOUR choice or just the fallback. It decides what
# happens when the port is taken: a port you named is never silently
# swapped for another one; an unnamed one may move.
PORT_NAMED = bool(os.environ.get("PORT", "").strip())
PORT_TRIES = 20

# Native mode keeps everything it makes beside the app, all prefixed
# .local- so one .gitignore line covers the lot.
VENV = os.path.join(HERE, ".local-venv")
DATA = os.path.join(HERE, ".local-data")
LOG = os.path.join(HERE, ".local-native.log")
PIDFILE = os.path.join(HERE, ".local-native.json")

# The same two the Dockerfile installs, pinned the same way, plus
# tzdata — Windows ships no zone database at all, so without it
# ZoneInfo("Europe/London") raises on the first startup and the only
# clue is a stack trace.
WHEELS = ("boto3>=1.34,<2", "dnspython>=2.6,<3", "tzdata")

# Windows consoles before Windows 10 do not do ANSI, and a log full of
# escape codes is worse than no colour.
COLOUR = sys.stdout.isatty() and (os.name != "nt" or
                                  os.environ.get("WT_SESSION") or
                                  os.environ.get("TERM"))

if os.name == "nt":
    # A Windows console prints any character fine, but the moment the
    # output is piped or redirected to a file Python switches to the
    # legacy code page and a dash or a tick raises UnicodeEncodeError
    # — so `run-native.cmd > out.txt` would die partway through with a
    # traceback instead of starting the app. Ask for UTF-8 and accept
    # a replacement character over a crash.
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:                                      # noqa: BLE001
            pass


def _c(code, text):
    return "\033[%sm%s\033[0m" % (code, text) if COLOUR else text


def say(msg):   print("  %s" % msg)
def good(msg):  print("  %s %s" % (_c('32', 'OK'), msg))
def bad(msg):   print("  %s %s" % (_c('31', 'XX'), msg))
def step(msg):  print("\n%s" % _c('1', '==> ' + msg))


class Stop(Exception):
    """Something the person needs to fix, said plainly."""


def me(native=False):
    """How to say 'this script' back to whoever is reading the output."""
    base = r"python scripts\run_local.py" if os.name == "nt" \
        else "python3 scripts/run_local.py"
    return base + (" native" if native else "")


# ------------------------------------------------------------- runtime

def find_runtime() -> str:
    tried = []
    for rt in ("docker", "podman"):
        if not shutil.which(rt):
            continue
        tried.append(rt)
        try:
            subprocess.run([rt, "info"], capture_output=True, timeout=30,
                           check=True)
            return rt
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired,
                OSError):
            continue
    extra = ("\n\n  No container runtime, or no nested virtualisation to\n"
             "  run one? Skip the container entirely:\n"
             "    %s" % me(native=True))
    if tried:
        raise Stop(
            "%s installed, but not running.\n\n"
            "  Windows  start Docker Desktop, or: podman machine start\n"
            "  macOS    open Docker.app, or: podman machine start\n"
            "  Linux    sudo systemctl start docker%s"
            % (" and ".join(tried), extra))
    raise Stop(
        "neither docker nor podman is installed here.\n\n"
        "  Windows  winget install Docker.DockerDesktop\n"
        "           or  winget install RedHat.Podman\n"
        "  macOS    brew install --cask docker\n"
        "  Linux    your package manager, then start the service%s" % extra)


def run(rt, *args, capture=True, timeout=600):
    """The runtime, called with a list and no shell — so nothing on any
    platform gets a chance to reinterpret a path or a quote."""
    return subprocess.run([rt, *args], capture_output=capture, text=True,
                          timeout=timeout)


def is_running(rt) -> bool:
    out = run(rt, "ps", "--format", "{{.Names}}").stdout or ""
    return NAME in out.split()


def exists(rt) -> bool:
    out = run(rt, "ps", "-a", "--format", "{{.Names}}").stdout or ""
    return NAME in out.split()


# ----------------------------------------------------------- preflight

def port_free(port=None) -> "bool | None":
    """True, False, or None when the answer is genuinely unknown.

    A socket bind, not lsof — it is the same answer on every platform
    and needs nothing installed.
    """
    port = PORT if port is None else port
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if os.name != "nt":
            # On POSIX, SO_REUSEADDR lets a port still in TIME_WAIT be
            # bound, but is still refused when something is really
            # listening — checked, not assumed. Without it, stopping
            # and immediately restarting looks like "port taken".
            #
            # On WINDOWS the same flag means something else entirely:
            # it allows binding over a live listener, which would make
            # this report "free" when it is not. So there it is left
            # off and TIME_WAIT is the lesser problem.
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        with s:
            s.bind(("127.0.0.1", port))
        return True
    except OSError:
        return False
    except Exception:                                          # noqa: BLE001
        return None


SOURCES = ("app.py", "ui.py", "composeui.py", "auth.py", "sendbudget.py",
           "preflight.py", "senderconfig.py", "mailer.py", "messages.py",
           "maildoc.py", "mailscore.py", "listimport.py", "runner.py")


def check_files(need):
    for f in need:
        if not os.path.isfile(os.path.join(HERE, f)):
            raise Stop("sender/%s is missing. Run this from a checkout of\n"
                       "  the repo — it is built from these files." % f)
    if not os.path.isdir(os.path.join(HERE, "messages")):
        raise Stop("sender/messages/ is missing. Run this from a checkout\n"
                   "  of the repo — the messages are read at startup.")


def check_port(busy_is_ours=False):
    free = port_free()
    if free is True:
        good("port %d is free" % PORT)
    elif free is False and busy_is_ours:
        say("port %d is the copy already running — it will be replaced"
            % PORT)
    elif free is False:
        raise Stop("something else is already listening on port %d.\n\n"
                   "  Pick another:  PORT=3100 %s" % (PORT, me()))
    else:
        say("could not tell whether port %d is free — if the start fails, "
            "try PORT=3100" % PORT)


def preflight(rt):
    step("Checking this machine has what it needs")
    good("%s is running" % rt)
    check_files(("Dockerfile", "sender.json", "auth.py", "app.py"))
    good("the files the image is built from are all here")
    check_port(busy_is_ours=is_running(rt))


# --------------------------------------------------------------- build

def build(rt):
    step("Building the image")
    say("same Dockerfile the server uses")
    done = run(rt, "build", "-t", IMAGE, HERE)
    if done.returncode != 0:
        tail = ((done.stdout or "") + (done.stderr or "")).strip().splitlines()
        print("\n--- last 40 lines of the build ---")
        print("\n".join(tail[-40:]))
        raise Stop("the build failed.")
    good("built %s" % IMAGE)


# --------------------------------------------------------- credentials

def _gen_src(where):
    """The snippet that mints a sign-in, pointed at wherever auth.py is.

    Written as a one-liner because it is handed to `python -c`, and as
    a %r path because a Windows path is full of backslashes that must
    survive being read back as Python source.
    """
    return ("import json, sys; sys.path.insert(0, %r); import auth; "
            "u = auth.random_username(); p = auth.random_username(18); "
            "print(json.dumps({'user': u, 'password': p, "
            "'hash': auth.hash_password(p)}))" % where)


GEN = _gen_src("/app")


def _saved_credentials():
    """The sign-in from last time, if the file is whole. Else None."""
    if not os.path.isfile(CREDS):
        return None
    try:
        with open(CREDS, encoding="utf-8") as fh:
            saved = json.load(fh)
    except (OSError, ValueError):
        say("that file could not be read — making a new sign-in")
        return None
    if all(saved.get(k) for k in ("user", "password", "hash")) \
            and str(saved["hash"]).startswith("scrypt$"):
        good("reusing the details in sender/.local-credentials.json")
        return saved
    say("that file is incomplete — making a new sign-in")
    return None


def _banner(creds, title):
    """The sign-in, in a box that cannot be scrolled past by accident.

    Plain +-| rather than line-drawing characters: those come out as
    mojibake in an older Windows console, and a broken box around the
    one thing you need to read is worse than a plain one.
    """
    body = [
        title,
        "",
        "  User name   %s" % creds.get("user", "?"),
        "  Password    %s" % creds.get("password", "?"),
    ]
    # Never wider than 72, because a default Windows console is 80 and a
    # box that wraps is harder to read than no box at all. The file path
    # is the only long line, so it goes underneath rather than inside.
    width = min(max(len(line) for line in body) + 4, 72)
    bar = "+" + "-" * (width - 2) + "+"
    print()
    print("  " + bar)
    for line in body:
        print("  | " + line.ljust(width - 4)[:width - 4] + " |")
    print("  " + bar)
    print()
    say("Kept in this file, so you can always look it up:")
    say("  %s" % CREDS)


def _confirm_saved():
    """Wait, so a fresh sign-in is read rather than scrolled past.

    The details are already on disk before this is called, so there is
    nothing to lose by pressing Ctrl-C here.
    """
    if not sys.stdin.isatty():
        say("(not a terminal, so not pausing — the details are above)")
        return
    try:
        input("\n  Press Enter once you have saved these... ")
    except (EOFError, KeyboardInterrupt):
        print()
        say("carrying on — they are in the file shown above")


def _store_credentials(made, announce=True):
    if not str(made.get("hash", "")).startswith("scrypt$"):
        raise Stop("that hash does not look right: %r" % made.get("hash"))
    try:
        with open(CREDS, "w", encoding="utf-8") as fh:
            json.dump(made, fh, indent=2)
    except OSError as exc:
        raise Stop("made a sign-in but could not save it to\n  %s\n\n  %s\n\n"
                   "  Without saving it there is nothing to sign in with "
                   "next time." % (CREDS, exc)) from None
    try:
        # Owner-only. On Windows this is close to a no-op, which is why
        # the file is in .gitignore as well as being chmod'ed.
        os.chmod(CREDS, stat.S_IRUSR | stat.S_IWUSR)
    except OSError:
        pass
    if announce:
        good("a new sign-in has been made for this machine")
        _banner(made, "SAVE THESE NOW")
        say("This is local-only. It is not the sign-in the server uses,")
        say("and nothing here can read the server's.")
        _confirm_saved()
    return made


def _read_minted(done, what):
    if done.returncode != 0:
        raise Stop("could not make a sign-in %s. It said:\n\n%s"
                   % (what, (done.stderr or done.stdout or "").strip()[-800:]))
    try:
        return json.loads((done.stdout or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise Stop("%s returned something unexpected instead of a sign-in:"
                   "\n\n%s" % (what, (done.stdout or "")[-400:])) from None


def credentials(rt) -> dict:
    """A throwaway sign-in for this machine, made inside the image.

    Inside, because the image already carries the hashing code — so the
    host needs no Python packages and no importable checkout, which is
    one less thing to install on a locked-down Windows box.

    This is NOT the deployed password. Nothing here reads the server's
    secrets.
    """
    step("Sign-in for this local copy")
    saved = _saved_credentials()
    if saved:
        return saved
    done = run(rt, "run", "--rm", "--entrypoint", "python", IMAGE, "-c", GEN)
    return _store_credentials(_read_minted(done, "inside the image"))


def native_credentials() -> dict:
    """The same sign-in, minted by the virtual environment's Python.

    Same file, same shape, so you can switch between container and
    native without being handed a different password each time.
    """
    step("Sign-in for this local copy")
    saved = _saved_credentials()
    if saved:
        return saved
    done = subprocess.run([venv_python(), "-c", _gen_src(HERE)],
                          capture_output=True, text=True, timeout=120)
    return _store_credentials(_read_minted(done, "with this Python"))


def load_credentials(native=False) -> dict:
    if not os.path.isfile(CREDS):
        raise Stop("the local sign-in is not saved anywhere.\n\n"
                   "  %s\n  is not there, so there is nothing to sign in\n"
                   "  with. Starting it will make a new one and show it:\n"
                   "    %s" % (CREDS, me(native)))
    try:
        with open(CREDS, encoding="utf-8") as fh:
            saved = json.load(fh)
    except (OSError, ValueError) as exc:
        raise Stop("the saved sign-in could not be read:\n\n  %s\n  %s\n\n"
                   "  Delete that file and start it again to make a new "
                   "one." % (CREDS, exc)) from None
    if not all(saved.get(k) for k in ("user", "password", "hash")):
        raise Stop("the saved sign-in is incomplete:\n\n  %s\n\n"
                   "  Delete that file and start it again to make a new "
                   "one." % CREDS)
    return saved


def show_signin(native=False) -> int:
    """Print the sign-in, any time, running or not.

    The whole point of saving it to a file is being able to get it
    back, so there has to be one command that just shows it.
    """
    creds = load_credentials(native)
    _banner(creds, "YOUR SIGN-IN FOR THE LOCAL COPY")
    print()
    say("Open %s and sign in with these." % BASE)
    if not (native and native_running()):
        say("Nothing is running right now. Start it with:  %s" % me(native))
    return 0


# ------------------------------------------------- native: environment

def venv_python() -> str:
    """Where `python -m venv` puts the interpreter, which is not the
    same place on Windows as everywhere else."""
    if os.name == "nt":
        return os.path.join(VENV, "Scripts", "python.exe")
    return os.path.join(VENV, "bin", "python")


def ensure_venv():
    """Make sender/.local-venv and put the two dependencies in it.

    A virtual environment rather than the machine's Python because a
    rented Windows box is not ours to install into, pip there often
    needs admin rights it will not be given, and `clean` should be
    able to put everything back exactly as it was.
    """
    step("Setting up a Python just for this")
    if sys.version_info < (3, 9):
        raise Stop("this needs Python 3.9 or newer; the one running this\n"
                   "  script is %d.%d. Install a newer Python and run it\n"
                   "  again with that one."
                   % (sys.version_info[0], sys.version_info[1]))

    py = venv_python()
    if not os.path.isfile(py):
        made = subprocess.run([sys.executable, "-m", "venv", VENV],
                              capture_output=True, text=True, timeout=600)
        # Deliberately NOT checking the return code. Making a venv
        # inside a synced or mounted folder can fail at the ensurepip
        # step, print a traceback, exit non-zero — and still leave a
        # perfectly usable environment behind. Seen on this repo. So
        # the test is whether it WORKS, not whether it was tidy.
        if not os.path.isfile(py):
            out = ((made.stderr or "") + (made.stdout or "")).strip()
            hint = ""
            if "ensurepip" in out or "No module named venv" in out:
                hint = ("\n\n  On Debian or Ubuntu this usually means:\n"
                        "    sudo apt install python3-venv")
            raise Stop("could not make the virtual environment in\n"
                       "  sender/.local-venv. It said:\n\n%s%s"
                       % (out[-700:], hint))
        good("made sender/.local-venv")
    else:
        good("sender/.local-venv is already there")

    # pip is the part that goes missing when creation half-fails.
    if subprocess.run([py, "-m", "pip", "--version"],
                      capture_output=True, text=True,
                      timeout=120).returncode != 0:
        say("it has no pip — putting one in")
        boot = subprocess.run([py, "-m", "ensurepip", "--upgrade"],
                              capture_output=True, text=True, timeout=600)
        if subprocess.run([py, "-m", "pip", "--version"],
                          capture_output=True, text=True,
                          timeout=120).returncode != 0:
            raise Stop(
                "sender/.local-venv has no working pip, and one could not\n"
                "  be added. It said:\n\n%s\n\n"
                "  Remove the folder and try again:\n"
                "    %s clean"
                % (((boot.stderr or "") + (boot.stdout or "")).strip()[-700:],
                   me(native=True)))
        good("pip is working now")

    have = subprocess.run(
        [py, "-c", "import boto3, dns.resolver; from zoneinfo import "
         "ZoneInfo; ZoneInfo('Europe/London')"],
        capture_output=True, text=True, timeout=120)
    if have.returncode == 0:
        good("it already has what the app imports")
        return

    say("installing %s" % ", ".join(WHEELS))
    got = subprocess.run([py, "-m", "pip", "install", "--no-input",
                          "--disable-pip-version-check", *WHEELS],
                         capture_output=True, text=True, timeout=900)
    if got.returncode != 0:
        out = ((got.stderr or "") + (got.stdout or "")).strip()
        raise Stop("could not install them. It said:\n\n%s\n\n"
                   "  If this box has no route to the internet, fetch the\n"
                   "  wheels somewhere that does and install them from a\n"
                   "  folder:\n"
                   "    pip download %s -d wheels\n"
                   "    %s -m pip install --no-index --find-links wheels %s"
                   % (out[-700:], " ".join(WHEELS), py, " ".join(WHEELS)))

    again = subprocess.run(
        [py, "-c", "import boto3, dns.resolver; from zoneinfo import "
         "ZoneInfo; ZoneInfo('Europe/London')"],
        capture_output=True, text=True, timeout=120)
    if again.returncode != 0:
        raise Stop("they installed, but the app still cannot import them:"
                   "\n\n%s" % ((again.stderr or "").strip()[-700:]))
    good("installed, and the app's imports all work")


def _kill_cmd(pid):
    return ("taskkill /PID %d /F" % pid if os.name == "nt"
            else "kill -9 %d" % pid)


def _whos_there(port):
    """The command YOU can run to see what is holding a port.

    Printed, never called: lsof and netstat are not installed
    everywhere and say different things on each platform, which is
    exactly why this script does not depend on them.
    """
    if os.name == "nt":
        return "netstat -ano | findstr :%d" % port
    return "lsof -nP -iTCP:%d -sTCP:LISTEN" % port


def _probe(port, timeout=2.0):
    """Ask whatever is on the port whether it is this app.

    The local copy puts its own process id in /health, so the answer is
    a fact rather than a guess. Returns the pid, or None for "not this
    app, or nothing there".
    """
    body = ""
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/health" % port,
                                    timeout=timeout) as r:
            body = r.read(400).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        # A copy with a broken sender.json answers 503 — still ours.
        try:
            body = exc.read(400).decode("utf-8", "replace")
        except Exception:                                      # noqa: BLE001
            return None
    except Exception:                                          # noqa: BLE001
        return None
    try:
        got = json.loads(body)
    except ValueError:
        return None
    pid = got.get("pid") if isinstance(got, dict) else None
    return pid if isinstance(pid, int) and pid > 0 else None


def _port_state(port):
    """('free', None), ('ours', pid) or ('other', None)."""
    free = port_free(port)
    pid = _probe(port)
    if pid:
        return "ours", pid
    if free is True:
        return "free", None
    # False, or could not tell: either way, do not try to use it.
    return "other", None


def claim_port():
    """Settle which port to run on, and leave it genuinely free.

    A copy of this app in the way is stopped and its port taken back.
    Anything else is left strictly alone — moved around if you did not
    name a port, and refused if you did.
    """
    global PORT, BASE
    first = PORT
    for candidate in range(first, first + PORT_TRIES):
        state, pid = _port_state(candidate)

        if state == "ours":
            say("port %d is this app already (process %d) — stopping it "
                "to take the port back" % (candidate, pid))
            _terminate(pid)
            for _ in range(40):
                if _probe(candidate, timeout=1.0) is None:
                    break
                time.sleep(0.25)
            if _probe(candidate, timeout=1.0) is not None:
                raise Stop("the copy on port %d (process %d) would not "
                           "stop.\n\n  Stop it by hand:\n    %s"
                           % (candidate, pid, _kill_cmd(pid)))
            _forget(PIDFILE)
            good("port %d is free again" % candidate)
            state = "free"
            PORT, BASE = candidate, "http://127.0.0.1:%d" % candidate
            return

        if state == "free":
            if candidate == first:
                good("port %d is free" % candidate)
            else:
                good("moved to port %d" % candidate)
            PORT, BASE = candidate, "http://127.0.0.1:%d" % candidate
            return

        if PORT_NAMED:
            raise Stop(
                "you asked for port %d, and something else is on it.\n\n"
                "  What answered:  not this app\n"
                "  Find out what:  %s\n\n"
                "  Or let it choose a free one for you:\n    %s"
                % (candidate, _whos_there(candidate), me(native=True)))
        say("port %d is busy, and it is not this app" % candidate)

    raise Stop("ports %d to %d are all busy, which is unusual enough that\n"
               "  something is probably wrong. Have a look:\n    %s"
               % (first, first + PORT_TRIES - 1, _whos_there(first)))


def adopt_recorded_port():
    """Follow the running copy to whichever port it actually took.

    Without this, `verify` and `signin` would look at 3000 while the
    app sat on 3001, and report it as not running.
    """
    global PORT, BASE
    if PORT_NAMED:
        return          # you named one; that is the copy you mean
    info = _pidinfo()
    if info and isinstance(info.get("port"), int) and info["port"] != PORT:
        PORT = info["port"]
        BASE = "http://127.0.0.1:%d" % PORT


def native_preflight():
    step("Checking this machine has what it needs")
    good("Python %d.%d.%d" % sys.version_info[:3])
    check_files(SOURCES + ("sender.json",))
    good("every file the app imports is here")
    claim_port()


CONFIG_PROBE = (
    "import os, sys; sys.path.insert(0, %r); "
    "os.environ['SENDER_CONFIG'] = os.path.join(%r, 'sender.json'); "
    "import senderconfig; "
    "c = senderconfig.load(); "
    "print('CONFIG_OK', c['mode'], len(senderconfig.identities(c)))"
)


def check_config():
    """Read sender.json the way the app will, before starting anything.

    Otherwise a bad or unfindable config shows up only as /health
    answering 503 with no reason attached — it is deliberately silent
    when signed out — and the start just looks hung.
    """
    step("Reading sender.json")
    done = subprocess.run(
        [venv_python(), "-c", CONFIG_PROBE % (HERE, HERE)],
        capture_output=True, text=True, timeout=180, cwd=HERE)
    out = (done.stdout or "").strip()
    if done.returncode != 0 or "CONFIG_OK" not in out:
        detail = ((done.stderr or "") + "\n" + out).strip()
        # The useful line is the exception message, not the traceback.
        lines = [ln for ln in detail.splitlines() if ln.strip()]
        why = lines[-1] if lines else "(it said nothing)"
        raise Stop("sender.json will not load, so the app would start and\n"
                   "  then answer 503 with no explanation. It said:\n\n"
                   "    %s\n\n  Fix sender/sender.json and run it again."
                   % why[-400:])
    bits = out.split()
    mode = bits[1] if len(bits) > 2 else "?"
    count = bits[2] if len(bits) > 2 else "?"
    good("loaded: mode=%s, %s sending domain(s)" % (mode, count))
    if mode != "test":
        say("NOTE mode is '%s', not 'test'" % mode)


# ------------------------------------------------------- native: pids

def _forget(path) -> bool:
    """Delete a file we own, and never make that the thing that fails.

    A folder can be read-only, synced by something that holds a lock,
    or on a mount that refuses deletion outright. None of that is a
    reason for `stop` to blow up with a traceback instead of stopping
    the app.
    """
    try:
        if os.path.isfile(path):
            os.remove(path)
        return True
    except OSError:
        try:
            # Cannot remove it, so at least leave it saying nothing,
            # or the next run reads a pid that is long gone.
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{}")
        except OSError:
            pass
        return False


def _pidinfo():
    if not os.path.isfile(PIDFILE):
        return None
    try:
        with open(PIDFILE, encoding="utf-8") as fh:
            info = json.load(fh)
        return info if isinstance(info.get("pid"), int) else None
    except (OSError, ValueError, AttributeError):
        return None


def pid_alive(pid: int) -> bool:
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/NH"],
                             capture_output=True, text=True, timeout=60)
        return str(pid) in (out.stdout or "")
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        # Alive, but someone else's — which on a shared box means the
        # number has been recycled. pid_is_ours sorts that out.
        return True
    except OSError:
        return False
    return True


def pid_is_ours(pid: int) -> bool:
    """Is that number still OUR app, or has the operating system handed
    it to something else?

    Worth asking before sending a signal: pid files go stale, numbers
    get reused, and `stop` must never kill a stranger's process.
    """
    if os.name == "nt":
        out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/NH",
                              "/FO", "CSV"],
                             capture_output=True, text=True, timeout=60)
        return "python" in (out.stdout or "").lower()
    proc = "/proc/%d/cmdline" % pid
    if os.path.exists(proc):
        try:
            with open(proc, "rb") as fh:
                return b"python" in fh.read().lower()
        except OSError:
            return False
    try:
        out = subprocess.run(["ps", "-p", str(pid), "-o", "command="],
                             capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return True          # cannot tell; the pid file is all we have
    return "python" in (out.stdout or "").lower()


def _terminate(pid):
    """Ask the process to stop, then insist. Used by `stop` and by the
    port claim, so both behave identically."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                       capture_output=True, text=True, timeout=120)
    else:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
        for _ in range(40):
            if not pid_alive(pid):
                break
            time.sleep(0.25)
        if pid_alive(pid):
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
    for _ in range(20):
        if not pid_alive(pid):
            break
        time.sleep(0.25)


def native_running() -> bool:
    info = _pidinfo()
    return bool(info) and pid_alive(info["pid"]) and pid_is_ours(info["pid"])


# ------------------------------------------------------ native: run it

def start_native(creds):
    step("Starting it on this machine")
    # No stop_native() here. claim_port() has already taken back the
    # port, stopping any copy of ours that held it. Stopping "the
    # recorded copy" as well would kill a healthy copy on a DIFFERENT
    # port, which is exactly what running two ports is for.
    os.makedirs(DATA, exist_ok=True)

    env = dict(os.environ)
    env.update({
        "SENDER_LOCAL": "1",
        "DATA_DIR": DATA,
        # senderconfig falls back to /app/sender.json, which is where it
        # lives INSIDE the image and nowhere at all out here. Without
        # this the app starts, serves pages, and quietly answers 503 on
        # /health with no reason given — an hour of head-scratching.
        "SENDER_CONFIG": os.path.join(HERE, "sender.json"),
        # The one that matters. app.py defaults to every interface,
        # which is right behind Caddy on the server and wrong here: on
        # a rented Windows box with a public address that would put the
        # dashboard on the open internet. Loopback only, always.
        "BIND": "127.0.0.1",
        "PORT": str(PORT),
        "RUNNER": os.environ.get("RUNNER", "off"),
        "SENDER_USER": creds["user"],
        "SENDER_PASSWORD_HASH": creds["hash"],
        "PYTHONUNBUFFERED": "1",
    })
    # A BUCKET left over in the shell would be ignored anyway in local
    # mode, but removing it means there is no path at all from here to
    # anything in the cloud.
    env.pop("BUCKET", None)

    kwargs = {}
    if os.name == "nt":
        # Detached and in its own group, so closing the window or
        # pressing Ctrl-C in it does not take the app down with it.
        kwargs["creationflags"] = (
            getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200) |
            getattr(subprocess, "DETACHED_PROCESS", 0x8))
    else:
        kwargs["start_new_session"] = True

    log = open(LOG, "w", encoding="utf-8")
    try:
        proc = subprocess.Popen(
            [venv_python(), "-u", "app.py"], cwd=HERE, env=env,
            stdout=log, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, **kwargs)
    except OSError as exc:
        log.close()
        raise Stop("could not start it: %s" % exc) from None
    finally:
        try:
            log.close()
        except OSError:
            pass

    with open(PIDFILE, "w", encoding="utf-8") as fh:
        json.dump({"pid": proc.pid, "port": PORT, "started": time.time()},
                  fh, indent=2)
    good("started as process %d" % proc.pid)


def _log_text():
    try:
        with open(LOG, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return ""


def wait_for_health_native():
    step("Waiting for it to answer")
    info = _pidinfo() or {}
    pid = info.get("pid", 0)
    for i in range(1, 61):
        if pid and not pid_alive(pid):
            print("\n--- it stopped. Why: ---")
            print(_log_text()[-2000:])
            raise Stop("it did not stay up. The reason is just above.")
        try:
            with urllib.request.urlopen(BASE + "/health", timeout=3) as r:
                if r.status == 200:
                    good("health answered 200 after %ds" % i)
                    return
        except Exception:                                      # noqa: BLE001
            pass
        time.sleep(1)
    print("\n--- last of the log ---")
    print(_log_text()[-2000:])
    raise Stop("health never came back 200.")


def check_bound_to_loopback():
    """Read back what it actually bound to, rather than trusting that
    the environment variable was honoured."""
    text = _log_text()
    if "listening on 127.0.0.1" in text:
        good("bound to 127.0.0.1 only — not reachable from the network")
        return
    if "listening on" in text:
        first = [ln for ln in text.splitlines() if "listening on" in ln]
        raise Stop("it is listening on every network interface, not just\n"
                   "  this machine:\n\n    %s\n\n"
                   "  On a rented box that puts the dashboard on the open\n"
                   "  internet. Stop it now:\n    %s stop\n\n"
                   "  Then update app.py so it reads BIND."
                   % (first[0].strip(), me(native=True)))
    say("could not read the startup line, so could not confirm it is "
        "loopback-only")


def stop_one(port, quiet=False) -> bool:
    """Stop whatever copy of THIS app is on a port. True if it stopped.

    Asked over HTTP rather than read from the pid file, so it works on
    a copy whose pid file was deleted, or one you started from another
    terminal. A stranger on the port has no pid to give back, so this
    can never stop anything that is not ours.
    """
    pid = _probe(port)
    if not pid:
        return False
    if not quiet:
        say("stopping the copy on port %d (process %d)" % (port, pid))
    _terminate(pid)
    for _ in range(40):
        if _probe(port, timeout=1.0) is None:
            break
        time.sleep(0.25)
    if _probe(port, timeout=1.0) is not None:
        raise Stop("the copy on port %d (process %d) would not stop.\n\n"
                   "  Stop it by hand:\n    %s"
                   % (port, pid, _kill_cmd(pid)))
    info = _pidinfo()
    if info and info.get("port") == port:
        _forget(PIDFILE)
    return True


def stop_all(quiet=False) -> int:
    """Stop every copy of this app across the ports it ever uses.

    For when copies have been left behind in terminals that are gone.
    It only ever stops something that identifies itself as this app.
    """
    first = int(os.environ.get("PORT", "3000"))
    stopped = 0
    for port in range(first, first + PORT_TRIES):
        if stop_one(port, quiet=quiet):
            stopped += 1
    info = _pidinfo()
    if info and pid_alive(info["pid"]) and pid_is_ours(info["pid"]):
        # Recorded but not answering: half dead, still holding things.
        if not quiet:
            say("stopping process %d, which was recorded but not answering"
                % info["pid"])
        _terminate(info["pid"])
        stopped += 1
    _forget(PIDFILE)
    if not quiet:
        if stopped:
            good("stopped %d cop%s" % (stopped,
                                       "y" if stopped == 1 else "ies"))
        else:
            good("there was nothing of ours running on ports %d to %d"
                 % (first, first + PORT_TRIES - 1))
    return stopped


def stop_native(quiet=False):
    # A port named on the command line wins: that is the copy you mean.
    if PORT_NAMED and stop_one(PORT, quiet=quiet):
        if not quiet:
            good("stopped — the data in sender/.local-data is kept")
        return
    info = _pidinfo()
    if not info:
        # No note of it, but something of ours may still be on the port.
        if stop_one(PORT, quiet=quiet):
            if not quiet:
                good("stopped — the data in sender/.local-data is kept")
            return
        if not quiet:
            say("it was not running")
        return
    pid = info["pid"]
    if not pid_alive(pid):
        _forget(PIDFILE)
        if not quiet:
            say("it was not running — cleared the stale note of it")
        return
    if not pid_is_ours(pid):
        _forget(PIDFILE)
        if not quiet:
            say("process %d is no longer the app — the number has been "
                "reused, so nothing was stopped" % pid)
        return

    _terminate(pid)
    _forget(PIDFILE)
    if pid_alive(pid) and pid_is_ours(pid):
        raise Stop("process %d would not stop. Stop it by hand:\n"
                   "    %s" % (pid, _kill_cmd(pid)))
    if not quiet:
        good("stopped — the data in sender/.local-data is kept")


def follow_native_log():
    if not os.path.isfile(LOG):
        raise Stop("there is no log yet. Start it with:\n    %s"
                   % me(native=True))
    with open(LOG, encoding="utf-8", errors="replace") as fh:
        while True:
            line = fh.readline()
            if line:
                sys.stdout.write(line)
                sys.stdout.flush()
                continue
            if not native_running():
                say("(it is not running)")
                return
            time.sleep(0.4)


# The wrong-password check in verify() is worth having, but it counts
# against the five-attempts-then-locked-out rule exactly like a real
# mistake would. Run verify five times in a quarter of an hour and you
# would be locked out of your own copy by its own test. So the attempt
# is taken back afterwards, and `unlock` exists for the times you lock
# yourself out by hand.
UNLOCK_SRC = (
    "import os, sys, sqlite3; sys.path.insert(0, %r); "
    "os.environ['DATA_DIR'] = %r; "
    "os.environ['SENDER_CONFIG'] = %r; "
    "import senderconfig; "
    "c = sqlite3.connect(senderconfig.ledger_path()); "
    "n = 0\n"
    "try:\n"
    "    n = c.execute('delete from logins where ok = 0').rowcount\n"
    "    c.commit()\n"
    "except sqlite3.Error:\n"
    "    pass\n"
    "print('CLEARED', n)"
)


def clear_lockout(quiet=False):
    """Forget the failed sign-in attempts. Nothing else is touched."""
    if not os.path.isfile(venv_python()):
        if not quiet:
            raise Stop("there is no local environment yet, so there is\n"
                       "  nothing to unlock. Start it with:\n    %s"
                       % me(native=True))
        return 0
    src = UNLOCK_SRC % (HERE, DATA, os.path.join(HERE, "sender.json"))
    done = subprocess.run([venv_python(), "-c", src], cwd=HERE,
                          capture_output=True, text=True, timeout=180)
    out = (done.stdout or "").strip()
    if done.returncode != 0 or "CLEARED" not in out:
        if quiet:
            return 0
        raise Stop("could not clear the failed attempts:\n\n  %s"
                   % ((done.stderr or out).strip()[-500:]))
    n = int(out.split()[-1] or 0)
    if not quiet:
        if n:
            good("forgot %d failed attempt%s — you can sign in again now"
                 % (n, "" if n == 1 else "s"))
        else:
            good("there were no failed attempts to forget")
        say("The user name and password are unchanged: %s signin"
            % me(native=True))
    return n


# -------------------------------------------------------------- verify

def verify(creds, native=False) -> None:
    """The part that makes this worth running.

    Answering on a port proves very little. The failures that matter
    are the ones where it answers perfectly and you still cannot get
    in — a Secure cookie over plain http is exactly that: you sign in,
    get bounced back, and no log says why. So this signs in for real.
    """
    step("Proving it actually works")
    fails = []

    def check(name, cond, extra=""):
        (good if cond else bad)(name + ("  — %s" % extra if extra and not cond
                                        else ""))
        if not cond:
            fails.append(name)

    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(jar),
        _NoRedirect())

    def get(path):
        try:
            with opener.open(BASE + path, timeout=10) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")
        except Exception as exc:                               # noqa: BLE001
            return 0, repr(exc)

    def post(path, fields):
        data = urllib.parse.urlencode(fields).encode()
        try:
            with opener.open(urllib.request.Request(BASE + path, data=data),
                             timeout=10) as r:
                return r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")
        except Exception as exc:                               # noqa: BLE001
            return 0, repr(exc)

    code, body = get("/health")
    check("health says it is well",
          code == 200 and '"ok": true' in body.replace('"ok":true',
                                                       '"ok": true'),
          "%s %s" % (code, body[:70]))

    code, front = get("/")
    check("the sign-in page is up, so the lock is on", "Sign in" in front)
    check("nothing leaks before you sign in", "Compose" not in front)
    check("it is not asking for an S3 bucket",
          "No bucket configured" not in front)
    check("it says it is the local copy, not the server",
          "On this machine, not the server" in front)

    code, _ = post("/login", {"username": creds["user"],
                              "password": creds["password"]})
    check("signing in is accepted", code == 303, "got %s" % code)
    check("the browser was given a session cookie",
          any(c.name == "sender_session" and c.value for c in jar),
          "this is the Secure-over-http trap")

    code, inside = get("/")
    check("and the dashboard loads while signed in", "Compose" in inside)

    bad_tabs = [t for t in ("messages", "lists", "activity", "settings")
                if get("/?tab=%s" % t)[0] != 200]
    check("every tab renders", not bad_tabs, str(bad_tabs))

    jar2 = http.cookiejar.CookieJar()
    opener2 = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(jar2), _NoRedirect())
    try:
        r = opener2.open(urllib.request.Request(
            BASE + "/login",
            data=urllib.parse.urlencode(
                {"username": creds["user"],
                 "password": "definitely-not-it"}).encode()), timeout=10)
        wrong = r.status
    except urllib.error.HTTPError as e:
        wrong = e.code
    except Exception:                                          # noqa: BLE001
        wrong = 0
    check("a wrong password is refused", wrong == 200, "got %s" % wrong)

    if native:
        check("the ledger is being written where we can see it",
              os.path.isdir(DATA), DATA)
        # Give back the attempt the wrong-password check just spent.
        clear_lockout(quiet=True)
        good("the failed attempt this check made has been taken back")

    if fails:
        raise Stop("it is running, but not working properly:\n    "
                   + "\n    ".join(fails))
    print("\n  " + _c("32", "All checks passed."))


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A 303 is the answer here, not something to chase."""

    def redirect_request(self, *a, **k):
        return None


# -------------------------------------------------------------- report

def report(creds, native=False):
    sending = ("SMTP password supplied — test copies can go out"
               if os.environ.get("SMTP_PASSWORD_MAIL")
               else "no SMTP password, so nothing can actually send")
    cmd = me(native)
    where = ("sender/.local-data — a plain folder you can look in"
             if native else
             "'%s' volume — survives stop and restart" % VOLUME)
    how = ("straight on this machine, no container"
           if native else "in a container")
    browser = ("Open it in a browser ON THIS MACHINE — Edge, Chrome, "
               "whichever is there." if os.name == "nt" else
               "Open it in any browser on this machine.")
    print("""
-------------------------------------------------------------
  Running at   %s
               %s
               Only this machine can reach it. Not the network.

  User name    %s
  Password     %s

  Running      %s
  Sending      %s
  Background   RUNNER=%s
  Data         %s

  stop         %s stop
  logs         %s logs
  check again  %s verify
  sign-in      %s signin      <- shows these again any time
-------------------------------------------------------------
""" % (BASE, browser, creds['user'], creds['password'], how, sending,
       os.environ.get('RUNNER', 'off'), where, cmd, cmd, cmd, cmd))



def _say_who(native=False):
    """Which user name to sign in as. Never the password: `status` gets
    run in front of other people, `signin` does not."""
    try:
        creds = load_credentials(native)
    except Stop:
        say("no sign-in saved yet — starting it will make one")
        return
    say("sign in as '%s'  (password: %s signin)" % (creds["user"], me(native)))


# --------------------------------------------------- native: the whole

def native_main(what) -> int:
    if what in ("signin", "status", "logs", "verify", "stop"):
        adopt_recorded_port()

    if what == "stopall":
        stop_all()
        return 0

    if what == "signin":
        return show_signin(native=True)

    if what == "unlock":
        clear_lockout()
        return 0

    if what == "status":
        info = _pidinfo()
        if native_running():
            good("running as process %d on %s" % (info["pid"], BASE))
            if info.get("started"):
                up = int(time.time() - info["started"])
                say("up for %dm %ds" % (up // 60, up % 60))
        elif info:
            say("not running (the last process, %d, is gone). Start it "
                "again:\n    %s" % (info["pid"], me(native=True)))
        else:
            say("not started yet. Start it with:\n    %s" % me(native=True))
        _say_who(native=True)
        return 0

    if what == "logs":
        follow_native_log()
        return 0

    if what == "stop":
        stop_native()
        return 0

    if what == "clean":
        print("\nThis removes sender/.local-venv, sender/.local-data and")
        print("the local sign-in. Lists and drafts in it are lost.")
        if not sys.stdin.isatty():
            raise Stop("nothing was removed — run this one in a terminal\n"
                       "  where it can ask you to confirm.")
        if input("Type yes to go ahead: ").strip() != "yes":
            raise Stop("nothing was removed.")
        stop_native(quiet=True)
        for path in (VENV, DATA):
            shutil.rmtree(path, ignore_errors=True)
        for path in (LOG, PIDFILE, CREDS):
            _forget(path)
        good("removed the environment, the data, the log and the sign-in")
        return 0

    if what == "verify":
        if not native_running():
            raise Stop("it is not running. Start it with:\n    %s"
                       % me(native=True))
        creds = load_credentials(native=True)
        verify(creds, native=True)
        report(creds, native=True)
        return 0

    if what == "restart":
        creds = load_credentials(native=True)
        claim_port()
        start_native(creds)
        wait_for_health_native()
        check_bound_to_loopback()
        verify(creds, native=True)
        report(creds, native=True)
        return 0

    say("running it straight on this machine, no container")
    native_preflight()
    ensure_venv()
    check_config()
    creds = native_credentials()
    start_native(creds)
    wait_for_health_native()
    check_bound_to_loopback()
    verify(creds, native=True)
    report(creds, native=True)
    return 0


# ---------------------------------------------------------------- main

WORDS = ("start", "verify", "status", "logs", "stop", "stopall",
         "restart", "clean", "signin", "unlock")


def main(argv) -> int:
    argv = [a for a in argv]
    native = (os.environ.get("SENDER_NATIVE", "").strip().lower()
              in ("1", "true", "yes", "on"))

    if argv and argv[0].lower() in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    while "--native" in argv:
        argv.remove("--native")
        native = True
    if argv and argv[0].lower() == "native":
        argv.pop(0)
        native = True

    what = (argv[0] if argv else "start").lower()
    if what in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    if what not in WORDS:
        print("\n'%s' is not something this does.\n"
              "  Try: %s\n"
              "  Add 'native' in front to skip the container: %s\n"
              % (what, ", ".join(WORDS), me(native=True)), file=sys.stderr)
        return 2

    if native:
        return native_main(what)

    if what == "signin":
        return show_signin()

    if what == "unlock":
        raise Stop("unlock only applies to the copy running straight on\n"
                   "  this machine:\n    %s unlock" % me(native=True))

    if what == "stopall":
        raise Stop("stopall only applies to copies running straight on\n"
                   "  this machine:\n    %s stopall" % me(native=True))

    rt = find_runtime()

    if what == "status":
        if is_running(rt):
            good("running")
            print(run(rt, "ps", "--filter", "name=%s" % NAME, "--format",
                      "table {{.Names}}\t{{.Status}}\t{{.Ports}}").stdout)
        elif exists(rt):
            say("stopped. Start it again with: %s" % me())
        else:
            say("not built yet. Start it with: %s" % me())
        _say_who()
        return 0

    if what == "logs":
        if not is_running(rt):
            raise Stop("it is not running. Start it with:\n    %s" % me())
        subprocess.run([rt, "logs", "-f", NAME])
        return 0

    if what == "stop":
        if run(rt, "stop", NAME).returncode == 0:
            good("stopped — the data is kept")
        else:
            say("it was not running")
        return 0

    if what == "clean":
        print("\nThis removes the container, the image AND the local ledger")
        print("in the %s volume. Lists and drafts in it are lost." % VOLUME)
        if not sys.stdin.isatty():
            raise Stop("nothing was removed — run this one in a terminal\n"
                       "  where it can ask you to confirm.")
        if input("Type yes to go ahead: ").strip() != "yes":
            raise Stop("nothing was removed.")
        run(rt, "rm", "-f", NAME)
        run(rt, "rmi", "-f", IMAGE)
        run(rt, "volume", "rm", "-f", VOLUME)
        _forget(CREDS)
        good("removed the container, the image, the volume and the sign-in")
        return 0

    if what == "verify":
        if not is_running(rt):
            raise Stop("it is not running. Start it with:\n    %s" % me())
        creds = load_credentials()
        verify(creds)
        report(creds)
        return 0

    if what == "restart":
        creds = load_credentials()
        run(rt, "rm", "-f", NAME)
        start_container(rt, creds)
        wait_for_health(rt)
        verify(creds)
        report(creds)
        return 0

    say("using %s" % rt)
    preflight(rt)
    build(rt)
    creds = credentials(rt)
    start_container(rt, creds)
    wait_for_health(rt)
    verify(creds)
    report(creds)
    return 0


# ----------------------------------------------------------- container

def start_container(rt, creds):
    step("Starting it")
    run(rt, "rm", "-f", NAME)
    run(rt, "volume", "create", VOLUME)

    args = [
        "run", "-d", "--name", NAME,
        "-p", "127.0.0.1:%d:3000" % PORT,
        "-v", "%s:/data" % VOLUME,
        "-e", "SENDER_LOCAL=1",
        "-e", "DATA_DIR=/data",
        "-e", "RUNNER=%s" % os.environ.get('RUNNER', 'off'),
        "-e", "SENDER_USER=%s" % creds['user'],
        "-e", "SENDER_PASSWORD_HASH=%s" % creds['hash'],
    ]
    # Passed as list elements, so a password with spaces, quotes, a *
    # or a $ arrives exactly as written on every platform.
    smtp = os.environ.get("SMTP_PASSWORD_MAIL")
    if smtp:
        args += ["-e", "SMTP_PASSWORD_MAIL=%s" % smtp]

    done = run(rt, *args, "-e", "PORT=3000", IMAGE)
    if done.returncode != 0:
        raise Stop("the container would not start:\n\n"
                   + ((done.stderr or done.stdout or "").strip()[-800:]))
    good("bound to 127.0.0.1:%d only — not reachable from the network"
         % PORT)


def wait_for_health(rt):
    step("Waiting for it to answer")
    for i in range(1, 61):
        if not is_running(rt):
            print("\n--- it stopped. Why: ---")
            print((run(rt, "logs", NAME).stdout or "")[-2000:])
            print((run(rt, "logs", NAME).stderr or "")[-2000:])
            raise Stop("the container did not stay up.")
        try:
            with urllib.request.urlopen(BASE + "/health", timeout=3) as r:
                if r.status == 200:
                    good("health answered 200 after %ds" % i)
                    return
        except Exception:                                      # noqa: BLE001
            pass
        time.sleep(1)
    print("\n--- last of the log ---")
    print((run(rt, "logs", NAME).stdout or "")[-2000:])
    raise Stop("health never came back 200.")


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except Stop as exc:
        print("\n%s %s\n" % (_c('31', 'Stopped:'), exc), file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print("\nStopped.\n", file=sys.stderr)
        sys.exit(130)
