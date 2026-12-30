"""
모듈 4: 최근 공시 및 뉴스 수집·중복 제거기 (modules/news_fetcher.py)

주요 기능:
1. OpenDART 공시 검색 API(list.json)로 최근 3개월(90일) 공시 수집 및 주요 이슈 자동 태깅
2. API 키가 필요 없는 '네이버 금융 종목 뉴스' + '구글 뉴스 RSS'로 최근 30일 종목 뉴스 수집
3. 제목 토큰 유사도(Jaccard) 기반으로 중복 기사를 제거해 핵심 10~15건으로 압축
4. 부분 실패 방어 (Graceful Degradation): 한 출처가 실패해도 나머지로 정상 완료
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from modules.flow_adapter import DEFAULT_HEADERS

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

CONFIG_DIR = PROJECT_ROOT / "config"
RAW_DIR = PROJECT_ROOT / "data" / "raw"
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"

DART_BASE_URL = "https://opendart.fss.or.kr/api"

# 공시 중요 이슈 자동 태깅 규칙
DISCLOSURE_TAGS = [
    ("실적", ["잠정실적", "영업실적", "매출액또는손익구조", "분기보고서", "반기보고서", "사업보고서"]),
    ("수주/계약", ["단일판매", "공급계약"]),
    ("자금조달/CB", ["유상증자", "전환사채", "신주인수권부사채", "교환사채", "전환청구권"]),
    ("지분변동", ["대량보유", "최대주주", "임원ㆍ주요주주", "임원·주요주주", "주식등의대량보유"]),
    ("주주환원", ["자기주식", "현금ㆍ현물배당", "현금·현물배당", "무상증자"]),
]


def _load_json(path: Path) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _tag_disclosure(report_nm: str) -> list[str]:
    tags = []
    for label, keywords in DISCLOSURE_TAGS:
        if any(kw in report_nm for kw in keywords):
            tags.append(label)
    return tags or ["일반"]


def fetch_recent_disclosures(ticker: str, days: int = 90) -> tuple[list[dict[str, Any]], str | None]:
    """OpenDART 최근 3개월 공시 목록을 수집하고 중요 태그를 부여한다."""
    try:
        load_dotenv(dotenv_path=PROJECT_ROOT / ".env", encoding="utf-8-sig")
        api_key = os.getenv("DART_API_KEY", "").strip()
        corp_map_path = RAW_DIR / "corp_codes.json"
        if not corp_map_path.exists():
            return [], "corp_codes.json 캐시 없음 (dart_fetcher.py 먼저 실행 필요)"

        corp_map = _load_json(corp_map_path)
        if ticker not in corp_map:
            return [], f"종목코드 {ticker} 고유번호 없음"

        corp_code = corp_map[ticker]["corp_code"]
        end_dt = datetime.now()
        bgn_dt = end_dt - timedelta(days=days)

        resp = requests.get(
            f"{DART_BASE_URL}/list.json",
            params={
                "crtfc_key": api_key,
                "corp_code": corp_code,
                "bgn_de": bgn_dt.strftime("%Y%m%d"),
                "end_de": end_dt.strftime("%Y%m%d"),
                "page_count": 50,
            },
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        if data.get("status") == "013":
            return [], None
        if data.get("status") != "000":
            return [], f"DART 공시 조회 오류: {data.get('status')} / {data.get('message')}"

        disclosures = []
        for item in data.get("list", []):
            rnm = item.get("report_nm", "").strip()
            rdt = item.get("rcept_dt", "")
            date_fmt = f"{rdt[:4]}-{rdt[4:6]}-{rdt[6:8]}" if len(rdt) == 8 else rdt
            tags = _tag_disclosure(rnm)
            disclosures.append(
                {
                    "date": date_fmt,
                    "title": rnm,
                    "tags": tags,
                    "is_priority": tags != ["일반"],
                    "rcept_no": item.get("rcept_no", ""),
                    "url": f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={item.get('rcept_no', '')}",
                }
            )
        return disclosures, None
    except Exception as e:
        safe_msg = re.sub(r"crtfc_key=[^&\s]+", "crtfc_key=***", str(e))
        return [], f"DART 공시 수집 실패: {safe_msg}"


def fetch_naver_finance_news(ticker: str, days: int = 30) -> tuple[list[dict[str, Any]], str | None]:
    """네이버 금융 종목별 뉴스 탭에서 최근 30일 기사를 무료·무인증으로 수집한다."""
    articles: list[dict[str, Any]] = []
    cutoff = datetime.now() - timedelta(days=days)
    try:
        for page in (1, 2):
            resp = requests.get(
                "https://finance.naver.com/item/news_news.naver",
                params={"code": ticker, "page": page},
                headers=DEFAULT_HEADERS,
                timeout=15,
            )
            resp.raise_for_status()
            ctype = resp.headers.get("Content-Type", "").lower()
            if "utf-8" in ctype:
                html = resp.content.decode("utf-8", errors="replace")
            else:
                try:
                    html = resp.content.decode("utf-8")
                except UnicodeDecodeError:
                    html = resp.content.decode("cp949", errors="replace")
            soup = BeautifulSoup(html, "lxml")

            for tr in soup.select("table.type5 tbody tr"):
                # 연관기사 중복 행(relation_lst)은 건너뛴다
                if "relation_lst" in (tr.get("class") or []):
                    continue
                a_tag = tr.select_one("td.title a")
                info_tag = tr.select_one("td.info")
                date_tag = tr.select_one("td.date")
                if not a_tag or not date_tag:
                    continue

                title = a_tag.get_text(" ", strip=True)
                press = info_tag.get_text(strip=True) if info_tag else "네이버금융"
                date_raw = date_tag.get_text(strip=True)  # 예: "2026.12.28 14:30"
                m = re.search(r"(\d{4})\.(\d{2})\.(\d{2})", date_raw)
                if not m:
                    continue
                dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                if dt < cutoff:
                    continue

                href = a_tag.get("href", "")
                link = f"https://finance.naver.com{href}" if href.startswith("/") else href
                articles.append(
                    {
                        "date": dt.strftime("%Y-%m-%d"),
                        "title": title,
                        "source": press,
                        "channel": "naver_finance",
                        "url": link,
                    }
                )
        return articles, None
    except Exception as e:
        return articles, f"네이버 금융 뉴스 수집 실패: {e}"


def fetch_google_news_rss(query: str, days: int = 30) -> tuple[list[dict[str, Any]], str | None]:
    """구글 뉴스 RSS에서 최근 30일 기사를 무료·무인증으로 수집한다 (정확 일치 따옴표로 노이즈 차단)."""
    articles: list[dict[str, Any]] = []
    cutoff = datetime.now() - timedelta(days=days)
    try:
        exact_q = query if ('"' in query or " OR " in query) else f'"{query}"'
        q_encoded = urllib.parse.quote(f"{exact_q} when:{days}d")
        url = f"https://news.google.com/rss/search?q={q_encoded}&hl=ko&gl=KR&ceid=KR:ko"
        resp = requests.get(url, headers=DEFAULT_HEADERS, timeout=15)
        resp.raise_for_status()

        root = ET.fromstring(resp.content)
        for item in root.findall("./channel/item")[:30]:
            title_raw = (item.findtext("title") or "").strip()
            source = (item.findtext("source") or "Google News").strip()
            link = (item.findtext("link") or "").strip()
            pub_raw = (item.findtext("pubDate") or "").strip()

            # 구글 뉴스 제목 끝의 " - 언론사명" 제거
            title = re.sub(r"\s*-\s*[^-]+$", "", title_raw).strip() if " - " in title_raw else title_raw

            date_str = ""
            if pub_raw:
                try:
                    dt = parsedate_to_datetime(pub_raw).replace(tzinfo=None)
                    if dt < cutoff:
                        continue
                    date_str = dt.strftime("%Y-%m-%d")
                except Exception:
                    date_str = ""

            articles.append(
                {
                    "date": date_str,
                    "title": title,
                    "source": source,
                    "channel": "google_rss",
                    "url": link,
                }
            )
        return articles, None
    except Exception as e:
        return articles, f"구글 뉴스 RSS 수집 실패: {e}"


def _title_tokens(title: str) -> set[str]:
    """제목 유사도 비교용 한글/영문/숫자 토큰 + 2-gram 집합을 생성한다."""
    cleaned = re.sub(r"[^가-힣a-zA-Z0-9\s]", " ", title).lower()
    words = [w for w in cleaned.split() if len(w) >= 2]
    tokens = set(words)
    compact = "".join(words)
    for i in range(max(0, len(compact) - 1)):
        tokens.add(compact[i : i + 2])
    return tokens


def deduplicate_news(articles: list[dict[str, Any]], threshold: float = 0.42, max_items: int = 15) -> list[dict[str, Any]]:
    """최신순 정렬 후 제목 토큰 Jaccard 유사도 기준으로 중복 기사를 제거한다."""
    sorted_articles = sorted(articles, key=lambda x: x.get("date", ""), reverse=True)
    kept: list[dict[str, Any]] = []
    kept_tokens: list[set[str]] = []

    for art in sorted_articles:
        tok = _title_tokens(art.get("title", ""))
        if not tok:
            continue
        is_dup = False
        for prev_tok in kept_tokens:
            union = tok | prev_tok
            if not union:
                continue
            sim = len(tok & prev_tok) / len(union)
            if sim >= threshold:
                is_dup = True
                break
        if not is_dup:
            kept.append(art)
            kept_tokens.append(tok)
        if len(kept) >= max_items:
            break

    return kept


def fetch_company_news_and_disclosures(ticker: str) -> dict[str, Any]:
    """단일 종목의 최근 3개월 공시 및 최근 30일 중복 제거 뉴스를 수집해 저장한다."""
    watchlist = _load_json(CONFIG_DIR / "watchlist.json").get("watchlist", [])
    corp_name = ticker
    search_query = ticker
    for item in watchlist:
        if item.get("ticker") == ticker:
            corp_name = item.get("name", ticker)
            search_query = item.get("search_query", corp_name)
            break

    disclosures, disc_err = fetch_recent_disclosures(ticker, days=90)
    gg_news, gg_err = fetch_google_news_rss(search_query, days=30)

    raw_news = gg_news
    dedup_news = deduplicate_news(raw_news, threshold=0.42, max_items=15)

    result = {
        "ticker": ticker,
        "corp_name": corp_name,
        "search_query": search_query,
        "fetched_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "disclosures_3m": disclosures,
        "news_raw_count": len(raw_news),
        "news_dedup_count": len(dedup_news),
        "news_30d": dedup_news,
        "errors": [e for e in (disc_err, gg_err) if e],
    }

    _save_json(PROCESSED_DIR / f"{ticker}_news.json", result)
    return result


def print_news_verification(result: dict[str, Any]) -> None:
    """터미널에 최근 공시 및 중복 제거 뉴스 요약을 출력한다."""
    print("\n" + "=" * 78)
    print(f" [공시·뉴스 검증 요약] {result['corp_name']} ({result['ticker']})")
    print("=" * 78)

    discs = result.get("disclosures_3m", [])
    priority_discs = [d for d in discs if d["is_priority"]]
    print(f"\n[1] 최근 3개월 OpenDART 공시: 총 {len(discs)}건 (주요 태깅 {len(priority_discs)}건)")
    for d in (priority_discs[:8] or discs[:8]):
        tag_str = ",".join(d["tags"])
        print(f"  - [{d['date']}] ({tag_str}) {d['title']}")

    news = result.get("news_30d", [])
    print(
        f"\n[2] 최근 30일 핵심 뉴스: 원본 {result['news_raw_count']}건 -> "
        f"중복 제거 후 {result['news_dedup_count']}건"
    )
    for idx, n in enumerate(news[:10], 1):
        print(f"  {idx:2d}. [{n['date']}] ({n['source']}) {n['title']}")

    if result.get("errors"):
        print(f"\n[부분 오류 기록] {'; '.join(result['errors'])}")
    print("=" * 78)


if __name__ == "__main__":
    target_ticker = sys.argv[1] if len(sys.argv) > 1 else "257720"
    res = fetch_company_news_and_disclosures(target_ticker)
    print_news_verification(res)
