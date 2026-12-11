"""Who is allowed in, and for how long.

The honest framing first: this proves someone knows the password. It
does not prove they are UJ. Nothing with one factor can. What it does
buy is a door that expires, a way to log out, and a limit on guessing —
which is what the previous arrangement, a browser dialog that remembered
the password until the browser closed, did not have.

Three rules this file exists to keep:

  DEFAULT DENY. No credentials configured means nobody gets in, not
  everybody. A missing environment variable must never read as "open".

  THE TOKEN IS NEVER STORED. The database holds the SHA-256 of a
  session token, so a copy of the ledger is not a set of live sessions.
  The real token exists only in the cookie.

  EVERY COMPARISON IS CONSTANT TIME. Both the password check and the
  session lookup, because an attacker who can measure how long a "no"
  takes can walk a secret out one character at a time.

No new dependencies: scrypt and hmac are standard library. bcrypt would
have meant pulling a package into the image for no gain.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import re
import secrets
from dataclasses import dataclass

# Tuned so a single check costs ~100ms on the small instance this runs
# on. That is unnoticeable once a day and ruinous at a thousand guesses
# a second, which is the whole point.
SCRYPT_N = 2 ** 14
SCRYPT_R = 8
SCRYPT_P = 1
DK_LEN = 32

SESSION_HOURS = 24
COOKIE = "sender_session"

# Guessing limits, per client address.
MAX_FAILURES = 5
LOCKOUT_MINUTES = 15

USER_ENV = "SENDER_USER"
HASH_ENV = "SENDER_PASSWORD_HASH"

_ALPHABET = "abcdefghijkmnpqrstuvwxyz23456789"    # no l, o, 0, 1


class AuthError(Exception):
    """The stored hash cannot be read."""


def random_username(length: int = 14) -> str:
    """A name nobody will guess and no bot will try.

    Obscurity, not security — it stops the scripted attempts at 'admin'
    and 'root' rather than a person who means it. Worth having because
    it costs nothing; not worth relying on.
    """
    return "".join(secrets.choice(_ALPHABET) for _ in range(length))


def hash_password(password: str) -> str:
    if not password or len(password) < 12:
        raise AuthError(
            "that password is under 12 characters. This page can arm a "
            "day of sending, so length is the only thing between it and "
            "the internet.")
    salt = secrets.token_bytes(16)
    key = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N,
                         r=SCRYPT_R, p=SCRYPT_P, dklen=DK_LEN)
    return (f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}$"
            f"{salt.hex()}${key.hex()}")


def verify_password(stored: str, password: str) -> bool:
    """Constant time against the stored hash. False on anything odd."""
    try:
        scheme, n, r, p, salt_hex, key_hex = (stored or "").split("$")
        if scheme != "scrypt":
            return False
        salt, expected = bytes.fromhex(salt_hex), bytes.fromhex(key_hex)
        got = hashlib.scrypt(
            (password or "").encode("utf-8"), salt=salt,
            n=int(n), r=int(r), p=int(p), dklen=len(expected))
    except (ValueError, TypeError, MemoryError):
        return False
    return hmac.compare_digest(got, expected)


def new_token() -> str:
    """What goes in the cookie. 256 bits, so it is not worth guessing."""
    return secrets.token_urlsafe(32)


def fingerprint(token: str) -> str:
    """What goes in the database. Never the token itself."""
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def env_secret(name: str) -> str:
    """A secret from the environment, in either spelling it may arrive in.

        SENDER_USER       the value itself, for running this by hand
        SENDER_USER_B64   base64, which is how deploy.py passes it

    Only the second actually turns up in the container: deploy.py writes
    every secret base64-encoded, because no quoting style in a compose
    .env file survives every character a password can contain. A reader
    that knows only the plain spelling finds nothing, reports itself as
    unconfigured, and locks the owner out of their own page — which is
    exactly what happened the first time this shipped.

    senderconfig.py does the same thing for SMTP passwords. Two copies of
    six lines is worth less than the risk of moving a working, tested
    decoder, but if a third caller ever needs this, it should become one.
    """
    value = (os.environ.get(name) or "").strip()
    if value:
        return value
    encoded = (os.environ.get(f"{name}_B64") or "").strip()
    if not encoded:
        return ""
    try:
        return base64.b64decode(encoded, validate=True).decode().strip()
    except (binascii.Error, ValueError, UnicodeDecodeError):
        # Garbled is treated as absent, which denies rather than admits.
        return ""


@dataclass(frozen=True)
class Credentials:
    username: str
    password_hash: str

    @staticmethod
    def from_env() -> "Credentials | None":
        """None means nobody can log in — never means anyone can."""
        user = env_secret(USER_ENV)
        stored = env_secret(HASH_ENV)
        if not user or not stored:
            return None
        return Credentials(username=user, password_hash=stored)

    def check(self, username: str, password: str) -> bool:
        # Both compared in constant time, and the password is always
        # hashed even when the name is wrong — otherwise a wrong name
        # returns faster than a wrong password, which tells an attacker
        # when they have found the name.
        name_ok = hmac.compare_digest(
            (username or "").strip().encode("utf-8"),
            self.username.encode("utf-8"))
        pass_ok = verify_password(self.password_hash, password)
        return name_ok and pass_ok


def client_ip(headers, fallback: str = "") -> str:
    """The address to rate-limit, as Caddy reports it.

    X-Forwarded-For is only trustworthy because nothing reaches this
    process except through Caddy — the container port is not published.
    If that ever changes, this becomes spoofable and the limit becomes
    decorative.
    """
    forwarded = (headers.get("X-Forwarded-For") or "").split(",")[0].strip()
    if forwarded and re.match(r"^[0-9a-fA-F:.]{3,45}$", forwarded):
        return forwarded
    return fallback or "unknown"


def cookie_header(token: str, secure: bool = True,
                  max_age: int = SESSION_HOURS * 3600) -> str:
    """HttpOnly so a script cannot read it; SameSite=Lax so another
    site cannot POST with it, which is the CSRF cover."""
    bits = [f"{COOKIE}={token}", "Path=/", "HttpOnly", "SameSite=Lax",
            f"Max-Age={max_age}"]
    if secure:
        bits.append("Secure")
    return "; ".join(bits)


def clear_cookie(secure: bool = True) -> str:
    return cookie_header("", secure=secure, max_age=0)


def token_from_cookies(raw: str) -> str:
    """Pull our cookie out of the header, ignoring everyone else's."""
    for part in (raw or "").split(";"):
        name, _, value = part.strip().partition("=")
        if name == COOKIE:
            return value.strip()
    return ""
