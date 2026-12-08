#!/usr/bin/env python3
"""Fetch recent posts from a PUBLIC Telegram channel via its web preview (t.me/s/<channel>).

No login or API key needed. Only works for public channels with web preview enabled.

Usage:
    python3 tools/tg_fetch.py <channel> [--days N] [--max N] [--out FILE]

Output: JSON list of {id, url, date, views, text, links}, newest last.
"""
import argparse
import datetime as dt
import json
import re
import sys
import time

import requests
from bs4 import BeautifulSoup

BASE = "https://t.me/s/{channel}"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; tg-preview-reader)"}
EMBED = "https://t.me/{channel}/{id}?embed=1&mode=tme"


class PreviewOff(Exception):
    """t.me/s/<channel> redirects to the channel page: web preview is off (e.g. content protection)."""


def parse_page(html, channel):
    soup = BeautifulSoup(html, "html.parser")
    posts = []
    for msg in soup.select("div.tgme_widget_message[data-post]"):
        post_id = int(msg["data-post"].split("/")[-1])
        text_el = msg.select_one(".tgme_widget_message_text")
        if text_el:
            for br in text_el.find_all("br"):
                br.replace_with("\n")
        text = text_el.get_text("").strip() if text_el else ""
        links = [a["href"] for a in text_el.select("a[href]")] if text_el else []
        time_el = msg.select_one("time[datetime]")
        date = time_el["datetime"] if time_el else None
        views_el = msg.select_one(".tgme_widget_message_views")
        doc_el = msg.select_one(".tgme_widget_message_document_title")
        posts.append({
            "id": post_id,
            "url": f"https://t.me/{channel}/{post_id}",
            "date": date,
            "views": views_el.get_text(strip=True) if views_el else None,
            "text": text,
            "document": doc_el.get_text(strip=True) if doc_el else None,
            "links": links,
        })
    return posts


def fetch(channel, days, max_posts):
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
    seen, before = {}, None
    while len(seen) < max_posts:
        url = BASE.format(channel=channel) + (f"?before={before}" if before else "")
        r = requests.get(url, headers=HEADERS, timeout=20)
        r.raise_for_status()
        if "/s/" not in r.url:
            raise PreviewOff(f"web preview off: {url} -> {r.url}")
        page = parse_page(r.text, channel)
        if not page:
            break
        for p in page:
            seen[p["id"]] = p
        oldest = min(page, key=lambda p: p["id"])
        if oldest["date"] and dt.datetime.fromisoformat(oldest["date"]) < cutoff:
            break
        if before == oldest["id"]:
            break
        before = oldest["id"]
        time.sleep(1)
    posts = sorted(seen.values(), key=lambda p: p["id"])
    posts = [p for p in posts if not p["date"] or dt.datetime.fromisoformat(p["date"]) >= cutoff]
    return posts[-max_posts:]


def _embed(channel, post_id):
    r = requests.get(EMBED.format(channel=channel, id=post_id), headers=HEADERS, timeout=20)
    r.raise_for_status()
    if f'data-post="{channel}/{post_id}"' not in r.text:
        return None
    soup = BeautifulSoup(r.text, "html.parser")
    msg = soup.select_one("div.tgme_widget_message[data-post]")
    p = parse_page(str(msg), channel)[0] if msg else None
    if p is None:
        return None
    fwd = soup.select_one("a.tgme_widget_message_forwarded_from_name[href]")
    fname = soup.select_one(".tgme_widget_message_forwarded_from_name")
    p["forwarded_from"] = fname.get_text(" ", strip=True) if fname else None
    p["forwarded_url"] = fwd["href"] if fwd else None
    p["not_supported"] = "text_not_supported" in r.text
    return p


def fetch_by_embed(channel, days, start_id, max_misses=25, max_scan=600):
    """Fallback when the web preview is off: walk post ids one by one via the embed widget.

    Posts whose own text is hidden ("Please open Telegram to view this post") are resolved
    through their forward origin when that origin is a public channel. Returns (posts, stats).
    """
    cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
    posts, misses, pid, scanned = [], 0, start_id, 0
    stats = {"scanned_from": start_id, "hidden": 0, "resolved": 0, "unresolved": 0, "unresolved_from": {}}
    while misses < max_misses and scanned < max_scan:
        pid += 1
        scanned += 1
        p = _embed(channel, pid)
        time.sleep(0.4)
        if p is None:
            misses += 1
            continue
        misses = 0
        if p["date"] and dt.datetime.fromisoformat(p["date"]) < cutoff:
            continue
        if not p["text"] and p["not_supported"]:
            stats["hidden"] += 1
            src = p["forwarded_url"]
            m = re.match(r"https://t\.me/([A-Za-z0-9_]+)/(\d+)", src or "")
            o = None
            if m:
                try:
                    o = _embed(m.group(1), int(m.group(2)))
                except requests.RequestException:
                    o = None
                time.sleep(0.4)
            if o and (o["text"] or o["document"]):
                p.update(text=o["text"], document=o["document"], links=o["links"], origin_url=o["url"])
                stats["resolved"] += 1
            else:
                stats["unresolved"] += 1
                k = p["forwarded_from"] or "(원출처 표시 없음)"
                stats["unresolved_from"][k] = stats["unresolved_from"].get(k, 0) + 1
                continue
        posts.append(p)
    stats["last_id"] = pid - misses
    # collect.last_seen_id() 가 다음 실행의 시작점으로 읽도록 URL 형태로도 남김
    stats["last_url"] = f"https://t.me/{channel}/{stats['last_id']}"
    return posts, stats


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("channel", help="channel username without @")
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--max", type=int, default=200)
    ap.add_argument("--out")
    a = ap.parse_args()
    posts = fetch(a.channel.lstrip("@"), a.days, a.max)
    data = json.dumps(posts, ensure_ascii=False, indent=2)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(data)
        print(f"{len(posts)} posts -> {a.out}", file=sys.stderr)
    else:
        print(data)


if __name__ == "__main__":
    main()
