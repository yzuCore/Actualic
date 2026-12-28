import ipaddress
import re
from dataclasses import dataclass, field
from urllib.parse import unquote, urlsplit

MAX_LINK = 4_096
MAX_TEXT = 20_000
MAX_LINKS = 25
FOUND = re.compile(r"https?:[/\\]{2}[^\s<>`]+", re.I)
MASKED = r"\[([^\[\]\n]{1,300})\]\(<?(https?:[/\\]{2}[^\s<>()]+(?:\([^\s<>()]*\)[^\s<>()]*)*)"
LINKS = re.compile(f"{MASKED}|({FOUND.pattern})", re.I)
HOST = re.compile(r"(?=.{1,253}$)(?:[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
NUMBER = re.compile(r"0x[0-9a-f]*|[0-9]+")
PORTS = {"http": 80, "https": 443}
TRACKING = re.compile(r"(?:utm_[a-z]+|fbclid|gclid|igshid|mc_[ce]id|msclkid|usp)=.*", re.I)
SECOND_LEVEL = frozenset("ac co com edu gob gov go gv ltd me mil ne net nom or org plc sch web".split())
SHARED = frozenset("""
000webhostapp.com allvaluelink.com amazonaws.com app.link appspot.com azureedge.net azurewebsites.net beacons.ai bio.link
bio.site biz.id blogspot.com bolt.host bubbleapps.io campsite.bio canva.site carrd.co chatbot.page cloudfront.net
codesandbox.io craftum.io deno.dev durable.co dweb.link eu.cc eu.org firebaseapp.com free.nf flow.page flowcode.com fly.dev
framer.app framer.media framer.website ghost.io github.io gitbook.io gitlab.io glitch.me godaddysites.com herokuapp.com
hostingersite.com hstn.me iceiy.com infinityfreeapp.com komi.io lnk.bio linkin.bio linktr.ee lovable.app mobirisesite.com
my.canva.site my.id mybluehost.me myclickfunnels.com myportfolio.com myqcloud.com myshopify.com mystrikingly.com
netlify.app ngrok-free.app ngrok.app ngrok.io nip.io notion.site onrender.com pages.dev paginas.site plutio.com
pythonanywhere.com r2.dev railway.app rf.gd repl.co replit.app scanned.page sites.google.com sslip.io square.site
start.page storage.googleapis.com surge.sh systeme.io teachable.com teemill.com tilda.ws translate.goog
trycloudflare.com typedream.app up.railway.app vercel.app w3spaces.com wcomhost.com web.app webflow.io webnode.page
webwave.dev weebly.com weeblysite.com windows.net wixsite.com wixstudio.com wordpress.com workers.dev wpengine.com
wpenginepowered.com yolasite.com zya.me
""".split())
SHORTENERS = frozenset("""
aka.ms bit.ly bitly.com bl.ink buff.ly cutt.ly did.li dub.sh ead.me forms.gle goo.gl hotm.art href.li hubs.ly is.gd lnkd.in
me-qr.com ow.ly q-r.to qr-codes.io qrco.de qrs.ly rb.gy rebrand.ly reurl.cc rs6.net s.id short.io shorturl.at smarturl.it
soo.gd surl.li t.co t.ly tiny.cc tiny.one tinyurl.com tr.ee tw1.ru urlz.fr v.gd wl.co zpr.io
""".split())
WELL_KNOWN = frozenset("""
adobe.com airtable.com archive.org atlassian.net bing.com booking.com box.com calendly.com campaign-archive.com
canva.com change.org clickup.com constantcontact.com docusign.com docusign.net ebay.com etsy.com eventbrite.com
evernote.com figma.com flickr.com formstack.com gitlab.com gofundme.com gravatar.com hsforms.com hubspot.com imgur.com
issuu.com jotform.com kickstarter.com live.com mailchimp.com mediafire.com medium.com mega.nz monday.com naver.com
notion.com notion.so office.com padlet.com patreon.com pinterest.com quora.com reddit.com sendgrid.net sharepoint.com
shopify.com slack.com soundcloud.com sourceforge.net squarespace.com stackoverflow.com substack.com surveymonkey.com
trello.com tumblr.com twitter.com typeform.com vimeo.com vk.com wetransfer.com wikipedia.org wix.com x.com yahoo.com
yandex.ru zendesk.com zoho.com zoom.us
""".split())


class BadLink(ValueError):
    pass


@dataclass(frozen=True)
class Link:
    url: str
    host: str
    port: int
    path: str
    before: str = field(default="", repr=False)

    @property
    def key(self):
        port = "" if self.port in (80, 443) else f":{self.port}"
        path, _, query = self.path.partition("?")
        query = "&".join(part for part in query.split("&") if part and not TRACKING.fullmatch(part))
        return f"{self.host}{port}{path.rstrip('/')}" + (f"?{query}" if query else "")

    @property
    def address(self):
        if not self.host.startswith("[") and not self.host.replace(".", "").isdigit():
            return None
        return ipaddress.ip_address(self.host.strip("[]"))


def public(address):
    address = ipaddress.ip_address(address)
    if address.version == 6:
        inside = address.ipv4_mapped or address.sixtofour or (address.teredo or (None, None))[1]
        if address in ipaddress.ip_network("64:ff9b::/96"):
            inside = ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
        if inside is not None and not public(inside):
            return False
        if address.ipv4_mapped:
            return True
    return address.is_global and not address.is_multicast


def number_address(host):
    parts = host.split(".")
    if not NUMBER.fullmatch(parts[-1]):
        return None
    if len(parts) > 4 or not all(NUMBER.fullmatch(part) for part in parts):
        raise BadLink("That address isn't valid.")
    try:
        values = [int(part[2:] or "0", 16) if part.startswith("0x") else int(part, 8 if part[0] == "0" else 10)
                  for part in parts]
    except ValueError:
        raise BadLink("That address isn't valid.") from None
    if any(value > 255 for value in values[:-1]) or values[-1] >= 256 ** (5 - len(values)):
        raise BadLink("That address isn't valid.")
    total = values[-1] + sum(value << 8 * (3 - place) for place, value in enumerate(values[:-1]))
    return str(ipaddress.IPv4Address(total))


def read_host(host):
    if ":" in host:
        try:
            return f"[{ipaddress.IPv6Address(host)}]"
        except ValueError:
            raise BadLink("That address isn't valid.") from None
    try:
        host = host.encode("idna").decode("ascii").lower().rstrip(".")
    except UnicodeError:
        raise BadLink("That website name isn't valid.") from None
    if address := number_address(host):
        return address
    if not HOST.fullmatch(host):
        raise BadLink("That website name isn't valid.")
    return host


def read(text):
    text = text.strip().strip("<>")
    if not text or len(text) > MAX_LINK or re.search(r"[\s\x00-\x1f\x7f]", text):
        raise BadLink("Give one web link.")
    if not re.match(r"[a-z][a-z0-9+.-]*:[/\\]{2}", text, re.I):
        text = f"https://{text}"
    start = re.split(r"[?#]", text, maxsplit=1)[0]
    text = start.replace("\\", "/") + text[len(start):]
    try:
        parts = urlsplit(text)
        port = parts.port
        name = parts.hostname
    except ValueError:
        raise BadLink("That link isn't valid.") from None
    if parts.scheme not in PORTS or not name:
        raise BadLink("Only http and https links can be checked.")
    host, port = read_host(name), PORTS[parts.scheme] if port is None else port
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    before = parts.netloc.rpartition("@")[0]
    shown = "" if port == PORTS[parts.scheme] else f":{port}"
    return Link(f"{parts.scheme}://{host}{shown}{path}", host, port, path, unquote(before))


def tidy(text):
    while text and (text[-1] in ".,;:!?'\"*_~|]}" or (text[-1] == ")" and text.count(")") > text.count("("))):
        text = text[:-1]
    return text


def find(text):
    links = {}
    for match in LINKS.finditer(text[:MAX_TEXT]):
        words, target, bare = match.groups()
        try:
            link = read(tidy(target or bare.split("](", 1)[0]))
        except BadLink:
            continue
        if link.url not in links and len(links) == MAX_LINKS:
            break
        if links.get(link.url, (None, None))[1] is None:
            links[link.url] = link, words
    return list(links.values())


def shared_part(labels):
    if len(labels) > 2 and "blogspot" in labels[-3:-1]:
        return len(labels) - labels.index("blogspot")
    return next((take for take in (3, 2) if ".".join(labels[-take:]) in SHARED), 0)


def site(host):
    if host.startswith("[") or host.replace(".", "").isdigit():
        return host
    labels = host.split(".")
    if take := shared_part(labels):
        return ".".join(labels[-take - 1:])
    if len(labels) > 2 and len(labels[-1]) == 2 and labels[-2] in SECOND_LEVEL:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def shared(host):
    return shared_part(host.split(".")) > 0
