"""Create a first-run configuration without printing or replacing credentials."""

import base64
from getpass import GetPassWarning, getpass
import os
import secrets
from tempfile import NamedTemporaryFile
import warnings


CALLBACK = "http://127.0.0.1:8765/callback"


def quoted(value):
    if any(ord(char) < 32 or ord(char) == 127 for char in value) or "${" in value:
        raise ValueError("Settings cannot contain control characters or variable substitutions.")
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def publish_new(path, content):
    stream = NamedTemporaryFile(dir=path.parent, prefix=".env.", delete=False)
    temporary = path.with_name(os.path.basename(stream.name))
    try:
        with stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def configure(config, out, *, ask=input, hidden=getpass):
    env, key = config / ".env", config / "session.key"
    if os.path.lexists(env) or os.path.lexists(key):
        print("A configuration or session key already exists. Run `python -m management.cli doctor` to check it.", file=out)
        return 1

    def secret(prompt):
        with warnings.catch_warnings():
            warnings.simplefilter("error", GetPassWarning)
            value = hidden(prompt).strip()
        if not value or any(char.isspace() for char in value):
            raise ValueError("A credential was empty or contained spaces. Run setup again and paste the full value.")
        return value

    print("Actualic setup\nOpen https://discord.com/developers/applications and select your bot.\n"
          "In Bot, enable Presence, Server Members and Message Content, then copy the bot token.", file=out)
    try:
        values = {"DISCORD_TOKEN": secret("Bot token (hidden): ")}
        values["ACTUALIC_SESSION_KEY_FILE"] = key.absolute().as_posix()
        if ask("Set up Last.fm now? [y/N] ").strip().lower() in {"y", "yes"}:
            print("Create an API account at https://www.last.fm/api/account/create.", file=out)
            values["LASTFM_API_KEY"] = secret("Last.fm API key (hidden): ")
            values["LASTFM_API_SECRET"] = secret("Last.fm shared secret (hidden): ")
        if ask("Enable the local dashboard? [y/N] ").strip().lower() in {"y", "yes"}:
            print(f"In Discord OAuth2, add {CALLBACK} as a redirect. Copy the client secret from the same page.", file=out)
            values["ACTUALIC_DASHBOARD_SECRET"] = secret("OAuth2 client secret (hidden): ")
        if ask("Connect an existing local Lavalink node? [y/N] ").strip().lower() in {"y", "yes"}:
            port = ask("Lavalink port [2333]: ").strip() or "2333"
            if not port.isascii() or not port.isdecimal() or len(port) > 5 or not 1 <= int(port) <= 65535:
                raise ValueError("Choose a Lavalink port between 1 and 65535.")
            values["ACTUALIC_LAVALINK_PORT"] = port
            values["LAVALINK_PASSWORD"] = secret("Lavalink password (hidden): ")
        content = "# Private Actualic configuration\n" + "".join(f"{name}={quoted(value)}\n" for name, value in values.items())
        publish_new(key, base64.urlsafe_b64encode(secrets.token_bytes(32)) + b"\n")
        try:
            publish_new(env, content.encode("utf-8"))
        except BaseException:
            key.unlink(missing_ok=True)
            raise
    except (KeyboardInterrupt, EOFError):
        print("Setup cancelled.", file=out)
        return 1
    except GetPassWarning:
        print("Open setup in a terminal that can hide credentials.", file=out)
        return 1
    except ValueError as error:
        print(str(error), file=out)
        return 1
    except OSError:
        print("Could not create the private settings files. Check that config is writable and supports hard links.", file=out)
        return 1

    print("Settings saved. Keep config/.env and config/session.key private and back up the key separately.\n"
          "Use `python -m management.cli doctor`, then `python bot.py`.\n"
          "Invite your bot with Discord’s bot and applications.commands scopes. Run `?setup` in your server.", file=out)
    if "LAVALINK_PASSWORD" in values:
        print("Install config/requirements-music.txt to use the Lavalink connection.", file=out)
    if "ACTUALIC_DASHBOARD_SECRET" in values:
        print("Open http://127.0.0.1:8765 on the bot’s machine after it connects.", file=out)
    return 0
