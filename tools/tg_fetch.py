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
import sys
import time

import requests
from bs4 import BeautifulSoup

BASE = "https://t.me/s/{channel}"
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; tg-preview-reader)"}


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
