"""
텔레그램 주간 요약 알림 발송기 (modules/telegram_notifier.py)

주요 기능:
1. modules/dashboard_builder.py의 데이터를 재사용해 모든 활성 관심종목의
   4대 축 신호등(펀더멘털·재무·차트·수급)과 핵심 지표(PER, ROE, 5일 외인수급)를 요약한다.
2. GitHub Pages 배포 URL(DASHBOARD_URL 환경변수)이 있으면 클릭 가능한 대시보드 링크를 함께 첨부한다.
3. TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID가 미설정된 경우 오류로 중단하지 않고 안전하게 건너뛴다.

사용법:
  python modules/telegram_notifier.py            # 실제 텔레그램 전송
  python modules/telegram_notifier.py --dry-run  # 전송 없이 메시지 미리보기만 출력
"""

from __future__ import annotations

import argparse
import html
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from modules.dashboard_builder import _collect_dashboard_rows

TELEGRAM_API_BASE = "https://api.telegram.org"


def _mask_bot_token(text: str) -> str:
    return re.sub(r"bot[0-9A-Za-z:_-]+", "bot***", text)


def _signal_emoji(signals: dict[str, dict[str, str]], key: str) -> str:
    level = signals.get(key, {}).get("level", "none")
    return {"green": "🟢", "yellow": "🟡", "red": "🔴"}.get(level, "⚪")


def build_telegram_message(dashboard_url: str = "") -> str:
    """텔레그램 HTML parse_mode용 주간 포렌식 요약 메시지를 생성한다."""
    rows = _collect_dashboard_rows()
    today_str = datetime.now().strftime("%Y-%m-%d")

    lines: list[str] = [
        f"<b>📊 [Stock Forensic Brief] 관심종목 AI 분석 완료 ({today_str})</b>",
        f"총 <b>{len(rows)}개</b> 관심종목 업데이트",
        "",
    ]

    for r in rows:
        name = html.escape(str(r["name"]))
        ticker = html.escape(str(r["ticker"]))
        price = f"{r['current_price']:,}원" if r.get("current_price") is not None else "N/A"
        per = f"{r['per']:.2f}배" if r.get("per") is not None else "N/A"
        roe = f"{r['roe']:.1f}%" if r.get("roe") is not None else "N/A"
        f5d = f"{r['foreign_5d']:+.1f}억" if r.get("foreign_5d") is not None else "N/A"

        sigs = r.get("signals", {})
        sig_line = (
            f"펀더 {_signal_emoji(sigs, 'fundamental')} | "
            f"재무 {_signal_emoji(sigs, 'financial')} | "
            f"차트 {_signal_emoji(sigs, 'chart')} | "
            f"수급 {_signal_emoji(sigs, 'flow')}"
        )

        lines.append(f"<b>• {name} ({ticker})</b> — {price}")
        lines.append(f"  {sig_line}")
        lines.append(f"  PER {per} · ROE {roe} · 5일 외인 {f5d}")
        lines.append("")

    clean_url = dashboard_url.strip()
    if clean_url:
        safe_url = html.escape(clean_url, quote=True)
        lines.append(f'🌐 <a href="{safe_url}">종합 대시보드 바로 열기 (모바일 지원)</a>')
    else:
        lines.append("💡 로컬 output/index.html에서 전체 리포트를 확인하세요.")

    message = "\n".join(lines).strip()
    # 텔레그램 단일 메시지 최대 길이(4096자) 보호
    if len(message) > 3950:
        message = message[:3920] + "\n\n... (이하 대시보드에서 전체 확인)"
    return message


def send_telegram_summary(dry_run: bool = False) -> bool:
    """환경변수에서 텔레그램 키를 읽어 요약 알림을 발송한다."""
    load_dotenv(dotenv_path=PROJECT_ROOT / ".env", encoding="utf-8-sig")

    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    dashboard_url = os.getenv("DASHBOARD_URL", "").strip()

    message = build_telegram_message(dashboard_url=dashboard_url)

    if dry_run:
        print("=== [텔레그램 알림 미리보기 (--dry-run)] ===")
        print(message)
        print("============================================")
        return True

    if (
        not bot_token
        or not chat_id
        or "your_" in bot_token
        or "your_" in chat_id
    ):
        print("[텔레그램] TELEGRAM_BOT_TOKEN 또는 TELEGRAM_CHAT_ID가 설정되지 않아 알림 전송을 건너뜁니다.")
        return False

    endpoint = f"{TELEGRAM_API_BASE}/bot{bot_token}/sendMessage"
    payload = {
        "chat_id": chat_id,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }

    try:
        resp = requests.post(endpoint, json=payload, timeout=20)
        resp.raise_for_status()
        data = resp.json()
        if data.get("ok"):
            print("[텔레그램] 주간 요약 알림 전송 완료!")
            return True
        print(f"[텔레그램 경고] 응답 오류: {data.get('description', '알 수 없는 오류')}")
        return False
    except Exception as exc:
        print(f"[텔레그램 경고] 전송 실패 (파이프라인은 정상 유지): {_mask_bot_token(str(exc))}")
        return False


def main() -> None:
    parser = argparse.ArgumentParser(description="관심종목 AI 분석 결과 텔레그램 알림 발송기")
    parser.add_argument("--dry-run", action="store_true", help="실제 전송 없이 메시지 미리보기만 출력")
    args = parser.parse_args()
    send_telegram_summary(dry_run=args.dry_run)


if __name__ == "__main__":
    main()
