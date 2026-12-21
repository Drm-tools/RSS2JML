import binascii
import json
import struct
import tempfile
import unittest
from pathlib import Path

import rss_jml as J

SAMPLE = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:dc="http://purl.org/dc/elements/1.1/">
<channel>
  <title>Liftoff News</title>
  <link>http://liftoff.msfc.nasa.gov/</link>
  <description>Liftoff to Space Exploration. &lt;b&gt;Daily&lt;/b&gt; news.</description>
  <language>en-us</language>
  <copyright>Copyright 2026 NASA</copyright>
  <pubDate>Tue, 10 Jun 2026 04:00:00 GMT</pubDate>
  <lastBuildDate>Tue, 10 Jun 2026 09:41:01 GMT</lastBuildDate>
  <category domain="x">Space</category>
  <generator>Weblog Editor 2.0</generator>
  <docs>http://blogs.law.harvard.edu/tech/rss</docs>
  <ttl>60</ttl>
  <image><url>http://x/y.png</url><title>Liftoff</title><link>http://liftoff.msfc.nasa.gov/</link></image>
  <skipHours><hour>2</hour><hour>3</hour></skipHours>
  <item>
    <title>Star City</title>
    <link>http://liftoff.msfc.nasa.gov/news/2026/news-starcity.asp</link>
    <description>&lt;p&gt;How do Americans get ready to work with Russians aboard the &lt;b&gt;International Space Station&lt;/b&gt;?&lt;/p&gt;&lt;p&gt;They take a crash course in culture, language and protocol at Russia's Star City.&lt;br/&gt;Second line.&lt;/p&gt;</description>
    <author>lawyer@boyer.net (Lawyer Boyer)</author>
    <category domain="http://x/cat">Training</category>
    <category>ISS</category>
    <comments>http://liftoff.msfc.nasa.gov/comments/1</comments>
    <enclosure url="http://x/a.mp3" length="12345" type="audio/mpeg"/>
    <guid isPermaLink="false">item-1</guid>
    <pubDate>Tue, 03 Jun 2026 09:39:21 GMT</pubDate>
    <source url="http://x/src.xml">Other Feed</source>
  </item>
  <item>
    <title>Ticker only</title>
    <guid>item-2</guid>
    <link>http://t/2</link>
  </item>
  <item>
    <description>No title here, only text with Pneumonoultramicroscopicsilicovolcanoconiosis inside.</description>
    <guid>item-3</guid>
    <pubDate>Tue, 03 Jun 2026 10:00:00 +0200</pubDate>
    <dc:creator>Ann Author</dc:creator>
  </item>
  <item>
    <title>Umlauts \u00e4\u00f6\u00fc \u20ac and CJK \u6f22\u5b57</title>
    <description>Plain text, no markup.</description>
    <guid>item-4</guid>
  </item>
</channel></rss>"""


def norm(ch):
    d = lambda s: J.plain(J.html_to_text(s))
    items = []
    for i in ch.items:
        items.append(dict(
            title=J.clean_line(i.title), description=d(i.description), link=i.link,
            comments=i.comments, author=i.author, pub=i.pub, guid=i.guid, gp=i.guid_perma,
            cats=i.cats, enc=i.enclosure, src=i.source))
    return dict(title=ch.title, link=ch.link, description=d(ch.description), meta=ch.meta, items=items)


def roundtrip(xml, **kw):
    svc = J.rss_to_service(xml.encode() if isinstance(xml, str) else xml, {}, J.Options(**kw))
    objs = {o.oid: o for o in (J.parse_object(b) for b in svc.objects.values())}
    toc = J.parse_toc(svc.toc[0])
    rss, warn = J.service_to_rss(objs, toc)
    return svc, objs, J.parse_rss(J.rss_bytes(rss)), warn


class RoundTrip(unittest.TestCase):
    def test_sample_is_semantically_lossless(self):
        svc, objs, back, warn = roundtrip(SAMPLE)
        self.assertEqual(warn, [])
        want = norm(J.parse_rss(SAMPLE.encode()))
        got = norm(back)
        self.assertEqual(want["meta"], got["meta"])
        self.assertEqual({k: want[k] for k in ("title", "link", "description")},
                         {k: got[k] for k in ("title", "link", "description")})
        self.assertEqual(want["items"], got["items"])

    def test_types_and_flags(self):
        svc, objs, _, _ = roundtrip(SAMPLE)
        root, about = objs[0], objs[1]
        self.assertEqual((root.otype, root.static), (J.T_MENU, True))
        self.assertEqual((about.otype, about.static), (J.T_PLAIN, True))
        kinds = sorted(o.otype for o in objs.values() if o.oid >= J.ITEM_BASE)
        self.assertEqual(kinds, [J.T_PLAIN, J.T_PLAIN, J.T_PLAIN, J.T_TITLE])  # "Ticker only" is title-only
        # root menu: About + 4 items, first link goes to 0x0001 (raw bytes 00 01)
        self.assertEqual(len(root.links), 5)
        self.assertEqual(root.links[0][0], 1)

    def test_visible_byline_and_intro_marker(self):
        _, objs, _, _ = roundtrip(SAMPLE)
        star = next(o for o in objs.values() if o.title == "Star City")
        self.assertIn(J.INTRO, star.body)                                  # 0x14 after first paragraph
        self.assertIn(J.HL_ON + "International Space Station" + J.HL_OFF, star.body)
        self.assertTrue(star.body.endswith("2026-06-03 09:39 UTC" + J.BR + "By Lawyer Boyer"))
        loc = next(o for o in objs.values() if "No title" in J.plain(o.body))
        self.assertIn("2026-06-03 10:00 +02:00", loc.body)
        self.assertIn(J.WBRK, loc.body)                                    # 45-char word got soft breaks
        self.assertNotIn(J.WBRK, J.plain(loc.body))

    def test_object_header_layout(self):
        svc, _, _, _ = roundtrip(SAMPLE, compress=False)
        b = svc.objects[0]
        self.assertEqual(b[:3], bytes([0x00, 0x00, (1 << 5) | (1 << 4)]))  # root, menu, static, rev 0
        self.assertEqual(b[3], J.C_TITLE)


class Limits(unittest.TestCase):
    def test_paging_and_depth(self):
        items = "".join(f"<item><title>Item {i}</title><guid>g{i}</guid><description>d{i}</description></item>"
                        for i in range(70))
        xml = f"<rss version='2.0'><channel><title>T</title><link>http://t</link><description>d</description>{items}</channel></rss>"
        svc, objs, back, _ = roundtrip(xml)
        menus = [o for o in objs.values() if o.otype == J.T_MENU]
        self.assertEqual(len(menus), 3)                                    # 71 entries -> 31+31+(9+1 more) pages
        self.assertTrue(all(1 <= len(m.links) <= 32 for m in menus))
        self.assertEqual([i.guid for i in back.items], [f"g{i}" for i in range(70)])  # order kept
        self.assertEqual(J.parse_toc(svc.toc[0])["object_count"], len(objs))

    def test_too_many_pages_rejected(self):
        items = "".join(f"<item><title>I{i}</title><guid>g{i}</guid></item>" for i in range(700))
        xml = f"<rss version='2.0'><channel><title>T</title><link>http://t</link><description>d</description>{items}</channel></rss>"
        with self.assertRaises(ValueError):
            J.rss_to_service(xml.encode(), {}, J.Options(max_items=700))

    def test_4092_limit_keeps_byline(self):
        big = " ".join(f"word{i}" for i in range(5000))
        xml = (f"<rss version='2.0'><channel><title>T</title><link>http://t</link><description>d</description>"
               f"<item><title>Big</title><guid>big</guid><pubDate>Tue, 03 Jun 2026 09:39:21 GMT</pubDate>"
               f"<author>a@b.c (Zed)</author><description>{big}</description></item></channel></rss>")
        svc, objs, back, _ = roundtrip(xml, compress=False)
        self.assertTrue(all(len(b) <= J.MAX_OBJECT for b in svc.objects.values()))
        self.assertTrue(any("truncated" in n for n in svc.notes))
        it = back.items[0]
        self.assertEqual((it.pub, it.author), ("Tue, 03 Jun 2026 09:39:21 GMT", "a@b.c (Zed)"))
        self.assertTrue(it.description.endswith("\u2026"))                 # byline was stripped, not left in text
        self.assertNotIn("By Zed", it.description)

    def test_compression_roundtrip(self):
        text = "Repeat after me. " * 120
        xml = (f"<rss version='2.0'><channel><title>T</title><link>http://t</link><description>d</description>"
               f"<item><title>Z</title><guid>z</guid><description>{text}</description></item></channel></rss>")
        svc, objs, back, _ = roundtrip(xml)
        z = next(o for o in objs.values() if o.title == "Z")
        self.assertTrue(z.compressed)
        raw = next(b for oid, b in svc.objects.items() if oid == z.oid)
        self.assertEqual(raw[3 if False else 3], 0x08)                     # method byte follows 3-byte header
        self.assertEqual(back.items[0].description, text.strip())
        svc2, objs2, _, _ = roundtrip(xml, compress=False)
        self.assertFalse(any(o.compressed for o in objs2.values()))

    def test_data_section_splitting(self):
        payload = bytes(range(256)) * 2 + b"xyz"                           # 515 bytes -> 3 sections
        buf = bytes([J.C_TITLE]) + J.ds_bytes(0x77, payload) + b"Hello"
        blocks, ds = J.parse_content(buf)
        self.assertEqual(ds, [bytes([0x77]) + payload])
        self.assertEqual(bytes(blocks[0][2]), b"Hello")


class Management(unittest.TestCase):
    def test_toc_fragments(self):
        items = "".join(f"<item><title>I{i}</title><guid>g{i}</guid></item>" for i in range(20))
        xml = f"<rss version='2.0'><channel><title>T</title><link>http://t</link><description>d</description><ttl>30</ttl>{items}</channel></rss>"
        svc = J.rss_to_service(xml.encode(), {}, J.Options(toc_block_max=J.TOC_HDR + 3 * 7))
        self.assertGreater(len(svc.toc), 1)
        tocs = [J.parse_toc(b) for b in svc.toc]
        self.assertTrue(all(t["timeout"] == 30 and t["block_count"] == len(tocs) for t in tocs))
        self.assertEqual(tocs[0]["preceding"], 0)
        seen = []
        for t in tocs:
            ids = [e[0] for e in t["entities"]]
            self.assertEqual(ids, sorted(ids))
            if seen:
                self.assertEqual(t["preceding"], seen[-1])
                self.assertGreater(ids[0], seen[-1])
            seen += ids
        self.assertEqual(seen, sorted(svc.objects))
        for oid, desc in (e for t in tocs for e in t["entities"]):
            self.assertEqual(svc.objects[oid][2], desc)                    # TOC description == header byte

    def test_revision_index_follows_content(self):
        st = {}
        a = J.rss_to_service(SAMPLE.encode(), st).objects
        b = J.rss_to_service(SAMPLE.encode(), st).objects
        self.assertEqual(a, b)                                             # unchanged -> identical bytes
        toc_rev = st["toc_rev"]
        changed = SAMPLE.replace("Plain text, no markup.", "Changed text.")
        c = J.rss_to_service(changed.encode(), st).objects
        diff = [oid for oid in a if a[oid] != c[oid]]
        self.assertEqual(len(diff), 1)
        self.assertEqual(c[diff[0]][2] & 7, 1)                             # revision 0 -> 1
        self.assertEqual(st["toc_rev"], (toc_rev + 1) % 256)

    def test_stable_ids(self):
        a = J.rss_to_service(SAMPLE.encode(), {}).objects.keys()
        b = J.rss_to_service(SAMPLE.replace("Star City", "Star City 2").encode(), {}).objects.keys()
        self.assertEqual(set(a), set(b))                                   # IDs come from guid, not text

    def test_crc_and_datagroup(self):
        self.assertEqual(J.crc16(b"123456789"), 0xD64E)
        dg = J.datagroup(b"\x01\x02\x03", 0, 5)
        self.assertEqual(dg[:2], bytes([0x40, 0x50]))                      # CRC flag, type 0, continuity 5
        self.assertEqual(J.undatagroup(dg), (0, b"\x01\x02\x03"))
        with self.assertRaises(ValueError):
            J.undatagroup(dg[:-1] + bytes([dg[-1] ^ 1]))


class ForeignJml(unittest.TestCase):
    def test_journaline_service_to_rss(self):
        enc = lambda o: J.encode_object(o, compress=False)
        root = J.JmlObject(0, J.T_MENU, True, title="Sports", links=[(0x10, "Soccer"), (0x20, "Ticker")])
        soccer = J.JmlObject(0x10, J.T_MENU, False, title="Soccer",
                             links=[(0x11, "Report"), (0x12, "Results"), (0, "Main menu")])
        report = J.JmlObject(0x11, J.T_PLAIN, title="Germany tops EU", body="Research by Eurostat." + J.BR + "More.")
        results = J.JmlObject(0x12, J.T_LIST, title="Round 32",
                              lines=["TSV 1860\x05Cottbus\x053:0", "Dortmund\x05N\u00fcrnberg\x054:1"])
        ticker = J.JmlObject(0x20, J.T_TITLE, title="Housing boom continues")
        unknown = struct.pack(">HB", 0x30, 7 << 5) + b"\x01junk"
        d = Path(tempfile.mkdtemp())
        for o in (root, soccer, report, results, ticker):
            (d / f"{o.oid:04x}.jml").write_bytes(enc(o))
        (d / "0030.jml").write_bytes(unknown)
        svc, toc, warn = J.read_service(d)
        self.assertIn("0030.jml: unknown object type ignored", warn)
        rss, w = J.service_to_rss(svc)
        self.assertEqual(w, [])
        back = J.parse_rss(J.rss_bytes(rss))
        self.assertEqual(back.title, "Sports")
        got = {i.title: i for i in back.items}
        self.assertEqual(set(got), {"Germany tops EU", "Round 32", "Housing boom continues"})
        self.assertEqual(got["Germany tops EU"].cats, [["Soccer", ""]])
        self.assertEqual(got["Germany tops EU"].description, "Research by Eurostat.<br/>More.")
        self.assertIn("Dortmund | N\u00fcrnberg | 4:1", got["Round 32"].description)
        self.assertEqual(got["Housing boom continues"].cats, [])
        self.assertEqual(len(back.items), 3)                               # back-link to root not followed


class Text(unittest.TestCase):
    def test_html_to_text(self):
        self.assertEqual(J.html_to_text("<p>One</p><p>Two <em>x</em> y</p>"), "One" + J.BR + "Two " + J.HL_ON + "x" + J.HL_OFF + " y")
        self.assertEqual(J.html_to_text("a<br>b<script>x()</script>"), "a" + J.BR + "b")
        self.assertEqual(J.html_to_text("<ul><li>a</li><li>b</li></ul>"), "- a" + J.BR + "- b")
        self.assertEqual(J.html_to_text("AT&amp;T  \n  caf&eacute;"), "AT&T caf\u00e9")

    def test_soft_wrap_is_lossless(self):
        for n in (16, 19, 21, 22, 23, 45, 61):
            w = "abcdefghij" * 7
            w = w[:n]
            self.assertEqual(J.soft_wrap(w).replace(J.WBRK, ""), w)

    def test_no_stray_control_codes_in_content(self):
        o = J.JmlObject(5, J.T_PLAIN, title="a\x01b\x02", body="x\x00y\x1az")
        c = J.build_content(o)
        blocks, ds = J.parse_content(c)
        self.assertEqual(ds, [])
        self.assertEqual([b[0] for b in blocks], [J.C_TITLE, J.C_BODY])


class Wscs(unittest.TestCase):
    def test_packet_boundaries(self):
        packets = list(J.drm_packets([b"abcd", b"abcdefg", b"x"], 4, 2))
        self.assertEqual([p[:-2] for p in packets], [
            b"\xe0abcd", b"\xa1abcd", b"\x6a\x03efg", b"\xeb\x01x\0\0"])
        for length, pid in [(0, 0), (256, 0), (94, -1), (94, 4)]:
            with self.assertRaises(ValueError):
                list(J.drm_packets([b"x"], length, pid))

    def test_packet_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst, state = (Path(tmp) / s for s in ("feed.xml", "news.pkt", "state.json"))
            src.write_bytes(SAMPLE.encode())
            args = ["wscs", str(src), str(dst), "--state", str(state),
                    "--packet-length", "13", "--packet-id", "3"]
            self.assertEqual(J.main(args), 0)
            raw = dst.read_bytes()
            self.assertTrue(state.exists())
            self.assertEqual(J.main(args), 0)
            self.assertEqual(dst.read_bytes(), raw)

        # Reassemble the receiver side independently of the packet writer.
        self.assertEqual(len(raw) % 16, 0)
        self.assertGreater(len(raw), 8 * 16)
        objects, entries, group = {}, [], bytearray()
        for i in range(0, len(raw), 16):
            packet = raw[i:i + 16]
            h = packet[0]
            self.assertEqual(h & 0x37, 0x30 | ((i // 16) % 8))
            self.assertEqual(bool(h & 0x80), not group)
            self.assertEqual(binascii.crc_hqx(packet[:-2], 0xffff) ^ 0xffff,
                             int.from_bytes(packet[-2:], "big"))
            if h & 8:
                self.assertTrue(h & 0x40)
                self.assertLess(packet[1], 13)
                group.extend(packet[2:2 + packet[1]])
            else:
                group.extend(packet[1:-2])
            if h & 0x40:
                typ, data = J.undatagroup(bytes(group))
                group.clear()
                if typ == 0:
                    obj = J.parse_object(data)
                    self.assertIsNone(J.extras_of(obj))
                    objects[obj.oid] = data
                else:
                    self.assertEqual(typ, 6)
                    entries.extend(J.parse_toc(data)["entities"])
        self.assertFalse(group)
        self.assertEqual(objects, J.rss_to_service(SAMPLE.encode(), opts=J.Options(extras=False)).objects)
        self.assertEqual(entries, [(oid, data[2]) for oid, data in objects.items()])

    def test_default_packet_file_and_failed_update(self):
        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / "feed.xml", Path(tmp) / "news.pkt"
            src.write_bytes(SAMPLE.encode())
            args = ["wscs", str(src), str(dst)]
            J.main(args)
            raw = dst.read_bytes()
            self.assertEqual(len(raw) % 97, 0)
            self.assertEqual(raw[0] & 0xb0, 0x90)
            src.write_bytes(b"<feed/>")
            with self.assertRaises(ValueError):
                J.main(args)
            self.assertEqual(dst.read_bytes(), raw)


class Cli(unittest.TestCase):
    def test_cli_roundtrip_with_datagroups(self):
        tmp = Path(tempfile.mkdtemp())
        (tmp / "f.xml").write_text(SAMPLE, encoding="utf-8")
        st = tmp / "state.json"
        self.assertEqual(J.main(["encode", str(tmp / "f.xml"), str(tmp / "out"), "--datagroups", "--state", str(st)]), 0)
        self.assertTrue(list((tmp / "out").glob("*.dg")))
        self.assertIn("toc_rev", json.loads(st.read_text()))
        self.assertEqual(J.main(["decode", str(tmp / "out"), "-o", str(tmp / "back.xml")]), 0)
        self.assertEqual(norm(J.parse_rss(SAMPLE.encode()))["items"], norm(J.parse_rss((tmp / "back.xml").read_bytes()))["items"])
        self.assertEqual(J.main(["dump", str(tmp / "out")]), 0)

    def test_rejects_entities_and_non_rss(self):
        with self.assertRaises(ValueError):
            J.parse_rss(b"<!DOCTYPE x [<!ENTITY a 'b'>]><rss><channel/></rss>")
        with self.assertRaises(ValueError):
            J.parse_rss(b"<feed xmlns='http://www.w3.org/2005/Atom'/>")


if __name__ == "__main__":
    unittest.main()
