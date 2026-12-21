# RSS2JML
![](https://img.shields.io/badge/Coverage-88%25-83A603.svg?prefix=$coverage$)   ![](https://img.shields.io/badge/Statements-89%25-83A603.svg?prefix=$statements$)   ![](https://img.shields.io/badge/Branches-83%25-83A603.svg?prefix=$branches$)   ![](https://img.shields.io/badge/Functions-89%25-83A603.svg?prefix=$functions$)   ![](https://img.shields.io/badge/Lines-89%25-83A603.svg?prefix=$lines$)

A python script to create JML from RSS feeds, Vibe Coded with Claude against RSS 2.0 and ETSI TS 102 979 V1.1.1

## Use
RSS 2.0  -> JML objects + TOC block(s):

    python3 rss_jml.py encode  FEED.xml|URL OUTDIR

JML objects -> RSS 2.0:

    python3 rss_jml.py decode OUTDIR  [-o feed.xml]

print the object tree:

    python3 rss_jml.py dump OUTDIR

### Options

    --state use a JSON file to keep revision indices between runs
    --datagroups wrap in MSC data groups (.dg)
    --max-items <int> default=300
    --no-compress
    --no-lang
    --no-wordbreaks
    --no-intro
    --about-label <string> default="About this feed"
    --more-label <string> default="More..."
    
## Details

see [MAPPING.md](MAPPING.md) for the element-by-element table.

## Broadcast with wscs

From the RSS2JML directory, generate a single looping DRM packet file for
[mdigen](https://github.com/Drm-tools/wscs). The defaults match the news
component in `examples/services-slideshow-example.xml`.

    python3 rss_jml.py wscs feed.xml news.pkt --state news.json --no-wordbreaks --no-intro

The last two options avoid optional word-break and introduction markers
that Dream's Journaline decoder passes through as control characters.

In the wscs example, change the news component to
`implementor="PacketFile"` and set its source to the absolute path of the file,
for example `<source_selector>/srv/drm/news.pkt</source_selector>`.
Keep the Journaline application data `044A00000000`, domain 1 and data unit
indicator 1. Configure the example's audio input and MDI destination as usual.
The built-in `JML` implementor plays its own demo pages and ignores the file.

For another stream, set both of these options to match its XML configuration.

* `--packet-length 94` sets the payload length in bytes (1–255), matching
  `<packet_length>`. Each packet also has a one-byte header and two-byte CRC.
* `--packet-id 1` selects the component's zero-based position (0–3).
  Use 0 for a stream with Journaline as its only component.

The file contains Journaline objects followed by the table of contents,
wrapped in MSC data groups and DRM packets. Private RSS metadata is omitted
to save bandwidth. Keep using `encode` for reversible directory output and
use separate state files for the two modes.

Run the same command after updating the feed. The writer replaces the file
atomically. With [live PacketFile updates](https://github.com/Drm-tools/wscs/pull/6),
mdigen switches to the validated replacement at a carousel boundary and
keeps playing the previous version if validation fails. Older versions of
mdigen need a restart to open the replacement.
