# RSS 2.0 <-> ETSI TS 102 979 V1.1.1 (Journaline JML)

JML is a **binary** low-profile format for DAB/DRM (clauses 4-6). Objects are
self-contained, <= 4092 bytes, linked by 16-bit IDs. `rss_jml.py` implements this table.

## Service structure

| RSS | JML object | ID |
|---|---|---|
| `<channel>` | Root **menu** (type 1), title = channel title | `0x0000` |
| channel metadata | **Plain text** "About" object (type 2) | `0x0001` |
| each `<item>` | **Plain text** (type 2), or **Title-only** (type 3) if no description | `0x0100-0xEFFF`, from SHA-1 of guid/link, so stable across runs |
| more than 31 items | continuation menus, last entry "More..." | `0x0002...` |

Menu limits honoured: 32 link items per menu, 20 hierarchy levels (so ~560 items max; `--max-items` defaults to 300).
Static flag: root, About and menu pages = 1; items = 0 (they expire from the feed).

## Element mapping

Native = a real JML construct every receiver understands. Extras = JSON in a proprietary data section
(DS type `0xFF`, prefix `RSS2`) which receivers ignore (5.3.2.2) but this decoder reads for lossless return.

| RSS element | JML representation |
|---|---|
| channel `title` | root menu title block (`0x01`); About title |
| channel `description` | About body block (`0x03`); HTML to text |
| channel `link` | About general link target (DS `0x03`, type URL) |
| channel `language` | DS `0xA0` default language (ISO 639-2, 3 letters) on every object + extras |
| channel `copyright` | last visible line of About body + extras |
| channel `ttl` | TOC `Timeout` (minutes, 6.2.2) + extras |
| other channel fields (`pubDate`, `lastBuildDate`, `category`, `generator`, `docs`, `cloud`, `image`, `rating`, `textInput`, `skipHours`, `skipDays`, `managingEditor`, `webMaster`) | extras on About |
| item `title` | title block (`0x01`); menu label (capped 80 chars) |
| item `description` / `content:encoded` | body block (`0x03`) |
| item `link` | general link target, label "Full story" |
| item `comments` | general link target, label "Comments" |
| item `pubDate`, `author` / `dc:creator` | visible byline lines at end of body + extras |
| item `guid`, `category`, `enclosure`, `source` | extras |
| item without title | title derived from description, extras flag `nt` so the decoder restores "no title" |

## Text mapping

| HTML in description | JML |
|---|---|
| `<p>`, `<br>`, block tags | `0x10` preferred line break |
| first paragraph break | `0x14` end of introductory section (`--no-intro` to disable) |
| `<b>` `<strong>` `<em>` `<i>` `<h1-6>` | `0x12` ... `0x13` highlight |
| `<li>` | `- ` prefix |
| words > 15 chars | `0x11` preferred word break every 10 chars |
| everything else | dropped; control bytes `0x00-0x1F` are stripped from text |

## Encoding details

- Header: ID (2 bytes) + description byte `type(3) static(1) compress(1) revision(3)`. See assumption below.
- Compression: raw deflate, window 4096, method byte `0x08`; used only when strictly smaller.
- Over-size items: description is truncated (`...`), byline kept; reported on stderr. About drops extras if it must.
- Revision index: with `--state FILE`, increments mod 8 only when an object's content changes. TOC revision likewise (mod 256).
- TOC: block type `0x54`, entities `(ID, description byte)` sorted by ID, fragmented to fit 4092 bytes.
- `--datagroups`: MSC data group wrapper (8.1.1), type 0 = object, 6 = TOC, CRC-16.

## Reverse (JML -> RSS 2.0)

- Our own output: extras restore everything; the visible byline/copyright lines are removed by recomputing them.
- Any other Journaline service: depth-first walk from `0x0000`; each message becomes an item; menu titles become
  `<category>` (joined with `/`); list-message columns become ` | `; `0x05`/`0x14` etc. handled; unknown object types ignored;
  already-visited targets (e.g. "back to main menu") skipped.
- Descriptions are emitted as escaped HTML with `<br/>` so line breaks survive RSS readers.

## Not preserved

HTML structure beyond breaks/emphasis/list dashes, images, links inside descriptions, namespaced elements other than
`content:encoded` and `dc:creator`, and the exact whitespace of descriptions. Round trip is semantic, not byte-identical
(the test suite compares normalised text).

## Assumptions to verify against a real receiver

1. The description byte order (text of 5.2 vs the figure, whose extraction was ambiguous). Switch with `DESC_LAYOUT` in the code.
2. CRC-16 parameters (init `0xFFFF`, inverted, poly `0x1021`) come from my knowledge of EN 300 401 annex E, which I did not have to hand.
3. ISO 639-2 uses terminology codes (`deu`, `fra`); some TTS engines expect bibliographic ones (`ger`, `fre`).
4. TOC `Timeout` is set from `ttl`; both are minutes but `ttl` is a refresh hint, so a broadcaster may prefer a larger value.
