#!/usr/bin/env python3
"""
rss_jml.py - executable mapping between RSS 2.0 and ETSI TS 102 979 V1.1.1
(Journaline) JML objects.

    encode  FEED.xml|URL  OUTDIR   RSS 2.0  -> JML objects + TOC block(s)
    wscs    FEED.xml|URL  FILE     single DRM packet carousel for mdigen PacketFile
    decode  OUTDIR  [-o feed.xml]  JML objects -> RSS 2.0
    dump    OUTDIR                 print the object tree
    (see MAPPING.md for the element-by-element table)

Stdlib only (Python 3.9+).

Spec facts relied on (all from TS 102 979 V1.1.1):
  * object = 3-byte standard header (ID16, type3|static1|compress1|rev3) +
    content section, max 4092 bytes uncompressed; optional raw-deflate
    (window 4096) with a 1-byte method (0x08) after the header   [5.1, 5.2]
  * types: 1 menu, 2 plain text, 3 title-only, 4 list              [5.2]
  * JML codes 0x00-0x05, escape codes 0x10-0x14, 0x1A-0x1D         [5.3]
  * menu: 1..32 link items; hierarchy <= 20 levels                 [4.3, 5.3.1]
  * TOC block layout (type 0x54)                                   [6.2.2]
  * MSC data group wrapper, type 0 = object, 6 = management data   [8.1.1]

ASSUMPTION: the text list in 5.2 orders the description byte as
type(3) static(1) compress(1) revision(3); the figure's extraction is
ambiguous. Change DESC_LAYOUT below if a receiver disagrees.
"""
from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import struct
import sys
import tempfile
import zlib
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Optional

# --------------------------------------------------------------------------
# Constants
# --------------------------------------------------------------------------
MAX_OBJECT = 4092
T_MENU, T_PLAIN, T_TITLE, T_LIST = 1, 2, 3, 4
C_END, C_TITLE, C_LINK, C_BODY, C_LISTITEM, C_COLUMN = 0, 1, 2, 3, 4, 5
BR, WBRK, HL_ON, HL_OFF, INTRO = "\x10", "\x11", "\x12", "\x13", "\x14"
E_DS_START, E_DS_CONT, E_EXT_BEGIN, E_EXT_END = 0x1A, 0x1B, 0x1C, 0x1D
DS_LINK, DS_PROP, DS_LANG = 0x03, 0xFF, 0xA0
LINK_JML, LINK_URL = 0x00, 0x02
TOC_TYPE = 0x54
TOC_HDR = 13
ROOT_ID, ABOUT_ID, PAGE_BASE, ITEM_BASE, ITEM_MAX = 0x0000, 0x0001, 0x0002, 0x0100, 0xEFFF
MAGIC = b"RSS2"          # prefix of our proprietary (DS type 0xFF) payload
LABEL_LINK, LABEL_COMMENTS = "Full story", "Comments"
MAX_LEVELS = 20
DESC_LAYOUT = "type-static-compress-rev"   # see ASSUMPTION above

LANG3 = {
    "en": "eng", "de": "deu", "fr": "fra", "es": "spa", "it": "ita", "nl": "nld",
    "pt": "por", "sv": "swe", "da": "dan", "no": "nor", "nb": "nob", "fi": "fin",
    "pl": "pol", "cs": "ces", "sk": "slk", "hu": "hun", "ro": "ron", "bg": "bul",
    "el": "ell", "ru": "rus", "uk": "ukr", "tr": "tur", "ar": "ara", "he": "heb",
    "ja": "jpn", "ko": "kor", "zh": "zho", "hi": "hin", "cy": "cym", "ga": "gle",
    "ca": "cat", "hr": "hrv", "sl": "slv", "sr": "srp", "lt": "lit", "lv": "lav",
    "et": "est",
}
LANG2 = {v: k for k, v in LANG3.items()}

_CTL = re.compile(r"[\x00-\x1f\x7f]")
_BADCTL = re.compile(r"[\x00-\x04\x06-\x0f\x15-\x1f]")   # keeps 0x05, 0x10-0x14
_LONGWORD = re.compile(r"[^\s\x10-\x14]{16,}")


# --------------------------------------------------------------------------
# Options / data model
# --------------------------------------------------------------------------
@dataclass
class Options:
    max_items: int = 300
    compress: bool = True
    lang: bool = True
    wordbreaks: bool = True
    intro: bool = True
    ext_len: int = 0
    about_label: str = "About this feed"
    more_label: str = "More..."
    toc_block_max: int = MAX_OBJECT      # lowered by tests to force fragments
    extras: bool = True                  # private RSS round-trip metadata


@dataclass
class Item:
    title: str = ""
    description: str = ""
    link: str = ""
    comments: str = ""
    author: str = ""
    pub: str = ""
    guid: str = ""
    guid_perma: str = ""
    cats: list = field(default_factory=list)       # [[text, domain], ...]
    enclosure: Optional[dict] = None               # {u, l, t}
    source: Optional[dict] = None                  # {u, t}


@dataclass
class Channel:
    title: str = ""
    link: str = ""
    description: str = ""
    meta: dict = field(default_factory=dict)       # short-key extras
    items: list = field(default_factory=list)


@dataclass
class JmlObject:
    oid: int
    otype: int
    static: bool = False
    rev: int = 0
    title: str = ""
    body: str = ""
    links: list = field(default_factory=list)      # menu: [(target, label)]
    lines: list = field(default_factory=list)      # list message lines
    ds: list = field(default_factory=list)         # [(ds_type, data bytes)]
    compressed: bool = False
    wire_size: int = 0


# --------------------------------------------------------------------------
# Text helpers
# --------------------------------------------------------------------------
def clean_line(s: str) -> str:
    return " ".join(_CTL.sub(" ", s or "").split())


def sanitize_marked(s: str) -> str:
    return _BADCTL.sub("", s)


def soft_wrap(s: str) -> str:
    """TS 5.3.2 table 2: recommend 'preferred word break' in words > 15 chars."""
    def split(m):
        w = m.group(0)
        parts = [w[i:i + 10] for i in range(0, len(w), 10)]
        if len(parts) > 1 and len(parts[-1]) < 4:
            last = parts.pop()
            parts[-1] += last
        return WBRK.join(parts)
    return _LONGWORD.sub(split, s)


def plain(s: str) -> str:
    """JML marked text -> plain text (breaks become \\n, formatting dropped)."""
    s = s.replace(INTRO, "\n").replace(BR, "\n").replace("\x05", "\t")
    return re.sub("[\x11\x12\x13]", "", s)


class _H2T(HTMLParser):
    BLOCK = {"p", "div", "ul", "ol", "table", "tr", "blockquote", "pre", "section",
             "article", "header", "footer", "h1", "h2", "h3", "h4", "h5", "h6", "dl", "dt", "dd"}
    EMPH = {"b", "strong", "em", "i", "h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.need_break, self.space = [], False, False
        self.skip, self.hl = 0, 0

    def _emit(self, s):
        if self.need_break:
            if self.out and self.out[-1] != BR:
                self.out.append(BR)
            self.need_break = self.space = False
        elif self.space and self.out and self.out[-1] not in (BR, " ", HL_ON):
            self.out.append(" ")
        self.space = False
        self.out.append(s)

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag == "br":
            self.need_break = True
        elif tag == "li":
            self.need_break = True
            self._emit("- ")
        elif tag in self.BLOCK:
            self.need_break = True
        if tag in self.EMPH and not self.skip:
            self.hl += 1
            if self.hl == 1:
                self._emit(HL_ON)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        if tag in self.EMPH and not self.skip and self.hl:
            self.hl -= 1
            if self.hl == 0:
                self.out.append(HL_OFF)
        if tag in self.BLOCK or tag == "li":
            self.need_break = True

    def handle_data(self, data):
        if self.skip:
            return
        data = _CTL.sub(lambda m: " " if m.group(0) in "\t\n\r\x0b\x0c" else "", data)
        words = data.split()
        if not words:
            if data:
                self.space = True
            return
        if data[0].isspace():
            self.space = True
        self._emit(" ".join(words))
        if data[-1].isspace():
            self.space = True


def html_to_text(src: str) -> str:
    """HTML (or plain text) -> JML marked text. <br>/blocks -> BR, <b>/<em> -> highlight."""
    p = _H2T()
    p.feed(src or "")
    p.close()
    if p.hl:
        p.out.append(HL_OFF)
    s = "".join(p.out)
    s = s.replace(HL_ON + HL_OFF, "")
    s = re.sub(" *\x10 *", BR, s)
    return s.strip(BR + " ")


def truncate_marked(s: str, n: int) -> str:
    cut = s[:n].rstrip(BR + WBRK + " ")
    if cut.count(HL_ON) > cut.count(HL_OFF):
        cut += HL_OFF
    return cut + "\u2026"


# --------------------------------------------------------------------------
# Low-level JML encoding
# --------------------------------------------------------------------------
def pack_desc(otype: int, static: bool, compressed: bool, rev: int) -> int:
    if DESC_LAYOUT == "type-static-rev-compress":
        return (otype << 5) | (int(static) << 4) | ((rev & 7) << 1) | int(compressed)
    return (otype << 5) | (int(static) << 4) | (int(compressed) << 3) | (rev & 7)


def unpack_desc(d: int):
    if DESC_LAYOUT == "type-static-rev-compress":
        return d >> 5, bool((d >> 4) & 1), bool(d & 1), (d >> 1) & 7
    return d >> 5, bool((d >> 4) & 1), bool((d >> 3) & 1), d & 7


def ds_bytes(ds_type: int, data: bytes) -> bytes:
    """Data section escape sequence(s) 0x1A / 0x1B, 5.3.2 table 2."""
    payload = bytes([ds_type]) + data
    out = bytearray()
    for i in range(0, len(payload), 256):
        chunk = payload[i:i + 256]
        out += bytes([E_DS_START if i == 0 else E_DS_CONT, len(chunk) - 1]) + chunk
    return bytes(out)


def _enc(s: str) -> bytes:
    return sanitize_marked(s).encode("utf-8", "ignore")


def build_content(o: JmlObject) -> bytes:
    c = bytearray([C_TITLE])
    for t, d in o.ds:                       # before the first visual character
        c += ds_bytes(t, d)
    c += _enc(o.title)
    if o.otype == T_MENU:
        for tid, label in o.links:
            c += bytes([C_LINK]) + struct.pack(">H", tid) + _enc(label)
    elif o.otype == T_PLAIN:
        c += bytes([C_BODY]) + _enc(o.body)
    elif o.otype == T_LIST:
        for line in o.lines:
            c += bytes([C_LISTITEM]) + _enc(line)
    return bytes(c)


def deflate(data: bytes) -> bytes:
    z = zlib.compressobj(9, zlib.DEFLATED, -12)      # raw RFC 1951, 4096 window
    return z.compress(data) + z.flush()


def encode_object(o: JmlObject, compress=True, ext_len=0, content: bytes = None) -> bytes:
    content = build_content(o) if content is None else content
    hdr = struct.pack(">H", o.oid)
    raw = hdr + bytes([pack_desc(o.otype, o.static, False, o.rev)]) + bytes(ext_len) + content
    if len(raw) > MAX_OBJECT:
        raise ValueError(f"object {o.oid:04x} is {len(raw)} bytes (> {MAX_OBJECT})")
    if compress:
        z = deflate(content)
        if 3 + ext_len + 1 + len(z) < len(raw):
            return (hdr + bytes([pack_desc(o.otype, o.static, True, o.rev)])
                    + bytes(ext_len) + b"\x08" + z)
    return raw


def object_size(o: JmlObject, ext_len=0) -> int:
    return 3 + ext_len + len(build_content(o))


# --------------------------------------------------------------------------
# Low-level JML decoding
# --------------------------------------------------------------------------
def parse_content(content: bytes):
    blocks, ds, cur = [], [], None
    i, n = 0, len(content)
    while i < n:
        b = content[i]
        if b < 0x10:
            if b == C_COLUMN and cur is not None and cur[0] == C_LISTITEM:
                cur[2].append(b)
                i += 1
                continue
            i += 1
            if b == C_END:
                cur = None
                continue
            target = None
            if b == C_LINK:                       # raw 2-byte object ID (may be < 0x20)
                if i + 2 > n:
                    break
                target = (content[i] << 8) | content[i + 1]
                i += 2
            cur = [b, target, bytearray()]
            blocks.append(cur)
        elif b in (E_DS_START, E_DS_CONT):
            if i + 1 >= n:
                break
            ln = content[i + 1] + 1
            chunk = content[i + 2:i + 2 + ln]
            i += 2 + ln
            if b == E_DS_START:
                ds.append(bytearray(chunk))
            elif ds:
                ds[-1] += chunk
        elif b in (E_EXT_BEGIN, E_EXT_END):
            i += 2
        else:
            i += 1
            if cur is not None and (b < 0x15 or b >= 0x20):
                cur[2].append(b)                   # text byte or marker 0x10-0x14
            # other escape codes are unknown: ignored
    return blocks, [bytes(d) for d in ds]


def parse_object(buf: bytes, ext_len=0) -> Optional[JmlObject]:
    if len(buf) < 3 + ext_len:
        raise ValueError("object shorter than its header")
    oid, desc = struct.unpack(">HB", buf[:3])
    otype, static, comp, rev = unpack_desc(desc)
    if otype not in (T_MENU, T_PLAIN, T_TITLE, T_LIST):
        return None                                # receiver shall ignore unknown types
    body = buf[3 + ext_len:]
    if comp:
        if not body or body[0] != 0x08:
            return None
        body = zlib.decompressobj(-15).decompress(body[1:])
    blocks, ds = parse_content(body)
    o = JmlObject(oid, otype, static, rev, compressed=comp, wire_size=len(buf))
    o.ds = [(d[0], d[1:]) for d in ds if d]
    dec = lambda b: bytes(b).decode("utf-8", "replace")
    for code, target, text in blocks:
        if code == C_TITLE and not o.title:
            o.title = dec(text)
        elif code == C_LINK and otype == T_MENU:
            o.links.append((target, dec(text)))
        elif code == C_BODY and otype == T_PLAIN:
            o.body = dec(text)
        elif code == C_LISTITEM and otype == T_LIST:
            o.lines.append(dec(text))
    return o


def extras_of(o: JmlObject) -> Optional[dict]:
    for t, d in o.ds:
        if t == DS_PROP and d.startswith(MAGIC):
            try:
                return json.loads(d[len(MAGIC):].decode("utf-8"))
            except ValueError:
                return None
    return None


def link_targets(o: JmlObject):
    """General link targets (DS 0x03): [(link_type, address_bytes, label)]."""
    out = []
    for t, d in o.ds:
        if t != DS_LINK or len(d) < 2:
            continue
        ltype, rest = d[0], d[1:]
        if ltype == LINK_JML:
            addr, label = rest[:2], rest[3:]
        else:
            addr, _, label = rest.partition(b"\x00")
        out.append((ltype, addr, label.decode("utf-8", "replace")))
    return out


def default_lang(o: JmlObject) -> str:
    for t, d in o.ds:
        if t == DS_LANG and len(d) == 3:
            return LANG2.get(d.decode("ascii", "ignore"), "")
    return ""


# --------------------------------------------------------------------------
# MSC data group (8.1.1) - header 2 bytes, CRC flag = 1, no segmentation
# --------------------------------------------------------------------------
def crc16(data: bytes) -> int:
    """CRC-16/CCITT, init 0xFFFF, inverted (EN 300 401 annex E; CRC-16/GENIBUS)."""
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc ^ 0xFFFF


def datagroup(payload: bytes, dg_type: int, cont: int = 0) -> bytes:
    body = struct.pack(">H", 0x4000 | (dg_type << 8) | ((cont & 15) << 4)) + payload
    return body + struct.pack(">H", crc16(body))


def undatagroup(buf: bytes):
    if len(buf) < 4 or crc16(buf[:-2]) != struct.unpack(">H", buf[-2:])[0]:
        raise ValueError("MSC data group CRC mismatch")
    hdr = struct.unpack(">H", buf[:2])[0]
    if hdr & 0xB000:                       # extension, segment, user-access must be 0
        raise ValueError("unsupported MSC data group header flags")
    return (hdr >> 8) & 0xF, buf[2:-2]


# --------------------------------------------------------------------------
# RSS 2.0 parsing
# --------------------------------------------------------------------------
NS_DC = "{http://purl.org/dc/elements/1.1/}"
NS_CONTENT = "{http://purl.org/rss/1.0/modules/content/}"


def _t(el, tag) -> str:
    c = el.find(tag)
    return (c.text or "").strip() if c is not None else ""


def parse_rss(data: bytes) -> Channel:
    if b"<!ENTITY" in data:
        raise ValueError("DTD entity declarations are not accepted")
    root = ET.fromstring(data)
    if root.tag != "rss" or root.find("channel") is None:
        raise ValueError("not an RSS 2.0 document (no <rss><channel>)")
    ch = root.find("channel")
    c = Channel(_t(ch, "title"), _t(ch, "link"), _t(ch, "description"))
    for tag, key in [("language", "lang"), ("copyright", "cr"), ("managingEditor", "me"),
                     ("webMaster", "wm"), ("pubDate", "pd"), ("lastBuildDate", "lb"),
                     ("generator", "gen"), ("docs", "docs"), ("rating", "rate"), ("ttl", "ttl")]:
        v = _t(ch, tag)
        if v:
            c.meta[key] = v
    cats = [[(e.text or "").strip(), e.get("domain", "")] for e in ch.findall("category")]
    if cats:
        c.meta["cat"] = cats
    if ch.find("cloud") is not None:
        c.meta["cloud"] = dict(ch.find("cloud").attrib)
    for tag, key in (("image", "img"), ("textInput", "ti")):
        e = ch.find(tag)
        if e is not None:
            c.meta[key] = {k.tag: (k.text or "").strip() for k in e if (k.text or "").strip()}
    for tag, key in (("skipHours", "sh"), ("skipDays", "sd")):
        e = ch.find(tag)
        if e is not None:
            c.meta[key] = [(k.text or "").strip() for k in e]
    for e in ch.findall("item"):
        it = Item(title=_t(e, "title"), description=_t(e, "description"), link=_t(e, "link"),
                  comments=_t(e, "comments"), author=_t(e, "author"), pub=_t(e, "pubDate"))
        if not it.description:
            it.description = (e.findtext(NS_CONTENT + "encoded") or "").strip()
        if not it.author:
            it.author = (e.findtext(NS_DC + "creator") or "").strip()
        g = e.find("guid")
        if g is not None:
            it.guid, it.guid_perma = (g.text or "").strip(), g.get("isPermaLink", "")
        it.cats = [[(x.text or "").strip(), x.get("domain", "")] for x in e.findall("category")]
        en = e.find("enclosure")
        if en is not None:
            it.enclosure = {"u": en.get("url", ""), "l": en.get("length", ""), "t": en.get("type", "")}
        so = e.find("source")
        if so is not None:
            it.source = {"u": so.get("url", ""), "t": (so.text or "").strip()}
        c.items.append(it)
    return c


# --------------------------------------------------------------------------
# RSS -> JML
# --------------------------------------------------------------------------
def fmt_date(raw: str) -> str:
    try:
        dt = parsedate_to_datetime(raw)
    except (TypeError, ValueError):
        return ""
    s = dt.strftime("%Y-%m-%d %H:%M")
    off = dt.utcoffset() if dt.tzinfo else None
    if dt.tzinfo is None:
        return s
    if not off:
        return s + " UTC"
    mins = int(off.total_seconds() // 60)
    return f"{s} {'+' if mins >= 0 else '-'}{abs(mins) // 60:02d}:{abs(mins) % 60:02d}"


def author_name(a: str) -> str:
    m = re.search(r"\(([^)]*)\)", a or "")
    return clean_line(m.group(1) if m else a)


def item_trailer(ex: dict) -> str:
    """Visible byline derived from extras. Same function runs in the decoder to strip it."""
    lines = []
    d = fmt_date(ex.get("d", ""))
    if d:
        lines.append(d)
    a = author_name(ex.get("a", ""))
    if a:
        lines.append("By " + a)
    return BR.join(lines)


def _extras_ds(d: dict):
    return (DS_PROP, MAGIC + json.dumps(d, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def _link_ds(url: str, label: str):
    url = _CTL.sub("", url)
    return (DS_LINK, bytes([LINK_URL]) + url.encode("utf-8") + b"\x00" + label.encode("utf-8"))


def _lang_ds(lang: str):
    p = lang.lower().replace("_", "-").split("-")[0]
    code = LANG3.get(p) or (p if len(p) == 3 and p.isalpha() else "")
    return (DS_LANG, code.encode("ascii")) if code else None


def _title_for(it: Item, desc: str) -> str:
    t = clean_line(it.title)
    if t:
        return t
    t = clean_line(plain(desc).replace("\n", " "))
    return (t[:60].rstrip() + "\u2026") if len(t) > 60 else (t or "(untitled)")


def _fit(make, desc: str, notes: list, label: str, ext_len: int) -> JmlObject:
    """Shrink description (then extras, then title) until the object fits 4092 bytes."""
    o = make(desc, True)
    if object_size(o, ext_len) <= MAX_OBJECT:
        return o
    lo, hi = 0, len(desc)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if object_size(make(truncate_marked(desc, mid), True), ext_len) <= MAX_OBJECT:
            lo = mid
        else:
            hi = mid - 1
    if lo > 0 or object_size(make(truncate_marked(desc, 0), True), ext_len) <= MAX_OBJECT:
        notes.append(f"{label}: description truncated to {lo} of {len(desc)} chars")
        return make(truncate_marked(desc, lo), True)
    o = make("", False)
    notes.append(f"{label}: extras dropped to fit {MAX_OBJECT} bytes")
    if object_size(o, ext_len) > MAX_OBJECT:
        raise ValueError(f"{label}: cannot fit object into {MAX_OBJECT} bytes")
    return o


def make_item_object(oid: int, it: Item, chan_lang: str, opts: Options, notes: list) -> Optional[JmlObject]:
    desc = html_to_text(it.description)
    if not desc and not clean_line(it.title):
        notes.append("skipped an item with neither title nor description")
        return None
    title = _title_for(it, desc)
    ex = {}
    if not clean_line(it.title):
        ex["nt"] = 1
    if it.guid:
        ex["g"] = it.guid
        if it.guid_perma:
            ex["gp"] = it.guid_perma
    if it.author:
        ex["a"] = it.author
    if it.pub:
        ex["d"] = it.pub
    if it.cats:
        ex["c"] = it.cats
    if it.enclosure:
        ex["e"] = it.enclosure
    if it.source:
        ex["s"] = it.source
    trailer = item_trailer(ex)
    if opts.intro and BR in desc:
        desc = desc.replace(BR, INTRO, 1)              # 0x14: end of introductory section
    if opts.wordbreaks:
        title, desc = soft_wrap(title), soft_wrap(desc)
    otype = T_PLAIN if desc else T_TITLE

    def make(d: str, with_extras: bool) -> JmlObject:
        ds = []
        l3 = _lang_ds(chan_lang) if (opts.lang and chan_lang) else None
        if l3:
            ds.append(l3)
        if it.link:
            ds.append(_link_ds(it.link, LABEL_LINK))
        if it.comments:
            ds.append(_link_ds(it.comments, LABEL_COMMENTS))
        if opts.extras and ex and with_extras:
            ds.append(_extras_ds(ex))
        body = d + (BR + trailer if d and trailer else "")
        return JmlObject(oid, otype, False, title=title, body=body if otype == T_PLAIN else "", ds=ds)

    return _fit(make, desc, notes, f"item {oid:04x}", opts.ext_len)


def make_about_object(ch: Channel, chan_lang: str, opts: Options, notes: list) -> JmlObject:
    desc = html_to_text(ch.description)
    cr = clean_line(ch.meta.get("cr", ""))
    ex = dict(ch.meta)
    ex.update(k="channel", v=1)
    if opts.intro and BR in desc:
        desc = desc.replace(BR, INTRO, 1)
    if opts.wordbreaks:
        desc = soft_wrap(desc)
    title = soft_wrap(clean_line(ch.title) or "Feed") if opts.wordbreaks else (clean_line(ch.title) or "Feed")

    def make(d: str, with_extras: bool) -> JmlObject:
        ds = []
        l3 = _lang_ds(chan_lang) if (opts.lang and chan_lang) else None
        if l3:
            ds.append(l3)
        if ch.link:
            ds.append(_link_ds(ch.link, LABEL_LINK))
        if opts.extras and with_extras:
            ds.append(_extras_ds(ex))
        body = d + (BR + cr if d and cr else (cr if cr else ""))
        return JmlObject(ABOUT_ID, T_PLAIN, True, title=title, body=body, ds=ds)

    if not desc:
        desc = "-"                                  # plain text message needs visible body text
        ex["nd"] = 1
    return _fit(make, desc, notes, "about", opts.ext_len)


def _label(title: str, cap: int, wb: bool) -> str:
    t = clean_line(plain(title))
    if len(t) > cap:
        t = t[:cap - 1].rstrip() + "\u2026"
    return soft_wrap(t) if wb else t


def make_menu(oid: int, title: str, entries, ds, static: bool, opts: Options) -> JmlObject:
    for cap in (80, 48, 32, 20, 12, 8):
        links = [(tid, _label(lab, cap, opts.wordbreaks) or "?") for tid, lab in entries]
        o = JmlObject(oid, T_MENU, static, title=title, links=links, ds=ds)
        if object_size(o, opts.ext_len) <= MAX_OBJECT:
            return o
    raise ValueError("menu does not fit into one object")


def assign_ids(items) -> list:
    used, ids, span = set(), [], ITEM_MAX - ITEM_BASE + 1
    for it in items:
        key = it.guid or it.link or (it.title + "|" + it.pub)
        oid = ITEM_BASE + int.from_bytes(hashlib.sha1(key.encode("utf-8")).digest()[:4], "big") % span
        while oid in used:
            oid = ITEM_BASE + (oid - ITEM_BASE + 1) % span
        used.add(oid)
        ids.append(oid)
    return ids


@dataclass
class Service:
    objects: dict          # oid -> encoded bytes
    toc: list              # list of TOC block bytes
    notes: list
    state: dict


def _finalize(o: JmlObject, state: dict, opts: Options) -> bytes:
    content = build_content(o)
    sha = hashlib.sha1(bytes([o.otype, int(o.static)]) + content).hexdigest()
    key = f"{o.oid:04x}"
    prev = state["objects"].get(key)
    if prev is None:
        rev = 0
    elif prev["sha"] == sha:
        rev = prev["rev"]
    else:
        rev = (prev["rev"] + 1) % 8
    o.rev = rev
    state["_next"][key] = {"sha": sha, "rev": rev}
    return encode_object(o, opts.compress, opts.ext_len, content)


def build_toc(objects: dict, revision: int, timeout: int, block_max: int) -> list:
    ents = sorted((oid, b[2]) for oid, b in objects.items())
    per = max(1, (block_max - TOC_HDR) // 3)
    chunks = [ents[i:i + per] for i in range(0, len(ents), per)] or [[]]
    blocks, prev = [], 0
    for idx, ch in enumerate(chunks):
        hdr = struct.pack(">BBBBHHHBH", TOC_TYPE, revision & 255, len(chunks), idx,
                          0 if idx == 0 else prev, len(ents), min(timeout, 0xFFFF), 3, 0)
        blocks.append(hdr + b"".join(struct.pack(">HB", i, d) for i, d in ch))
        prev = ch[-1][0] if ch else 0
    return blocks


def parse_toc(buf: bytes) -> dict:
    (typ, rev, cnt, idx, prec, nobj, tmo, elen, xlen) = struct.unpack(">BBBBHHHBH", buf[:TOC_HDR])
    if typ != TOC_TYPE:
        raise ValueError("not a TOC block")
    p = TOC_HDR + xlen
    ents = []
    while p + elen <= len(buf):
        oid, desc = struct.unpack(">HB", buf[p:p + 3])
        ents.append((oid, desc))
        p += elen
    return dict(revision=rev, block_count=cnt, block_index=idx, preceding=prec,
                object_count=nobj, timeout=tmo, entities=ents)


def rss_to_service(data: bytes, state: Optional[dict] = None, opts: Optional[Options] = None) -> Service:
    opts = opts or Options()
    state = state if state is not None else {}
    state.setdefault("objects", {})
    state["_next"] = {}
    ch = parse_rss(data)
    notes: list = []
    items = ch.items[:opts.max_items]
    if len(ch.items) > len(items):
        notes.append(f"{len(ch.items) - len(items)} items beyond --max-items dropped")
    lang = ch.meta.get("lang", "")
    ids = assign_ids(items)
    objs: list = [make_about_object(ch, lang, opts, notes)]
    entries = [(ABOUT_ID, opts.about_label)]
    for oid, it in zip(ids, items):
        o = make_item_object(oid, it, lang, opts, notes)
        if o:
            objs.append(o)
            entries.append((oid, o.title))
    # pack menu entries into pages of <= 32 (31 + a "more" link when more follow)
    pages, q = [], list(entries)
    while q:
        if len(q) <= 32:
            pages.append(q)
            q = []
        else:
            pages.append(q[:31])
            q = q[31:]
    if len(pages) + 1 > MAX_LEVELS or len(pages) > 254:
        raise ValueError(f"{len(pages)} menu pages would exceed {MAX_LEVELS} hierarchy levels; lower --max-items")
    page_ids = [ROOT_ID] + [PAGE_BASE + i for i in range(len(pages) - 1)]
    title = clean_line(ch.title) or "Feed"
    for i, pg in enumerate(pages):
        pg = list(pg)
        if i + 1 < len(pages):
            pg.append((page_ids[i + 1], opts.more_label))
        ex = {"k": "root" if i == 0 else "page", "v": 1}
        o = make_menu(page_ids[i], soft_wrap(title) if opts.wordbreaks else title, pg,
                      [_extras_ds(ex)] if opts.extras else [], True, opts)
        objs.append(o)
    encoded = {o.oid: _finalize(o, state, opts) for o in objs}
    try:
        ttl = int(ch.meta.get("ttl", "0"))
    except ValueError:
        ttl = 0
    toc_sha = hashlib.sha1(b"".join(struct.pack(">HB", i, b[2]) for i, b in sorted(encoded.items()))).hexdigest()
    if "toc_sha" not in state:
        toc_rev = 0
    elif state["toc_sha"] == toc_sha:
        toc_rev = state.get("toc_rev", 0)
    else:
        toc_rev = (state.get("toc_rev", 0) + 1) % 256
    toc = build_toc(encoded, toc_rev, max(ttl, 0), opts.toc_block_max)
    state["objects"] = state.pop("_next")
    state["toc_sha"], state["toc_rev"] = toc_sha, toc_rev
    return Service(encoded, toc, notes, state)


# --------------------------------------------------------------------------
# JML -> RSS
# --------------------------------------------------------------------------
def _walk(svc, menu, cats, seen, out, warn):
    for tid, label in menu.links:
        if tid in seen:
            continue
        t = svc.get(tid)
        if t is None:
            warn.append(f"missing object {tid:04x} ({clean_line(plain(label))!r})")
            continue
        seen.add(tid)
        ex = extras_of(t) or {}
        if ex.get("k") == "channel":
            continue
        if t.otype == T_MENU:
            sub = cats if ex.get("k") == "page" else cats + [clean_line(plain(t.title))]
            _walk(svc, t, sub, seen, out, warn)
        else:
            out.append((t, cats))


def to_html(s: str) -> str:
    """Plain text -> RSS description markup: escape, newline -> <br/> (HTML would collapse \\n)."""
    return html.escape(s, quote=False).replace("\n", "<br/>")


def _strip_tail(body: str, tail: str) -> str:
    return body[:-(len(tail) + 1)] if tail and body.endswith(BR + tail) else body


def _body_text(t: JmlObject, ex: dict, trailer: str) -> str:
    if t.otype == T_PLAIN:
        b = re.sub("[\x11\x12\x13]", "", t.body).replace(INTRO, BR)
        b = _strip_tail(b, trailer)
        return plain(b)
    if t.otype == T_LIST:
        return "\n".join(plain(l).replace("\t", " | ") for l in t.lines)
    return ""


def message_to_item(t: JmlObject, cats: list) -> ET.Element:
    ex = extras_of(t) or {}
    it = ET.Element("item")

    def add(tag, text=None, **attrs):
        e = ET.SubElement(it, tag, {k: v for k, v in attrs.items() if v != ""})
        if text:
            e.text = text
        return e

    title = "" if ex.get("nt") else clean_line(plain(t.title))
    link = comments = ""
    for ltype, addr, label in link_targets(t):
        if ltype != LINK_URL:
            continue
        url = addr.decode("utf-8", "replace")
        if label == LABEL_COMMENTS and not comments:
            comments = url
        elif not link:
            link = url
    desc = _body_text(t, ex, item_trailer(ex))
    if title:
        add("title", title)
    if link:
        add("link", link)
    if desc:
        add("description", to_html(desc))
    if ex.get("a"):
        add("author", ex["a"])
    if ex.get("c"):
        for text, dom in ex["c"]:
            add("category", text, domain=dom)
    elif cats:
        add("category", "/".join(cats))
    if comments:
        add("comments", comments)
    if ex.get("e"):
        add("enclosure", url=ex["e"].get("u", ""), length=ex["e"].get("l", ""), type=ex["e"].get("t", ""))
    add("guid", ex.get("g") or f"jml:{t.oid:04x}",
        isPermaLink=ex.get("gp", "") if ex.get("g") else "false")
    if ex.get("d"):
        add("pubDate", ex["d"])
    if ex.get("s"):
        add("source", ex["s"].get("t", ""), url=ex["s"].get("u", ""))
    return it


def service_to_rss(svc: dict, toc: Optional[dict] = None):
    """svc: oid -> JmlObject. Returns (rss Element, warnings)."""
    warn: list = []
    if ROOT_ID not in svc:
        raise ValueError("service has no root object 0x0000")
    root = svc[ROOT_ID]
    about, out, seen = None, [], {ROOT_ID}
    if root.otype == T_MENU:
        for tid, _ in root.links:
            t = svc.get(tid)
            if t is not None and (extras_of(t) or {}).get("k") == "channel":
                about = t
        _walk(svc, root, [], seen, out, warn)
    else:
        out.append((root, []))
    aex = extras_of(about) if about else {}
    aex = aex or {}
    rss = ET.Element("rss", version="2.0")
    ch = ET.SubElement(rss, "channel")

    def add(tag, text="", **attrs):
        e = ET.SubElement(ch, tag, attrs)
        if text:
            e.text = text
        return e

    title = clean_line(plain(root.title)) or "Journaline service"
    add("title", title)
    url = ""
    if about:
        for ltype, addr, _ in link_targets(about):
            if ltype == LINK_URL:
                url = addr.decode("utf-8", "replace")
                break
    add("link", url or "urn:etsi:ts102979:service")
    desc = ""
    if about and not aex.get("nd"):
        desc = _body_text(about, aex, clean_line(aex.get("cr", "")))
    add("description", to_html(desc) if desc else title)
    lang = aex.get("lang") or default_lang(about or root)
    for key, tag in [("lang", "language"), ("cr", "copyright"), ("me", "managingEditor"),
                     ("wm", "webMaster"), ("pd", "pubDate"), ("lb", "lastBuildDate")]:
        v = lang if key == "lang" else aex.get(key)
        if v:
            add(tag, v)
    for text, dom in aex.get("cat", []):
        add("category", text, **({"domain": dom} if dom else {}))
    for key, tag in [("gen", "generator"), ("docs", "docs")]:
        if aex.get(key):
            add(tag, aex[key])
    if aex.get("cloud"):
        add("cloud", **aex["cloud"])
    ttl = aex.get("ttl") or (str(toc["timeout"]) if toc and toc.get("timeout") else "")
    if ttl:
        add("ttl", ttl)
    for key, tag in (("img", "image"), ("ti", "textInput")):
        if aex.get(key):
            e = add(tag)
            for k, v in aex[key].items():
                ET.SubElement(e, k).text = v
    if aex.get("rate"):
        add("rating", aex["rate"])
    for key, tag in (("sh", "skipHours"), ("sd", "skipDays")):
        if aex.get(key) is not None:
            e = add(tag)
            for v in aex[key]:
                ET.SubElement(e, "hour" if key == "sh" else "day").text = v
    for t, cats in out:
        ch.append(message_to_item(t, cats))
    return rss, warn


def rss_bytes(rss: ET.Element) -> bytes:
    ET.indent(rss)
    return ET.tostring(rss, encoding="utf-8", xml_declaration=True)


# --------------------------------------------------------------------------
# Files / CLI
# --------------------------------------------------------------------------
def drm_packets(groups, length: int, packet_id: int):
    """Split each MSC data group into a DRM data unit (wscs PacketEncoder)."""
    if not 1 <= length <= 255 or not 0 <= packet_id <= 3:
        raise ValueError("packet length must be 1..255 and packet ID 0..3")
    ci = 0
    for group in groups:
        for pos in range(0, len(group), length):
            chunk = group[pos:pos + length]
            header = (packet_id << 4) | ci
            if pos == 0:
                header |= 0x80  # first
            if pos + length >= len(group):
                header |= 0x40  # last
            if len(chunk) < length:
                header |= 0x08  # first payload byte gives the useful byte count
                chunk = (bytes([len(chunk)]) + chunk).ljust(length, b"\0")
            packet = bytes([header]) + chunk
            yield packet + struct.pack(">H", crc16(packet))
            ci = (ci + 1) & 7


def write_wscs(svc: Service, path: Path, length: int, packet_id: int):
    def groups():
        for i, (_, obj) in enumerate(sorted(svc.objects.items())):
            yield datagroup(obj, 0, i)
        for i, block in enumerate(svc.toc):
            yield datagroup(block, 6, i)

    # Publish only a complete carousel. PacketFile keeps its open file until restart.
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        staged = Path(tmp) / "carousel"
        with staged.open("wb") as stream:
            stream.writelines(drm_packets(groups(), length, packet_id))
        staged.replace(path)


def write_service(svc: Service, outdir: Path, datagroups=False):
    outdir.mkdir(parents=True, exist_ok=True)
    for f in list(outdir.glob("*.jml")) + list(outdir.glob("*.dg")) + [outdir / "toc.bin"]:
        if f.exists():
            f.unlink()
    cont = 0
    for oid, b in sorted(svc.objects.items()):
        if datagroups:
            (outdir / f"{oid:04x}.dg").write_bytes(datagroup(b, 0, cont))
            cont += 1
        else:
            (outdir / f"{oid:04x}.jml").write_bytes(b)
    for i, b in enumerate(svc.toc):
        if datagroups:
            (outdir / f"toc{i}.dg").write_bytes(datagroup(b, 6, cont))
            cont += 1
        else:
            (outdir / ("toc.bin" if i == 0 else f"toc{i}.bin")).write_bytes(b)


def read_service(d: Path, ext_len=0):
    svc, tocs, warn = {}, [], []
    for f in sorted(d.iterdir()):
        raw = f.read_bytes()
        try:
            if f.suffix == ".dg":
                typ, raw = undatagroup(raw)
                if typ == 6:
                    tocs.append(parse_toc(raw))
                    continue
                if typ != 0:
                    continue
            elif f.name.startswith("toc") and f.suffix == ".bin":
                tocs.append(parse_toc(raw))
                continue
            elif f.suffix != ".jml":
                continue
            o = parse_object(raw, ext_len)
            if o is None:
                warn.append(f"{f.name}: unknown object type ignored")
            else:
                svc[o.oid] = o
        except Exception as e:                                 # noqa: BLE001
            warn.append(f"{f.name}: {e}")
    toc = None
    if tocs:
        toc = dict(tocs[0])
        toc["entities"] = sorted(e for t in tocs for e in t["entities"])
    return svc, toc, warn


def dump(svc: dict, out=sys.stdout):
    names = {T_MENU: "menu", T_PLAIN: "text", T_TITLE: "title", T_LIST: "list"}
    seen = set()

    def show(oid, depth):
        o = svc.get(oid)
        pad = "  " * depth
        if o is None:
            print(f"{pad}{oid:04x} <missing>", file=out)
            return
        flag = ("S" if o.static else "-") + ("Z" if o.compressed else "-")
        print(f"{pad}{oid:04x} {names[o.otype]:5} {flag} r{o.rev} {o.wire_size:4}B  "
              f"{clean_line(plain(o.title))[:60]}", file=out)
        if o.otype == T_MENU and oid not in seen:
            seen.add(oid)
            for tid, _ in o.links:
                if tid in seen:
                    continue
                show(tid, depth + 1)
    show(ROOT_ID, 0)
    orphans = sorted(set(svc) - seen - {t for o in svc.values() for t, _ in o.links})
    for oid in orphans:
        show(oid, 0)


def _load_source(src: str) -> bytes:
    if re.match(r"https?://", src):
        from urllib.request import Request, urlopen
        with urlopen(Request(src, headers={"User-Agent": "rss_jml/1.0"}), timeout=30) as r:
            return r.read()
    return sys.stdin.buffer.read() if src == "-" else Path(src).read_bytes()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("encode")
    w = sub.add_parser("wscs", help="write a looping PacketFile for mdigen")
    for parser in (e, w):
        parser.add_argument("src")
        parser.add_argument("--state", help="JSON file keeping revision indices between runs")
        parser.add_argument("--max-items", type=int, default=300)
        parser.add_argument("--no-compress", action="store_true")
        parser.add_argument("--no-lang", action="store_true")
        parser.add_argument("--no-wordbreaks", action="store_true")
        parser.add_argument("--no-intro", action="store_true")
        parser.add_argument("--about-label", default="About this feed")
        parser.add_argument("--more-label", default="More...")
    e.add_argument("dest", metavar="outdir")
    e.add_argument("--datagroups", action="store_true", help="wrap in MSC data groups (.dg)")
    w.add_argument("dest", metavar="file")
    w.add_argument("--packet-length", type=int, default=94, help="payload bytes (default 94)")
    w.add_argument("--packet-id", type=int, default=1, help="component index (default 1)")
    d = sub.add_parser("decode")
    d.add_argument("dir")
    d.add_argument("-o", "--output")
    u = sub.add_parser("dump")
    u.add_argument("dir")
    a = ap.parse_args(argv)

    if a.cmd in ("encode", "wscs"):
        broadcast = a.cmd == "wscs"
        if broadcast:
            if not 1 <= a.packet_length <= 255 or not 0 <= a.packet_id <= 3:
                w.error("packet length must be 1..255 and packet ID 0..3")
            if any(Path(a.dest).resolve() == Path(name).resolve()
                   for name in (a.src, a.state) if name):
                w.error("output must differ from the feed and state files")
        opts = Options(max_items=a.max_items, compress=not a.no_compress, lang=not a.no_lang,
                       wordbreaks=not a.no_wordbreaks, intro=not a.no_intro,
                       about_label=a.about_label, more_label=a.more_label, extras=not broadcast)
        st = {}
        if a.state and Path(a.state).exists():
            st = json.loads(Path(a.state).read_text())
        svc = rss_to_service(_load_source(a.src), st, opts)
        if broadcast:
            write_wscs(svc, Path(a.dest), a.packet_length, a.packet_id)
        else:
            write_service(svc, Path(a.dest), a.datagroups)
        if a.state:
            Path(a.state).write_text(json.dumps(svc.state, indent=1))
        tot = sum(len(b) for b in svc.objects.values())
        print(f"{len(svc.objects)} objects, {tot} bytes, {len(svc.toc)} TOC block(s) -> {a.dest}")
        for n in svc.notes:
            print("note:", n, file=sys.stderr)
        return 0
    svc, toc, warn = read_service(Path(a.dir))
    for w in warn:
        print("warning:", w, file=sys.stderr)
    if a.cmd == "dump":
        dump(svc)
        if toc:
            print(f"TOC rev {toc['revision']}, {toc['object_count']} objects, timeout {toc['timeout']} min")
        return 0
    rss, w2 = service_to_rss(svc, toc)
    for w in w2:
        print("warning:", w, file=sys.stderr)
    data = rss_bytes(rss)
    if a.output:
        Path(a.output).write_bytes(data)
    else:
        sys.stdout.buffer.write(data)
    return 0


if __name__ == "__main__":
    sys.exit(main())
