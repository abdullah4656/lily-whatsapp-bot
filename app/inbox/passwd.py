"""python -m app.inbox.passwd NAME — asks for a password and prints the INBOX_USERS entry.

Add the printed `NAME:scrypt$…` to INBOX_USERS (several users: separate with ';').
"""

from __future__ import annotations

import getpass
import sys

from app.inbox.auth import hash_password


def main() -> None:
    if len(sys.argv) != 2 or ":" in sys.argv[1] or ";" in sys.argv[1]:
        sys.exit("usage: python -m app.inbox.passwd NAME   (no ':' or ';' in the name)")
    first = getpass.getpass("Password (at least 10 characters): ")
    if len(first) < 10:
        sys.exit("too short")
    if getpass.getpass("Again: ") != first:
        sys.exit("the two passwords differ")
    print(f"{sys.argv[1]}:{hash_password(first)}")


if __name__ == "__main__":
    main()
