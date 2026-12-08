#!/usr/bin/env python3
"""Collect recent posts from the sources in digest/sources.yaml and score them.

Usage:
    python3 tools/collect.py [--hours N] [--out FILE]

Default window: since the previous run (latest digest/raw/*.json generated_at) plus 15 min overlap,
clamped to 6~72h; 24h if there is no previous run.
Output: JSON {generated_at, window_hours, posts: [...]} sorted by score, newest first within ties.
Each post gets topic tags (keyword match) and a heuristic quality score; the final
selection is done by a person or Claude reading the posts (see digest/PROMPT.md).
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
import time
from email.utils import parsedate_to_datetime

import requests
import yaml
from bs4 import BeautifulSoup

sys.path.insert(0, os.path.dirname(__file__))
from tg_fetch import fetch as tg_fetch, fetch_by_embed, PreviewOff  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
KST = dt.timezone(dt.timedelta(hours=9))
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; digest-reader)"}

SPAM = re.compile(r"리딩방|무료\s*방|VIP|수익\s*인증|입장\s*하기|추천\s*종목\s*받|카톡\s*상담|오픈채팅|급등\s*예정|광고|AD\b|이벤트\s*참여")
NUM = re.compile(r"\d[\d,.]*\s*(%|억|조|원|달러|배|bp|pt|p\b|만)")
REPORT_LINK = re.compile(r"\.pdf|stock\.pstatic\.net|research|report|dart\.fss|sec\.gov|clinicaltrials", re.I)


def compile_topics(topics):
    out = {}
    for name, kws in topics.items():
        parts = []
        for k in kws:
            k = str(k)
            esc = re.escape(k)
            # ASCII keywords need word boundaries ("AI" must not match "SAID")
            parts.append(rf"(?<![A-Za-z]){esc}(?![A-Za-z])" if re.fullmatch(r"[A-Za-z0-9&/ .-]+", k) else esc)
        # 흔한 오탐 제외 (예: '바이오디젤'·'바이오매스'는 바이오 업종이 아님)
        if name == "바이오":
            parts = [f"(?:{x})(?!디젤|매스|연료|에탄올|플라스틱)" for x in parts]
        out[name] = re.compile("|".join(parts))
    return out


def tag(text, topic_re):
    return [name for name, rx in topic_re.items() if rx.search(text)]


def score(p, tier):
    t = p["text"]
    s = 0.0
    n = len(t)
    s += min(n, 2000) / 400            # 0~5: 분량
    s += min(len(NUM.findall(t)), 10) * 0.3   # 0~3: 구체적 수치
    if p.get("document") or any(REPORT_LINK.search(l) for l in p.get("links", [])):
        s += 1.5                       # 원문(리포트/공시) 첨부·링크
    s += {"user": 3.0, "official": 2.0, "individual": 1.0, "aggregator": 0.0}.get(tier, 0)
    if n < 80:
        s -= 2                         # 링크만 있는 단문
    if SPAM.search(t):
        s -= 5
    return round(s, 2)


def fetch_rss(url, cutoff):
    r = requests.get(url, headers=HEADERS, timeout=20)
    r.raise_for_status()
    soup = BeautifulSoup(r.content, "xml")
    posts = []
    for it in soup.find_all(["item", "entry"]):
        title = it.find("title").get_text(strip=True) if it.find("title") else ""
        link_el = it.find("link")
        link = (link_el.get("href") or link_el.get_text(strip=True)) if link_el else ""
        d_el = it.find(["pubDate", "published", "updated"])
        try:
            d = parsedate_to_datetime(d_el.get_text(strip=True)) if d_el else None
        except Exception:
            d = dt.datetime.fromisoformat(d_el.get_text(strip=True).replace("Z", "+00:00")) if d_el else None
        if d and d < cutoff:
            continue
        body_el = it.find(["description", "content", "summary"])
        body = BeautifulSoup(body_el.get_text(), "html.parser").get_text("\n", strip=True) if body_el else ""
        posts.append({"url": link, "date": d.isoformat() if d else None, "text": f"{title}\n{body}".strip(),
                      "title": title, "links": [link], "document": None, "views": None})
    return posts


BLOG_LINK = re.compile(r"https?://(?:m\.)?blog\.naver\.com/(?:PostView\.naver\?blogId=([A-Za-z0-9_-]+)&(?:amp;)?logNo=(\d+)|([A-Za-z0-9_-]+)/(\d+))")


def fetch_naver_post(blog_id, log_no):
    """네이버 블로그 글 1건의 제목·본문. 모바일 페이지를 읽는다."""
    url = f"https://m.blog.naver.com/{blog_id}/{log_no}"
    r = requests.get(url, headers=HEADERS, timeout=20)
    r.raise_for_status()
    s = BeautifulSoup(r.text, "html.parser")
    title = s.select_one(".se-title-text, .tit_h3, title")
    body = s.select_one(".se-main-container, #viewTypeSelector, .post_ct")
    date = s.select_one(".blog_date, .se_publishDate, .date")
    ttl = re.sub(r"\s*:\s*네이버 블로그\s*$", "", title.get_text(" ", strip=True)) if title else ""
    txt = body.get_text("\n", strip=True) if body else ""
    # 모바일 화면 머리말(카테고리·작성자·'이웃추가 본문 기타 기능' 등) 제거
    cut = txt.find("기타 기능")
    if 0 <= cut < 400:
        txt = txt[cut + len("기타 기능"):].strip()
    txt = txt.replace("\u200b", "").strip()
    return {
        "url": f"https://blog.naver.com/{blog_id}/{log_no}",
        "title": ttl,
        "text": f"{ttl}\n{txt}".strip(),
        "blog_date": date.get_text(strip=True) if date else None,
    }


def collect_linked_blogs(posts, limit=40):
    """텔레그램 글이 공유한 네이버 블로그 글의 원문을 가져온다. 공유한 채널 수가 많은 순."""
    shared = {}
    for p in posts:
        for l in p.get("links", []) + re.findall(r"https?://\S+", p["text"]):
            m = BLOG_LINK.search(l)
            if not m:
                continue
            bid, no = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
            lst = shared.setdefault((bid, no), [])
            if p["url"] not in lst:
                lst.append(p["url"])
    out, err = [], None
    for (bid, no), by in sorted(shared.items(), key=lambda kv: -len(kv[1]))[:limit]:
        try:
            b = fetch_naver_post(bid, no)
        except Exception as e:  # 호스트 차단 등: 한 번 실패하면 나머지도 실패하므로 중단
            err = {"source": "naver_blog", "error": f"{type(e).__name__}: {e}"[:300], "pending_links": len(shared)}
            break
        b.update(source=f"네이버 블로그 {bid}", blog_id=bid, kind="blog_linked", tier="individual",
                 date=None, links=[b["url"]], document=None, views=None, shared_by=by)
        out.append(b)
        time.sleep(1)
    return out, err, {f"{k[0]}/{k[1]}": v for k, v in shared.items()}


def last_seen_id(handle):
    """digest/raw/*.json 에 남은 해당 채널의 가장 큰 글 번호 (대체 수집 시작점)."""
    raw_dir = os.path.join(ROOT, "digest", "raw")
    best = None
    rx = re.compile(rf"https://t\.me/{re.escape(handle)}/(\d+)")
    for f in os.listdir(raw_dir) if os.path.isdir(raw_dir) else []:
        if f.endswith(".json"):
            for m in rx.finditer(open(os.path.join(raw_dir, f), encoding="utf-8").read()):
                n = int(m.group(1))
                best = n if best is None or n > best else best
    return best


def since_last_run(now):
    """직전 정리 이후 시간(+15분 겹침). 직전 기록이 없으면 24시간."""
    raw_dir = os.path.join(ROOT, "digest", "raw")
    last = None
    for f in os.listdir(raw_dir) if os.path.isdir(raw_dir) else []:
        if not f.endswith(".json"):
            continue
        try:
            with open(os.path.join(raw_dir, f), encoding="utf-8") as fh:
                head = fh.read(400)
            m = re.search(r'"generated_at":\s*"([^"]+)"', head)
            g = dt.datetime.fromisoformat(m.group(1)) if m else None
        except Exception:
            g = None
        if g and (last is None or g > last):
            last = g
    if last is None:
        return 24.0
    h = (now - last).total_seconds() / 3600 + 0.25
    return round(min(max(h, 6.0), 72.0), 2)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=float)
    ap.add_argument("--out")
    a = ap.parse_args()
    now = dt.datetime.now(dt.timezone.utc)
    hours = a.hours or since_last_run(now)
    cutoff = now - dt.timedelta(hours=hours)

    cfg = yaml.safe_load(open(os.path.join(ROOT, "digest", "sources.yaml"), encoding="utf-8"))
    topic_re = compile_topics(cfg["topics"])
    posts, errors = [], []

    for src in cfg.get("telegram", []):
        try:
            items = tg_fetch(src["handle"], hours / 24, 300)
        except PreviewOff as e:
            # 웹 미리보기가 꺼진 채널: 글 번호를 하나씩 열고, 본문이 가려진 글은 공개 원출처에서 가져옴
            start = last_seen_id(src["handle"])
            if start is None:
                errors.append({"source": src["handle"], "error": f"{e}; 이전 글 번호 기록이 없어 대체 수집 불가"})
                continue
            try:
                items, st = fetch_by_embed(src["handle"], hours / 24, start)
            except Exception as e2:
                errors.append({"source": src["handle"], "error": f"{e}; 대체 수집 실패: {e2}"[:300]})
                continue
            errors.append({"source": src["handle"], "error": "웹 미리보기 꺼짐 → 글별 위젯으로 대체 수집",
                           "fallback": st})
        except Exception as e:
            errors.append({"source": src["handle"], "error": str(e)})
            continue
        for p in items:
            p.update(source=src["name"], handle=src["handle"], kind="telegram", tier=src["tier"])
            posts.append(p)
        time.sleep(1)

    for src in cfg.get("blogs") or []:
        try:
            items = fetch_rss(src["rss"], cutoff)
        except Exception as e:
            errors.append({"source": src["name"], "error": str(e)})
            continue
        for p in items:
            # 네이버 블로그 RSS는 본문 일부만 주므로 원문 전체를 다시 가져옴
            m = BLOG_LINK.search(p["url"] or "")
            if m:
                bid, no = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
                try:
                    full = fetch_naver_post(bid, no)
                    p.update(url=full["url"], text=full["text"] or p["text"], title=full["title"] or p["title"])
                except Exception as e:
                    errors.append({"source": src["name"], "error": f"full text: {e}"[:300]})
                time.sleep(1)
            p.update(source=src["name"], kind="blog", tier=src.get("tier", "individual"))
            posts.append(p)

    blog_posts, blog_err, blog_links = collect_linked_blogs(posts)
    posts.extend(blog_posts)
    if blog_err:
        errors.append(blog_err)

    for p in posts:
        p["topics"] = tag(p["text"] + " " + (p.get("document") or ""), topic_re)
        p["score"] = score(p, p["tier"])
        if p.get("date"):
            p["date_kst"] = dt.datetime.fromisoformat(p["date"]).astimezone(KST).strftime("%Y-%m-%d %H:%M")

    # 같은 글이 여러 채널에 재게시된 경우: 본문 앞 120자가 같으면 점수 높은 것만 남김
    seen = {}
    for p in sorted(posts, key=lambda x: -x["score"]):
        key = re.sub(r"\s+", "", p["text"])[:120]
        if key and key in seen:
            seen[key].setdefault("also_in", []).append(p["url"])
            continue
        seen[key or p["url"]] = p
    posts = sorted(seen.values(), key=lambda x: (-x["score"], x.get("date") or ""))

    out = {"generated_at": now.astimezone(KST).isoformat(), "window_hours": hours,
           "n_posts": len(posts), "errors": errors, "naver_blog_links": blog_links, "posts": posts}
    data = json.dumps(out, ensure_ascii=False, indent=1)
    if a.out:
        os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
        open(a.out, "w", encoding="utf-8").write(data)
        topics = {}
        for p in posts:
            for t in p["topics"]:
                topics[t] = topics.get(t, 0) + 1
        print(f"{len(posts)} posts ({hours:.0f}h), errors={len(errors)}, by topic={topics} -> {a.out}", file=sys.stderr)
    else:
        print(data)


if __name__ == "__main__":
    main()
