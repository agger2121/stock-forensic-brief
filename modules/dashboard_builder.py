"""
관심종목 종합 비교 대시보드 생성기 (modules/dashboard_builder.py)

주요 기능:
1. config/watchlist.json의 활성 종목 기준으로 data/processed/{ticker}_snapshot.json과
   output/ 폴더의 최신 AI 리포트(.md / .html)를 읽어온다.
2. 각 종목의 4대 축 신호등(펀더멘털·재무·차트·수급)과 핵심 지표(PER, ROE, OPM, RSI, 최근 5일 외국인 수급)를
   한 표로 비교하고, 각 종목 HTML 리포트로 바로 이동할 수 있는 output/index.html을 생성한다.
"""

from __future__ import annotations

import html
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = PROJECT_ROOT / "config"
PROCESSED_DIR = PROJECT_ROOT / "data" / "processed"
OUTPUT_DIR = PROJECT_ROOT / "output"

SIGNAL_AXES = [
    ("fundamental", "펀더멘털"),
    ("financial", "재무·현금"),
    ("chart", "차트 추세"),
    ("flow", "수급 흐름"),
]


def _load_json(path: Path) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def _find_latest_output_file(ticker: str, ext: str) -> Path | None:
    """output/ 폴더에서 특정 종목의 가장 최신 리포트 파일(.md 또는 .html)을 찾는다."""
    if not OUTPUT_DIR.exists():
        return None
    candidates = sorted(
        OUTPUT_DIR.glob(f"{ticker}_*{ext}"),
        key=lambda p: (p.name, p.stat().st_mtime),
        reverse=True,
    )
    return candidates[0] if candidates else None


def _parse_signals_from_markdown(md_path: Path | None) -> dict[str, dict[str, str]]:
    """
    AI 리포트(.md)의 '## 1. 핵심 요약' 내 '4대 축 신호등 표'에서만
    각 축의 신호등(🟢 양호 / 🟡 주의 / 🔴 위험)과 핵심 근거를 추출한다.
    """
    parsed: dict[str, dict[str, str]] = {}
    if not md_path or not md_path.exists():
        return parsed

    text = md_path.read_text(encoding="utf-8")
    axis_matchers = {
        "fundamental": ("펀더멘털", "성장성"),
        "financial": ("재무", "현금흐름"),
        "chart": ("차트", "추세"),
        "flow": ("수급", "흐름"),
    }

    for line in text.splitlines():
        stripped = line.strip()
        # 2번 섹션(정량 재무) 이후의 다른 표(예: 4번 수급 표 헤더)는 절대 읽지 않음
        if re.match(r"^##\s*2\.", stripped):
            break
        if not stripped.startswith("|") or "---" in stripped:
            continue
        cols = [c.strip() for c in stripped.strip("|").split("|")]
        if len(cols) < 2:
            continue
        axis_col, signal_col = cols[0], cols[1]
        reason_col = cols[2] if len(cols) >= 3 else ""

        # 실제 신호등 값(양호/주의/위험)이 없는 일반 표 헤더 행은 무시
        if "🟢" in signal_col or "양호" in signal_col:
            level, label = "green", "🟢 양호"
        elif "🟡" in signal_col or "주의" in signal_col:
            level, label = "yellow", "🟡 주의"
        elif "🔴" in signal_col or "위험" in signal_col:
            level, label = "red", "🔴 위험"
        else:
            continue

        for key, keywords in axis_matchers.items():
            if key in parsed:
                continue
            if any(kw in axis_col for kw in keywords):
                parsed[key] = {"level": level, "label": label, "reason": reason_col}
                break

    return parsed


def _collect_dashboard_rows() -> list[dict[str, Any]]:
    wl_path = CONFIG_DIR / "watchlist.json"
    if not wl_path.exists():
        return []
    items = [
        item for item in _load_json(wl_path).get("watchlist", [])
        if item.get("enabled", True)
    ]

    rows: list[dict[str, Any]] = []
    for item in items:
        ticker = item.get("ticker", "")
        snap_path = PROCESSED_DIR / f"{ticker}_snapshot.json"
        snap = _load_json(snap_path) if snap_path.exists() else {}

        meta = snap.get("meta", {})
        fin = snap.get("financials", {})
        mkt = snap.get("market", {})

        mkt_snap = mkt.get("snapshot", {})
        val = mkt.get("valuation", {})
        tech = mkt.get("technical", {})
        flow = mkt.get("flow", {})

        ttm_ratios = fin.get("ttm", {}).get("ratios", {})
        latest_q = fin.get("quarterly", [])[-1] if fin.get("quarterly") else {}
        q_ratios = latest_q.get("ratios", {})

        md_path = _find_latest_output_file(ticker, ".md")
        html_path = _find_latest_output_file(ticker, ".html")
        signals = _parse_signals_from_markdown(md_path)

        rows.append(
            {
                "ticker": ticker,
                "name": meta.get("corp_name") or item.get("name", ticker),
                "market": item.get("market", ""),
                "industry_label": meta.get("industry_label") or item.get("industry", ""),
                "financial_period": meta.get("financial_period", "-"),
                "market_date": meta.get("market_date", "-"),
                "current_price": mkt_snap.get("current_price"),
                "market_cap_eok": mkt_snap.get("market_cap_eok"),
                "per": val.get("per"),
                "pbr": val.get("pbr"),
                "roe": ttm_ratios.get("roe_pct"),
                "opm": ttm_ratios.get("opm_pct") if ttm_ratios.get("opm_pct") is not None else q_ratios.get("opm_pct"),
                "rsi": tech.get("rsi14", {}).get("value"),
                "rsi_status": tech.get("rsi14", {}).get("status", ""),
                "foreign_5d": flow.get("cumulative_net_eok", {}).get("5d", {}).get("foreign"),
                "inst_5d": flow.get("cumulative_net_eok", {}).get("5d", {}).get("institution"),
                "signals": signals,
                "html_filename": html_path.name if html_path else None,
                "has_snapshot": bool(snap),
            }
        )

    return rows


def _fmt_num(val: Any, suffix: str = "", signed: bool = False, decimals: int = 2) -> str:
    if val is None:
        return '<span class="muted">N/A</span>'
    try:
        num = float(val)
        fmt = f"{num:+,.{decimals}f}" if signed else f"{num:,.{decimals}f}"
        return f"{fmt}{suffix}"
    except (TypeError, ValueError):
        return html.escape(str(val))


def _render_badge(signal: dict[str, str] | None) -> str:
    if not signal:
        return '<span class="badge badge-none">-</span>'
    level = signal.get("level", "none")
    label = html.escape(signal.get("label", "-"))
    reason = html.escape(signal.get("reason", ""))
    cls = {
        "green": "badge-green",
        "yellow": "badge-yellow",
        "red": "badge-red",
    }.get(level, "badge-none")
    title_attr = f' title="{reason}"' if reason else ""
    return f'<span class="badge {cls}"{title_attr}>{label}</span>'


def _render_foreign_flow(val: Any, inst_val: Any) -> str:
    if val is None:
        return '<span class="muted">N/A</span>'
    num = float(val)
    cls = "flow-pos" if num > 0 else ("flow-neg" if num < 0 else "muted")
    inst_tip = f"5일 기관 순매수: {inst_val:+.1f}억원" if inst_val is not None else ""
    title_attr = f' title="{html.escape(inst_tip)}"' if inst_tip else ""
    return f'<span class="{cls}"{title_attr}>{num:+,.1f}억원</span>'


def build_dashboard() -> Path:
    """관심종목 비교 대시보드 output/index.html을 생성하고 경로를 반환한다."""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    rows = _collect_dashboard_rows()
    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    total_cnt = len(rows)
    report_cnt = sum(1 for r in rows if r["html_filename"])
    fund_green_cnt = sum(1 for r in rows if r["signals"].get("fundamental", {}).get("level") == "green")
    foreign_buy_cnt = sum(1 for r in rows if (r["foreign_5d"] or 0) > 0)

    table_rows_html: list[str] = []
    for r in rows:
        price_str = f"{r['current_price']:,}원" if r["current_price"] is not None else "N/A"
        cap_str = f"{r['market_cap_eok']:,.0f}억" if r["market_cap_eok"] is not None else "-"
        rsi_html = (
            f'{_fmt_num(r["rsi"], decimals=1)}<div class="sub">{html.escape(r["rsi_status"])}</div>'
            if r["rsi"] is not None
            else '<span class="muted">N/A</span>'
        )
        if r["html_filename"]:
            link_html = (
                f'<a class="btn-report" href="{html.escape(r["html_filename"])}">'
                f'리포트 보기 &rarr;</a>'
            )
        else:
            link_html = '<span class="muted">미생성</span>'

        table_rows_html.append(
            f"""
            <tr>
              <td class="col-stock">
                <div class="stock-name">{html.escape(r['name'])} <span class="ticker">{html.escape(r['ticker'])}</span></div>
                <div class="sub">{html.escape(r['industry_label'])} · 재무 {html.escape(r['financial_period'])}</div>
              </td>
              <td class="num">
                <div class="price">{price_str}</div>
                <div class="sub">시총 {cap_str}</div>
              </td>
              <td class="center">{_render_badge(r['signals'].get('fundamental'))}</td>
              <td class="center">{_render_badge(r['signals'].get('financial'))}</td>
              <td class="center">{_render_badge(r['signals'].get('chart'))}</td>
              <td class="center">{_render_badge(r['signals'].get('flow'))}</td>
              <td class="num">{_fmt_num(r['per'], '배')}</td>
              <td class="num">{_fmt_num(r['roe'], '%')}</td>
              <td class="num">{_fmt_num(r['opm'], '%')}</td>
              <td class="num">{rsi_html}</td>
              <td class="num">{_render_foreign_flow(r['foreign_5d'], r['inst_5d'])}</td>
              <td class="center">{link_html}</td>
            </tr>
            """
        )

    tbody_content = (
        "\n".join(table_rows_html)
        if table_rows_html
        else '<tr><td colspan="12" class="center muted" style="padding:36px;">등록된 활성 관심종목이 없습니다.</td></tr>'
    )

    page_html = f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>관심종목 AI 포렌식 대시보드 — stock-forensic-brief</title>
  <style>
    :root {{
      --bg: #f4f6f9;
      --paper: #ffffff;
      --ink: #1e293b;
      --muted: #64748b;
      --line: #e2e8f0;
      --accent: #0f4c81;
      --accent-soft: #eef5fc;
      --green-bg: #dcfce7;
      --green-ink: #166534;
      --yellow-bg: #fef9c3;
      --yellow-ink: #854d0e;
      --red-bg: #fee2e2;
      --red-ink: #991b1b;
    }}

    * {{ box-sizing: border-box; }}

    body {{
      margin: 0;
      padding: 28px 16px 64px;
      background: var(--bg);
      color: var(--ink);
      font-family: "Pretendard", "Malgun Gothic", "Apple SD Gothic Neo", -apple-system, BlinkMacSystemFont, sans-serif;
      line-height: 1.6;
      font-size: 14.5px;
    }}

    .container {{
      max-width: 1240px;
      margin: 0 auto;
      background: var(--paper);
      border: 1px solid var(--line);
      border-radius: 14px;
      box-shadow: 0 8px 28px rgba(15, 23, 42, 0.06);
      overflow: hidden;
    }}

    .header {{
      background: linear-gradient(135deg, #0f2942 0%, #15436b 100%);
      color: #ffffff;
      padding: 28px 34px;
    }}

    .eyebrow {{
      font-size: 12px;
      letter-spacing: 0.08em;
      text-transform: uppercase;
      color: #93c5fd;
      margin-bottom: 6px;
      font-weight: 600;
    }}

    .header h1 {{
      margin: 0 0 8px;
      font-size: 25px;
      font-weight: 700;
    }}

    .header .meta {{
      font-size: 13px;
      color: #cbd5e1;
    }}

    .main {{
      padding: 26px 34px 36px;
    }}

    .kpi-grid {{
      display: grid;
      grid-template-columns: repeat(4, minmax(0, 1fr));
      gap: 14px;
      margin-bottom: 24px;
    }}

    .kpi-card {{
      background: #f8fafc;
      border: 1px solid var(--line);
      border-radius: 10px;
      padding: 14px 18px;
    }}

    .kpi-label {{
      font-size: 12.5px;
      color: var(--muted);
      margin-bottom: 4px;
      font-weight: 600;
    }}

    .kpi-value {{
      font-size: 22px;
      font-weight: 700;
      color: #0f172a;
      font-variant-numeric: tabular-nums;
    }}

    .kpi-sub {{
      font-size: 12px;
      color: var(--muted);
      margin-top: 2px;
    }}

    .hint {{
      font-size: 12.5px;
      color: var(--muted);
      margin: 0 0 12px;
    }}

    .table-wrap {{
      width: 100%;
      overflow-x: auto;
      border: 1px solid var(--line);
      border-radius: 10px;
    }}

    table {{
      width: 100%;
      border-collapse: collapse;
      font-size: 13.5px;
    }}

    thead th {{
      background: #f1f5f9;
      color: #0f172a;
      font-weight: 700;
      padding: 11px 10px;
      border-bottom: 2px solid #cbd5e1;
      white-space: nowrap;
      text-align: left;
    }}

    thead th.center {{ text-align: center; }}
    thead th.num {{ text-align: right; }}

    tbody td {{
      padding: 12px 10px;
      border-bottom: 1px solid var(--line);
      vertical-align: middle;
      white-space: nowrap;
    }}

    tbody tr:nth-child(even) {{ background: #fafcff; }}
    tbody tr:hover {{ background: #f1f7fd; }}
    tbody tr:last-child td {{ border-bottom: none; }}

    .col-stock {{ min-width: 185px; }}
    .stock-name {{ font-weight: 700; font-size: 14.5px; color: #0f172a; }}
    .ticker {{ font-size: 12px; font-weight: 600; color: var(--muted); margin-left: 4px; }}
    .price {{ font-weight: 700; color: #0f172a; }}
    .sub {{ font-size: 11.5px; color: var(--muted); margin-top: 2px; }}

    .center {{ text-align: center; }}
    .num {{ text-align: right; font-variant-numeric: tabular-nums; }}
    .muted {{ color: var(--muted); }}

    .badge {{
      display: inline-block;
      padding: 3px 9px;
      border-radius: 999px;
      font-size: 12px;
      font-weight: 700;
      cursor: default;
    }}
    .badge-green {{ background: var(--green-bg); color: var(--green-ink); }}
    .badge-yellow {{ background: var(--yellow-bg); color: var(--yellow-ink); }}
    .badge-red {{ background: var(--red-bg); color: var(--red-ink); }}
    .badge-none {{ background: #f1f5f9; color: var(--muted); }}

    .flow-pos {{ color: #dc2626; font-weight: 700; }}
    .flow-neg {{ color: #2563eb; font-weight: 700; }}

    .btn-report {{
      display: inline-block;
      padding: 6px 12px;
      border-radius: 7px;
      background: var(--accent);
      color: #ffffff;
      text-decoration: none;
      font-size: 12.5px;
      font-weight: 600;
      transition: background 0.15s ease;
    }}
    .btn-report:hover {{ background: #0b375e; }}

    .footer {{
      padding: 16px 34px;
      background: #f8fafc;
      border-top: 1px solid var(--line);
      font-size: 12px;
      color: var(--muted);
      display: flex;
      justify-content: space-between;
      flex-wrap: wrap;
      gap: 8px;
    }}

    @media (max-width: 900px) {{
      .kpi-grid {{ grid-template-columns: repeat(2, minmax(0, 1fr)); }}
      .header, .main, .footer {{ padding-left: 18px; padding-right: 18px; }}
    }}
  </style>
</head>
<body>
  <div class="container">
    <header class="header">
      <div class="eyebrow">STOCK FORENSIC BRIEF · WATCHLIST DASHBOARD</div>
      <h1>관심종목 AI 포렌식 종합 대시보드</h1>
      <div class="meta">config/watchlist.json 활성 종목 기준 · 최근 갱신: {generated_at}</div>
    </header>

    <main class="main">
      <section class="kpi-grid">
        <div class="kpi-card">
          <div class="kpi-label">활성 관심종목</div>
          <div class="kpi-value">{total_cnt}개</div>
          <div class="kpi-sub">AI 리포트 연결 {report_cnt}개</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">펀더멘털 양호 (🟢)</div>
          <div class="kpi-value">{fund_green_cnt} / {total_cnt}</div>
          <div class="kpi-sub">최신 AI 신호등 기준</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">외국인 5일 순매수 우위</div>
          <div class="kpi-value">{foreign_buy_cnt} / {total_cnt}</div>
          <div class="kpi-sub">최근 5거래일 누적 추정</div>
        </div>
        <div class="kpi-card">
          <div class="kpi-label">기준 지표 안내</div>
          <div class="kpi-value" style="font-size:16px;padding-top:4px;">TTM · 14일 RSI</div>
          <div class="kpi-sub">ROE·OPM은 최근 4분기 합산</div>
        </div>
      </section>

      <p class="hint">※ 각 신호등 배지나 외국인 수급 수치에 마우스를 올리면 상세 근거를 확인할 수 있습니다. 오른쪽 <strong>리포트 보기</strong> 버튼을 누르면 종목별 심층 HTML 리포트로 바로 이동합니다.</p>

      <div class="table-wrap">
        <table>
          <thead>
            <tr>
              <th>종목 (업종)</th>
              <th class="num">현재가 / 시총</th>
              <th class="center">펀더멘털</th>
              <th class="center">재무·현금</th>
              <th class="center">차트 추세</th>
              <th class="center">수급 흐름</th>
              <th class="num">PER</th>
              <th class="num">ROE</th>
              <th class="num">OPM</th>
              <th class="num">RSI(14)</th>
              <th class="num">5일 외인수급</th>
              <th class="center">심층 리포트</th>
            </tr>
          </thead>
          <tbody>
            {tbody_content}
          </tbody>
        </table>
      </div>
    </main>

    <footer class="footer">
      <span>OpenDART 공시 · 네이버 증권 · yfinance 데이터를 파이썬으로 정량 계산하고 AI가 교차 분석한 종합 현황판입니다.</span>
      <span>최종 투자 판단의 책임은 투자자 본인에게 있습니다.</span>
    </footer>
  </div>
</body>
</html>
"""

    out_path = OUTPUT_DIR / "index.html"
    out_path.write_text(page_html, encoding="utf-8")
    print(f"[대시보드 생성 완료] {out_path} (총 {total_cnt}개 종목 반영)")
    return out_path


if __name__ == "__main__":
    build_dashboard()
