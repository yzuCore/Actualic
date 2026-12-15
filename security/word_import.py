"""Bounded word list parsing and private import confirmation."""

import io
import sqlite3
from dataclasses import dataclass

import discord

from core.command_ui import UsageError, card, field, safe

IMPORT_LIMIT = 32 * 1024
FORMAT = (
    "Use `normal: hello` or `priority: cool`. Separate entries with a new line or `/`."
)


@dataclass
class WordImport:
    words: dict
    duplicates: int
    invalid: tuple


def split_entries(text):
    entry = []
    escaped = False
    for character in text.splitlines():
        entry.clear()
        escaped = False
        for char in character:
            if escaped:
                if char not in {"/", "\\"}:
                    entry.append("\\")
                entry.append(char)
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == "/":
                yield "".join(entry)
                entry.clear()
            else:
                entry.append(char)
        # A legacy single trailing backslash is a line continuation marker.
        yield "".join(entry)


def parse_words(text, normalise):
    if len(text.encode("utf-8")) > IMPORT_LIMIT:
        raise UsageError("Use a list smaller than 32 KB.")
    words = {"normal": [], "priority": []}
    duplicates = 0
    invalid = []
    for index, raw in enumerate(split_entries(text), 1):
        raw = raw.strip()
        if not raw:
            continue
        tier, separator, phrase = raw.partition(":")
        tier, phrase = tier.strip().casefold(), normalise(phrase)
        if (
            not separator
            or tier not in words
            or not 1 <= len(phrase) <= 60
            or any(ord(c) < 32 for c in phrase)
        ):
            invalid.append(index)
        elif phrase in words[tier]:
            duplicates += 1
        elif len(words[tier]) >= 100:
            invalid.append(index)
        else:
            words[tier].append(phrase)
    return WordImport(words, duplicates, tuple(invalid))


def apply_words(cfg, result, expected, *, replace):
    current = {tier: list(cfg.get(tier, {}).get("words", [])) for tier in result.words}
    if current != expected:
        raise UsageError("The word list changed. Preview your import again.")
    if replace and result.invalid:
        raise UsageError("Fix the lines marked as wrong before replacing the list.")
    combined = {
        tier: list(dict.fromkeys([] if replace else current[tier]))
        + [word for word in additions if replace or word not in current[tier]]
        for tier, additions in result.words.items()
    }
    if any(len(entries) > 100 for entries in combined.values()):
        raise UsageError("Each tier can hold up to 100 phrases. Shorten the import.")
    for tier, entries in combined.items():
        cfg.setdefault(tier, {})["words"] = entries
    return len(combined["normal"]), len(combined["priority"])


FORM_TIMEOUT = 600


class ImportWords(discord.ui.Modal, title="Import restricted words"):
    paste = discord.ui.TextInput(
        label="Paste tier: phrase",
        style=discord.TextStyle.paragraph,
        required=False,
        max_length=4000,
    )

    def __init__(self, panel):
        # Long enough to find and upload a file; the submit still rechecks authority.
        super().__init__(timeout=FORM_TIMEOUT)
        self.panel = panel
        self.attachment = discord.ui.FileUpload(
            required=False, min_values=0, max_values=1
        )
        self.add_item(
            discord.ui.Label(
                text="Or upload a UTF-8 .txt file", component=self.attachment
            )
        )

    async def on_submit(self, interaction):
        from security.badwords import normalise

        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            guild = await self.panel.authorise(interaction)
            text = self.paste.value.strip()
            files = self.attachment.values
            if files and text:
                raise UsageError("Choose pasted text or a file.")
            if files:
                attachment = files[0]
                if (
                    not attachment.filename.casefold().endswith(".txt")
                    or attachment.size > IMPORT_LIMIT
                ):
                    raise UsageError("Choose a plain text (.txt) file of up to 32 KB.")
                data = await attachment.read()
                if len(data) > IMPORT_LIMIT:
                    raise UsageError("Choose a file of up to 32 KB.")
                text = data.decode("utf-8-sig")
            result = parse_words(text, normalise)
            if not any(result.words.values()):
                raise UsageError("Nothing in that list could be used. " + FORMAT)
            expected = {
                tier: list(
                    self.panel.service.config(guild.id).get(tier, {}).get("words", [])
                )
                for tier in result.words
            }
            view = ImportConfirm(self.panel, result, expected)
            await interaction.followup.send(
                embed=view.embed(),
                view=view,
                ephemeral=True,
                allowed_mentions=discord.AllowedMentions.none(),
            )
        except (UsageError, UnicodeError, discord.HTTPException, OSError) as error:
            await interaction.followup.send(
                (
                    str(error)
                    if isinstance(error, UsageError)
                    else "Could not read that UTF-8 file."
                ),
                ephemeral=True,
            )


class ImportConfirm(discord.ui.View):
    def __init__(self, panel, result, expected):
        super().__init__(timeout=90)
        self.panel, self.result, self.expected = panel, result, expected
        self.used = False
        self.replace.disabled = bool(result.invalid)

    def embed(self):
        existing = sum(
            word in self.expected[tier]
            for tier, words in self.result.words.items()
            for word in words
        )
        invalid = self.result.invalid
        description = f"{self.result.duplicates} repeated · {existing} already listed · {len(invalid)} invalid"
        if invalid:
            description += (
                "\nInvalid entry numbers: "
                + ", ".join(map(str, invalid[:15]))
                + ". Replace is disabled until these are fixed."
            )
        else:
            description += "\nReplace clears both current word lists before importing."
        embed = card("Import preview", description)
        for tier, words in self.result.words.items():
            preview = "\n".join(safe(word, 60) for word in words[:8])
            field(
                embed, f"{tier.title()} · {len(words)}", preview or "None", inline=False
            )
        embed.remove_footer()
        return embed

    async def commit(self, interaction, *, replace):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            guild = await self.panel.authorise(interaction)
            if self.used or self.is_finished():
                raise UsageError("This preview has expired.")
            self.used = True
            counts = None

            def update(cfg):
                nonlocal counts
                counts = apply_words(cfg, self.result, self.expected, replace=replace)

            await self.panel.service.change(guild.id, None, update)
            self.stop()
            error = None
        except (UsageError, discord.HTTPException, OSError, sqlite3.Error) as exc:
            error = (
                str(exc)
                if isinstance(exc, UsageError)
                else "Could not save the word list."
            )
        await interaction.followup.send(
            error or f"Saved {counts[0]} normal and {counts[1]} priority phrases.",
            ephemeral=True,
        )

    @discord.ui.button(label="Confirm append", style=discord.ButtonStyle.primary)
    async def append(self, interaction, button):
        await self.commit(interaction, replace=False)

    @discord.ui.button(label="Confirm replace", style=discord.ButtonStyle.danger)
    async def replace(self, interaction, button):
        await self.commit(interaction, replace=True)


def word_file(cfg):
    def line(tier, word):
        return tier + ": " + word.replace("\\", "\\\\").replace("/", "\\/")

    text = "\n".join(
        line(tier, word)
        for tier in ("normal", "priority")
        for word in cfg.get(tier, {}).get("words", ())
    )
    return discord.File(
        io.BytesIO((text + "\n").encode()), filename="actualic-words.txt"
    )
