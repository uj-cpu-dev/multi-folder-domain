"""Makes the two secrets the sign-in needs. Run it on your own machine.

    python3 scripts/make_password.py

It prints a random user name and a scrambled version of the password you
type. Neither the password nor anything that can be turned back into it
leaves your machine — the scrambling is one-way, which is why the server
can check a password without ever being able to read one.

Nothing is written to any file and nothing is sent anywhere. Copy the two
values into the repository's secrets, then deploy.
"""
import getpass
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import auth                                                   # noqa: E402


def main() -> int:
    print("\nSign-in details for the sender dashboard")
    print("-" * 46)

    username = auth.random_username()
    print(f"\n  User name:  {username}")
    print("  (random on purpose — it stops bots trying 'admin'. "
          "Save it somewhere.)\n")

    try:
        first = getpass.getpass("  Choose a password (12+ chars): ")
        again = getpass.getpass("  Type it again:                 ")
    except (KeyboardInterrupt, EOFError):
        print("\n  Stopped. Nothing was generated.")
        return 1

    if first != again:
        print("\n  Those did not match. Nothing was generated — run it "
              "again.")
        return 1
    try:
        hashed = auth.hash_password(first)
    except auth.AuthError as exc:
        print(f"\n  {exc}\n  Nothing was generated — run it again.")
        return 1

    print("\n" + "-" * 46)
    print("Add these two as repository secrets, then push:\n")
    print(f"  SENDER_USER")
    print(f"  {username}\n")
    print(f"  SENDER_PASSWORD_HASH")
    print(f"  {hashed}\n")
    print("-" * 46)
    print("The password itself is not printed and not stored anywhere.")
    print("If you lose it, run this again and replace both secrets.\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
