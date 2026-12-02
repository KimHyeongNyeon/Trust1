#!/usr/bin/env python3
"""Read Korean disclosures (DART) for cross-checking digest items.

Usage:
    python3 tools/dart.py list <회사명> [YYYYMMDD시작] [YYYYMMDD끝]
    python3 tools/dart.py read <rcpNo> [섹션이름키워드 ...]
    python3 tools/dart.py grep <rcpNo> <키워드> [키워드 ...]

- list: 기간 내 공시 목록(접수일, 보고서명, rcpNo)
- read: 공시 본문(섹션별 텍스트). 키워드를 주면 이름에 키워드가 든 섹션만
- grep: 본문 전체에서 키워드 주변 문맥
원문 링크: https://dart.fss.or.kr/dsaf001/main.do?rcpNo=<rcpNo>
"""
import re
import sys
import time

import requests
from bs4 import BeautifulSoup

H = {"User-Agent": "Mozilla/5.0", "Referer": "https://dart.fss.or.kr/dsab007/main.do"}
S = requests.Session()


def get(url, **kw):
    for i in range(4):  # 프록시가 가끔 연결을 끊으므로 재시도
        try:
            r = S.request(kw.pop("method", "GET"), url, headers=H, timeout=40, **kw)
            r.encoding = "utf-8"
            return r
        except requests.exceptions.ConnectionError:
            time.sleep(2 * (i + 1))
    raise RuntimeError(f"DART 접속 실패: {url}")


def list_filings(name, start="20260101", end=None):
    end = end or time.strftime("%Y%m%d")  # DART는 미래 날짜를 끝으로 주면 빈 결과를 돌려줌
    get("https://dart.fss.or.kr/dsab007/main.do")
    data = {"currentPage": "1", "maxResults": "100", "maxLinks": "10", "sort": "date", "series": "desc",
            "textCrpNm": name, "startDate": start, "endDate": end, "reportNamePopYn": "N"}
    r = get("https://dart.fss.or.kr/dsab007/detailSearch.ax", method="POST", data=data)
    out = []
    for tr in BeautifulSoup(r.text, "html.parser").select("table tbody tr"):
        tds = [re.sub(r"\s+", " ", td.get_text(" ", strip=True)) for td in tr.select("td")]
        a = tr.select_one('a[href*="rcpNo"]')
        if len(tds) >= 5 and a:
            out.append({"date": tds[4], "title": tds[2], "filer": tds[3],
                        "rcpNo": re.search(r"rcpNo=(\d+)", a["href"]).group(1)})
    return out


def sections(rcp):
    m = get(f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcp}").text
    title = re.search(r"<title>([^<]*)", m).group(1)
    blocks = re.findall(r"node\d+\['text'\] *= *\"([^\"]*)\";(.*?)node\d+\['dtd'\]", m, re.S)
    secs = []
    for name, body in blocks:
        g = {k: re.search(rf"\['{k}'\] *= *\"([^\"]*)\"", body) for k in ("dcmNo", "eleId", "offset", "length")}
        if all(g.values()):
            secs.append((name, {k: v.group(1) for k, v in g.items()}))
    if not secs:  # 단일 문서 공시: viewDoc("rcp","dcm","ele","off","len","dtd") 형태
        v = re.search(r'viewDoc\("(\d+)", "(\d+)", "(\d+)", "(\d+)", "(\d+)", "([^"]+)"', m)
        if v:
            secs.append(("본문", {"dcmNo": v.group(2), "eleId": v.group(3), "offset": v.group(4),
                                 "length": v.group(5), "dtd": v.group(6)}))
    return title, secs


def section_text(rcp, p):
    u = (f"https://dart.fss.or.kr/report/viewer.do?rcpNo={rcp}&dcmNo={p['dcmNo']}&eleId={p['eleId']}"
         f"&offset={p['offset']}&length={p['length']}&dtd={p.get('dtd', 'dart4.xsd')}")
    r = get(u)
    if p.get("dtd") == "HTML":  # 단일 문서 공시는 EUC-KR(CP949)로 내려옴
        r.encoding = "cp949"
    return BeautifulSoup(r.text, "html.parser").get_text(" ", strip=True)


def main():
    cmd = sys.argv[1]
    if cmd == "list":
        for f in list_filings(*sys.argv[2:5]):
            print(f["date"], f["rcpNo"], f["title"], "|", f["filer"])
    elif cmd in ("read", "grep"):
        rcp, keys = sys.argv[2], sys.argv[3:]
        title, secs = sections(rcp)
        print("#", title, f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={rcp}")
        for name, p in secs:
            if cmd == "read" and keys and not any(k in name for k in keys):
                continue
            txt = section_text(rcp, p)
            time.sleep(0.7)
            if cmd == "read":
                print(f"\n## {name}\n{txt}")
            else:
                for k in keys:
                    for mm in re.finditer(re.escape(k), txt):
                        print(f"@@ [{name}] {k}: …{txt[max(mm.start() - 200, 0):mm.start() + 300]}…")


if __name__ == "__main__":
    main()
