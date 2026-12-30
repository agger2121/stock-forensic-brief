"""
모듈 3-2: 주가·차트 기술적 지표·수급·밸류에이션 분석기 (modules/market_analyzer.py)

주요 기능:
1. 네이버 금융 종목 메인 페이지(1순위)에서 현재가, 시가총액, 상장주식수, 배당수익률 수집
2. yfinance(차트 전용)로 최근 1년 일봉 OHLCV 수집 후 순수 pandas/numpy 기술적 지표 계산 (TA-Lib 미사용)
   - 이평선(5/20/60/120), 정배열/역배열/혼조, 이격도, 52주 위치
   - RSI(14), 볼린저밴드(20, 2σ) 위치·스퀴즈, MACD(12, 26, 9)
   - 20일 평균 대비 거래량 배수, 최근 3개월 핵심 매물대
3. flow_adapter.py 수급 데이터 가공 (5/20/60일 누적 순매수 억원, 연속 일수, 쌍끌이, 시총 대비 강도)
4. data/processed/{ticker}_financials.json과 결합해 PER, PBR, ROE, EV/EBITDA, EV/EBIT 산출
"""

from __future__ import annotations

import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import requests
import yfinance as yf
from bs4 import BeautifulSoup

# 모듈 단독 실행 시 프로젝트 루트 import 경로 보정
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from modules.flow_adapter import DEFAULT_HEADERS, fetch_investor_flow
from modules.financial_calculator import calculate_valuation

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

CONFIG_DIR = PROJECT_ROOT / "config"
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"
EOK = 100_000_000


def _load_json(path: Path) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _parse_korean_market_cap_to_eok(text: str) -> float | None:
    """네이버 금융 시가총액 문자열(예: '2조 7,500', '9,850')을 억원 단위 숫자로 변환."""
    cleaned = re.sub(r"\s+", "", text).replace(",", "")
    if not cleaned:
        return None
    jo = 0.0
    eok = 0.0
    m_jo = re.search(r"(\d+)조", cleaned)
    if m_jo:
        jo = float(m_jo.group(1))
        rest = cleaned[m_jo.end() :]
        m_eok = re.search(r"(\d+)", rest)
        if m_eok:
            eok = float(m_eok.group(1))
    else:
        m_eok = re.search(r"(\d+)", cleaned)
        if m_eok:
            eok = float(m_eok.group(1))
    total = jo * 10000.0 + eok
    return total if total > 0 else None


def fetch_naver_stock_snapshot(ticker: str) -> dict[str, Any]:
    """네이버 증권 공식 JSON API(basic + integration)에서 현재가, 시가총액, 배당수익률을 수집한다."""
    basic_resp = requests.get(
        f"https://m.stock.naver.com/api/stock/{ticker}/basic",
        headers=DEFAULT_HEADERS,
        timeout=15,
    )
    basic_resp.raise_for_status()
    basic = basic_resp.json()

    int_resp = requests.get(
        f"https://m.stock.naver.com/api/stock/{ticker}/integration",
        headers=DEFAULT_HEADERS,
        timeout=15,
    )
    int_resp.raise_for_status()
    integ = int_resp.json()

    info_map = {item.get("code"): item.get("value", "") for item in integ.get("totalInfos", [])}

    # 현재가
    price = None
    price_raw = str(basic.get("closePrice", "")).replace(",", "").strip()
    if price_raw.isdigit():
        price = int(price_raw)

    # 시가총액 (억원 -> 원)
    market_cap_eok = _parse_korean_market_cap_to_eok(str(info_map.get("marketValue", "")))
    market_cap_won = (market_cap_eok * EOK) if market_cap_eok else None

    # 발행주식수 추정 (시가총액 / 현재가)
    shares_outstanding = int(round(market_cap_won / price)) if (market_cap_won and price) else None

    # 배당수익률 (%)
    dividend_yield_pct = None
    dvr_raw = str(info_map.get("dividendYieldRatio", ""))
    m_dvr = re.search(r"([\d\.]+)", dvr_raw)
    if m_dvr:
        dividend_yield_pct = round(float(m_dvr.group(1)), 2)

    # 외국인 소진율 (%)
    foreign_ratio_pct = None
    fr_raw = str(info_map.get("foreignRate", ""))
    m_fr = re.search(r"([\d\.]+)", fr_raw)
    if m_fr:
        foreign_ratio_pct = round(float(m_fr.group(1)), 2)

    return {
        "source": "naver_stock_api",
        "current_price": price,
        "market_cap_eok": round(market_cap_eok, 1) if market_cap_eok else None,
        "market_cap_won": market_cap_won,
        "shares_outstanding": shares_outstanding,
        "dividend_yield_pct": dividend_yield_pct,
        "foreign_ratio_pct": foreign_ratio_pct,
    }


def _compute_technical_indicators(df: pd.DataFrame) -> dict[str, Any]:
    """순수 pandas/numpy로 이동평균선, RSI, 볼린저밴드, MACD, 거래량·매물대를 계산한다."""
    df = df.dropna(subset=["Close", "High", "Low", "Volume"]).copy()
    if len(df) < 30:
        raise ValueError(f"일봉 데이터가 너무 적습니다 ({len(df)}거래일).")

    close = df["Close"].astype(float)
    high = df["High"].astype(float)
    low = df["Low"].astype(float)
    volume = df["Volume"].astype(float)

    latest_close = float(close.iloc[-1])
    latest_date = df.index[-1].strftime("%Y-%m-%d")

    # 1) 이동평균선 및 배열 판별
    ma5 = float(close.rolling(5).mean().iloc[-1])
    ma20 = float(close.rolling(20).mean().iloc[-1])
    ma60 = float(close.rolling(60).mean().iloc[-1]) if len(df) >= 60 else None
    ma120 = float(close.rolling(120).mean().iloc[-1]) if len(df) >= 120 else None

    if ma60 and ma120:
        if ma5 > ma20 > ma60 > ma120:
            ma_alignment = "정배열"
        elif ma5 < ma20 < ma60 < ma120:
            ma_alignment = "역배열"
        else:
            ma_alignment = "혼조"
    else:
        ma_alignment = "혼조(데이터부족)"

    disp20 = round(((latest_close / ma20) - 1.0) * 100.0, 2)
    disp60 = round(((latest_close / ma60) - 1.0) * 100.0, 2) if ma60 else None

    # 52주 최고·최저가 대비 현재 위치(%)
    high_52w = float(high.max())
    low_52w = float(low.min())
    pos_52w_pct = (
        round(((latest_close - low_52w) / (high_52w - low_52w)) * 100.0, 2)
        if high_52w > low_52w
        else None
    )

    # 2) RSI (14일, Wilder EMA 방식)
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / 14, min_periods=14, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    rsi_series = 100.0 - (100.0 / (1.0 + rs))
    rsi14 = round(float(rsi_series.iloc[-1]), 2) if pd.notna(rsi_series.iloc[-1]) else None
    if rsi14 is None:
        rsi_status = "데이터 미확보"
    elif rsi14 <= 30:
        rsi_status = "과매도"
    elif rsi14 >= 70:
        rsi_status = "과열"
    else:
        rsi_status = "중립"

    # 3) 볼린저 밴드 (20일, 2σ) 및 60일 하위 20% 스퀴즈 여부
    bb_mid = close.rolling(20).mean()
    bb_std = close.rolling(20).std(ddof=0)
    bb_upper = bb_mid + 2.0 * bb_std
    bb_lower = bb_mid - 2.0 * bb_std
    bw_series = ((bb_upper - bb_lower) / bb_mid) * 100.0

    cur_upper = float(bb_upper.iloc[-1])
    cur_lower = float(bb_lower.iloc[-1])
    cur_bw = round(float(bw_series.iloc[-1]), 2)
    bb_pos_pct = (
        round(((latest_close - cur_lower) / (cur_upper - cur_lower)) * 100.0, 2)
        if cur_upper > cur_lower
        else None
    )
    recent_bw = bw_series.dropna().tail(60)
    bw_p20 = float(recent_bw.quantile(0.20)) if len(recent_bw) >= 20 else None
    bb_squeeze = bool(bw_p20 is not None and cur_bw <= bw_p20)

    # 4) MACD (12, 26, 9)
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    macd_line = ema12 - ema26
    signal_line = macd_line.ewm(span=9, adjust=False).mean()
    macd_hist = macd_line - signal_line

    m_now, s_now = float(macd_line.iloc[-1]), float(signal_line.iloc[-1])
    m_prev, s_prev = float(macd_line.iloc[-2]), float(signal_line.iloc[-2])
    if m_prev <= s_prev and m_now > s_now:
        macd_status = "골든크로스(상승전환)"
    elif m_prev >= s_prev and m_now < s_now:
        macd_status = "데드크로스(하락전환)"
    elif m_now > s_now:
        macd_status = "상승우위(MACD>시그널)"
    else:
        macd_status = "하락우위(MACD<시그널)"

    # 5) 거래량 배수 및 최근 3개월(약 60거래일) 핵심 매물대
    vol_ma20 = float(volume.rolling(20).mean().iloc[-1])
    latest_vol = float(volume.iloc[-1])
    vol_ratio_20d = round(latest_vol / vol_ma20, 2) if vol_ma20 > 0 else None

    recent_3m = df.tail(60)
    p_min = float(recent_3m["Low"].min())
    p_max = float(recent_3m["High"].max())
    if p_max > p_min:
        bins = np.linspace(p_min, p_max, 11)
        typical_price = (recent_3m["High"] + recent_3m["Low"] + recent_3m["Close"]) / 3.0
        bucket_idx = np.clip(np.digitize(typical_price, bins) - 1, 0, 9)
        vol_by_bucket = np.zeros(10)
        for b, v in zip(bucket_idx, recent_3m["Volume"].values):
            vol_by_bucket[b] += float(v)
        top_b = int(np.argmax(vol_by_bucket))
        total_v = float(vol_by_bucket.sum())
        poc_zone = {
            "price_low": round(float(bins[top_b])),
            "price_high": round(float(bins[top_b + 1])),
            "volume_share_pct": round((vol_by_bucket[top_b] / total_v) * 100.0, 2) if total_v > 0 else None,
        }
    else:
        poc_zone = None

    return {
        "latest_trade_date": latest_date,
        "yf_close": round(latest_close),
        "ma": {
            "ma5": round(ma5),
            "ma20": round(ma20),
            "ma60": round(ma60) if ma60 else None,
            "ma120": round(ma120) if ma120 else None,
            "alignment": ma_alignment,
            "disparity_20d_pct": disp20,
            "disparity_60d_pct": disp60,
        },
        "range_52w": {
            "high": round(high_52w),
            "low": round(low_52w),
            "current_position_pct": pos_52w_pct,
        },
        "rsi14": {
            "value": rsi14,
            "status": rsi_status,
        },
        "bollinger_20_2": {
            "upper": round(cur_upper),
            "middle": round(ma20),
            "lower": round(cur_lower),
            "position_pct": bb_pos_pct,
            "bandwidth_pct": cur_bw,
            "is_squeeze_60d_bottom20": bb_squeeze,
        },
        "macd_12_26_9": {
            "macd": round(m_now, 2),
            "signal": round(s_now, 2),
            "histogram": round(float(macd_hist.iloc[-1]), 2),
            "status": macd_status,
        },
        "volume": {
            "latest_volume": int(latest_vol),
            "avg_20d_volume": int(vol_ma20),
            "ratio_vs_20d": vol_ratio_20d,
            "core_resistance_zone_3m": poc_zone,
        },
    }


def _summarize_investor_flow(
    flow_rows: list[dict[str, Any]],
    market_cap_won: float | None,
) -> dict[str, Any]:
    """flow_adapter.py의 일별 수급 리스트를 5/20/60일 누적 금액·연속 일수·강도로 요약한다."""
    if not flow_rows:
        return {"error": "수급 데이터 없음"}

    def sum_eok(n_days: int, key: str) -> float:
        subset = flow_rows[:n_days]
        total_won = sum(r[key] * r["close_price"] for r in subset)
        return round(total_won / EOK, 1)

    def streak_days(key: str) -> int:
        first = flow_rows[0][key]
        if first == 0:
            return 0
        sign = 1 if first > 0 else -1
        count = 0
        for r in flow_rows:
            val = r[key]
            if (sign > 0 and val > 0) or (sign < 0 and val < 0):
                count += 1
            else:
                break
        return count * sign

    f_5d = sum_eok(5, "foreign_net_qty")
    i_5d = sum_eok(5, "institution_net_qty")
    p_5d = sum_eok(5, "individual_net_qty")

    f_20d = sum_eok(20, "foreign_net_qty")
    i_20d = sum_eok(20, "institution_net_qty")
    p_20d = sum_eok(20, "individual_net_qty")

    f_60d = sum_eok(60, "foreign_net_qty")
    i_60d = sum_eok(60, "institution_net_qty")
    p_60d = sum_eok(60, "individual_net_qty")

    mcap_eok = (market_cap_won / EOK) if market_cap_won else None
    f_20d_intensity = round((f_20d / mcap_eok) * 100.0, 2) if mcap_eok else None
    i_20d_intensity = round((i_20d / mcap_eok) * 100.0, 2) if mcap_eok else None

    return {
        "latest_date": flow_rows[0]["date"],
        "days_collected": len(flow_rows),
        "cumulative_net_eok": {
            "5d": {"foreign": f_5d, "institution": i_5d, "individual": p_5d},
            "20d": {"foreign": f_20d, "institution": i_20d, "individual": p_20d},
            "60d": {"foreign": f_60d, "institution": i_60d, "individual": p_60d},
        },
        "streak_days": {
            "foreign": streak_days("foreign_net_qty"),
            "institution": streak_days("institution_net_qty"),
        },
        "dual_buying_5d": bool(f_5d > 0 and i_5d > 0),
        "intensity_20d_vs_mcap_pct": {
            "foreign": f_20d_intensity,
            "institution": i_20d_intensity,
        },
        "error": None,
    }


def analyze_market(ticker: str) -> dict[str, Any]:
    """단일 종목의 시세·차트·수급·밸류에이션을 통합 분석하고 JSON으로 저장한다."""
    watchlist = _load_json(CONFIG_DIR / "watchlist.json").get("watchlist", [])
    corp_name = ticker
    yf_symbol = f"{ticker}.KQ"
    for item in watchlist:
        if item.get("ticker") == ticker:
            corp_name = item.get("name", ticker)
            yf_symbol = item.get("yf_symbol", f"{ticker}.KQ")
            break

    # 1) 네이버 금융 기본 스냅샷 (Graceful Degradation)
    snapshot: dict[str, Any] = {}
    snapshot_error = None
    try:
        snapshot = fetch_naver_stock_snapshot(ticker)
    except Exception as e:
        snapshot_error = f"네이버 시세 스냅샷 실패: {e}"

    # 2) yfinance 1년 일봉 및 기술적 지표
    technical: dict[str, Any] = {}
    tech_error = None
    try:
        hist = yf.Ticker(yf_symbol).history(period="1y", auto_adjust=False)
        technical = _compute_technical_indicators(hist)
    except Exception as e:
        tech_error = f"yfinance 차트 계산 실패: {e}"

    # 3) 수급 어댑터 호출
    flow_summary: dict[str, Any] = {}
    try:
        flow_rows = fetch_investor_flow(ticker, days=60)
        flow_summary = _summarize_investor_flow(flow_rows, snapshot.get("market_cap_won"))
    except Exception as e:
        flow_summary = {"error": f"수급 수집 실패: {e}"}

    # 4) 재무 데이터와 결합해 밸류에이션 산출
    valuation: dict[str, Any] = {}
    fin_path = PROCESSED_DIR / f"{ticker}_financials.json"
    if fin_path.exists():
        fin_summary = _load_json(fin_path)
        valuation = calculate_valuation(
            financial_summary=fin_summary,
            market_cap_won=snapshot.get("market_cap_won"),
            dividend_yield_pct=snapshot.get("dividend_yield_pct"),
        )

    result = {
        "ticker": ticker,
        "corp_name": corp_name,
        "yf_symbol": yf_symbol,
        "analyzed_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "snapshot": snapshot,
        "snapshot_error": snapshot_error,
        "technical": technical,
        "technical_error": tech_error,
        "flow": flow_summary,
        "valuation": valuation,
    }

    _save_json(PROCESSED_DIR / f"{ticker}_market.json", result)
    return result


def print_market_verification(result: dict[str, Any]) -> None:
    """터미널에 시세·밸류에이션·차트·수급 검증 요약을 출력한다."""
    def fmt(v: Any, suffix: str = "") -> str:
        return f"{v}{suffix}" if v is not None else "N/A"

    snap = result.get("snapshot", {})
    tech = result.get("technical", {})
    val = result.get("valuation", {})
    flow = result.get("flow", {})

    print("\n" + "=" * 78)
    print(f" [시장·차트·수급 검증 요약] {result['corp_name']} ({result['ticker']})")
    print("=" * 78)

    price_str = f"{snap['current_price']:,}원" if snap.get("current_price") else "N/A"
    print(
        f"  - 현재가(네이버): {price_str} | 시가총액: {fmt(snap.get('market_cap_eok'), '억원')} "
        f"| 배당수익률: {fmt(snap.get('dividend_yield_pct'), '%')}"
    )
    if val:
        print(
            f"  - 밸류에이션(TTM): PER {fmt(val.get('per'), '배')} | PBR {fmt(val.get('pbr'), '배')} "
            f"| ROE {fmt(val.get('roe_pct'), '%')} | EV/EBITDA {fmt(val.get('ev_ebitda'), '배')} "
            f"| EV/EBIT {fmt(val.get('ev_ebit'), '배')}"
        )

    if tech:
        ma = tech["ma"]
        r52 = tech["range_52w"]
        rsi = tech["rsi14"]
        bb = tech["bollinger_20_2"]
        macd = tech["macd_12_26_9"]
        vol = tech["volume"]
        poc = vol.get("core_resistance_zone_3m")

        print(f"\n[차트 기술적 지표] (기준일: {tech['latest_trade_date']})")
        print(
            f"  - 이평선: 5일 {ma['ma5']:,} / 20일 {ma['ma20']:,} / 60일 {fmt(ma['ma60'])} / "
            f"120일 {fmt(ma['ma120'])} -> [{ma['alignment']}]"
        )
        print(
            f"  - 이격도: 20일선 {ma['disparity_20d_pct']:+.2f}% / 60일선 {fmt(ma['disparity_60d_pct'], '%')} "
            f"| 52주 위치: {fmt(r52['current_position_pct'], '%')} ({r52['low']:,}~{r52['high']:,}원)"
        )
        print(
            f"  - 모멘텀: RSI(14) {fmt(rsi['value'])} [{rsi['status']}] | "
            f"MACD {macd['macd']} (시그널 {macd['signal']}) -> [{macd['status']}]"
        )
        print(
            f"  - 볼린저밴드(20,2σ): 하단 {bb['lower']:,} ~ 상단 {bb['upper']:,} "
            f"(위치 {fmt(bb['position_pct'], '%')} / 밴드폭 {bb['bandwidth_pct']}% / 스퀴즈: {bb['is_squeeze_60d_bottom20']})"
        )
        poc_str = (
            f"{poc['price_low']:,}~{poc['price_high']:,}원 (비중 {poc['volume_share_pct']}%)"
            if poc
            else "N/A"
        )
        print(
            f"  - 거래량: 20일 평균 대비 {fmt(vol['ratio_vs_20d'], '배')} | 최근 3개월 핵심 매물대: {poc_str}"
        )

    if flow and not flow.get("error"):
        cum = flow["cumulative_net_eok"]
        st = flow["streak_days"]
        inten = flow["intensity_20d_vs_mcap_pct"]
        print(f"\n[투자자별 수급 요약] (기준일: {flow['latest_date']}, 단위: 억원)")
        print(
            f"  - 최근 5일 누적 : 외국인 {cum['5d']['foreign']:+.1f}억 | 기관 {cum['5d']['institution']:+.1f}억 "
            f"| 개인 {cum['5d']['individual']:+.1f}억 (쌍끌이: {flow['dual_buying_5d']})"
        )
        print(
            f"  - 최근 20일 누적: 외국인 {cum['20d']['foreign']:+.1f}억 (시총대비 {fmt(inten['foreign'], '%')}) | "
            f"기관 {cum['20d']['institution']:+.1f}억 (시총대비 {fmt(inten['institution'], '%')})"
        )
        print(
            f"  - 최근 60일 누적: 외국인 {cum['60d']['foreign']:+.1f}억 | 기관 {cum['60d']['institution']:+.1f}억"
        )
        print(
            f"  - 연속 순매수(+)/순매도(-) 일수: 외국인 {st['foreign']:+d}일 | 기관 {st['institution']:+d}일"
        )
    elif flow.get("error"):
        print(f"\n[수급 경고] {flow['error']}")

    print("=" * 78)


if __name__ == "__main__":
    target_ticker = sys.argv[1] if len(sys.argv) > 1 else "257720"
    res = analyze_market(target_ticker)
    print_market_verification(res)
