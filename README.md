# RSS2JML
![](https://img.shields.io/badge/Coverage-88%25-83A603.svg?prefix=$coverage$)   ![](https://img.shields.io/badge/Statements-89%25-83A603.svg?prefix=$statements$)   ![](https://img.shields.io/badge/Branches-83%25-83A603.svg?prefix=$branches$)   ![](https://img.shields.io/badge/Functions-89%25-83A603.svg?prefix=$functions$)   ![](https://img.shields.io/badge/Lines-89%25-83A603.svg?prefix=$lines$)

A python script to create JML from RSS feeds, Vibe Coded with Claude against RSS 2.0 and ETSI TS 102 979 V1.1.1

## Use
RSS 2.0  -> JML objects + TOC block(s):

    rss_jml encode  FEED.xml|URL OUTDIR

JML objects -> RSS 2.0:

    rss_jml decode OUTDIR  [-o feed.xml]

print the object tree:

    rss_jml dump OUTDIR

### Options

    --state use a JSON file to keep revision indices between runs
    --datagroups wrap in MSC data groups (.dg)")
    --max-items <int> default=300
    --no-compress
    --no-lang
    --no-wordbreaks
    --no-intro
    --about-label <string> default="About this feed"
    --more-label <string> default="More..."
    
## Details

see [MAPPING.md](MAPPING.md) for the element-by-element table.

## Notes

* wscs expects a single file and loops back to the beginning. Either augment wscs to read all the files in a directory or augment this code to concatenate the files into a compatible single file.
* the 'extra' JML objects used to allow round tripping represent unwanted overhead and should be stored in a way that won't be sent as part of the stream
