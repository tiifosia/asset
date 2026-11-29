"""Send daily MY ASSET summary or error notifications via Telegram Bot API."""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

PORTFOLIO_PATH = Path("public/data/portfolio.json")
KST = timezone(timedelta(hours=9))
PROVIDER_LABELS = {
    "gateio": "Gate.io",
    "toss": "토스증권",
    "kis": "한투 ISA",
}


def env_flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "y", "on"}


def format_kst_timestamp(raw_ts: str | None) -> str:
    if not raw_ts:
        return "-"
    cleaned = raw_ts.strip()
    for fmt in ("%Y-%m-%d %H:%M:%S UTC", "%Y-%m-%d %H:%M UTC"):
        try:
            dt = datetime.strptime(cleaned, fmt).replace(tzinfo=timezone.utc).astimezone(KST)
            return dt.strftime("%Y-%m-%d %H:%M KST")
        except ValueError:
            pass
    return cleaned


def fmt_krw_signed(val: float | int | None) -> str:
    if val is None:
        return "-"
    num = int(round(val))
    sign = "+" if num >= 0 else "-"
    return f"{sign}₩{abs(num):,}"


def build_message() -> tuple[str, bool]:
    is_test = env_flag("IS_TEST", default=False)
    outcomes = {
        "MDD": os.environ.get("FETCH_MDD_OUTCOME", "").strip(),
        "매크로": os.environ.get("FETCH_MACRO_OUTCOME", "").strip(),
        "포트폴리오": os.environ.get("FETCH_PORTFOLIO_OUTCOME", "").strip(),
        "커밋": os.environ.get("COMMIT_OUTCOME", "").strip(),
    }
    failed_steps = [label for label, state in outcomes.items() if state == "failure"]

    portfolio: dict[str, Any] = {}
    if PORTFOLIO_PATH.is_file():
        portfolio = json.loads(PORTFOLIO_PATH.read_text(encoding="utf-8"))

    providers = portfolio.get("providers") or {}
    failed_providers = [
        PROVIDER_LABELS.get(key, key)
        for key, info in providers.items()
        if isinstance(info, dict) and info.get("status") == "error"
    ]

    has_error = bool(failed_steps or failed_providers or not portfolio)
    header = "[MY ASSET 업데이트 오류]" if has_error else "[MY ASSET 업데이트 완료]"
    if is_test:
        header += " (테스트)"

    lines = [header]
    if portfolio:
        summary = portfolio.get("summary") or {}
        lines.append(f"- 기준 시각: {format_kst_timestamp(portfolio.get('updated_at'))}")

        total_krw = summary.get("total_krw")
        total_usd = summary.get("total_usd")
        if total_krw is not None and total_usd is not None:
            lines.append(f"- 총자산: ₩{int(round(total_krw)):,} (${float(total_usd):,.2f})")

        daily_krw = summary.get("daily_change_krw")
        daily_pct = summary.get("daily_change_pct")
        curr_dd = summary.get("current_drawdown")
        change_parts: list[str] = []
        if daily_krw is not None and daily_pct is not None:
            change_parts.append(f"전일 대비 {fmt_krw_signed(daily_krw)} ({float(daily_pct):+.2f}%)")
        if curr_dd is not None:
            change_parts.append(f"고점 대비 {float(curr_dd):.2f}%")
        if change_parts:
            lines.append("- " + " · ".join(change_parts))

        for key in ("gateio", "toss", "kis"):
            acct = summary.get(key) or {}
            krw = acct.get("total_krw")
            usd = acct.get("total_usd")
            if krw is not None and usd is not None:
                lines.append(f"  · {PROVIDER_LABELS[key]}: ₩{int(round(krw)):,} (${float(usd):,.2f})")

    if failed_steps:
        lines.append(f"- 실패 단계: {', '.join(failed_steps)}")
    if failed_providers:
        lines.append(f"- 연동 오류 계좌: {', '.join(failed_providers)}")
    if not portfolio:
        lines.append("- 안내: public/data/portfolio.json 파일을 찾지 못했습니다.")

    lines.append("https://tiifosia.github.io/asset/")
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    run_id = os.environ.get("GITHUB_RUN_ID", "").strip()
    if repo and run_id and has_error:
        lines.append(f"실행 로그: https://github.com/{repo}/actions/runs/{run_id}")

    return "\n".join(lines), has_error


def send_message(token: str, chat_id: str, text: str) -> None:
    payload = json.dumps({
        "chat_id": chat_id,
        "text": text,
        "disable_web_page_preview": True,
    }).encode("utf-8")
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendMessage",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        if resp.status != 200:
            raise RuntimeError(f"Telegram API returned HTTP {resp.status}")


def main() -> int:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("Telegram notification skipped (TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not set).")
        return 0

    text, has_error = build_message()
    try:
        send_message(token, chat_id, text)
        print(f"Sent Telegram notification (has_error={has_error}).")
    except Exception as exc:
        print(f"Warning: Telegram send failed ({exc}).", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
