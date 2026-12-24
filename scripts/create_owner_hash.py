"""Generate an Argon2id owner password hash for Replit Secrets."""

from __future__ import annotations

from getpass import getpass

from argon2 import PasswordHasher


def main() -> None:
    password = getpass("New owner password (minimum 12 characters): ")
    confirmation = getpass("Repeat owner password: ")
    if len(password) < 12:
        raise SystemExit("Password must contain at least 12 characters.")
    if password != confirmation:
        raise SystemExit("Passwords did not match.")
    print(PasswordHasher().hash(password))


if __name__ == "__main__":
    main()
