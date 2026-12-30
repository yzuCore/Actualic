from urllib.parse import urlsplit

import discord

from core.command_ui import UsageError, no_pings
from core.theme import COMMUNITY


def picture_link(item):
    try:
        url = urlsplit(item)
        if url.scheme != "https" or url.username or url.password or any(c.isspace() for c in item) or len(item) > 400:
            raise ValueError
        if url.hostname not in {"cdn.discordapp.com", "media.discordapp.net"}:
            raise ValueError
    except ValueError:
        raise UsageError("Use the link of a picture that's on Discord: right-click it and choose Copy Link.") from None
    return item


def template(value):
    if not isinstance(value, dict):
        raise UsageError("Send a message template.")
    result = {}
    for name, limit in (
        ("text", 1500), ("title", 150), ("footer", 150),
        ("thumbnail", 400), ("image", 400), ("button", 60), ("link", 400),
    ):
        item = value.get(name, "")
        if not isinstance(item, str) or len(item) > limit:
            raise UsageError(f"{name.title()} is limited to {limit} characters.")
        item = item.strip()
        if item and name in {"thumbnail", "image", "link"}:
            try:
                url = urlsplit(item)
                if url.scheme != "https" or not url.hostname or url.username or url.password or any(c.isspace() for c in item):
                    raise ValueError
                if name != "link" and url.hostname not in {"cdn.discordapp.com", "media.discordapp.net"}:
                    raise ValueError
            except ValueError:
                raise UsageError("Use HTTPS links and Discord CDN image URLs.") from None
        result[name] = item
    if not result["text"]:
        raise UsageError("Enter a message.")
    if bool(result["button"]) != bool(result["link"]):
        raise UsageError("Set the button label and link together.")
    colour = value.get("colour", COMMUNITY)
    if type(colour) is not int or not 0 <= colour <= 0xFFFFFF:
        raise UsageError("Choose a valid colour.")
    result["colour"] = colour
    result["layout"] = value.get("layout", "embed")
    if result["layout"] not in ("embed", "components"):
        raise UsageError("Choose Embed or Components V2.")
    return result


def message_payload(settings, member, *, mention=False):
    from community.settings import render, render_mention

    def text(key, limit):
        return no_pings(render(settings.get(key, ""), member)[:limit])

    title, body, footer = text("title", 256), text("text", 1800), text("footer", 256)
    if mention:
        body = render_mention(settings.get("text", ""), member, no_pings)[:1800]
    button = settings.get("button")
    if settings.get("layout") == "components":
        view = discord.ui.LayoutView(timeout=None)
        children = []
        if title:
            children.append(discord.ui.TextDisplay("## " + title))
        content = discord.ui.TextDisplay(body)
        if settings.get("thumbnail"):
            children.append(discord.ui.Section(content, accessory=discord.ui.Thumbnail(settings["thumbnail"])))
        else:
            children.append(content)
        if settings.get("image"):
            children.append(discord.ui.MediaGallery(discord.MediaGalleryItem(settings["image"])))
        if footer:
            children.append(discord.ui.TextDisplay("-# " + footer))
        if button:
            children.append(discord.ui.ActionRow(discord.ui.Button(label=button, url=settings["link"])))
        view.add_item(discord.ui.Container(*children, accent_colour=settings["colour"]))
        return {"view": view}
    embed = discord.Embed(title=title or None, description=body, colour=settings["colour"])
    if settings.get("thumbnail"):
        embed.set_thumbnail(url=settings["thumbnail"])
    if settings.get("image"):
        embed.set_image(url=settings["image"])
    if footer:
        embed.set_footer(text=footer)
    payload = {"embed": embed}
    if button:
        view = discord.ui.View(timeout=None)
        view.add_item(discord.ui.Button(label=button, url=settings["link"]))
        payload["view"] = view
    return payload
