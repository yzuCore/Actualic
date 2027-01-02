import ipaddress
import re
import unicodedata
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, unquote, urlsplit

MAX_LINK = 4_096
MAX_TEXT = 20_000
MAX_LINKS = 100
FOUND = re.compile(r"https?:[/\\]{2}[^\s<>`]+", re.I)
MASKED = r"\[([^\[\]\n]{1,300})\]\(<?(https?:[/\\]{2}[^\s<>()]+(?:\([^\s<>()]*\)[^\s<>()]*)*)"
LINKS = re.compile(f"{MASKED}|({FOUND.pattern})", re.I)
HOST = re.compile(r"(?=.{1,253}$)(?:[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
NUMBER = re.compile(r"0x[0-9a-f]*|[0-9]+")
ENCODED = re.compile(r"%([0-9a-f]{2})", re.I)
PORTS = {"http": 80, "https": 443}
GLOBAL, NAT64 = ipaddress.ip_network("2000::/3"), ipaddress.ip_network("64:ff9b::/96")
RELAY = ipaddress.ip_network("192.88.99.0/24")
TRACKING = re.compile(r"(?:utm_[a-z]+|fbclid|gclid|igshid|mc_[ce]id|msclkid|usp)=.*", re.I)
SECOND_LEVEL = frozenset("ac co com edu gob gov go gv ltd me mil ne net nom or org plc sch web".split())
REGISTRIES = frozenset("""
ae.org br.com cn.com co.com com.de com.se de.com eu.com gb.net gr.com hu.net in.net jp.net jpn.com mex.com ru.com sa.com
se.net uk.com uk.net us.com us.org za.com
""".split())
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
FORWARDERS = (
    ("disq.us", "/", "url"), ("facebook.com", "/l.php", "u"), ("href.li", "/", None), ("instagram.com", "/", "u"),
    ("slack-redir.net", "/link", "url"), ("steamcommunity.com", "/linkfilter", "u"),
    ("steamcommunity.com", "/linkfilter", "url"), ("vk.com", "/away.php", "to"), ("vk.ru", "/away.php", "to"),
    ("vkontakte.ru", "/away.php", "to"), ("wl.co", "/l", "u"), ("youtube.com", "/redirect", "q"),
)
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

    def named(self, path, query):
        port = "" if self.port in (80, 443) else f":{self.port}"
        query = "&".join(part for part in query.split("&") if part and not TRACKING.fullmatch(part))
        return f"{self.host}{port}{path.rstrip('/')}" + (f"?{query}" if query else "")

    @property
    def key(self):
        path, _, query = self.path.partition("?")
        return self.named(direct(spelled(path)), spelled(query))

    @property
    def keys(self):
        path, _, query = self.path.partition("?")
        return tuple(dict.fromkeys((self.key, self.named(path, query))))

    @property
    def address(self):
        if not self.host.startswith("[") and not self.host.replace(".", "").isdigit():
            return None
        return ipaddress.ip_address(self.host.strip("[]"))


def spelled(text):
    def plainly(found):
        letter = chr(int(found[1], 16))
        return letter if letter.isascii() and (letter.isalnum() or letter in "-._~") else found[0].upper()
    return ENCODED.sub(plainly, text)


def direct(path):
    if "/." not in path:
        return path
    parts = []
    for part in path.split("/")[1:]:
        if part == "..":
            del parts[-1:]
        elif part != ".":
            parts.append(part)
    return "/" + "/".join(parts)


def public(address):
    address = ipaddress.ip_address(address)
    if address.version == 4:
        return address.is_global and not address.is_multicast and address not in RELAY
    low = ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    if address.ipv4_mapped or address in NAT64:
        return public(low)
    if address not in GLOBAL or not address.is_global:
        return False
    inside = address.sixtofour or (address.teredo or (None, None))[1]
    if int(address) >> 32 & 0xFDFFFFFF == 0x5EFE:
        inside = low
    return inside is None or public(inside)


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


def to_ascii(host):
    labels = []
    for label in re.split("[.\u3002\uff0e\uff61]", host):
        if re.search("[\u00df\u1e9e\u03c2]", label):
            label = "xn--" + unicodedata.normalize("NFKC", label).lower().encode("punycode").decode("ascii")
        labels.append(label)
    return ".".join(labels).encode("idna").decode("ascii").lower().rstrip(".")


def read_host(host):
    if "%" in host:
        host = unquote(host, errors="strict")
    if ":" in host:
        try:
            return f"[{ipaddress.IPv6Address(host)}]"
        except ValueError:
            raise BadLink("That address isn't valid.") from None
    try:
        host = to_ascii(host)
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
    try:
        host = read_host(name)
    except UnicodeDecodeError:
        raise BadLink("That website name isn't valid.") from None
    port = PORTS[parts.scheme] if port is None else port
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    before = parts.netloc.rpartition("@")[0]
    shown = "" if port == PORTS[parts.scheme] else f":{port}"
    return Link(f"{parts.scheme}://{host}{shown}{path}", host, port, path, unquote(before))


def tidy(text):
    while text and (text[-1] in ".,;:!?'\"*_~|]}" or (text[-1] == ")" and text.count(")") > text.count("("))):
        text = text[:-1]
    return text


class Found(list):
    def __init__(self, items=(), *, unread=0, cut_short=False):
        super().__init__(items)
        self.unread = unread
        self.cut_short = cut_short

    @property
    def complete(self):
        return not self.unread and not self.cut_short


def find(text):
    links, unread, cut_short = {}, 0, len(text) > MAX_TEXT
    for match in LINKS.finditer(text[:MAX_TEXT]):
        words, target, bare = match.groups()
        try:
            link = read(tidy(target or bare.split("](", 1)[0]))
        except BadLink:
            unread += 1
            continue
        if link.url not in links and len(links) == MAX_LINKS:
            cut_short = True
            break
        if links.get(link.url, (None, None))[1] is None:
            links[link.url] = link, words
    return Found(links.values(), unread=unread, cut_short=cut_short)


def forwards(link):
    path, _, query = link.path.partition("?")
    path, home = path.rstrip("/") or "/", site(link.host)
    if home.split(".")[0] == "google" and path == "/url":
        names = ["q", "url"]
    else:
        names = [name for where, start, name in FORWARDERS if (where, start) == (home, path)]
    given = dict(parse_qsl(query)) if names else {}
    for name in names:
        target = unquote(query) if name is None else given.get(name, "")
        if re.match(r"https?:[/\\]{2}", target, re.I):
            try:
                return read(target)
            except BadLink:
                return None
    return None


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
    if len(labels) > 2 and is_ending(".".join(labels[-2:])):
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def is_ending(host):
    labels = host.split(".")
    return host in REGISTRIES or (len(labels) == 2 and len(labels[1]) == 2 and labels[0] in SECOND_LEVEL)


def shared(host):
    return shared_part(host.split(".")) > 0
