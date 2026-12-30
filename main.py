"""
stock-forensic-brief 통합 CLI 실행 진입점 (main.py)

사용법:
  python main.py 257720              # 기본 실행 (캐시 활용 + AI 리포트 .md/.html 생성)
  python main.py 257720 --refresh    # OpenDART 원본 및 시세 강제 재수집 후 리포트 생성
  python main.py 257720 --only-data  # AI 호출 없이 데이터 수집·계산 및 [검증 요약]만 출력
  python main.py --all               # watchlist.json의 모든 활성 종목을 차례대로 분석
  python main.py --all --only-data   # 모든 활성 종목의 데이터 수집·계산만 일괄 검증
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

PROJECT_ROOT = Path(__file__).resolve().parent
CONFIG_DIR = PROJECT_ROOT / "config"

from modules.dart_fetcher import fetch_company_dart_data
from modules.financial_calculator import calculate_company_financials
from modules.market_analyzer import analyze_market
from modules.news_fetcher import fetch_company_news_and_disclosures
from modules.ai_reporter import generate_forensic_report
from modules.dashboard_builder import build_dashboard


def _mask_secrets(text: str) -> str:
    """오류 로그에 API 키 등 민감한 쿼리 파라미터가 노출되지 않도록 마스킹한다."""
    return re.sub(r"(crtfc_key|api_key|key)=([^&\s\"')]+)", r"\1=***", text, flags=re.IGNORECASE)


def _load_watchlist(enabled_only: bool = True) -> list[dict[str, Any]]:
    wl_path = CONFIG_DIR / "watchlist.json"
    if not wl_path.exists():
        return []
    with open(wl_path, "r", encoding="utf-8") as f:
        items = json.load(f).get("watchlist", [])
    if enabled_only:
        return [item for item in items if item.get("enabled", True)]
    return items


def _get_watchlist_item(ticker: str) -> dict[str, Any]:
    for item in _load_watchlist(enabled_only=False):
        if item.get("ticker") == ticker:
            return item
    return {"ticker": ticker, "name": ticker, "industry": "distribution_export"}


def _print_unified_verification_summary(
    fin: dict[str, Any],
    mkt: dict[str, Any],
    news: dict[str, Any],
) -> None:
    """PRD 7절 규칙: 사용자가 네이버 금융·DART와 1분 안에 대조할 수 있는 [검증 요약] 블록 출력."""
    def fmt(v: Any, suffix: str = "") -> str:
        return f"{v}{suffix}" if v is not None else "N/A"

    snap = mkt.get("snapshot", {})
    val = mkt.get("valuation", {})
    tech = mkt.get("technical", {})
    flow = mkt.get("flow", {})
    latest_q = fin.get("quarterly", [])[-1] if fin.get("quarterly") else {}
    q_am = latest_q.get("amounts_eok", {})
    q_ra = latest_q.get("ratios", {})
    ttm_ra = fin.get("ttm", {}).get("ratios", {})

    price_str = f"{snap['current_price']:,}원" if snap.get("current_price") else "N/A"
    f_5d = flow.get("cumulative_net_eok", {}).get("5d", {}).get("foreign")
    f_5d_str = f"{f_5d:+.1f}억원" if f_5d is not None else "N/A"

    print("\n" + "#" * 78)
    print(f" [검증 요약] {fin.get('corp_name')} ({fin.get('ticker')}) — 네이버 금융·DART 1분 대조용")
    print("#" * 78)
    print(
        f"  1) 주가·시총 : 최신 종가 {price_str} | 시가총액 {fmt(snap.get('market_cap_eok'), '억원')} "
        f"| PER {fmt(val.get('per'), '배')} | PBR {fmt(val.get('pbr'), '배')}"
    )
    print(
        f"  2) 최근 분기 : [{latest_q.get('label', 'N/A')}] 매출 {fmt(q_am.get('revenue'), '억원')} | "
        f"영업이익 {fmt(q_am.get('operating_income'), '억원')} | OCF {fmt(q_am.get('ocf'), '억원')}"
    )
    print(
        f"  3) 핵심 비율 : GPM {fmt(q_ra.get('gpm_pct'), '%')} | OPM {fmt(q_ra.get('opm_pct'), '%')} | "
        f"CCC {fmt(ttm_ra.get('ccc_days'), '일')} | ROE {fmt(ttm_ra.get('roe_pct'), '%')}"
    )
    print(
        f"  4) 차트·수급 : RSI(14) {fmt(tech.get('rsi14', {}).get('value'))} "
        f"[{tech.get('rsi14', {}).get('status', 'N/A')}] | 최근 5일 외국인 순매수 {f_5d_str}"
    )
    print(
        f"  5) 공시·뉴스 : 최근 3개월 공시 {len(news.get('disclosures_3m', []))}건 | "
        f"최근 30일 중복제거 뉴스 {news.get('news_dedup_count', 0)}건"
    )
    print("#" * 78 + "\n")


def run_pipeline(ticker: str, refresh: bool = False, only_data: bool = False) -> dict[str, Any]:
    item = _get_watchlist_item(ticker)
    industry = item.get("industry", "distribution_export")

    print(f"=== stock-forensic-brief 실행 시작: {item.get('name', ticker)} ({ticker}) ===")

    # 1. OpenDART 재무제표 원본 및 주석 수집
    fetch_company_dart_data(ticker=ticker, industry_key=industry, refresh=refresh)

    # 2. 정량 재무 지표 계산
    fin = calculate_company_financials(ticker=ticker)

    # 3. 시세·차트·수급·밸류에이션 분석
    mkt = analyze_market(ticker=ticker)

    # 4. 최근 공시 및 뉴스 수집·중복 제거
    news = fetch_company_news_and_disclosures(ticker=ticker)

    # 5. 터미널 [검증 요약] 출력
    _print_unified_verification_summary(fin, mkt, news)

    if only_data:
        print("[--only-data 모드] 데이터 수집·계산 검증을 완료하고 AI 호출 없이 종료합니다.")
        return {"ticker": ticker, "name": item.get("name", ticker), "html_path": None}

    # 6. Gemini AI 심층 브리핑 및 MD/HTML 리포트 생성
    paths = generate_forensic_report(ticker=ticker)
    print("=== 전체 파이프라인 완료 ===")
    print(f"브라우저에서 HTML 리포트를 열어 확인하세요: {paths['html_path']}")
    return {"ticker": ticker, "name": item.get("name", ticker), "html_path": paths.get("html_path")}


def run_all_watchlist(refresh: bool = False, only_data: bool = False) -> None:
    """config/watchlist.json에 등록된 활성(enabled=true) 종목을 순차 분석한다."""
    all_items = _load_watchlist(enabled_only=False)
    active_items = [item for item in all_items if item.get("enabled", True)]
    skipped_count = len(all_items) - len(active_items)

    if not active_items:
        print("[안내] config/watchlist.json에 실행할 활성 종목(enabled: true)이 없습니다.")
        return

    print("\n" + "=" * 78)
    print(
        f" [일괄 분석 시작] 총 {len(active_items)}개 종목 실행"
        + (f" (비활성 제외 {skipped_count}개)" if skipped_count else "")
    )
    print("=" * 78)

    results: list[dict[str, Any]] = []
    delay_sec = 1.0 if only_data else 4.0

    for idx, item in enumerate(active_items, start=1):
        ticker = item.get("ticker", "")
        name = item.get("name", ticker)
        print(f"\n>>> [{idx}/{len(active_items)}] {name} ({ticker}) 분석 시작 <<<")
        try:
            res = run_pipeline(ticker=ticker, refresh=refresh, only_data=only_data)
            results.append({"ticker": ticker, "name": name, "ok": True, "html_path": res.get("html_path"), "error": None})
        except Exception as exc:
            safe_err = _mask_secrets(str(exc))
            print(f"[오류] {name} ({ticker}) 분석 중 예외 발생 — 다음 종목으로 계속 진행합니다: {safe_err}")
            results.append({"ticker": ticker, "name": name, "ok": False, "html_path": None, "error": safe_err})

        if idx < len(active_items):
            print(f"[대기] API 호출 제한 보호를 위해 {delay_sec:.0f}초 후 다음 종목을 시작합니다...")
            time.sleep(delay_sec)

    ok_count = sum(1 for r in results if r["ok"])
    fail_count = len(results) - ok_count

    print("\n" + "=" * 78)
    print(f" [일괄 분석 결과 요약] 성공 {ok_count}건 / 실패 {fail_count}건 (전체 {len(results)}건)")
    print("=" * 78)
    for r in results:
        if r["ok"]:
            detail = f"HTML: {r['html_path']}" if r["html_path"] else "데이터 검증 완료 (--only-data)"
            print(f"  [성공] {r['name']} ({r['ticker']}) — {detail}")
        else:
            print(f"  [실패] {r['name']} ({r['ticker']}) — 사유: {r['error']}")
    print("=" * 78 + "\n")

    try:
        dashboard_path = build_dashboard()
        print(f"브라우저에서 종합 대시보드를 열어 확인하세요: {dashboard_path}")
    except Exception as exc:
        print(f"[경고] 종합 대시보드(output/index.html) 생성 중 오류 발생: {_mask_secrets(str(exc))}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="관심종목 AI 포렌식 심층 분석 프로그램 (stock-forensic-brief)"
    )
    parser.add_argument("ticker", nargs="?", default="257720", help="분석할 6자리 종목코드 (기본값: 257720)")
    parser.add_argument("--all", action="store_true", help="config/watchlist.json의 모든 활성 종목을 차례대로 분석")
    parser.add_argument("--refresh", action="store_true", help="캐시된 원본 데이터를 무시하고 새로 수집")
    parser.add_argument("--only-data", action="store_true", help="AI 호출 없이 데이터 수집·계산 검증만 실행")
    args = parser.parse_args()

    if args.all:
        run_all_watchlist(refresh=args.refresh, only_data=args.only_data)
    else:
        run_pipeline(ticker=args.ticker, refresh=args.refresh, only_data=args.only_data)


if __name__ == "__main__":
    main()
