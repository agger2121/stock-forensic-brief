"""
모듈 3-1: 투자자별 수급 수집 어댑터 (modules/flow_adapter.py)

설계 원칙:
- 비즈니스 로직(market_analyzer.py)과 수급 데이터 출처를 완전히 분리한다.
- 모든 어댑터(NaverFlowAdapter, 향후 KisFlowAdapter)는 동일한 표준 스키마(list[dict])를 반환한다.
- .env의 FLOW_PROVIDER 설정(기본값: naver)에 따라 어댑터를 선택한다.
"""

from __future__ import annotations

import os
import re
import sys
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any

import requests
from bs4 import BeautifulSoup
from dotenv import load_dotenv

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

PROJECT_ROOT = Path(__file__).resolve().parent.parent

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Referer": "https://finance.naver.com/",
}


def _parse_int(text: str) -> int:
    cleaned = re.sub(r"[^0-9\-]", "", text.strip())
    if not cleaned or cleaned == "-":
        return 0
    return int(cleaned)


class BaseFlowAdapter(ABC):
    """수급 수집 어댑터 공통 인터페이스."""

    @abstractmethod
    def fetch(self, ticker: str, days: int = 60) -> list[dict[str, Any]]:
        """
        최신 날짜순으로 정렬된 일별 투자자 수급 리스트를 반환한다.
        [
          {
            "date": "2026-12-29",
            "foreign_net_qty": 125000,
            "institution_net_qty": 45000,
            "individual_net_qty": -170000,
            "close_price": 45000
          }, ...
        ]
        """
        raise NotImplementedError


class NaverFlowAdapter(BaseFlowAdapter):
    """MVP 기본 수급 어댑터: 네이버 증권 공식 JSON API(투자자별 매매동향) 수집."""

    API_URL = "https://m.stock.naver.com/api/stock/{ticker}/trend"

    def fetch(self, ticker: str, days: int = 60) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        seen_dates: set[str] = set()
        page_size = min(60, max(20, days))
        max_pages = max(2, (days // page_size) + 1)

        for page in range(1, max_pages + 1):
            if len(results) >= days:
                break

            resp = requests.get(
                self.API_URL.format(ticker=ticker),
                params={"pageSize": page_size, "page": page},
                headers=DEFAULT_HEADERS,
                timeout=15,
            )
            resp.raise_for_status()
            rows = resp.json()
            if not isinstance(rows, list) or not rows:
                break

            rows_added = 0
            for item in rows:
                bizdate = str(item.get("bizdate", "")).strip()
                if len(bizdate) != 8:
                    continue
                date_str = f"{bizdate[:4]}-{bizdate[4:6]}-{bizdate[6:8]}"
                if date_str in seen_dates:
                    continue

                close_price = _parse_int(str(item.get("closePrice", "0")))
                frgn_qty = _parse_int(str(item.get("foreignerPureBuyQuant", "0")))
                inst_qty = _parse_int(str(item.get("organPureBuyQuant", "0")))
                indiv_qty = _parse_int(str(item.get("individualPureBuyQuant", "0")))

                seen_dates.add(date_str)
                results.append(
                    {
                        "date": date_str,
                        "foreign_net_qty": frgn_qty,
                        "institution_net_qty": inst_qty,
                        "individual_net_qty": indiv_qty,
                        "close_price": close_price,
                    }
                )
                rows_added += 1
                if len(results) >= days:
                    break

            if rows_added == 0:
                break
            time.sleep(0.55)  # PRD 규칙: 0.5초 이상 요청 간격 준수

        results.sort(key=lambda x: x["date"], reverse=True)
        return results[:days]


class KisFlowAdapter(BaseFlowAdapter):
    """2단계 확장 예약 어댑터: 한국투자증권 오픈API 연동 슬롯."""

    def fetch(self, ticker: str, days: int = 60) -> list[dict[str, Any]]:
        raise NotImplementedError(
            "KisFlowAdapter는 Phase 2 확장 슬롯입니다. 현재 .env의 FLOW_PROVIDER=naver를 사용하세요."
        )


def fetch_investor_flow(ticker: str, days: int = 60) -> list[dict[str, Any]]:
    """표준 수급 수집 진입점. FLOW_PROVIDER 설정에 따라 적절한 어댑터를 호출한다."""
    load_dotenv(dotenv_path=PROJECT_ROOT / ".env", encoding="utf-8-sig")
    provider = os.getenv("FLOW_PROVIDER", "naver").strip().lower()

    adapter: BaseFlowAdapter
    if provider == "kis":
        adapter = KisFlowAdapter()
    else:
        adapter = NaverFlowAdapter()

    return adapter.fetch(ticker=ticker, days=days)


if __name__ == "__main__":
    target_ticker = sys.argv[1] if len(sys.argv) > 1 else "257720"
    print(f"[수급 어댑터 테스트] 종목코드: {target_ticker} (최근 60거래일 조회 중...)")
    rows = fetch_investor_flow(target_ticker, days=60)
    print(f"총 {len(rows)}거래일 수집 완료. 최근 5거래일 미리보기:")
    for r in rows[:5]:
        print(
            f"  {r['date']} | 종가 {r['close_price']:,}원 | "
            f"외국인 {r['foreign_net_qty']:+,}주 | 기관 {r['institution_net_qty']:+,}주"
        )
