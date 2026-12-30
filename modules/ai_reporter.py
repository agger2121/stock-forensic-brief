"""
모듈 5: AI 심층 브리핑 및 MD/HTML 리포트 생성기 (modules/ai_reporter.py)

주요 기능:
1. 모듈 1~4의 결과물(재무, 주석 비교쌍, 차트·수급·밸류에이션, 공시·뉴스, 업종 규칙)을
   단일 통합 스냅샷(data/processed/{ticker}_snapshot.json)으로 병합 저장
2. 신규 공식 SDK(google-genai)로 Gemini API 호출 (Markdown 본문만 생성해 토큰 절약)
   - 429 호출 제한 시 지수 백오프(10초 -> 30초 -> 60초) 최대 3회 재시도
   - 환각 방지 프롬프트(원문 주석 번호 인용 의무, 결측값 추측 금지, 과장 금지)
3. 파이썬(markdown + templates/report_template.html)으로 단독 실행 HTML 자동 렌더링
4. output/{ticker}_{name}_{YYYYMMDD}.md 및 .html 동시 저장
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import markdown
from dotenv import load_dotenv
from google import genai

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"
RAW_DIR = PROJECT_ROOT / "data" / "raw"
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"
TEMPLATES_DIR = PROJECT_ROOT / "templates"
OUTPUT_DIR = PROJECT_ROOT / "output"

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
REPRT_ORDER = {"11013": 1, "11012": 2, "11014": 3, "11011": 4}


def _load_json(path: Path) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def build_integrated_snapshot(ticker: str) -> dict[str, Any]:
    """모듈 1~4의 모든 산출물을 통합 스냅샷 JSON으로 결합해 저장한다."""
    watchlist = _load_json(CONFIG_DIR / "watchlist.json").get("watchlist", [])
    industry_rules_all = _load_json(CONFIG_DIR / "industry_rules.json")

    corp_name = ticker
    industry_key = "distribution_export"
    for item in watchlist:
        if item.get("ticker") == ticker:
            corp_name = item.get("name", ticker)
            industry_key = item.get("industry", "distribution_export")
            break

    fin_path = PROCESSED_DIR / f"{ticker}_financials.json"
    mkt_path = PROCESSED_DIR / f"{ticker}_market.json"
    news_path = PROCESSED_DIR / f"{ticker}_news.json"

    financials = _load_json(fin_path) if fin_path.exists() else {}
    market = _load_json(mkt_path) if mkt_path.exists() else {}
    news = _load_json(news_path) if news_path.exists() else {}

    # 최신 2개 분기 주석 파일 로드 (최신순 정렬)
    notes_files = list((RAW_DIR / ticker).glob("notes_*.json")) if (RAW_DIR / ticker).exists() else []
    notes_list = [_load_json(p) for p in notes_files]
    notes_list.sort(
        key=lambda x: (
            int(x.get("meta", {}).get("bsns_year", 0)),
            REPRT_ORDER.get(x.get("meta", {}).get("reprt_code", ""), 0),
        ),
        reverse=True,
    )
    notes_pair = notes_list[:2]

    industry_rule = industry_rules_all.get("industries", {}).get(industry_key, {})

    snapshot = {
        "meta": {
            "ticker": ticker,
            "corp_name": corp_name,
            "industry_key": industry_key,
            "industry_label": industry_rule.get("label", industry_key),
            "generated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "financial_period": financials.get("latest_period", "데이터 미확보"),
            "financial_fs_div": financials.get("latest_fs_div", "데이터 미확보"),
            "market_date": market.get("technical", {}).get("latest_trade_date")
            or market.get("flow", {}).get("latest_date")
            or datetime.now().strftime("%Y-%m-%d"),
        },
        "industry_focus_points": industry_rule.get("ai_focus_points", []),
        "financials": financials,
        "market": market,
        "news_and_disclosures": news,
        "notes_pair": notes_pair,
    }

    out_path = PROCESSED_DIR / f"{ticker}_snapshot.json"
    _save_json(out_path, snapshot)
    return snapshot


def _annotate_eok_in_note_text(text: str) -> str:
    """
    주석 원문 텍스트에서 '(단위 : 원 / 천원 / 백만원)'을 감지해,
    표(| ... |) 안의 큰 금액 옆에 파이썬이 정확히 계산한 '[XXX.X억원]'을 미리 병기한다.
    AI가 원·백만원 단위를 암산하다 자릿수 실수하는 문제를 원천 차단한다.
    """
    unit_divisor = None
    min_digits = 7
    if re.search(r"단위\s*[:：]\s*백만원", text):
        unit_divisor = 100.0
        min_digits = 2
    elif re.search(r"단위\s*[:：]\s*천원", text):
        unit_divisor = 100_000.0
        min_digits = 4
    elif re.search(r"단위\s*[:：]\s*원", text):
        unit_divisor = 100_000_000.0
        min_digits = 7

    if unit_divisor is None:
        return text

    # 표 행(| ... |) 내부의 콤마 포함 정수 또는 괄호 음수 예: (1,369,228,854) / 365,797,069,511
    num_pattern = re.compile(r"(?<=\|\s)(\(?\d{1,3}(?:,\d{3})+\)?)(?=\s*\|)")

    def _repl(m: re.Match[str]) -> str:
        raw_tok = m.group(1)
        is_neg = raw_tok.startswith("(") and raw_tok.endswith(")")
        digits = raw_tok.strip("()").replace(",", "")
        if len(digits) < min_digits:
            return raw_tok
        try:
            val = float(digits)
            if is_neg:
                val = -val
            eok = round(val / unit_divisor, 1)
            return f"{raw_tok} [{eok:,.1f}억원]"
        except ValueError:
            return raw_tok

    annotated_lines = []
    for line in text.splitlines():
        if line.startswith("|") and "---" not in line:
            annotated_lines.append(num_pattern.sub(_repl, line))
        else:
            annotated_lines.append(line)
    return "\n".join(annotated_lines)


def _preprocess_notes_pair(notes_pair: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """원본(Raw)을 건드리지 않고 AI 전달용 주석 복사본에만 억원 환산 주석을 덧붙인다."""
    processed = []
    for note_doc in notes_pair:
        new_doc = {
            "meta": note_doc.get("meta", {}),
            "error": note_doc.get("error"),
            "matched_notes": {
                title: _annotate_eok_in_note_text(body)
                for title, body in note_doc.get("matched_notes", {}).items()
            },
        }
        processed.append(new_doc)
    return processed


def _build_prompt(snapshot: dict[str, Any]) -> str:
    """PRD 환각 방지 규칙과 고정 6단 목차를 강제하는 프롬프트를 구성한다."""
    meta = snapshot["meta"]
    focus_points = "\n".join(f"  - {pt}" for pt in snapshot.get("industry_focus_points", []))

    # AI에 넘길 데이터에서 불필요한 원 단위 raw_won 중복을 줄여 토큰 효율화 + 주석 억원 사전환산 적용
    payload = {
        "meta": meta,
        "financials": {
            k: v
            for k, v in snapshot.get("financials", {}).items()
            if k in ("latest_period", "latest_fs_div", "fs_basis_changed", "ttm_method", "unmapped_accounts", "ttm", "annual", "quarterly")
        },
        "market": snapshot.get("market", {}),
        "news_and_disclosures": {
            "disclosures_3m": snapshot.get("news_and_disclosures", {}).get("disclosures_3m", [])[:10],
            "news_30d": snapshot.get("news_and_disclosures", {}).get("news_30d", [])[:12],
        },
        "notes_pair": _preprocess_notes_pair(snapshot.get("notes_pair", [])),
    }

    data_json = json.dumps(payload, ensure_ascii=False)

    return f"""당신은 보수적인 포렌식 회계사 겸 중장기 펀더멘털 애널리스트입니다.
아래 제공된 `{meta['corp_name']} ({meta['ticker']})`의 정량 재무 데이터, 직전 분기 vs 최신 분기 원문 주석, 차트·수급 데이터, 공시·뉴스를 교차 분석하여 **한국어 Markdown 심층 리포트**를 작성하세요.

[필수 제약 규칙 — 환각 방지]
1. **숫자 변조·암산 금지**: 제공된 JSON의 파이썬 계산 수치(억원, %, 배, 일)와 주석 표 안에 파이썬이 미리 환산해 둔 `[XXX.X억원]` 값을 그대로 인용하세요. 절대 직접 암산으로 자릿수를 바꾸거나 지어내지 마세요.
2. **원문 출처 인용 의무**: 재무제표 주석(3번 섹션)에서 지적하는 모든 항목 옆에 반드시 원문 출처(예: `2026년 3분기 보고서 주석 9. 재고자산`)와 정확한 금액(억원 환산, 소수점 1자리) 또는 비율(%)을 함께 적으세요.
3. **과장·지어내기 금지**: 직전 분기 대비 눈에 띄는 변화나 리스크가 없는 항목은 억지로 위험 요소를 만들지 말고 `특이사항 없음`으로 기재하세요.
4. **결측값 존중**: `null`이거나 수집 실패로 표시된 항목(예: `ev_ebitda: null`)은 절대 추측하지 말고 `"데이터 미확보"`로 표기하세요.
5. **교차 분석 필수**: 펀더멘털(실적·주석) 방향성과 시장 반응(주가·차트·외국인/기관 수급)이 일치하는지, 괴리(엇박자)가 발생하고 있는지 반드시 해석하세요.
6. **출력 형식**: 순수 Markdown 본문만 출력하세요 (코드 블록 ```markdown 으로 감싸지 마세요). HTML 태그는 쓰지 마세요. 모든 Markdown 표(`| ... |`)의 바로 위와 아래에는 반드시 빈 줄을 1줄씩 넣고, 표 행 앞에 들여쓰기를 하지 마세요.

[업종 특화 집중 점검 포인트 ({meta['industry_label']})]
{focus_points}

[고정 6단 목차 — 반드시 아래 제목과 순서를 그대로 따를 것]

## 1. 핵심 요약 (Executive Summary)
- **3줄 투자 요약** (글머리 기호 3개)
- **4대 축 신호등 표**: 컬럼은 `| 분석 축 | 신호등 | 핵심 근거 |`로 작성하고, 신호등 칸에는 반드시 `🟢 양호`, `🟡 주의`, `🔴 위험` 중 하나를 사용하세요.
  - 4대 축: `펀더멘털 성장성`, `재무·현금흐름 건전성`, `차트 추세`, `수급 흐름`

## 2. 정량 재무 및 밸류에이션 팩트 시트
- **최근 3개년 연간 실적 표** (매출액, 영업이익, GPM, OPM, OCF, FCF, 부채비율)
- **최근 4개 분기 단독 실적 및 최신 TTM 표** (매출액, 영업이익, OPM, OCF, FCF, CCC)
- **밸류에이션 및 재무안정성 요약 표** (현재가, 시가총액, PER, PBR, ROE, EV/EBITDA, EV/EBIT, 순차입금, 배당수익률)
- 표 아래에 파이썬 계산 수치 기준 핵심 변화 2~3줄 정리

## 3. 재무제표 주석 포렌식 분석 (직전 분기 대비 변화)
### 3.1 업종 특화 점검 ({meta['industry_label']})
- 위 업종 특화 집중 점검 포인트별로 직전 분기 vs 최신 분기 원문 주석 표를 비교해 분석 (원문 주석 번호 + 금액/비율 필수 병기)
### 3.2 신규 주의 항목 (Red Flag 스캔)
- 우발부채·소송·보증, 차입금·CB 변동, 특수관계자 거래, 회계정책·추정 변경을 항목별로 스캔해 신규 추가·급변 사항을 기재 (특이 변동 없으면 `특이사항 없음`)

## 4. 차트 기술적 지표 및 투자자 수급 분석
- **차트 기술적 지표 요약 표** (이평선 배열, 20일/60일 이격도, 52주 위치, RSI(14), 볼린저밴드 위치·스퀴즈, MACD 상태, 거래량 배수, 최근 3개월 핵심 매물대)
- **투자자별 수급 요약 표** (5일/20일/60일 외국인·기관·개인 누적 순매수 억원, 연속 매매 일수, 20일 시총 대비 수급 강도)
- 차트와 수급이 시사하는 단기·중기 수급 해석

## 5. 최근 1~3개월 주요 공시 및 뉴스 이슈
- 펀더멘털과 주가에 실질적인 영향을 줄 핵심 공시 및 뉴스 3~5건을 날짜와 함께 요약하고 투자 관점의 시사점 정리

## 6. 종합 인사이트: 펀더멘털 vs 시장 반응 교차 점검
- **펀더멘털 vs 주가·수급 교차 해석** (일치 여부 및 괴리 원인 진단)
- **긍정 요인 3가지**
- **핵심 리스크 3가지**
- **다음 분기 보고서 발표 시 반드시 확인할 체크포인트 3가지**

---
[분석 대상 통합 데이터 JSON]
{data_json}
"""


def _call_gemini_with_backoff(prompt: str) -> str:
    """Gemini API(google-genai)를 호출하며 429 제한 시 10초->30초->60초 지수 백오프로 최대 3회 재시도."""
    load_dotenv(dotenv_path=PROJECT_ROOT / ".env", encoding="utf-8-sig")
    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key or "붙여넣기" in api_key or "your_" in api_key:
        raise ValueError("GEMINI_API_KEY가 .env 파일에 올바르게 설정되어 있지 않습니다.")

    model_name = os.getenv("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
    client = genai.Client(api_key=api_key)

    backoff_delays = [8, 20, 45]
    last_err: Exception | None = None

    for attempt in range(len(backoff_delays) + 1):
        try:
            print(f"[AI] Gemini ({model_name}) 심층 분석 리포트 생성 요청 중... (시도 {attempt + 1})")
            resp = client.models.generate_content(
                model=model_name,
                contents=prompt,
            )
            text = (resp.text or "").strip()
            # 혹시 AI가 전체를 ```markdown ... ``` 코드펜스로 감쌌을 경우 제거
            text = re.sub(r"^```(?:markdown|md)?\s*\n", "", text)
            text = re.sub(r"\n```\s*$", "", text)
            return text.strip()
        except Exception as e:
            last_err = e
            err_str = str(e)
            is_retryable = any(
                code in err_str for code in ("429", "RESOURCE_EXHAUSTED", "503", "UNAVAILABLE", "500")
            )
            if is_retryable and attempt < len(backoff_delays):
                wait_sec = backoff_delays[attempt]
                print(f"  [경고] Gemini 일시적 혼잡/제한 감지 -> {wait_sec}초 후 재시도합니다...")
                time.sleep(wait_sec)
                continue
            raise

    raise RuntimeError(f"Gemini API 호출 실패: {last_err}")


def _normalize_markdown_tables(md_text: str) -> str:
    """
    AI가 표(| ... |) 위아래에 빈 줄을 누락하거나 리스트 아래에 들여쓰기해
    Python-Markdown tables 파서가 표를 인식하지 못하는 현상을 원천 방지한다.
    """
    sep_pat = re.compile(r"^\s*\|?(?:\s*:?-{2,}:?\s*\|)+\s*:?-{2,}:?\s*\|?\s*$")
    lines = md_text.splitlines()
    out: list[str] = []
    in_table = False

    for i, line in enumerate(lines):
        stripped = line.strip()
        is_pipe_row = "|" in stripped and (stripped.startswith("|") or stripped.endswith("|") or stripped.count("|") >= 2)
        next_is_sep = (i + 1 < len(lines)) and bool(sep_pat.match(lines[i + 1]))

        if not in_table and is_pipe_row and next_is_sep:
            # 표 시작: 앞줄이 빈 줄이 아니면 빈 줄 강제 삽입
            if out and out[-1].strip() != "":
                out.append("")
            out.append(stripped)
            in_table = True
            continue

        if in_table:
            if is_pipe_row or sep_pat.match(stripped):
                out.append(stripped)
            else:
                # 표 종료: 표 바로 뒤에 빈 줄이 없으면 삽입
                if stripped != "":
                    out.append("")
                out.append(line)
                in_table = False
            continue

        out.append(line)

    return "\n".join(out)


def _render_html_from_markdown(
    md_text: str,
    title: str,
    subtitle: str,
    generated_at: str,
) -> str:
    """Markdown 본문을 Self-contained HTML 템플릿에 끼워 넣어 렌더링한다."""
    template_path = TEMPLATES_DIR / "report_template.html"
    with open(template_path, "r", encoding="utf-8") as f:
        template = f.read()

    normalized_md = _normalize_markdown_tables(md_text)
    body_html = markdown.markdown(
        normalized_md,
        extensions=["tables", "fenced_code", "nl2br"],
    )

    # 반응형 표 래퍼 감싸기
    body_html = body_html.replace("<table>", '<div class="table-wrap"><table>').replace(
        "</table>", "</table></div>"
    )

    # 신호등 이모지 텍스트를 스타일 배지로 변환
    body_html = re.sub(
        r"🟢\s*([가-힣a-zA-Z·/]+)",
        r'<span class="badge badge-green">🟢 \1</span>',
        body_html,
    )
    body_html = re.sub(
        r"🟡\s*([가-힣a-zA-Z·/]+)",
        r'<span class="badge badge-yellow">🟡 \1</span>',
        body_html,
    )
    body_html = re.sub(
        r"🔴\s*([가-힣a-zA-Z·/]+)",
        r'<span class="badge badge-red">🔴 \1</span>',
        body_html,
    )

    html = (
        template.replace("{{TITLE}}", title)
        .replace("{{SUBTITLE}}", subtitle)
        .replace("{{GENERATED_AT}}", generated_at)
        .replace("{{CONTENT_HTML}}", body_html)
    )
    return html


def generate_forensic_report(ticker: str) -> dict[str, str]:
    """통합 스냅샷 생성 -> Gemini 심층 분석 -> .md 및 .html 리포트 저장."""
    snapshot = build_integrated_snapshot(ticker)
    meta = snapshot["meta"]
    corp_name = meta["corp_name"]
    today_str = datetime.now().strftime("%Y%m%d")

    prompt = _build_prompt(snapshot)
    ai_md = _call_gemini_with_backoff(prompt)

    # 리포트 최상단 기준 시점 메타 헤더 고정 삽입
    subtitle = (
        f"데이터 기준 시점: 재무 {meta['financial_period']} ({meta['financial_fs_div']}) "
        f"| 주가·수급 {meta['market_date']} | 업종: {meta['industry_label']}"
    )
    full_md = (
        f"# {corp_name} ({ticker}) AI 포렌식 심층 분석 리포트\n\n"
        f"> **[{subtitle}]**  \n"
        f"> 생성일시: {meta['generated_at']}\n\n"
        f"{ai_md}\n"
    )

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    base_name = f"{ticker}_{corp_name}_{today_str}"
    md_path = OUTPUT_DIR / f"{base_name}.md"
    html_path = OUTPUT_DIR / f"{base_name}.html"

    with open(md_path, "w", encoding="utf-8") as f:
        f.write(full_md)

    full_html = _render_html_from_markdown(
        md_text=full_md,
        title=f"{corp_name} ({ticker}) AI 포렌식 심층 분석",
        subtitle=subtitle,
        generated_at=meta["generated_at"],
    )
    with open(html_path, "w", encoding="utf-8") as f:
        f.write(full_html)

    print(f"[리포트 생성 완료]\n  - Markdown: {md_path}\n  - HTML    : {html_path}")
    return {"md_path": str(md_path), "html_path": str(html_path)}


if __name__ == "__main__":
    target_ticker = sys.argv[1] if len(sys.argv) > 1 else "257720"
    generate_forensic_report(target_ticker)
