from __future__ import annotations

import getpass

from app.auth import hash_password


def main() -> None:
    password = getpass.getpass("New Personal Health OS password: ")
    confirm = getpass.getpass("Confirm password: ")
    if password != confirm:
        raise SystemExit("Passwords did not match.")
    if len(password) < 12:
        raise SystemExit("Use at least 12 characters.")
    print(hash_password(password))


if __name__ == "__main__":
    main()
