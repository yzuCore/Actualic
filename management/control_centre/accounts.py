"""Who may use the Control Centre on this computer.

Passwords are kept as scrypt hashes and recovery codes as SHA-256 hashes. This guards the app, not the computer:
anyone who can already use your SSH key or your files doesn't need the Control Centre. The classic menus
(scripts/console.bat) stay open as the way in when this can't be used.
"""

import base64
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
from tempfile import NamedTemporaryFile
import time
import unicodedata

from .eye_preferences import preference_path

COST = 2**15
LEAST_PASSWORD = 10
FREE_TRIES, LONGEST_WAIT = 4, 900
ROLES = {"owner": "can do everything", "viewer": "can look, but can't change anything"}


class Refused(Exception):
    """A sign-in or a change that isn't allowed. The words are safe to show."""


def accounts_path():
    override = os.environ.get("ACTUALIC_CENTRE_ACCOUNTS")
    return Path(override).expanduser() if override else preference_path().with_name("accounts.json")


def hash_password(password):
    salt = secrets.token_bytes(16)
    made = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=COST, r=8, p=1, maxmem=COST * 2048)
    return f"{COST}${base64.b64encode(salt).decode()}${base64.b64encode(made).decode()}"


def check_password(password, stored):
    try:
        cost, salt, made = stored.split("$")
        again = hashlib.scrypt(password.encode("utf-8"), salt=base64.b64decode(salt), n=int(cost), r=8, p=1,
                               maxmem=int(cost) * 2048)
        return hmac.compare_digest(again, base64.b64decode(made))
    except (ValueError, AttributeError):
        return False


def digest(code):
    return hashlib.sha256("".join(c for c in code.upper() if c.isalnum()).encode()).hexdigest()


def fold(name):
    return " ".join(unicodedata.normalize("NFKC", name).split()).casefold()


class Accounts:
    def __init__(self, path=None, clock=time.time):
        self.path, self.clock = Path(path or accounts_path()), clock

    # The file ------------------------------------------------------------------------------------

    def read(self):
        try:
            found = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(found, dict) and isinstance(found.get("accounts"), dict):
                return found
        except FileNotFoundError:
            return {"accounts": {}}
        except (OSError, ValueError):
            pass
        # Never treated as empty, or damaging the file would let anyone become the owner.
        raise Refused(f"The accounts file can't be read: {self.path}. Use scripts\\console.bat until it's fixed.")

    def write(self, data):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        pending = None
        try:
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent, delete=False) as file:
                pending = Path(file.name)  # made readable by its owner only
                json.dump(data, file)
            pending.replace(self.path)
        except OSError:
            raise Refused("The accounts file couldn't be saved, so nothing changed.") from None
        finally:
            if pending is not None:
                pending.unlink(missing_ok=True)

    def empty(self):
        return not self.read()["accounts"]

    def everyone(self):
        return [(row["name"], row["role"]) for row in self.read()["accounts"].values()]

    # Accounts ------------------------------------------------------------------------------------

    def create(self, name, password, role="viewer"):
        """(name, role, recovery codes). The first account is the owner's; the codes are never shown again."""
        name = " ".join(unicodedata.normalize("NFKC", name).split())
        if not 2 <= len(name) <= 32 or any(not (c.isalnum() or c in " ._-") for c in name):
            raise Refused("Use 2 to 32 letters, numbers, spaces, dots, dashes or underscores for the name.")
        if role not in ROLES:
            raise Refused("The roles are " + " and ".join(ROLES) + ".")
        stored, codes = self.protect(password, name)
        data = self.read()
        if fold(name) in data["accounts"]:
            raise Refused("That name is taken.")
        role = role if data["accounts"] else "owner"
        data["accounts"][fold(name)] = {"name": name, "role": role, **stored, "failures": 0, "until": 0}
        self.write(data)
        return name, role, codes

    @staticmethod
    def protect(password, name):
        if not LEAST_PASSWORD <= len(password) <= 256:
            raise Refused(f"Use at least {LEAST_PASSWORD} characters for the password.")
        if len(set(password)) < 5 or fold(name) in password.casefold() and len(password) < len(name) + 8:
            raise Refused("That password is too easy to guess.")
        letters = "ABCDEFGHJKMNPQRSTVWXYZ23456789"
        codes = ["-".join("".join(secrets.choice(letters) for _ in range(5)) for _ in range(3)) for _ in range(6)]
        return {"password": hash_password(password), "codes": [digest(code) for code in codes]}, codes

    def set_password(self, name, password):
        stored, codes = self.protect(password, name)
        data = self.read()
        if fold(name) not in data["accounts"]:
            raise Refused("There's no account with that name.")
        data["accounts"][fold(name)].update(stored, failures=0, until=0)
        self.write(data)
        return codes

    def change(self, name, role=None):
        """Give someone another role, or remove them when no role is given. One owner always stays."""
        if role is not None and role not in ROLES:
            raise Refused("The roles are " + " and ".join(ROLES) + ".")
        data = self.read()
        row = data["accounts"].get(fold(name))
        if row is None:
            raise Refused("There's no account with that name.")
        others = any(r["role"] == "owner" for key, r in data["accounts"].items() if key != fold(name))
        if role != "owner" and not others:
            raise Refused("There has to be at least one owner.")
        if role is None:
            del data["accounts"][fold(name)]
        else:
            row["role"] = role
        self.write(data)

    # Signing in ----------------------------------------------------------------------------------

    def sign_in(self, name, secret, code=False):
        """(name, role), or Refused. With `code`, the secret is a recovery code, which then stops working."""
        data = self.read()
        row = data["accounts"].get(fold(name))
        wait = (row["until"] if row else 0) - self.clock()
        if wait > 0:
            raise Refused(f"Too many tries. Wait {int(wait) + 1} seconds.")
        if code:
            right = row is not None and digest(secret) in row["codes"]
        else:  # an unknown name takes as long as a wrong password
            right = check_password(secret[:1024], row["password"]) if row else not hash_password(secret[:1024])
        if not right:
            if row:
                row["failures"] += 1
                if row["failures"] >= FREE_TRIES:
                    row["until"] = self.clock() + min(LONGEST_WAIT, 2 ** (row["failures"] - FREE_TRIES + 2))
                self.write(data)
            raise Refused("That name and recovery code don't match." if code else "That name and password don't match.")
        if code:
            row["codes"].remove(digest(secret))
        if code or row["failures"]:
            row.update(failures=0, until=0)
            self.write(data)
        return row["name"], row["role"]


class ViewOnly:
    """A backend for someone who may look but not touch: the same readings and logs, and no actions."""

    classic = False

    def __init__(self, backend):
        self._backend = backend

    def __getattr__(self, name):
        return getattr(self._backend, name)

    def actions(self):
        return []


def needed(backend):
    """The Accounts to sign in with, or None where a sign-in adds nothing.

    Demo data and recordings are safe to show, and someone on SSH has already proved who they are with their key.
    """
    if backend.demo or getattr(backend, "replay", False) or os.environ.get("SSH_CONNECTION"):
        return None
    return Accounts()


# In a plain terminal -----------------------------------------------------------------------------


def ask_password(prompt="Password: "):
    from getpass import getpass

    return getpass(prompt)


def terminal_sign_in(accounts, ask=input, secret=ask_password, say=print):
    """(name, role), or None after leaving or three wrong tries."""
    try:
        if accounts.empty():
            say("Nobody owns this Control Centre yet. Make the owner's account.")
            name, password = ask("Name: "), secret()
            if secret("Password again: ") != password:
                say("Those passwords don't match.")
                return None
            name, role, codes = accounts.create(name, password)
            show_codes(codes, say)
            return name, role
        name = ask("Name: ")
        for _ in range(3):
            try:
                return accounts.sign_in(name, secret())
            except Refused as refused:
                say(str(refused))
    except Refused as refused:
        say(str(refused))
    except (EOFError, KeyboardInterrupt):
        say("")
    return None


def show_codes(codes, say=print):
    say("Recovery codes. Each lets you in once if you forget your password, and they won't be shown again:")
    for code in codes:
        say("  " + code)


def manage(accounts, ask=input, secret=ask_password, say=print):
    """python -m management.control_centre --accounts: add people, change roles and passwords."""
    me = terminal_sign_in(accounts, ask, secret, say)
    if me is None:
        return 1
    if me[1] != "owner":
        say(f"Only an owner can manage accounts. Type password to change yours, {me[0]}, or press Enter to leave.")
    else:
        say("Commands: list · add NAME · role NAME owner|viewer · remove NAME · password · exit")
    while True:
        try:
            word, _, rest = ask("accounts > ").strip().partition(" ")
            if word in ("", "exit", "quit"):
                return 0
            if word == "password":
                show_codes(accounts.set_password(me[0], secret("New password: ")), say)
            elif me[1] != "owner":
                say("Only an owner can do that.")
            elif word == "list":
                for name, role in accounts.everyone():
                    say(f"  {name:<32} {role:<7} {ROLES[role]}")
            elif word == "add" and rest:
                name, role, codes = accounts.create(rest, secret(f"Password for {rest}: "))
                say(f"{name} was added as a {role}.")
                show_codes(codes, say)
            elif word == "role" and len(rest.split()) > 1:
                name, _, role = rest.rpartition(" ")
                accounts.change(name, role)
                say(f"{name} is now {'an' if role == 'owner' else 'a'} {role}.")
            elif word == "remove" and rest:
                accounts.change(rest)
                say(f"{rest} was removed.")
            else:
                say("Commands: list · add NAME · role NAME owner|viewer · remove NAME · password · exit")
        except Refused as refused:
            say(str(refused))
        except (EOFError, KeyboardInterrupt):
            say("")
            return 0
