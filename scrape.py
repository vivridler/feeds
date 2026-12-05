#!/usr/bin/env python3
"""Build RSS feeds for websites that don't offer one.

Reads sites.yaml, scrapes each listing page, merges with the feed from the
previous run (so old entries aren't lost when they fall off the page) and
writes docs/<slug>.xml plus docs/index.html.
"""
import re
import sys
from datetime import datetime, timezone
from email.utils import format_datetime, parsedate_to_datetime
from pathlib import Path
from urllib.parse import urljoin
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

import requests
import yaml
from bs4 import BeautifulSoup
from dateutil import parser as dateparser

ROOT = Path(__file__).parent
OUT = ROOT / "docs"
UA = "Mozilla/5.0 (compatible; personal-rss-builder; +https://github.com)"
MEDIA_NS = "http://search.yahoo.com/mrss/"
MONTHS = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?"
DATE_PATTERNS = [
    rf"\b\d{{1,2}}(?:st|nd|rd|th)?\s+{MONTHS},?\s+\d{{4}}\b",   # 30 November 2026
    rf"\b{MONTHS}\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}\b",   # November 30, 2026
    r"\b\d{4}-\d{2}-\d{2}\b",                                    # 2026-11-30
    r"\b\d{1,2}/\d{1,2}/\d{4}\b",                                # 30/11/2026
]


def text(el):
    if not el:
        return ""
    t = " ".join(el.get_text(" ", strip=True).replace("\xa0", " ").split())
    return re.sub(r"\s+([.,;:!?])", r"\1", t)


def parse_date(s, fmt=None):
    if not s:
        return None
    try:
        d = datetime.strptime(s.strip(), fmt) if fmt else dateparser.parse(s, dayfirst=True)
    except (ValueError, OverflowError):
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def find_date(container, cfg):
    if cfg.get("date_sel"):
        el = container.select_one(cfg["date_sel"])
        return parse_date(el.get("datetime") or text(el), cfg.get("date_format")) if el else None
    t = container.find("time")
    if t:
        d = parse_date(t.get("datetime") or text(t), cfg.get("date_format"))
        if d:
            return d
    body = text(container)
    for pat in DATE_PATTERNS:
        m = re.search(pat, body)
        if m:
            d = parse_date(m.group(0))
            if d:
                return d
    return None


def find_image(container, base, cfg):
    img = container.select_one(cfg["image_sel"]) if cfg.get("image_sel") else container.find("img")
    if not img:
        src = container.find("source", srcset=True)
        cand = src["srcset"] if src else None
    else:
        attrs = ("data-src", "data-lazy-src", "src", "data-srcset", "srcset")
        cand = next((img[a] for a in attrs if img.get(a) and not img[a].startswith("data:")), None)
    if not cand or cand.startswith("data:"):
        return None
    cand = cand.split(",")[0].strip().split(" ")[0]
    return urljoin(base, cand)


def find_title(container, anchors, cfg):
    if cfg.get("title_sel"):
        return text(container.select_one(cfg["title_sel"]))
    h = container.find(re.compile(r"^h[1-6]$"))
    if h and text(h):
        return text(h)
    best = max((text(a) for a in anchors), key=len, default="")
    if best:
        return best
    img = container.find("img", alt=True)
    return img["alt"].strip() if img else ""


def find_desc(container, title, cfg):
    if cfg.get("desc_sel"):
        return text(container.select_one(cfg["desc_sel"]))
    paras = [text(p) for p in container.find_all("p")]
    paras = [p for p in paras if p and p != title and not any(re.fullmatch(pat, p) for pat in DATE_PATTERNS)]
    if paras:
        return max(paras, key=len)
    rest = text(container).replace(title, "", 1).strip()
    return rest[:400]


def scrape(cfg):
    resp = requests.get(cfg["url"], headers={"User-Agent": UA}, timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.content, "html.parser")  # bytes: let bs4 detect the charset
    base = resp.url
    pat = re.compile(cfg["link_pattern"])

    def matches(a):
        return a.get("href") and pat.search(a["href"].split("#")[0])

    entries = []  # (href, container, anchors)
    if cfg.get("item"):
        for c in soup.select(cfg["item"]):
            anchors = [a for a in c.find_all("a") if matches(a)]
            if anchors:
                entries.append((urljoin(base, anchors[0]["href"]), c, anchors))
    else:
        by_href = {}
        for a in soup.find_all("a"):
            if matches(a):
                by_href.setdefault(urljoin(base, a["href"].split("#")[0]), []).append(a)
        for href, anchors in by_href.items():
            # Climb from the link to the biggest element that holds no other entry.
            node = anchors[0]
            while node.parent is not None and node.parent.name not in ("body", "html", "[document]"):
                hrefs = {urljoin(base, a["href"].split("#")[0]) for a in node.parent.find_all("a") if matches(a)}
                if hrefs - {href}:
                    break
                node = node.parent
            entries.append((href, node, [a for a in node.find_all("a") if matches(a)] or anchors))

    items = []
    for href, c, anchors in entries:
        title = find_title(c, anchors, cfg)
        if not title:
            continue
        items.append({
            "link": href,
            "title": title,
            "date": find_date(c, cfg),
            "image": find_image(c, base, cfg),
            "desc": find_desc(c, title, cfg),
        })
    return items


def load_existing(path):
    if not path.exists():
        return {}
    old = {}
    for it in ET.parse(path).getroot().iter("item"):
        link = it.findtext("link")
        thumb = it.find(f"{{{MEDIA_NS}}}thumbnail")
        pub = it.findtext("pubDate")
        old[link] = {
            "link": link,
            "title": it.findtext("title") or "",
            "date": parsedate_to_datetime(pub) if pub else None,
            "image": thumb.get("url") if thumb is not None else None,
            "desc": it.findtext("{%s}plain" % "urn:x-feeds") or "",
        }
    return old


def write_feed(cfg, items, path):
    now = datetime.now(timezone.utc)
    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<rss version="2.0" xmlns:media="{MEDIA_NS}" xmlns:x="urn:x-feeds">',
        "<channel>",
        f"<title>{escape(cfg['title'])}</title>",
        f"<link>{escape(cfg['url'])}</link>",
        f"<description>{escape(cfg.get('description', cfg['title']))}</description>",
        f"<lastBuildDate>{format_datetime(now)}</lastBuildDate>",
    ]
    for it in items:
        html = ""
        if it["image"]:
            html += f'<p><img src="{escape(it["image"])}" alt="" style="max-width:300px"/></p>'
        if it["desc"]:
            html += f"<p>{escape(it['desc'])}</p>"
        out += [
            "<item>",
            f"<title>{escape(it['title'])}</title>",
            f"<link>{escape(it['link'])}</link>",
            f'<guid isPermaLink="true">{escape(it["link"])}</guid>',
            f"<pubDate>{format_datetime(it['date'])}</pubDate>",
            f"<description><![CDATA[{html}]]></description>",
            f"<x:plain>{escape(it['desc'])}</x:plain>",
        ]
        if it["image"]:
            out.append(f'<media:thumbnail url="{escape(it["image"])}"/>')
        out.append("</item>")
    out += ["</channel>", "</rss>", ""]
    path.write_text("\n".join(out), encoding="utf-8")


def write_index(sites):
    rows = "\n".join(
        f'<li><a href="{s["slug"]}.xml">{escape(s["title"])}</a> '
        f'<small>— from <a href="{escape(s["url"])}">{escape(s["url"])}</a></small></li>'
        for s in sites
    )
    (OUT / "index.html").write_text(
        f"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Feeds</title><style>body{{font:16px/1.5 system-ui;max-width:40em;margin:2em auto;padding:0 1em}}</style>
<h1>Feeds</h1><p>Copy a feed link into your RSS reader.</p><ul>{rows}</ul>
""", encoding="utf-8")


def main():
    sites = yaml.safe_load((ROOT / "sites.yaml").read_text())["sites"]
    only = set(sys.argv[1:])
    OUT.mkdir(exist_ok=True)
    failed = []
    now = datetime.now(timezone.utc)
    for cfg in sites:
        if only and cfg["slug"] not in only:
            continue
        path = OUT / f"{cfg['slug']}.xml"
        try:
            fresh = scrape(cfg)
        except Exception as e:  # noqa: BLE001
            print(f"✗ {cfg['slug']}: {e}")
            failed.append(cfg["slug"])
            continue
        if not fresh:
            print(f"✗ {cfg['slug']}: no entries matched link_pattern — feed left unchanged")
            failed.append(cfg["slug"])
            continue
        old = load_existing(path)
        new_count = 0
        for it in fresh:
            prev = old.get(it["link"])
            if prev is None:
                new_count += 1
            # Undated entries keep the date they were first seen.
            it["date"] = it["date"] or (prev and prev["date"]) or now
            old[it["link"]] = it
        items = sorted(old.values(), key=lambda i: i["date"], reverse=True)[: cfg.get("max_items", 50)]
        write_feed(cfg, items, path)
        print(f"✓ {cfg['slug']}: {len(fresh)} on page, {new_count} new, {len(items)} in feed")
    write_index(sites)
    if failed:
        sys.exit(f"Failed: {', '.join(failed)}")


if __name__ == "__main__":
    main()
