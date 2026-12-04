"""Checks on one message, in plain code. Each finding says what was found, in words.

Everything here works on values read from untrusted mail, so every input is bounded
(number of links, length of text) and nothing here raises on odd input.
"""

from __future__ import annotations

import contextlib
import ipaddress
import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass, field
from functools import lru_cache
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit

from publicsuffixlist import PublicSuffixList

MAX_LINKS = 200
MAX_HTML = 512 * 1024
MAX_TEXT = 100_000
MAX_PHONES = 20

# Brands that scams most often pretend to be, and the domains they really send from.
BRANDS: dict[str, tuple[str, ...]] = {
    "paypal": ("paypal.com", "paypal.co.uk", "paypal.de"),
    "apple": ("apple.com", "icloud.com", "me.com"),
    "icloud": ("apple.com", "icloud.com"),
    "amazon": ("amazon.com", "amazon.co.uk", "amazon.de", "amazon.ca", "amazonaws.com",
               "amazon.fr", "amazon.es", "amazon.it", "aws.com"),
    "microsoft": ("microsoft.com", "outlook.com", "live.com", "office.com", "office365.com",
                  "microsoftonline.com", "xbox.com", "skype.com", "azure.com"),
    "outlook": ("microsoft.com", "outlook.com", "live.com"),
    "office365": ("microsoft.com", "office.com", "office365.com"),
    "google": ("google.com", "gmail.com", "youtube.com", "googlemail.com"),
    "gmail": ("google.com", "gmail.com"),
    "netflix": ("netflix.com",),
    "chase": ("chase.com", "jpmorgan.com", "jpmchase.com"),
    "bankofamerica": ("bankofamerica.com", "bofa.com", "ml.com"),
    "wellsfargo": ("wellsfargo.com", "wf.com"),
    "citibank": ("citi.com", "citibank.com"),
    "usps": ("usps.com", "usps.gov"),
    "fedex": ("fedex.com",),
    "dhl": ("dhl.com", "dhl.de"),
    "ups": ("ups.com",),
    "irs": ("irs.gov", "treasury.gov"),
    "docusign": ("docusign.com", "docusign.net"),
    "dropbox": ("dropbox.com", "dropboxmail.com"),
    "coinbase": ("coinbase.com",),
    "metamask": ("metamask.io", "consensys.io", "consensys.net"),
    "facebook": ("facebook.com", "facebookmail.com", "meta.com", "fb.com"),
    "instagram": ("instagram.com", "facebookmail.com", "meta.com"),
    "linkedin": ("linkedin.com",),
    "venmo": ("venmo.com", "paypal.com"),
    "zelle": ("zellepay.com", "earlywarning.com"),
    "norton": ("norton.com", "nortonlifelock.com", "gen.com", "gendigital.com"),
    "mcafee": ("mcafee.com",),
    "geeksquad": ("bestbuy.com", "geeksquad.com"),
    "ebay": ("ebay.com", "ebay.co.uk", "ebay.de"),
    "walmart": ("walmart.com",),
    "costco": ("costco.com",),
    "steam": ("steampowered.com", "steamcommunity.com", "valvesoftware.com"),
    "binance": ("binance.com",),
    "adobe": ("adobe.com",),
    "spotify": ("spotify.com",),
    "verizon": ("verizon.com", "verizonwireless.com"),
    "xfinity": ("xfinity.com", "comcast.com", "comcast.net"),
    "protonmail": ("proton.me", "protonmail.com", "protonmail.ch"),
}  # fmt: skip
BRAND_DOMAINS = frozenset(d for ds in BRANDS.values() for d in ds)
# Multi-word brand names as they appear in display names, mapped to the keys above.
BRAND_PHRASES = {
    "bank of america": "bankofamerica", "wells fargo": "wellsfargo", "geek squad": "geeksquad",
    "pay pal": "paypal", "office 365": "office365", "microsoft 365": "microsoft",
    "apple id": "apple", "amazon prime": "amazon", "citi bank": "citibank",
    "chase bank": "chase", "chase card": "chase", "chase online": "chase",
    "jpmorgan chase": "chase", "chase sapphire": "chase", "apple support": "apple",
    "apple store": "apple", "apple pay": "apple", "ups store": "ups", "ups delivery": "ups",
    "steam support": "steam", "norton antivirus": "norton", "norton security": "norton",
    "norton 360": "norton",
}  # fmt: skip
# Brand names that are also everyday words or people's names: only the phrases above count.
AMBIGUOUS_BRANDS = frozenset({"chase", "apple", "ups", "steam", "norton", "adobe"})

# Link shorteners, and the click-tracking hosts that legitimate senders route links
# through (a mismatch between link text and destination is normal for these).
SHORTENERS = frozenset({
    "bit.ly", "tinyurl.com", "t.co", "goo.gl", "ow.ly", "is.gd", "buff.ly", "rebrand.ly",
    "cutt.ly", "shorturl.at", "rb.gy", "tiny.cc", "s.id", "t.ly", "bl.ink", "lnkd.in",
})  # fmt: skip
TRACKERS = frozenset({
    "sendgrid.net", "list-manage.com", "mcsv.net", "mailchimp.com", "mandrillapp.com",
    "hubspotlinks.com", "hubspotemail.net", "hs-sites.com", "sparkpostmail.com",
    "mailgun.org", "mailgun.net", "rs6.net", "exct.net", "klclick.com", "klclick1.com",
    "awstrack.me", "urldefense.com", "outlook.com", "mimecast.com", "mjt.lu",
    "cmail19.com", "cmail20.com", "createsend.com", "convertkit-mail.com", "ck.page",
    "substack.com", "beehiiv.com", "constantcontact.com", "sendibt3.com", "sendinblue.com",
    "brevo.com", "mailerlite.com", "customer.io", "postmarkapp.com", "salesforce.com",
    "marketo.com", "mktoweb.com", "pardot.com", "eloqua.com", "emarsys.net", "bnc.lt",
    "app.link", "google.com", "lt.acemlnb.com", "e2ma.net", "icptrack.com", "c.gle",
    "sbstck.com", "exponea.com", "fbclick.me", "linktr.ee", "ct.sendgrid.net",
})  # fmt: skip

RISKY_EXTENSIONS = frozenset({
    "exe", "scr", "com", "pif", "bat", "cmd", "vbs", "vbe", "js", "jse", "wsf", "wsh",
    "hta", "msi", "msix", "jar", "lnk", "ps1", "reg", "cpl", "iso", "img", "vhd", "vhdx",
    "appx", "dll", "apk",
})  # fmt: skip
SUSPECT_EXTENSIONS = frozenset({"html", "htm", "shtml", "svg", "docm", "xlsm", "pptm", "xlam"})
DOCUMENT_EXTENSIONS = frozenset({"pdf", "doc", "docx", "xls", "xlsx", "jpg", "jpeg", "png", "txt"})

# Letters from other scripts that look like Latin ones (Cyrillic, Greek), by code point,
# and ASCII look-alikes. Every i-like letter becomes l, since i and l are confused too.
_CONFUSABLE = str.maketrans({
    0x0430: "a", 0x0435: "e", 0x043E: "o", 0x0440: "p", 0x0441: "c", 0x0443: "y",
    0x0445: "x", 0x0456: "l", 0x0458: "j", 0x0455: "s", 0x0501: "d", 0x0261: "g",
    0x04BB: "h", 0x04CF: "l", 0x043A: "k", 0x043C: "m", 0x0442: "t", 0x0432: "b",
    0x043D: "h", 0x03BF: "o", 0x03B1: "a", 0x03BD: "v", 0x03C1: "p", 0x03C4: "t",
    0x03B9: "l", 0x03BA: "k", 0x03C7: "x", 0x03B5: "e",
    ord("0"): "o", ord("1"): "l", ord("i"): "l", ord("|"): "l", ord("!"): "l",
    ord("5"): "s", ord("$"): "s", ord("3"): "e", ord("@"): "a",
})  # fmt: skip

_psl = PublicSuffixList()


@dataclass(frozen=True)
class Finding:
    code: str
    weight: int
    detail: str
    hard: bool = False  # strong enough evidence on its own to call a message a scam

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "weight": self.weight, "detail": self.detail,
                "hard": self.hard}  # fmt: skip


@dataclass
class Known:
    """Domains this mailbox trusts by experience: regular senders, plus big brands."""

    domains: frozenset[str] = frozenset()
    _skeletons: dict[str, str] = field(default_factory=dict)
    _deletes: dict[str, str] = field(default_factory=dict)

    @classmethod
    def build(cls, regular: Iterable[str]) -> Known:
        domains = frozenset({*(d.lower() for d in regular if d), *BRAND_DOMAINS})
        k = cls(domains)
        for d in sorted(domains):
            label = _label(d)
            if len(label) < 4:
                continue
            k._skeletons.setdefault(skeleton(label), d)
            if len(label) >= 5:
                for variant in _deletions(label):
                    k._deletes.setdefault(variant, d)
        return k

    def lookalike_of(self, domain: str) -> str | None:
        """The known domain that ``domain`` imitates, if it looks like one but isn't."""
        reg = registrable(domain)
        if not reg or reg in self.domains:
            return None
        label = _label(reg)
        if len(label) < 4:
            return None
        # The same name with another ending (offerup.co, discord.gg, claude.ai) is usually
        # the company's own: only names spelled differently count.
        hit = self._skeletons.get(skeleton(label))
        if hit and _label(hit) != label:
            return hit
        if len(label) >= 5:
            for variant in [label, *_deletions(label)]:
                hit = self._deletes.get(variant)
                if hit and hit != reg and _label(hit) != label:
                    return hit
        return None


def registrable(host: str) -> str:
    """example.co.uk for mail.example.co.uk; the host itself if it has no known suffix."""
    host = host.strip().strip(".").lower()
    if not host:
        return ""
    try:
        return _psl.privatesuffix(host) or host
    except Exception:  # odd input from mail: never fail the check
        return host


def _label(domain: str) -> str:
    """The name part of a registrable domain: paypal for paypal.co.uk."""
    suffix = _psl.publicsuffix(domain) or ""
    name = domain[: -len(suffix) - 1] if suffix and domain.endswith("." + suffix) else domain
    return name.rsplit(".", 1)[-1]


@lru_cache(maxsize=4096)
def skeleton(label: str) -> str:
    s = label.lower().translate(_CONFUSABLE)
    return s.replace("rn", "m").replace("vv", "w").replace("cl", "d").replace("-", "")


def _deletions(label: str) -> list[str]:
    return [label[:i] + label[i + 1 :] for i in range(len(label))]


def _idna(host: str) -> tuple[str, bool]:
    """(Unicode form, whether one name mixes scripts, e.g. Latin with Cyrillic look-alikes).

    A name written wholly in another script (a Cyrillic or Chinese domain) is fine; one
    that mixes Latin letters with letters from another script is the classic trick.
    """
    try:
        uni = host.encode("ascii").decode("idna") if "xn--" in host else host
    except Exception:
        return host, True
    for label in uni.split("."):
        scripts: set[str] = set()
        for ch in label:
            if ch.isascii():
                if ch.isalpha():
                    scripts.add("LATIN")
                continue
            if not ch.isalpha():
                continue
            try:
                scripts.add(unicodedata.name(ch).split(" ")[0])
            except ValueError:
                scripts.add("?")
        if len(scripts) > 1:
            return uni, True
    return uni, False


# --- links ----------------------------------------------------------------------------


class _Anchors(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, str]] = []
        self._href: str | None = None
        self._text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a" and len(self.links) < MAX_LINKS:
            self._href = next((v for k, v in attrs if k == "href" and v), None)
            self._text = []

    def handle_data(self, data: str) -> None:
        if self._href is not None and sum(map(len, self._text)) < 500:
            self._text.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._href is not None:
            self.links.append((self._href.strip(), " ".join("".join(self._text).split())))
            self._href = None


_URL = re.compile(r"\bhttps?://[^\s<>\"')\]]{3,2000}", re.IGNORECASE)
_DOMAIN_TEXT = re.compile(
    r"^(?:https?://)?(?:www\.)?((?:[a-z0-9-]+\.)+[a-z]{2,24})(?:[/:?#]\S*)?$", re.IGNORECASE
)


def extract_links(html: str, text: str) -> list[tuple[str, str]]:
    """(href, visible text) for each link: anchors in HTML, bare URLs in plain text."""
    links: list[tuple[str, str]] = []
    if html:
        parser = _Anchors()
        with contextlib.suppress(Exception):  # malformed markup: keep what was read
            parser.feed(html[:MAX_HTML])
            parser.close()
        links = parser.links
    if not links and text:
        links = [(u, "") for u in _URL.findall(text[:MAX_TEXT])[:MAX_LINKS]]
    return links[:MAX_LINKS]


_HOSTNAME = re.compile(r"^(?:[0-9a-f:]+|[a-z0-9_](?:[a-z0-9_.-]{0,251}[a-z0-9])?)$")


def _host(url: str) -> str:
    try:
        parts = urlsplit(url)
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https"):
        return ""
    host = (parts.hostname or "").lower()
    # Malformed addresses (e.g. a query glued onto the host) aren't judged.
    return host if _HOSTNAME.match(host) else ""


def link_findings(
    links: list[tuple[str, str]], known: Known, sender: str = "", authenticated: bool = False
) -> list[Finding]:
    """sender is the sender's registrable domain; authenticated that it passed DMARC.

    Mail genuinely from a domain may route its own links through whatever click tracker it
    likes, so link text naming the sender's own domain isn't held against it.
    """
    out: dict[str, Finding] = {}

    def add(code: str, weight: int, detail: str, hard: bool = False) -> None:
        if code not in out or out[code].weight < weight:
            out[code] = Finding(code, weight, detail, hard)

    for href, shown in links:
        host = _host(href)
        if not host:
            continue
        reg = registrable(host)
        try:
            ipaddress.ip_address(host.strip("[]"))
            add("link_ip", 20, f"A link goes to a bare IP address ({host}).")
            continue
        except ValueError:
            pass
        uni, mixed = _idna(host)
        if mixed:
            add("link_idn", 25, f"A link's address uses look-alike characters ({uni}).", True)
        if reg in SHORTENERS:
            add("link_shortener", 5, f"A link is hidden behind a shortener ({reg}).")
        imitated = known.lookalike_of(host)
        if imitated:
            detail = f"A link goes to {reg}, which looks like {imitated} but isn't."
            add("link_lookalike", 40, detail, True)
        # paypal.com.account-check.top: a brand's domain worn as a subdomain.
        sub = host[: -len(reg)].rstrip(".") if reg and host.endswith(reg) else ""
        sub_labels = set(sub.split(".")) if sub else set()
        for d in BRAND_DOMAINS if sub and reg not in known.domains else ():
            name = _label(d)
            worn = f"{d}." in f"{sub}." or (len(name) >= 5 and name in sub_labels)
            if worn and registrable(d) != reg:
                detail = f"A link goes to {host}, which starts like {d} but is really {reg}."
                add("link_brand_subdomain", 35, detail, True)
                break
        m = _DOMAIN_TEXT.match(shown or "")
        if not m:
            continue
        shown_reg = registrable(m.group(1))
        if not shown_reg or shown_reg == reg or reg in TRACKERS or reg in SHORTENERS:
            continue
        if reg in known.domains or (authenticated and shown_reg == sender):
            continue
        detail = f"A link says {shown_reg} but goes to {reg}."
        if shown_reg in BRAND_DOMAINS or shown_reg in known.domains:
            add("link_text_mismatch", 30, detail, True)
        else:
            add("link_text_differs", 8, detail)
    return list(out.values())


# --- authentication ---------------------------------------------------------------------

# One result: "method=result", at the start of a ;-separated part. Properties in the same
# part ("policy.dmarc=reject", "header.d=...") are not results.
_VERDICT = re.compile(r"^\s*(dkim|spf|dmarc)\s*=\s*([a-z]+)", re.IGNORECASE)
_COMMENT = re.compile(r"\([^()]*\)")


def authentication(headers: list[str], trusted: Iterable[str]) -> dict[str, str] | None:
    """Verdicts from the first Authentication-Results header, if a trusted server wrote it.

    Each receiving server adds its header above the ones already there, so the first is
    the last server to receive the message: ours, or the provider mail was imported from.
    Anyone can put a header further down claiming anything, so only the first counts,
    and only if it names a server we trust.
    """
    if not headers:
        return None
    first = headers[0][:4000]
    words = first.split(";", 1)[0].split()
    authserv = words[0].lower() if words else ""
    allowed = {t.lower() for t in trusted if t}
    if authserv not in allowed:
        return None
    verdicts: dict[str, str] = {}
    spf_from_mailfrom = False
    # Comments can hold anything, ";" included: drop them (twice, for one level of nesting).
    body = _COMMENT.sub("", _COMMENT.sub("", first))
    for part in body.split(";")[1:]:
        m = _VERDICT.match(part)
        if not m:
            continue
        kind, value = m.group(1).lower(), m.group(2).lower()
        if kind == "dkim" and verdicts.get("dkim") == "pass":
            continue  # several DKIM signatures: one pass is enough
        if kind == "spf":
            # SPF is checked for the HELO name and for the envelope sender; the
            # envelope sender's result is the one that matters.
            mailfrom = "smtp.mailfrom" in part.lower()
            if spf_from_mailfrom and not mailfrom:
                continue
            spf_from_mailfrom = spf_from_mailfrom or mailfrom
        verdicts[kind] = value
    return verdicts


def auth_findings(verdicts: dict[str, str] | None, sender_domain: str) -> list[Finding]:
    if not verdicts:
        return []
    if verdicts.get("dmarc") == "fail":
        detail = (
            f"The sender's domain ({sender_domain}) says this message isn't from it (DMARC failed)."
        )
        return [Finding("dmarc_fail", 35, detail, hard=True)]
    if verdicts.get("spf") in ("fail", "softfail") and verdicts.get("dkim") != "pass":
        detail = (
            f"The server it came from isn't one {sender_domain} sends from, and it isn't "
            "signed (SPF and DKIM failed)."
        )
        return [Finding("spf_fail", 15, detail)]
    return []


def own_domain_findings(
    verdicts: dict[str, str] | None, sender_domain: str, own_domains: Iterable[str]
) -> list[Finding]:
    """Mail claiming to be from your own domain that your domain's own DMARC disowns.

    "Your mailbox is full", "messages failed to deliver": phishing often pretends to come
    from your own address or your mail server. Mail you really sent passes DMARC.
    """
    if not verdicts or verdicts.get("dmarc") != "fail" or not sender_domain:
        return []
    reg = registrable(sender_domain)
    if reg not in {registrable(d) for d in own_domains if d}:
        return []
    detail = (
        f"It claims to be from your own domain ({sender_domain}), but didn't come from "
        "your mail server."
    )
    return [Finding("forged_own_domain", 40, detail, hard=True)]


# --- sender -----------------------------------------------------------------------------

_DOMAIN_IN_NAME = re.compile(
    r"\b((?:[a-z0-9-]+\.)+(?:com|net|org|io|co|gov|edu|[a-z]{2}))\b", re.IGNORECASE
)


def brands_in(name: str) -> set[str]:
    text = " ".join(re.sub(r"[^a-z0-9 ]", " ", name.lower()).split())
    found = {key for phrase, key in BRAND_PHRASES.items() if phrase in text}
    words = set(text.split())
    found |= {b for b in BRANDS if b in words and b not in AMBIGUOUS_BRANDS}
    return found


def sender_findings(
    from_name: str,
    from_email: str,
    reply_to: list[str],
    known: Known,
    authenticated: bool = False,
) -> list[Finding]:
    """authenticated: the sender's domain passed DMARC, so the mail really is from it."""
    out: list[Finding] = []
    domain = from_email.rsplit("@", 1)[-1].lower() if "@" in from_email else ""
    reg = registrable(domain) if domain else ""
    if domain:
        _, mixed = _idna(domain)
        if mixed:
            detail = f"The sender's address uses look-alike characters ({domain})."
            out.append(Finding("sender_idn", 30, detail, hard=True))
        imitated = known.lookalike_of(domain)
        if imitated:
            detail = f"It's from {reg}, which looks like {imitated} but isn't."
            out.append(Finding("sender_lookalike", 40, detail, hard=True))
    name = from_name[:200]
    for m in _DOMAIN_IN_NAME.finditer(name):
        named = registrable(m.group(1))
        if named and reg and named != reg and "@" not in name:
            detail = f'The sender calls itself "{m.group(1)}" but writes from {reg}.'
            out.append(Finding("name_domain", 30, detail, hard=named in BRAND_DOMAINS))
            break
    for brand in sorted(brands_in(name)):
        # A brand's own sub-brands (microsoftrewards.com, amazonmusic.com), when the mail
        # is really from them, are fine.
        if authenticated and brand in _label(reg):
            continue
        if reg and reg not in {registrable(d) for d in BRANDS[brand]}:
            detail = f"The sender's name mentions {brand.title()} but it writes from {reg}."
            out.append(Finding("name_brand", 20, detail))
            break
    for addr in reply_to[:5] if not authenticated else []:
        rdomain = addr.rsplit("@", 1)[-1].lower() if "@" in addr else ""
        rreg = registrable(rdomain) if rdomain else ""
        if rreg and reg and rreg != reg:
            detail = f"Replies would go to {rreg}, not to {reg} where it came from."
            out.append(Finding("reply_to_differs", 5, detail))
            break
    return out


# --- attachments ------------------------------------------------------------------------


def attachment_findings(names: list[str]) -> list[Finding]:
    out: dict[str, Finding] = {}
    dangerous = RISKY_EXTENSIONS | SUSPECT_EXTENSIONS
    for raw in names[:100]:
        name = " ".join(raw.split()).lower()
        shown = raw[:80]
        parts = name.rsplit(".", 2)
        ext = parts[-1] if len(parts) > 1 else ""
        if len(parts) == 3 and parts[1] in DOCUMENT_EXTENSIONS and ext in dangerous:
            detail = f'An attachment pretends to be a .{parts[1]} but is a .{ext} ("{shown}").'
            out["attachment_double_ext"] = Finding("attachment_double_ext", 40, detail, True)
        elif ext in RISKY_EXTENSIONS:
            detail = f'An attachment is a program or disk image ("{shown}").'
            out.setdefault("attachment_program", Finding("attachment_program", 30, detail, True))
        elif ext in SUSPECT_EXTENSIONS:
            detail = (
                f'An attachment is a web page or macro document ("{shown}"), a common way to '
                "hide a fake sign-in form or code."
            )
            out.setdefault("attachment_suspect", Finding("attachment_suspect", 15, detail))
    return list(out.values())


# --- phone numbers ----------------------------------------------------------------------

_PHONE_CONTEXT = re.compile(
    r"(call|phone|tel|telephone|helpline|support|hotline|toll[- ]free|contact us|dial)",
    re.IGNORECASE,
)


_PHONE_SHAPE = re.compile(
    r"^\+|^\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}$" r"|^1[\s.-]\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}$"
)


def _looks_like_phone(raw: str) -> bool:
    """Written the way phone numbers are: an international + prefix, or 3-3-4 groups."""
    raw = raw.strip()
    return sum(c.isdigit() for c in raw) >= 10 and bool(_PHONE_SHAPE.search(raw))


def numbers_to_call(text: str, region: str) -> list[tuple[str, Any]]:
    """(as written, parsed) for each number the text offers as one to call."""
    import phonenumbers

    out: list[tuple[str, Any]] = []
    text = text[:MAX_TEXT]
    with contextlib.suppress(Exception):  # odd text: no numbers rather than a failure
        matcher = phonenumbers.PhoneNumberMatcher(
            text, region, leniency=phonenumbers.Leniency.POSSIBLE
        )
        for seen, match in enumerate(matcher):
            if seen >= MAX_PHONES:
                break
            if not _PHONE_CONTEXT.search(text[max(0, match.start - 60) : match.start]):
                continue
            if not _looks_like_phone(match.raw_string):
                continue  # a reference or order number, not one written to be dialled
            out.append((match.raw_string[:40], match.number))
    return out


def phone_findings(text: str, region: str) -> list[Finding]:
    """Numbers offered as a number to call that aren't real, or are premium rate."""
    import phonenumbers

    out: dict[str, Finding] = {}
    premium = phonenumbers.PhoneNumberType.PREMIUM_RATE
    for shown, number in numbers_to_call(text, region):
        if not phonenumbers.is_valid_number(number):
            detail = f'It asks you to call "{shown}", which isn\'t a real phone number.'
            out.setdefault("phone_invalid", Finding("phone_invalid", 10, detail))
        elif phonenumbers.number_type(number) == premium:
            detail = f'It asks you to call a premium-rate number ("{shown}").'
            out.setdefault("phone_premium", Finding("phone_premium", 20, detail))
    return list(out.values())


# --- the shape of the message -----------------------------------------------------------

# Free mail services: anyone can get an address there in a minute.
FREEMAIL = frozenset({
    "gmail.com", "googlemail.com", "icloud.com", "me.com", "mac.com", "outlook.com",
    "hotmail.com", "live.com", "msn.com", "yahoo.com", "ymail.com", "rocketmail.com",
    "aol.com", "gmx.com", "gmx.net", "gmx.de", "mail.com", "proton.me", "protonmail.com",
    "zoho.com", "yandex.com", "yandex.ru", "mail.ru", "qq.com", "163.com", "126.com",
    "web.de", "hotmail.co.uk", "yahoo.co.uk", "outlook.fr", "hotmail.fr", "libero.it",
})  # fmt: skip
# Words of buying and paying, as a shop or payment service would write them.
_COMMERCE = re.compile(
    r"\b(invoice|receipt|your (order|purchase|payment|subscription|account)|order (no|number"
    r"|#|confirm\w*)|payment (received|pending|confirm\w*|failed|declined|processed)|refund"
    r"|renewal|auto[- ]?renew\w*|transaction|charged|billing|shipping|shipment)\b",
    re.IGNORECASE,
)
_REPLY_PREFIX = re.compile(r"^\s*(re|aw|sv|antw|rif|vs|odp|ref)\s*(\[\d+\])?\s*:", re.IGNORECASE)
STRANGERS_MIN = 10  # addressees in To and Cc
STRANGER_DOMAINS_MIN = 6
SHORT_TEXT = 40  # characters a message's own text has, besides its subject
IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/jpg", "image/gif", "image/webp",
                         "image/bmp", "image/tiff"})  # fmt: skip
_BILLING_NAME = re.compile(r"invoice|receipt|order|payment|bill|statement", re.IGNORECASE)


def is_freemail(domain: str) -> bool:
    return registrable(domain) in FREEMAIL or domain.lower() in FREEMAIL


def recipient_findings(addressees: list[str], mailing_list: bool) -> list[Finding]:
    """Sent openly to a crowd of unrelated people: you're one name in a bought list.

    Mail to a group (family, a club) is usually to a few domains, or comes through a
    mailing list; a crowd spread over many domains in To and Cc isn't.
    """
    if mailing_list:
        return []
    addrs = {a.lower() for a in addressees[:500] if "@" in a}
    domains = {registrable(a.rsplit("@", 1)[1]) for a in addrs} - {""}
    if len(addrs) < STRANGERS_MIN or len(domains) < STRANGER_DOMAINS_MIN:
        return []
    detail = f"It was sent to {len(addrs)} addresses at {len(domains)} unrelated domains."
    return [Finding("crowd", 20, detail)]


def reply_findings(subject: str, in_reply_to: list[str], references: list[str]) -> list[Finding]:
    """ "Re:" with nothing it replies to: pretends to continue a conversation you had."""
    if not _REPLY_PREFIX.match(subject or "") or in_reply_to or references:
        return []
    detail = "It's titled as a reply, but doesn't reply to any message."
    return [Finding("fake_reply", 15, detail)]


def image_only_findings(
    own_text: str, subject: str, attachments: list[tuple[str, str]]
) -> list[Finding]:
    """Almost no text, and a picture or PDF: the content is kept where checks can't read it.

    attachments: (name, media type).
    """
    rest = " ".join(own_text.split())
    subject = " ".join((subject or "").split())
    if subject:
        rest = rest.replace(subject, "")
    if len(rest.strip()) >= SHORT_TEXT:
        return []
    files = [(n, t.lower()) for n, t in attachments[:50] if t]
    pictures = [n for n, t in files if t in IMAGE_TYPES or t == "application/pdf"]
    if not pictures:
        return []
    named = next((n for n in pictures if _BILLING_NAME.search(n)), None)
    if named:
        detail = f'It has almost no text, only an attachment called "{named[:80]}".'
        return [Finding("image_only", 20, detail)]
    return [Finding("image_only", 15, "It has almost no text, only a picture or PDF.")]


def commerce_findings(
    sender_domain: str,
    text: str,
    known: Known,
    authenticated: bool,
    region: str,
) -> list[Finding]:
    """Shop and payment talk from where shops and payment services don't write.

    text: subject, the message's text and any text read from its pictures.
    - free mail talking about orders, invoices or payments;
    - a brand's invoice or receipt with a number to call, not from that brand: the
      "call us if you didn't make this purchase" scam. From free mail, that's decisive.
    """
    text = text[:MAX_TEXT]
    if not sender_domain or not _COMMERCE.search(text):
        return []
    reg = registrable(sender_domain)
    free = is_freemail(sender_domain)
    out: list[Finding] = []
    if free:
        detail = f"It's about an order, invoice or payment, but comes from a free {reg} address."
        out.append(Finding("freemail_commerce", 15, detail))
    if reg in known.domains and not free:
        return out  # a sender you know, or a brand writing as itself
    numbers = numbers_to_call(text, region)
    if not numbers:
        return out
    for brand in sorted(brands_in(text)):
        own = {registrable(d) for d in BRANDS[brand]}
        if reg in own or (authenticated and brand in _label(reg)):
            continue
        detail = (
            f"It looks like a {brand.title()} invoice or receipt with a number to call "
            f'("{numbers[0][0]}"), but it comes from {reg}, not {brand.title()}.'
        )
        out.append(Finding("callback_scam", 35, detail, hard=free))
        break
    return out
