# RSS2JML
![](https://img.shields.io/badge/Coverage-88%25-83A603.svg?prefix=$coverage$)   ![](https://img.shields.io/badge/Statements-89%25-83A603.svg?prefix=$statements$)   ![](https://img.shields.io/badge/Branches-83%25-83A603.svg?prefix=$branches$)   ![](https://img.shields.io/badge/Functions-89%25-83A603.svg?prefix=$functions$)   ![](https://img.shields.io/badge/Lines-89%25-83A603.svg?prefix=$lines$)

A python script to create JML from RSS feeds

## Use
RSS 2.0  -> JML objects + TOC block(s):

    rss_jml encode  FEED.xml|URL OUTDIR

JML objects -> RSS 2.0:

    rss_jml decode OUTDIR  [-o feed.xml]

print the object tree:

    rss_jml dump OUTDIR

## Details

see [MAPPING.md](MAPPING.md) for the element-by-element table.