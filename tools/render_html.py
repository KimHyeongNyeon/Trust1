#!/usr/bin/env python3
"""Render a digest markdown file to a standalone HTML file (double-click to open).

Usage:
    python3 tools/render_html.py digest/2026-11-29.md [out.html]

- Self-contained: no external CSS/JS, works offline, light/dark mode, phone width.
- All links open in a new tab so the digest stays open.
"""
import html
import os
import re
import subprocess
import sys

try:
    import markdown
except ImportError:  # 새 컨테이너에서는 한 번 설치
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "markdown"], check=True)
    import markdown

CSS = """
:root{--bg:#ffffff;--fg:#1d1d1f;--muted:#6e6e73;--line:#e5e5ea;--accent:#0a66c2;--card:#f6f7f9;--ok:#1a7f37;--warn:#b35900}
@media (prefers-color-scheme: dark){:root{--bg:#111214;--fg:#e8e8ea;--muted:#9a9aa1;--line:#2c2d31;--accent:#6cb4ff;--card:#1a1b1e;--ok:#5bd27a;--warn:#ffb15c}}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.7 -apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Malgun Gothic","Noto Sans KR",sans-serif}
main{max-width:860px;margin:0 auto;padding:28px 16px 80px}
h1{font-size:1.6rem;line-height:1.35;margin:0 0 12px}
h2{font-size:1.25rem;margin:40px 0 12px;padding-bottom:6px;border-bottom:2px solid var(--line)}
h3{font-size:1.08rem;margin:26px 0 8px}
p,li{word-break:keep-all;overflow-wrap:anywhere}
ul,ol{padding-left:1.3em}
li{margin:4px 0}
a{color:var(--accent);text-decoration:none}
a:hover{text-decoration:underline}
a.fn{font-size:.78em;vertical-align:super;line-height:0;padding:0 1px;font-weight:600}
strong{font-weight:700}
hr{border:0;border-top:1px solid var(--line);margin:32px 0}
blockquote{margin:12px 0;padding:8px 14px;background:var(--card);border-left:3px solid var(--line);color:var(--muted)}
table{border-collapse:collapse;width:100%;margin:12px 0;font-size:.93rem;display:block;overflow-x:auto}
th,td{border:1px solid var(--line);padding:6px 10px;text-align:left;vertical-align:top}
th{background:var(--card)}
code{background:var(--card);padding:1px 5px;border-radius:4px;font-size:.9em}
.ok{color:var(--ok);font-weight:600}.warn{color:var(--warn);font-weight:600}
nav.toc{background:var(--card);border-radius:10px;padding:10px 14px;margin:16px 0 8px;font-size:.92rem}
nav.toc a{margin-right:12px;white-space:nowrap;display:inline-block}
footer{color:var(--muted);font-size:.85rem;margin-top:40px}
"""


def render(md_text):
    # python-markdown은 하위 목록 들여쓰기를 4칸으로 보므로, 2칸 들여쓰기를 두 배로 맞춤
    md_text = re.sub(r"^( +)", lambda m: m.group(1) * 2, md_text, flags=re.M)
    body = markdown.markdown(md_text, extensions=["tables", "sane_lists"])
    # 각주 [[n]](url) → 위첨자 [n] 링크 (markdown이 '[<a href=..>n</a>]' 형태로 만든 것을 정리)
    body = re.sub(r'\[<a href="([^"]+)">(\d+)</a>\]', r'<a class="fn" href="\1">[\2]</a>', body)
    body = re.sub(r'<a href="([^"]+)">\[(\d+)\]</a>', r'<a class="fn" href="\1">[\2]</a>', body)
    # 모든 링크 새 탭
    body = re.sub(r'<a (class="fn" )?href="', lambda m: f'<a {m.group(1) or ""}target="_blank" rel="noopener" href="', body)
    body = body.replace("✅", '<span class="ok">✅</span>').replace("⚠️", '<span class="warn">⚠️</span>')
    # h2 목차
    heads = re.findall(r"<h2>(.*?)</h2>", body)
    for i, h in enumerate(heads):
        body = body.replace(f"<h2>{h}</h2>", f'<h2 id="s{i}">{h}</h2>', 1)
    toc = "".join(f'<a href="#s{i}">{re.sub("<[^>]+>", "", h)}</a>' for i, h in enumerate(heads))
    m = re.search(r"<h1>(.*?)</h1>", body)
    title = re.sub("<[^>]+>", "", m.group(1)) if m else "양질의 글 모음"
    if m:
        body = body.replace(m.group(0), m.group(0) + f'<nav class="toc">{toc}</nav>', 1)
    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title><style>{CSS}</style></head>
<body><main>{body}<footer>각주 [n]을 누르면 원문이 새 탭에서 열립니다. 요약·정리일 뿐이며 투자 권유가 아닙니다.</footer></main></body></html>
"""


def main():
    src = sys.argv[1]
    out = sys.argv[2] if len(sys.argv) > 2 else os.path.splitext(src)[0] + ".html"
    with open(src, encoding="utf-8") as f:
        page = render(f.read())
    with open(out, "w", encoding="utf-8") as f:
        f.write(page)
    print(out)


if __name__ == "__main__":
    main()
