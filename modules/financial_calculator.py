"""
모듈 2: 정량 재무 지표 계산 엔진 (modules/financial_calculator.py)

주요 기능:
1. data/raw/{ticker}/dart_fs_*.json 원본과 config/account_mapping.json 결합
2. 1순위 K-IFRS 표준코드(account_id) + 2순위 정규화 한글 동의어(names) 매핑
   - 비용/CAPEX 등 abs_value=true 항목은 절대값(abs) 변환해 부호 뒤집힘 방지
   - 매핑 실패 키는 중단 없이 null 처리 후 unmapped_accounts에 기록
3. 4분기(Q4) 단독 실적 역산(연간 - 3분기 누적) 및 현금흐름표(CF) 누적 차감
4. TTM(최근 4개 분기 합산) 오차 방지 공식 적용:
   TTM = 직전 연도 연간 실적 + 올해 최신 분기 누적 - 전년 동기 누적
5. 수익성·안정성·현금흐름·운전자본(DSO/DIO/DPO/CCC)·ROE 지표 산출 및 검증 요약 출력
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

# Windows 터미널 한글 출력 깨짐 방지
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"
RAW_DIR = PROJECT_ROOT / "data" / "raw"
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"

EOK = 100_000_000  # 1억원 = 10^8원
REPRT_ORDER = {"11013": 1, "11012": 2, "11014": 3, "11011": 4}
REPRT_TO_Q = {"11013": 1, "11012": 2, "11014": 3, "11011": 4}

# 손익계산서·현금흐름표(기간 누적 흐름) 항목 키 목록
FLOW_KEYS = {
    "revenue",
    "cost_of_sales",
    "gross_profit",
    "sga_expense",
    "operating_income",
    "interest_expense",
    "net_income_controlling",
    "ocf",
    "capex_tangible",
    "capex_intangible",
    "cff",
    "depreciation_tangible",
    "amortization_intangible",
}


def _load_json(path: Path) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _normalize_name(name: str) -> str:
    """계정과목명에서 로마자·숫자 접두사, 공백, 특수기호를 제거해 매칭 정확도를 높인다."""
    s = name.strip()
    # 앞쪽 로마자/숫자 번호 제거 (예: "Ⅰ. 매출액", "1. 판매비와관리비", "(1) 매출원가")
    s = re.sub(r"^[ⅠⅡⅢⅣⅤⅥⅦⅧⅨⅩ\d]+[\.\)\s]+", "", s)
    s = re.sub(r"^\([가-힣\d]+\)\s*", "", s)
    s = re.sub(r"\s+", "", s)
    return s


def _parse_amount(val: Any) -> float | None:
    if val is None:
        return None
    s = str(val).strip().replace(",", "")
    if not s or s == "-":
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _to_eok(val: float | None) -> float | None:
    if val is None:
        return None
    return round(val / EOK, 1)


def _safe_div(num: float | None, den: float | None, scale: float = 1.0, digits: int = 2) -> float | None:
    if num is None or den is None or den == 0:
        return None
    return round((num / den) * scale, digits)


def _match_fs_div(sj_div: str, target_fs_type: str) -> bool:
    if target_fs_type == "IS":
        return sj_div in ("IS", "CIS")
    return sj_div == target_fs_type


def _extract_period_accounts(
    raw_list: list[dict[str, Any]],
    reprt_code: str,
    account_rules: dict[str, dict[str, Any]],
) -> tuple[dict[str, float | None], dict[str, float | None], list[str]]:
    """
    단일 보고서의 DART 계정 목록에서 표준 키별 금액을 추출한다.
    반환: (단독/기말 금액 dict, 연초부터 누적 금액 dict, 매핑 실패 키 목록)
    """
    standalone: dict[str, float | None] = {}
    cumulative: dict[str, float | None] = {}
    unmapped: list[str] = []

    for key, rule in account_rules.items():
        fs_type = rule["fs_type"]
        abs_flag = rule.get("abs_value", False)
        target_ids = rule.get("account_ids", [])
        target_names_norm = [_normalize_name(n) for n in rule.get("names", [])]

        candidates = [row for row in raw_list if _match_fs_div(row.get("sj_div", ""), fs_type)]
        matched_row = None

        # 1순위: K-IFRS 표준코드(account_id) 일치 (IS 본문 우선, CIS 보조)
        for aid in target_ids:
            for row in candidates:
                if (row.get("account_id") or "").strip() == aid:
                    matched_row = row
                    break
            if matched_row:
                break

        # 2순위: 정규화된 한글 계정명(account_nm) 일치
        if not matched_row:
            for tname in target_names_norm:
                for row in candidates:
                    if _normalize_name(row.get("account_nm", "")) == tname:
                        matched_row = row
                        break
                if matched_row:
                    break

        if not matched_row:
            standalone[key] = None
            cumulative[key] = None
            unmapped.append(key)
            continue

        thstrm = _parse_amount(matched_row.get("thstrm_amount"))
        thstrm_add = _parse_amount(matched_row.get("thstrm_add_amount"))

        if abs_flag:
            if thstrm is not None:
                thstrm = abs(thstrm)
            if thstrm_add is not None:
                thstrm_add = abs(thstrm_add)

        if fs_type == "BS":
            # 재무상태표는 기말 시점 잔액
            standalone[key] = thstrm
            cumulative[key] = thstrm
        elif fs_type == "CF":
            # OpenDART 현금흐름표는 사업/분기 모두 thstrm_amount가 연초부터 누적 금액!
            cum_val = thstrm_add if thstrm_add is not None else thstrm
            cumulative[key] = cum_val
            standalone[key] = cum_val if reprt_code == "11013" else None
        else:
            # 손익계산서(IS/CIS)
            if reprt_code == "11011":
                # 사업보고서 = 연간 전체
                cumulative[key] = thstrm
                standalone[key] = None  # 4분기 단독은 추후 연간 - 3분기 누적으로 역산
            elif reprt_code == "11013":
                # 1분기 = 단독이자 누적
                standalone[key] = thstrm
                cumulative[key] = thstrm
            else:
                # 반기(11012), 3분기(11014)
                if thstrm_add is not None:
                    cumulative[key] = thstrm_add
                    standalone[key] = thstrm
                else:
                    # thstrm_add가 비어있는 기업은 thstrm이 누적치일 가능성이 높으므로 추후 역산 처리
                    cumulative[key] = thstrm
                    standalone[key] = None

    return standalone, cumulative, unmapped


def _compute_metrics_for_period(
    flow: dict[str, float | None],
    bs: dict[str, float | None],
    ttm_flow: dict[str, float | None] | None,
    prev_eq: float | None,
    include_lease_in_debt: bool = True,
) -> dict[str, Any]:
    """단일 기간(연간/분기/TTM)의 정량 재무 지표를 계산한다."""
    rev = flow.get("revenue")
    cogs = flow.get("cost_of_sales")
    gp = flow.get("gross_profit")
    if gp is None and rev is not None and cogs is not None:
        gp = rev - cogs
    sga = flow.get("sga_expense")
    op = flow.get("operating_income")
    interest = flow.get("interest_expense")
    ni = flow.get("net_income_controlling")

    ocf = flow.get("ocf")
    capex_t = flow.get("capex_tangible") or 0.0
    capex_i = flow.get("capex_intangible") or 0.0
    has_capex = (flow.get("capex_tangible") is not None) or (flow.get("capex_intangible") is not None)
    capex = (capex_t + capex_i) if has_capex else None
    fcf = (ocf - capex) if (ocf is not None and capex is not None) else None

    # 감가상각비 (매핑 실패 시 None 유지 -> EV/EBITDA 예외 처리)
    dep_t = flow.get("depreciation_tangible")
    dep_i = flow.get("amortization_intangible")
    if dep_t is not None or dep_i is not None:
        da = (dep_t or 0.0) + (dep_i or 0.0)
        ebitda = (op + da) if op is not None else None
    else:
        da = None
        ebitda = None

    # 재무상태표 안정성 지표
    total_liab = bs.get("total_liabilities")
    total_eq = bs.get("total_equity")
    ctrl_eq = bs.get("controlling_equity") or total_eq
    cur_assets = bs.get("current_assets")
    cur_liab = bs.get("current_liabilities")

    cash = (bs.get("cash_and_equivalents") or 0.0) + (bs.get("short_term_financial_assets") or 0.0)
    has_cash = (bs.get("cash_and_equivalents") is not None) or (bs.get("short_term_financial_assets") is not None)
    cash_total = cash if has_cash else None

    debt_parts = [
        bs.get("short_term_borrowings"),
        bs.get("current_portion_of_long_term_debt"),
        bs.get("long_term_borrowings"),
        bs.get("bonds_payable"),
    ]
    if include_lease_in_debt:
        debt_parts.extend([bs.get("lease_liabilities_current"), bs.get("lease_liabilities_noncurrent")])

    total_debt = sum(x for x in debt_parts if x is not None) if any(x is not None for x in debt_parts) else 0.0
    net_debt = (total_debt - cash_total) if cash_total is not None else None

    # 운전자본 회전일수 (TTM 기준 손익을 사용해 분기 왜곡 방지)
    wc_flow = ttm_flow if ttm_flow is not None else flow
    wc_rev = wc_flow.get("revenue")
    wc_cogs = wc_flow.get("cost_of_sales")
    rec = bs.get("receivables")
    inv = bs.get("inventory")
    pay = bs.get("payables")

    dso = _safe_div(rec, wc_rev, scale=365.0, digits=1)
    dio = _safe_div(inv, wc_cogs, scale=365.0, digits=1)
    dpo = _safe_div(pay, wc_cogs, scale=365.0, digits=1)
    ccc = round(dso + dio - dpo, 1) if (dso is not None and dio is not None and dpo is not None) else None

    # ROE (TTM 지배주주순이익 / 평균 지배주주자본)
    roe_ni = wc_flow.get("net_income_controlling")
    avg_eq = ((ctrl_eq + prev_eq) / 2.0) if (ctrl_eq is not None and prev_eq is not None) else ctrl_eq
    roe = _safe_div(roe_ni, avg_eq, scale=100.0, digits=2)

    return {
        "amounts_eok": {
            "revenue": _to_eok(rev),
            "cost_of_sales": _to_eok(cogs),
            "gross_profit": _to_eok(gp),
            "sga_expense": _to_eok(sga),
            "operating_income": _to_eok(op),
            "net_income_controlling": _to_eok(ni),
            "ocf": _to_eok(ocf),
            "capex": _to_eok(capex),
            "fcf": _to_eok(fcf),
            "ebitda": _to_eok(ebitda),
            "total_assets": _to_eok(bs.get("total_assets")),
            "total_liabilities": _to_eok(total_liab),
            "total_equity": _to_eok(total_eq),
            "controlling_equity": _to_eok(ctrl_eq),
            "cash_and_st_fin": _to_eok(cash_total),
            "total_debt": _to_eok(total_debt),
            "net_debt": _to_eok(net_debt),
            "receivables": _to_eok(rec),
            "inventory": _to_eok(inv),
            "payables": _to_eok(pay),
        },
        "ratios": {
            "gpm_pct": _safe_div(gp, rev, scale=100.0, digits=2),
            "opm_pct": _safe_div(op, rev, scale=100.0, digits=2),
            "sga_ratio_pct": _safe_div(sga, rev, scale=100.0, digits=2),
            "interest_coverage": _safe_div(op, interest, scale=1.0, digits=2),
            "debt_ratio_pct": _safe_div(total_liab, total_eq, scale=100.0, digits=2),
            "current_ratio_pct": _safe_div(cur_assets, cur_liab, scale=100.0, digits=2),
            "net_debt_ratio_pct": _safe_div(net_debt, total_eq, scale=100.0, digits=2),
            "ocf_to_op_pct": _safe_div(ocf, op, scale=100.0, digits=2),
            "dso_days": dso,
            "dio_days": dio,
            "dpo_days": dpo,
            "ccc_days": ccc,
            "roe_pct": roe,
        },
        "raw_won": {
            "revenue": rev,
            "operating_income": op,
            "net_income_controlling": ni,
            "ebitda": ebitda,
            "controlling_equity": ctrl_eq,
            "net_debt": net_debt,
            "receivables": rec,
            "inventory": inv,
        },
    }


def calculate_valuation(
    financial_summary: dict[str, Any],
    market_cap_won: float | None,
    dividend_yield_pct: float | None = None,
) -> dict[str, float | None]:
    """모듈 3의 시가총액(원)과 결합해 PER, PBR, EV/EBITDA, EV/EBIT를 산출한다."""
    ttm = financial_summary.get("ttm")
    if not ttm or not market_cap_won:
        return {
            "per": None,
            "pbr": None,
            "ev_ebitda": None,
            "ev_ebit": None,
            "roe_pct": ttm["ratios"]["roe_pct"] if ttm else None,
            "dividend_yield_pct": dividend_yield_pct,
        }

    rw = ttm["raw_won"]
    ni = rw.get("net_income_controlling")
    eq = rw.get("controlling_equity")
    net_debt = rw.get("net_debt") or 0.0
    ev = market_cap_won + net_debt
    ebitda = rw.get("ebitda")
    ebit = rw.get("operating_income")

    return {
        "per": _safe_div(market_cap_won, ni, scale=1.0, digits=2) if (ni and ni > 0) else None,
        "pbr": _safe_div(market_cap_won, eq, scale=1.0, digits=2) if (eq and eq > 0) else None,
        "ev_ebitda": _safe_div(ev, ebitda, scale=1.0, digits=2) if (ebitda and ebitda > 0) else None,
        "ev_ebit": _safe_div(ev, ebit, scale=1.0, digits=2) if (ebit and ebit > 0) else None,
        "roe_pct": ttm["ratios"]["roe_pct"],
        "dividend_yield_pct": dividend_yield_pct,
    }


def calculate_company_financials(ticker: str) -> dict[str, Any]:
    """data/raw/{ticker}/의 OpenDART 원본 JSON들을 읽어 연간·분기·TTM 지표를 모두 계산한다."""
    ticker_dir = RAW_DIR / ticker
    fs_files = sorted(ticker_dir.glob("dart_fs_*.json"))
    if not fs_files:
        raise FileNotFoundError(f"{ticker_dir}에 OpenDART 원본 재무제표 파일이 없습니다. dart_fetcher.py를 먼저 실행하세요.")

    mapping_cfg = _load_json(CONFIG_DIR / "account_mapping.json")["accounts"]
    watchlist = _load_json(CONFIG_DIR / "watchlist.json").get("watchlist", [])
    include_lease = True
    corp_name = ticker
    for item in watchlist:
        if item.get("ticker") == ticker:
            include_lease = item.get("include_lease_in_debt", True)
            corp_name = item.get("name", ticker)
            break

    # 1) 모든 Raw 파일 파싱
    periods: dict[tuple[int, str], dict[str, Any]] = {}
    fs_divs_seen: set[str] = set()
    all_unmapped: set[str] = set()

    for path in fs_files:
        doc = _load_json(path)
        meta = doc["meta"]
        year = int(meta["bsns_year"])
        rc = meta["reprt_code"]
        fs_divs_seen.add(meta["fs_div"])
        standalone, cumulative, unmapped = _extract_period_accounts(
            doc["raw"].get("list", []), rc, mapping_cfg
        )
        all_unmapped.update(unmapped)
        periods[(year, rc)] = {
            "year": year,
            "reprt_code": rc,
            "meta": meta,
            "standalone": standalone,
            "cumulative": cumulative,
            "unmapped": unmapped,
        }

    fs_basis_changed = len(fs_divs_seen) > 1

    # 2) 단독 분기 실적 역산 (Q2 = 반기 누적 - Q1, Q3 = 3Q 누적 - 반기 누적, Q4 = 연간 - 3Q 누적)
    years = sorted({y for y, _ in periods.keys()})
    quarterly_records: list[dict[str, Any]] = []
    annual_records: list[dict[str, Any]] = []

    for y in years:
        p1 = periods.get((y, "11013"))
        p2 = periods.get((y, "11012"))
        p3 = periods.get((y, "11014"))
        p4 = periods.get((y, "11011"))  # 연간

        # Q1 단독
        if p1:
            quarterly_records.append(
                {
                    "label": f"{y}.1Q",
                    "year": y,
                    "quarter": 1,
                    "reprt_code": "11013",
                    "fs_div": p1["meta"]["fs_div"],
                    "flow": dict(p1["standalone"]),
                    "bs": dict(p1["standalone"]),
                }
            )

        # Q2 단독
        if p2:
            q2_flow = dict(p2["standalone"])
            for k in FLOW_KEYS:
                if q2_flow.get(k) is None and p1 and p2["cumulative"].get(k) is not None and p1["cumulative"].get(k) is not None:
                    q2_flow[k] = p2["cumulative"][k] - p1["cumulative"][k]
            quarterly_records.append(
                {
                    "label": f"{y}.2Q",
                    "year": y,
                    "quarter": 2,
                    "reprt_code": "11012",
                    "fs_div": p2["meta"]["fs_div"],
                    "flow": q2_flow,
                    "bs": dict(p2["standalone"]),
                }
            )

        # Q3 단독
        if p3:
            q3_flow = dict(p3["standalone"])
            for k in FLOW_KEYS:
                if q3_flow.get(k) is None and p2 and p3["cumulative"].get(k) is not None and p2["cumulative"].get(k) is not None:
                    q3_flow[k] = p3["cumulative"][k] - p2["cumulative"][k]
            quarterly_records.append(
                {
                    "label": f"{y}.3Q",
                    "year": y,
                    "quarter": 3,
                    "reprt_code": "11014",
                    "fs_div": p3["meta"]["fs_div"],
                    "flow": q3_flow,
                    "bs": dict(p3["standalone"]),
                }
            )

        # Q4 단독 (= 연간 - 3분기 누적) 및 연간 기록
        if p4:
            annual_records.append(
                {
                    "label": f"{y}년",
                    "year": y,
                    "reprt_code": "11011",
                    "fs_div": p4["meta"]["fs_div"],
                    "flow": dict(p4["cumulative"]),
                    "bs": dict(p4["standalone"]),
                }
            )
            if p3:
                q4_flow: dict[str, float | None] = {}
                for k in FLOW_KEYS:
                    ann_v = p4["cumulative"].get(k)
                    q3_cum_v = p3["cumulative"].get(k)
                    q4_flow[k] = (ann_v - q3_cum_v) if (ann_v is not None and q3_cum_v is not None) else None
                quarterly_records.append(
                    {
                        "label": f"{y}.4Q",
                        "year": y,
                        "quarter": 4,
                        "reprt_code": "11011",
                        "fs_div": p4["meta"]["fs_div"],
                        "flow": q4_flow,
                        "bs": dict(p4["standalone"]),
                    }
                )

    quarterly_records.sort(key=lambda x: (x["year"], x["quarter"]))
    annual_records.sort(key=lambda x: x["year"])

    # 3) 최신 보고서 기준 TTM(최근 4개 분기 합산) 오차 방지 공식 적용
    latest_key = max(periods.keys(), key=lambda k: (k[0], REPRT_ORDER[k[1]]))
    latest_y, latest_rc = latest_key
    latest_p = periods[latest_key]

    ttm_flow: dict[str, float | None] = {}
    ttm_method = ""
    if latest_rc == "11011":
        ttm_flow = dict(latest_p["cumulative"])
        ttm_method = f"{latest_y}년 사업보고서(연간)"
    else:
        prev_annual = periods.get((latest_y - 1, "11011"))
        prev_same_q = periods.get((latest_y - 1, latest_rc))
        if prev_annual and prev_same_q:
            ttm_method = f"{latest_y - 1}년 연간 + {latest_y}.{REPRT_TO_Q[latest_rc]}Q 누적 - {latest_y - 1}.{REPRT_TO_Q[latest_rc]}Q 누적"
            for k in FLOW_KEYS:
                v_ann = prev_annual["cumulative"].get(k)
                v_cur = latest_p["cumulative"].get(k)
                v_prv = prev_same_q["cumulative"].get(k)
                if v_ann is not None and v_cur is not None and v_prv is not None:
                    ttm_flow[k] = v_ann + v_cur - v_prv
                else:
                    ttm_flow[k] = None
        elif len(quarterly_records) >= 4:
            ttm_method = "최근 4개 단독 분기 합산 (폴백)"
            last4 = quarterly_records[-4:]
            for k in FLOW_KEYS:
                vals = [q["flow"].get(k) for q in last4]
                ttm_flow[k] = sum(vals) if all(v is not None for v in vals) else None

    # 4) 연간 지표 계산 (최근 3개년) + YoY 성장률
    annual_results: list[dict[str, Any]] = []
    for idx, rec in enumerate(annual_records):
        prev_eq = annual_records[idx - 1]["bs"].get("controlling_equity") if idx > 0 else None
        metrics = _compute_metrics_for_period(
            flow=rec["flow"],
            bs=rec["bs"],
            ttm_flow=rec["flow"],
            prev_eq=prev_eq,
            include_lease_in_debt=include_lease,
        )
        # YoY 성장률 계산
        yoy = {"revenue_yoy_pct": None, "op_yoy_pct": None, "ni_yoy_pct": None}
        if idx > 0:
            prev_flow = annual_records[idx - 1]["flow"]
            for fkey, ykey in [("revenue", "revenue_yoy_pct"), ("operating_income", "op_yoy_pct"), ("net_income_controlling", "ni_yoy_pct")]:
                cur_v = rec["flow"].get(fkey)
                prv_v = prev_flow.get(fkey)
                if cur_v is not None and prv_v is not None and prv_v > 0:
                    yoy[ykey] = round(((cur_v - prv_v) / prv_v) * 100.0, 2)
        metrics["growth"] = yoy
        annual_results.append(
            {
                "label": rec["label"],
                "year": rec["year"],
                "fs_div": rec["fs_div"],
                **metrics,
            }
        )

    # 5) 분기 지표 계산 (최근 4개 분기) + YoY / QoQ 성장률
    q_by_yq = {(q["year"], q["quarter"]): q for q in quarterly_records}
    quarterly_results: list[dict[str, Any]] = []
    for idx, rec in enumerate(quarterly_records):
        # 해당 분기 시점의 TTM (최근 4분기 합산) 계산
        if idx >= 3:
            win4 = quarterly_records[idx - 3 : idx + 1]
            q_ttm: dict[str, float | None] = {}
            for k in FLOW_KEYS:
                vals = [q["flow"].get(k) for q in win4]
                q_ttm[k] = sum(vals) if all(v is not None for v in vals) else None
        else:
            q_ttm = None

        prev_y_q = q_by_yq.get((rec["year"] - 1, rec["quarter"]))
        prev_eq = prev_y_q["bs"].get("controlling_equity") if prev_y_q else None

        metrics = _compute_metrics_for_period(
            flow=rec["flow"],
            bs=rec["bs"],
            ttm_flow=q_ttm,
            prev_eq=prev_eq,
            include_lease_in_debt=include_lease,
        )

        # YoY / QoQ 계산
        prev_q = quarterly_records[idx - 1] if idx > 0 else None
        growth: dict[str, float | None] = {
            "revenue_yoy_pct": None,
            "op_yoy_pct": None,
            "revenue_qoq_pct": None,
            "op_qoq_pct": None,
            "receivables_yoy_pct": None,
            "inventory_yoy_pct": None,
            "rec_vs_rev_gap_pp": None,
            "inv_vs_rev_gap_pp": None,
        }
        if prev_y_q:
            for fkey, gkey in [("revenue", "revenue_yoy_pct"), ("operating_income", "op_yoy_pct")]:
                cv, pv = rec["flow"].get(fkey), prev_y_q["flow"].get(fkey)
                if cv is not None and pv is not None and pv > 0:
                    growth[gkey] = round(((cv - pv) / pv) * 100.0, 2)
            for bkey, gkey in [("receivables", "receivables_yoy_pct"), ("inventory", "inventory_yoy_pct")]:
                cv, pv = rec["bs"].get(bkey), prev_y_q["bs"].get(bkey)
                if cv is not None and pv is not None and pv > 0:
                    growth[gkey] = round(((cv - pv) / pv) * 100.0, 2)
            if growth["revenue_yoy_pct"] is not None and growth["receivables_yoy_pct"] is not None:
                growth["rec_vs_rev_gap_pp"] = round(growth["receivables_yoy_pct"] - growth["revenue_yoy_pct"], 2)
            if growth["revenue_yoy_pct"] is not None and growth["inventory_yoy_pct"] is not None:
                growth["inv_vs_rev_gap_pp"] = round(growth["inventory_yoy_pct"] - growth["revenue_yoy_pct"], 2)

        if prev_q:
            for fkey, gkey in [("revenue", "revenue_qoq_pct"), ("operating_income", "op_qoq_pct")]:
                cv, pv = rec["flow"].get(fkey), prev_q["flow"].get(fkey)
                if cv is not None and pv is not None and pv > 0:
                    growth[gkey] = round(((cv - pv) / pv) * 100.0, 2)

        metrics["growth"] = growth
        quarterly_results.append(
            {
                "label": rec["label"],
                "year": rec["year"],
                "quarter": rec["quarter"],
                "fs_div": rec["fs_div"],
                **metrics,
            }
        )

    # 6) 최신 시점 TTM 종합 지표
    prev_y_same_p = periods.get((latest_y - 1, latest_rc))
    prev_y_eq = prev_y_same_p["standalone"].get("controlling_equity") if prev_y_same_p else None
    ttm_metrics = _compute_metrics_for_period(
        flow=ttm_flow,
        bs=latest_p["standalone"],
        ttm_flow=ttm_flow,
        prev_eq=prev_y_eq,
        include_lease_in_debt=include_lease,
    )

    latest_label = f"{latest_y}.{REPRT_TO_Q[latest_rc]}Q" if latest_rc != "11011" else f"{latest_y}.4Q(연간)"

    summary = {
        "ticker": ticker,
        "corp_name": corp_name,
        "latest_period": latest_label,
        "latest_fs_div": latest_p["meta"]["fs_div"],
        "fs_basis_changed": fs_basis_changed,
        "include_lease_in_debt": include_lease,
        "ttm_method": ttm_method,
        "unmapped_accounts": sorted(all_unmapped),
        "ttm": ttm_metrics,
        "annual": annual_results[-3:],
        "quarterly": quarterly_results[-4:],
    }

    out_path = PROCESSED_DIR / f"{ticker}_financials.json"
    _save_json(out_path, summary)
    return summary


def print_financial_verification(summary: dict[str, Any]) -> None:
    """터미널에 DART 수치 대조용 [검증 요약] 표를 깔끔하게 출력한다."""
    def fmt(val: Any, suffix: str = "") -> str:
        return f"{val}{suffix}" if val is not None else "N/A"

    print("\n" + "=" * 78)
    print(
        f" [재무 검증 요약] {summary['corp_name']} ({summary['ticker']}) | "
        f"최신 기준: {summary['latest_period']} ({summary['latest_fs_div']})"
    )
    print(f" TTM 산출 방식: {summary['ttm_method']}")
    if summary["fs_basis_changed"]:
        print(" [주의] 수집 기간 중 연결(CFS) ↔ 별도(OFS) 기준 전환이 감지되었습니다.")
    print("=" * 78)

    print("\n[1] 최근 3개년 연간 실적 (단위: 억원 / %)")
    header = f"{'기간':<10} {'매출액':>9} {'영업이익':>9} {'GPM(%)':>8} {'OPM(%)':>8} {'OCF':>9} {'FCF':>9} {'부채비율':>9}"
    print(header)
    print("-" * len(header))
    for a in summary["annual"]:
        am, ra = a["amounts_eok"], a["ratios"]
        print(
            f"{a['label']:<10} {fmt(am['revenue']):>9} {fmt(am['operating_income']):>9} "
            f"{fmt(ra['gpm_pct']):>8} {fmt(ra['opm_pct']):>8} "
            f"{fmt(am['ocf']):>9} {fmt(am['fcf']):>9} {fmt(ra['debt_ratio_pct']):>9}"
        )

    print("\n[2] 최근 4개 분기 단독 실적 (단위: 억원 / % / 일)")
    q_header = f"{'분기':<10} {'매출액':>9} {'영업이익':>9} {'OPM(%)':>8} {'OCF':>9} {'FCF':>9} {'CCC(일)':>9}"
    print(q_header)
    print("-" * len(q_header))
    for q in summary["quarterly"]:
        am, ra = q["amounts_eok"], q["ratios"]
        print(
            f"{q['label']:<10} {fmt(am['revenue']):>9} {fmt(am['operating_income']):>9} "
            f"{fmt(ra['opm_pct']):>8} {fmt(am['ocf']):>9} "
            f"{fmt(am['fcf']):>9} {fmt(ra['ccc_days']):>9}"
        )

    ttm_am = summary["ttm"]["amounts_eok"]
    ttm_ra = summary["ttm"]["ratios"]
    print(f"\n[3] 최신 TTM(최근 4분기 합산) 핵심 지표 ({summary['latest_period']} 기준)")
    print(
        f"  - TTM 매출액: {fmt(ttm_am['revenue'], '억원')} | TTM 영업이익: {fmt(ttm_am['operating_income'], '억원')} "
        f"(GPM {fmt(ttm_ra['gpm_pct'], '%')} / OPM {fmt(ttm_ra['opm_pct'], '%')})"
    )
    print(
        f"  - TTM OCF: {fmt(ttm_am['ocf'], '억원')} | TTM CAPEX: {fmt(ttm_am['capex'], '억원')} | "
        f"TTM FCF: {fmt(ttm_am['fcf'], '억원')} (OCF/영업이익: {fmt(ttm_ra['ocf_to_op_pct'], '%')})"
    )
    print(
        f"  - 운전자본 회전일수: DSO {fmt(ttm_ra['dso_days'], '일')} + DIO {fmt(ttm_ra['dio_days'], '일')} "
        f"- DPO {fmt(ttm_ra['dpo_days'], '일')} = CCC {fmt(ttm_ra['ccc_days'], '일')}"
    )
    print(
        f"  - 재무안정성: 부채비율 {fmt(ttm_ra['debt_ratio_pct'], '%')} | 유동비율 {fmt(ttm_ra['current_ratio_pct'], '%')} | "
        f"순차입금 {fmt(ttm_am['net_debt'], '억원')} | ROE {fmt(ttm_ra['roe_pct'], '%')}"
    )

    if summary["unmapped_accounts"]:
        print(f"\n[참고] 일부 보고서에서 매핑되지 않은 계정 키 (config/account_mapping.json 확인용):")
        print(f"  -> {', '.join(summary['unmapped_accounts'])}")
    print("=" * 78)


if __name__ == "__main__":
    target_ticker = sys.argv[1] if len(sys.argv) > 1 else "257720"
    res = calculate_company_financials(target_ticker)
    print_financial_verification(res)
