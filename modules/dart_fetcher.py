"""
모듈 1: OpenDART 재무제표 원본(Raw) 및 분기보고서 주석 수집기 (modules/dart_fetcher.py)

주요 기능:
1. OpenDART 전체 기업 고유번호(corp_code) 매핑 다운로드 및 로컬 캐싱 (data/raw/corp_codes.json)
2. 정기공시(사업/반기/분기보고서) 목록 조회 후 최근 3개년+분기 전체 재무제표(fnlttSinglAcntAll) 원본 JSON 저장
   - 연결재무제표(CFS) 우선 조회, 없을 시 별도재무제표(OFS) 폴백
3. 최신 보고서 및 직전 분기 보고서의 원문(document.xml) 다운로드 및 캐싱
4. 연결재무제표 주석 구간 분리 + <table> 태그의 Markdown 표 구조 보존 변환 + 업종·공통 포렌식 주석 추출
"""

from __future__ import annotations

import io
import json
import os
import re
import sys
import time
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any
import xml.etree.ElementTree as ET

import requests
from bs4 import BeautifulSoup, Tag
from dotenv import load_dotenv

# Windows 터미널 한글 출력 깨짐 방지
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"
RAW_DIR = PROJECT_ROOT / "data" / "raw"

DART_BASE_URL = "https://opendart.fss.or.kr/api"

# OpenDART 보고서 코드 매핑
REPRT_CODE_MAP = {
    "1분기보고서": "11013",
    "반기보고서": "11012",
    "3분기보고서": "11014",
    "사업보고서": "11011",
}
REPRT_ORDER = {"11013": 1, "11012": 2, "11014": 3, "11011": 4}
REPRT_LABEL = {"11013": "1Q", "11012": "2Q", "11014": "3Q", "11011": "4Q(연간)"}


def _get_dart_api_key() -> str:
    load_dotenv(dotenv_path=PROJECT_ROOT / ".env", encoding="utf-8-sig")
    api_key = os.getenv("DART_API_KEY", "").strip()
    if not api_key or "붙여넣기" in api_key or "your_" in api_key:
        raise ValueError("DART_API_KEY가 .env 파일에 올바르게 설정되어 있지 않습니다.")
    return api_key


def _load_json(path: Path) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def get_corp_code_map(api_key: str, refresh: bool = False) -> dict[str, dict[str, str]]:
    """OpenDART corpCode.xml을 내려받아 {종목코드(6자리): {corp_code, corp_name}} 매핑을 캐싱한다."""
    cache_path = RAW_DIR / "corp_codes.json"
    if cache_path.exists() and not refresh:
        return _load_json(cache_path)

    print("[DART] 전체 기업 고유번호(corpCode.xml) 다운로드 중...")
    resp = requests.get(
        f"{DART_BASE_URL}/corpCode.xml",
        params={"crtfc_key": api_key},
        timeout=30,
    )
    resp.raise_for_status()

    corp_map: dict[str, dict[str, str]] = {}
    with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
        xml_name = zf.namelist()[0]
        with zf.open(xml_name) as xf:
            tree = ET.parse(xf)
            root = tree.getroot()
            for item in root.findall("list"):
                stock_code = (item.findtext("stock_code") or "").strip()
                corp_code = (item.findtext("corp_code") or "").strip()
                corp_name = (item.findtext("corp_name") or "").strip()
                if stock_code:
                    corp_map[stock_code] = {
                        "corp_code": corp_code,
                        "corp_name": corp_name,
                    }

    _save_json(cache_path, corp_map)
    print(f"[DART] 고유번호 캐시 저장 완료 ({len(corp_map):,}개 상장사) -> {cache_path}")
    return corp_map


def _parse_report_meta(report_nm: str) -> tuple[str, str] | None:
    """공시 제목(예: '분기보고서 (2026.09)', '[기재정정]사업보고서 (2025.12)')에서 연도와 보고서 코드를 추출."""
    # 보고서 유형 판별
    reprt_code = None
    if "사업보고서" in report_nm:
        reprt_code = "11011"
    elif "반기보고서" in report_nm:
        reprt_code = "11012"
    elif "분기보고서" in report_nm:
        # 괄호 안의 기준 월로 1분기(03) vs 3분기(09) 판별
        m_ym = re.search(r"\((\d{4})\.(\d{2})\)", report_nm)
        if not m_ym:
            return None
        month = int(m_ym.group(2))
        if month in (1, 2, 3):
            reprt_code = "11013"
        elif month in (7, 8, 9):
            reprt_code = "11014"
        else:
            # 비12월 결산 법인 등 예외 대비
            reprt_code = "11013" if month <= 5 else "11014"
    else:
        return None

    m_year = re.search(r"\((\d{4})\.\d{2}\)", report_nm)
    if not m_year:
        return None
    return m_year.group(1), reprt_code


def fetch_regular_filings(
    api_key: str,
    corp_code: str,
    years_back: int = 4,
) -> list[dict[str, Any]]:
    """최근 N년간 정기공시(사업/반기/분기보고서) 목록을 조회하고 (연도, 보고서코드)별 최신 정정본 1건씩 반환."""
    now_year = datetime.now().year
    bgn_de = f"{now_year - years_back}0101"
    end_de = datetime.now().strftime("%Y%m%d")

    resp = requests.get(
        f"{DART_BASE_URL}/list.json",
        params={
            "crtfc_key": api_key,
            "corp_code": corp_code,
            "bgn_de": bgn_de,
            "end_de": end_de,
            "pblntf_ty": "A",  # 정기공시
            "page_count": 100,
        },
        timeout=20,
    )
    resp.raise_for_status()
    data = resp.json()
    if data.get("status") != "000":
        raise RuntimeError(f"정기공시 목록 조회 실패: {data.get('status')} / {data.get('message')}")

    # DART list.json은 최신 접수순으로 정렬되어 반환되므로, 동일 (year, reprt_code) 중 첫 번째(최신 정정본)를 유지
    latest_by_period: dict[tuple[str, str], dict[str, Any]] = {}
    for item in data.get("list", []):
        report_nm = item.get("report_nm", "")
        parsed = _parse_report_meta(report_nm)
        if not parsed:
            continue
        year, reprt_code = parsed
        key = (year, reprt_code)
        if key not in latest_by_period:
            latest_by_period[key] = {
                "bsns_year": year,
                "reprt_code": reprt_code,
                "rcept_no": item.get("rcept_no", ""),
                "rcept_dt": item.get("rcept_dt", ""),
                "report_nm": report_nm,
            }

    filings = sorted(
        latest_by_period.values(),
        key=lambda x: (int(x["bsns_year"]), REPRT_ORDER.get(x["reprt_code"], 0)),
        reverse=True,
    )
    return filings


def fetch_financial_statement_raw(
    api_key: str,
    ticker: str,
    corp_code: str,
    filing: dict[str, Any],
    refresh: bool = False,
) -> dict[str, Any] | None:
    """단일 보고서의 전체 재무제표(fnlttSinglAcntAll) 원본 JSON을 수집해 data/raw/{ticker}/에 통째로 저장."""
    year = filing["bsns_year"]
    reprt_code = filing["reprt_code"]
    out_path = RAW_DIR / ticker / f"dart_fs_{year}_{reprt_code}.json"

    if out_path.exists() and not refresh:
        return _load_json(out_path)

    # 연결(CFS) 우선 시도, 데이터 없음(013) 시 별도(OFS) 폴백
    chosen_fs_div = None
    raw_payload = None
    for fs_div in ("CFS", "OFS"):
        resp = requests.get(
            f"{DART_BASE_URL}/fnlttSinglAcntAll.json",
            params={
                "crtfc_key": api_key,
                "corp_code": corp_code,
                "bsns_year": year,
                "reprt_code": reprt_code,
                "fs_div": fs_div,
            },
            timeout=25,
        )
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("status") == "000" and payload.get("list"):
            chosen_fs_div = fs_div
            raw_payload = payload
            break
        time.sleep(0.25)

    if not raw_payload or not chosen_fs_div:
        print(f"  [경고] {year}년 {REPRT_LABEL.get(reprt_code, reprt_code)} 재무제표 데이터 없음 (스킵)")
        return None

    wrapped = {
        "meta": {
            "ticker": ticker,
            "corp_code": corp_code,
            "bsns_year": year,
            "reprt_code": reprt_code,
            "fs_div": chosen_fs_div,
            "rcept_no": filing.get("rcept_no", ""),
            "rcept_dt": filing.get("rcept_dt", ""),
            "report_nm": filing.get("report_nm", ""),
            "fetched_at": datetime.now().isoformat(timespec="seconds"),
        },
        "raw": raw_payload,
    }
    _save_json(out_path, wrapped)
    print(
        f"  [저장] {year}년 {REPRT_LABEL.get(reprt_code, reprt_code)} ({chosen_fs_div}, "
        f"{len(raw_payload['list'])}개 계정) -> {out_path.name}"
    )
    return wrapped


def _decode_xml_bytes(raw_bytes: bytes) -> str:
    """DART document.xml의 인코딩(UTF-8, EUC-KR, CP949)을 안전하게 디코딩."""
    for enc in ("utf-8", "cp949", "euc-kr"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def download_document_xml(
    api_key: str,
    ticker: str,
    filing: dict[str, Any],
    refresh: bool = False,
) -> Path | None:
    """공시 원문(document.xml ZIP)을 내려받아 가장 큰 본문 XML을 캐싱한다."""
    year = filing["bsns_year"]
    reprt_code = filing["reprt_code"]
    rcept_no = filing["rcept_no"]
    out_path = RAW_DIR / ticker / f"doc_{year}_{reprt_code}_{rcept_no}.xml"

    if out_path.exists() and not refresh:
        return out_path

    resp = requests.get(
        f"{DART_BASE_URL}/document.xml",
        params={"crtfc_key": api_key, "rcept_no": rcept_no},
        timeout=60,
    )
    resp.raise_for_status()

    # ZIP 파일이 아닌 오류 XML이 반환된 경우 방어
    if not resp.content.startswith(b"PK"):
        print(f"  [경고] {year}년 {REPRT_LABEL.get(reprt_code)} 원문 ZIP 다운로드 실패 (DART 응답 오류)")
        return None

    with zipfile.ZipFile(io.BytesIO(resp.content)) as zf:
        xml_files = [info for info in zf.infolist() if info.filename.lower().endswith(".xml")]
        if not xml_files:
            return None
        # 본문 보고서 XML은 보통 용량이 가장 크다
        main_info = max(xml_files, key=lambda x: x.file_size)
        xml_text = _decode_xml_bytes(zf.read(main_info.filename))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(xml_text)
    print(f"  [원문 저장] {year}년 {REPRT_LABEL.get(reprt_code)} ({len(xml_text):,}자) -> {out_path.name}")
    return out_path


def _table_to_markdown(table_tag: Tag) -> str:
    """HTML/XML <table> 태그를 행·열 구조가 보존된 Markdown 표로 변환한다 (DART 전용 TE/TU 태그 포함)."""
    rows: list[list[str]] = []
    for tr in table_tag.find_all("tr"):
        cells = tr.find_all(["th", "td", "te", "tu"])
        row_texts = []
        for cell in cells:
            text = re.sub(r"\s+", " ", cell.get_text(" ", strip=True))
            text = text.replace("|", "/")
            row_texts.append(text)
        if any(row_texts):
            rows.append(row_texts)

    if not rows:
        return ""

    max_cols = max(len(r) for r in rows)
    # 1열짜리 테두리 없는 레이아웃 테이블(설명 문구/제목)은 표 기호 없이 깔끔한 줄글로 반환
    border = str(table_tag.get("border", "")).strip()
    if max_cols == 1 and border == "0":
        return "\n" + "\n".join(r[0] for r in rows if r[0]) + "\n"

    normalized = [r + [""] * (max_cols - len(r)) for r in rows]

    lines = [
        "| " + " | ".join(normalized[0]) + " |",
        "| " + " | ".join(["---"] * max_cols) + " |",
    ]
    for r in normalized[1:]:
        lines.append("| " + " | ".join(r) + " |")
    return "\n" + "\n".join(lines) + "\n"


def _extract_notes_text_preserving_tables(xml_text: str, prefer_cfs: bool = True) -> str:
    """
    DART 보고서 XML에서 '연결재무제표 주석' 구간만 먼저 분리하고,
    <table> 태그는 Markdown 표로 보존한 평문 텍스트를 반환한다.
    """
    # 1) 연결재무제표 주석 섹션 범위 탐지 (별도 주석 및 본문 내 단순 인용 문구와 혼재 방지)
    section_text = xml_text
    if prefer_cfs:
        # 1순위: 공식 <TITLE> 태그 내부의 '연결재무제표 주석' 제목 (본문 내 "참고하시기 바랍니다" 오탐 방지)
        title_pat = re.compile(
            r"<TITLE[^>]*>[^<]*연결재무제표\s*(?:에\s*대한\s*)?주석[^<]*</TITLE>",
            re.IGNORECASE,
        )
        title_matches = list(title_pat.finditer(xml_text))
        start_idx = -1
        if title_matches:
            start_idx = title_matches[0].start()
        else:
            for pat in (r"연결재무제표\s*주석", r"연결재무제표에\s*대한\s*주석"):
                matches = list(re.finditer(pat, xml_text))
                if matches:
                    start_idx = matches[0].start()
                    break

        if start_idx != -1:
            tail = xml_text[start_idx:]
            # 별도 재무제표(<TITLE>4. 재무제표</TITLE> 또는 <TITLE>5. 재무제표 주석</TITLE>) 시작점에서 절단
            end_match = re.search(
                r"<TITLE[^>]*>[^<]*(?:4\.|5\.|Ⅳ\.|Ⅴ\.)\s*(?:별도)?재무제표(?:\s*주석)?\s*</TITLE>",
                tail[500:],
                re.IGNORECASE,
            )
            if end_match:
                section_text = tail[: 500 + end_match.start()]
            else:
                section_text = tail[:600000]  # 과도한 길이 방지

    # 2) BeautifulSoup으로 파싱하며 <table>을 Markdown 표로 치환
    soup = BeautifulSoup(section_text, "lxml")
    for table in soup.find_all("table"):
        md_table = _table_to_markdown(table)
        table.replace_with(soup.new_string(f"\n{md_table}\n"))

    plain = soup.get_text("\n")
    # 연속 빈 줄 정리
    plain = re.sub(r"\n{3,}", "\n\n", plain)
    return plain.strip()


def extract_forensic_notes(
    xml_path: Path,
    ticker: str,
    industry_key: str,
    filing: dict[str, Any],
    prefer_cfs: bool = True,
    refresh: bool = False,
) -> dict[str, Any]:
    """
    업종 특화 키워드 + 전 업종 공통 5대 포렌식 키워드에 해당하는 주석 섹션을 추출해 JSON으로 저장.
    실패 시 예외로 중단하지 않고 오류 사유를 기록한다 (Graceful Degradation).
    """
    year = filing["bsns_year"]
    reprt_code = filing["reprt_code"]
    out_path = RAW_DIR / ticker / f"notes_{year}_{reprt_code}.json"

    if out_path.exists() and not refresh:
        return _load_json(out_path)

    result: dict[str, Any] = {
        "meta": {
            "ticker": ticker,
            "bsns_year": year,
            "reprt_code": reprt_code,
            "report_nm": filing.get("report_nm", ""),
            "rcept_dt": filing.get("rcept_dt", ""),
            "industry": industry_key,
            "prefer_cfs": prefer_cfs,
        },
        "matched_notes": {},
        "error": None,
    }

    try:
        rules = _load_json(CONFIG_DIR / "industry_rules.json")
        common_kw = rules.get("common_forensic_notes", {}).get("keywords", [])
        ind_kw = rules.get("industries", {}).get(industry_key, {}).get("note_keywords", [])
        all_keywords = list(dict.fromkeys(ind_kw + common_kw))

        with open(xml_path, "r", encoding="utf-8") as f:
            xml_text = f.read()

        notes_plain = _extract_notes_text_preserving_tables(xml_text, prefer_cfs=prefer_cfs)

        # 주석 번호 헤더 패턴(예: "7. 재고자산", "주석 7. 재고자산", "12. 차입금")으로 섹션 분리
        header_regex = re.compile(
            r"(?m)^(?:\s*(?:주석\s*)?(\d{1,2})\.\s*([^\n|]{2,45}))$"
        )
        matches = list(header_regex.finditer(notes_plain))

        sections: list[tuple[str, str]] = []
        for i, m in enumerate(matches):
            title = f"{m.group(1)}. {m.group(2).strip()}"
            start = m.start()
            end = matches[i + 1].start() if i + 1 < len(matches) else len(notes_plain)
            body = notes_plain[start:end].strip()
            if len(body) >= 30:
                sections.append((title, body))

        # 키워드와 일치하는 주석 섹션만 수집 (AI 토큰 한도 보호를 위해 섹션당 최대 4,500자)
        for title, body in sections:
            for kw in all_keywords:
                if kw in title:
                    if title not in result["matched_notes"]:
                        result["matched_notes"][title] = body[:4500]
                    break

        # 만약 제목 매칭이 너무 적으면(예: 특이한 목차 형식) 키워드 주변 문맥 폴백 추출
        if len(result["matched_notes"]) < 3:
            for kw in all_keywords:
                if any(kw in t for t in result["matched_notes"]):
                    continue
                idx = notes_plain.find(kw)
                if idx != -1:
                    snippet = notes_plain[max(0, idx - 200) : idx + 2500].strip()
                    result["matched_notes"][f"[키워드 매칭] {kw}"] = snippet

        _save_json(out_path, result)
        print(
            f"  [주석 추출] {year}년 {REPRT_LABEL.get(reprt_code)} -> "
            f"{len(result['matched_notes'])}개 핵심 주석 섹션 저장 완료"
        )
    except Exception as e:
        result["error"] = f"주석 추출 실패: {e}"
        _save_json(out_path, result)
        print(f"  [경고] {year}년 {REPRT_LABEL.get(reprt_code)} 주석 추출 오류: {e}")

    return result


def fetch_company_dart_data(
    ticker: str,
    industry_key: str = "distribution_export",
    refresh: bool = False,
) -> dict[str, Any]:
    """단일 종목의 OpenDART 재무제표 원본 + 최신/직전 분기 주석 쌍을 일괄 수집한다."""
    api_key = _get_dart_api_key()
    corp_map = get_corp_code_map(api_key, refresh=refresh)

    if ticker not in corp_map:
        raise ValueError(f"종목코드 '{ticker}'를 OpenDART 고유번호 목록에서 찾을 수 없습니다.")

    corp_info = corp_map[ticker]
    corp_code = corp_info["corp_code"]
    corp_name = corp_info["corp_name"]
    print(f"\n[DART] '{corp_name}' ({ticker}, 고유번호: {corp_code}) 데이터 수집 시작...")

    filings = fetch_regular_filings(api_key, corp_code, years_back=4)
    print(f"[DART] 최근 4년간 정기공시 {len(filings)}건 확인됨.")

    # 1) 재무제표 Raw 수집 (최대 최근 12개 보고서: 3개년 연간 + 분기 커버)
    saved_fs: list[dict[str, Any]] = []
    for filing in filings[:12]:
        fs_data = fetch_financial_statement_raw(api_key, ticker, corp_code, filing, refresh=refresh)
        if fs_data:
            saved_fs.append(fs_data)
        time.sleep(0.15)

    # 2) 최신 보고서 vs 직전 분기 보고서 원문 주석 추출 (2건)
    notes_pair: list[dict[str, Any]] = []
    prefer_cfs = saved_fs[0]["meta"]["fs_div"] == "CFS" if saved_fs else True
    for filing in filings[:2]:
        try:
            xml_path = download_document_xml(api_key, ticker, filing, refresh=refresh)
            if xml_path:
                notes = extract_forensic_notes(
                    xml_path=xml_path,
                    ticker=ticker,
                    industry_key=industry_key,
                    filing=filing,
                    prefer_cfs=prefer_cfs,
                    refresh=refresh,
                )
                notes_pair.append(notes)
        except Exception as e:
            print(f"  [경고] {filing['bsns_year']} {filing['reprt_code']} 원문 처리 실패: {e}")
            notes_pair.append({"meta": filing, "matched_notes": {}, "error": str(e)})
        time.sleep(0.25)

    return {
        "ticker": ticker,
        "corp_code": corp_code,
        "corp_name": corp_name,
        "filings_count": len(saved_fs),
        "notes_pair": notes_pair,
    }


if __name__ == "__main__":
    target_ticker = sys.argv[1] if len(sys.argv) > 1 else "257720"
    refresh_flag = "--refresh" in sys.argv
    watchlist = _load_json(CONFIG_DIR / "watchlist.json").get("watchlist", [])
    industry = "distribution_export"
    for item in watchlist:
        if item.get("ticker") == target_ticker:
            industry = item.get("industry", "distribution_export")
            break

    summary = fetch_company_dart_data(target_ticker, industry_key=industry, refresh=refresh_flag)
    print(
        f"\n[완료] {summary['corp_name']}({summary['ticker']}) "
        f"재무제표 {summary['filings_count']}건 / 주석 비교쌍 {len(summary['notes_pair'])}건 수집 완료."
    )
    for n in summary["notes_pair"]:
        m = n.get("meta", {})
        titles = list(n.get("matched_notes", {}).keys())
        print(f"  - {m.get('bsns_year')} {REPRT_LABEL.get(m.get('reprt_code', ''), '')}: {len(titles)}개 주석 ({titles[:5]})")
