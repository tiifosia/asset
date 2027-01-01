"""Send daily MY ASSET summary or error notifications via Telegram Bot API."""

from __future__ import annotations

import html
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

PORTFOLIO_PATH = Path("public/data/portfolio.json")
US_INDEX_SPECS = (
    ("S&P 500", Path("public/data/history/SP500.json")),
    ("나스닥 100", Path("public/data/history/NASDAQ100.json")),
)
KST = timezone(timedelta(hours=9))
NY_TZ = ZoneInfo("America/New_York")
PROVIDER_LABELS = {
    "toss": "토스증권",
    "gateio": "Gate.io",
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
            return dt.strftime("%Y.%m.%d %H:%M KST")
        except ValueError:
            pass
    return cleaned


def fmt_krw_signed(val: float | int | None) -> str:
    if val is None:
        return "-"
    num = int(round(val))
    sign = "+" if num >= 0 else "-"
    return f"{sign}₩{abs(num):,}"


def get_target_us_session_date(now_utc: datetime | None = None) -> str:
    """Return the NY date of the most recent completed US regular session window."""
    ref = now_utc or datetime.now(timezone.utc)
    now_ny = ref.astimezone(NY_TZ)
    session_date = now_ny.date() if now_ny.hour >= 16 else (now_ny.date() - timedelta(days=1))
    return session_date.strftime("%Y-%m-%d")


def load_us_index_snapshot(history_path: Path, target_date: str) -> tuple[float, float, float] | None:
    """Load (close, point_diff, pct_diff) from index daily history only if it closed on target_date."""
    if not history_path.is_file():
        return None
    try:
        payload = json.loads(history_path.read_text(encoding="utf-8"))
    except Exception:
        return None
    daily = payload.get("daily")
    if not isinstance(daily, list) or len(daily) < 2:
        return None
    last_row, prev_row = daily[-1], daily[-2]
    if not (isinstance(last_row, list) and isinstance(prev_row, list) and len(last_row) >= 5 and len(prev_row) >= 5):
        return None
    if str(last_row[0]) != target_date:
        return None
    close = float(last_row[4])
    prev_close = float(prev_row[4])
    if prev_close <= 0:
        return None
    diff = close - prev_close
    pct = (diff / prev_close) * 100.0
    return close, diff, pct


def build_us_market_section(now_utc: datetime | None = None) -> str | None:
    """Format S&P 500 and NASDAQ 100 closing summary when the target US session was a trading day."""
    target_date = get_target_us_session_date(now_utc)
    lines: list[str] = []
    for label, path in US_INDEX_SPECS:
        snap = load_us_index_snapshot(path, target_date)
        if snap is None:
            continue
        close, diff, pct = snap
        badge = "🔴" if diff > 0 else ("🔵" if diff < 0 else "⚪")
        lines.append(f"{badge} {html.escape(label)}   <code>{close:,.2f}({diff:+,.2f}) {pct:+.2f}%</code>")
    if not lines:
        return None
    short_date = f"{target_date[5:7]}.{target_date[8:10]}"
    header = f"🇺🇸 <b>미국 증시</b> <i>({html.escape(short_date)} 마감)</i>"
    return "<blockquote>" + "\n".join([header, *lines]) + "</blockquote>"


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
    title = "🚨 <b>MY ASSET 업데이트 오류</b>" if has_error else "📊 <b>MY ASSET 일일 브리핑</b>"
    if is_test:
        title += "  <i>(테스트)</i>"

    sections: list[str] = [title]

    if portfolio:
        summary = portfolio.get("summary") or {}
        ts_str = html.escape(format_kst_timestamp(portfolio.get("updated_at")))
        sections.append(f"🕒 <i>{ts_str} 기준</i>")

        total_krw = summary.get("total_krw")
        total_usd = summary.get("total_usd")
        daily_krw = summary.get("daily_change_krw")
        daily_pct = summary.get("daily_change_pct")
        curr_dd = summary.get("current_drawdown")

        hero_lines = ["", "💰 <b>총자산</b>"]
        if total_krw is not None and total_usd is not None:
            hero_lines.append(f"<b>₩{int(round(total_krw)):,}</b>  <i>(${float(total_usd):,.2f})</i>")

        if daily_krw is not None and daily_pct is not None:
            daily_val = float(daily_krw)
            color_badge = "🔴" if daily_val > 0 else ("🔵" if daily_val < 0 else "⚪")
            hero_lines.append(f"{color_badge} 전일 대비  <code>{fmt_krw_signed(daily_krw)} ({float(daily_pct):+.2f}%)</code>")
        if curr_dd is not None:
            hero_lines.append(f"🏔 고점 대비  <code>{float(curr_dd):.2f}%</code>")
        sections.append("\n".join(hero_lines))

        acct_rows: list[tuple[int, str, float]] = []
        for key, label in PROVIDER_LABELS.items():
            acct = summary.get(key) or {}
            krw = acct.get("total_krw")
            usd = acct.get("total_usd")
            if krw is not None and usd is not None:
                acct_rows.append((int(round(krw)), label, float(usd)))

        if acct_rows:
            acct_rows.sort(key=lambda item: item[0], reverse=True)
            acct_lines = ["<b>계좌별 현황</b>"]
            for krw, label, usd in acct_rows:
                acct_lines.append(f"• {html.escape(label)}   <code>₩{krw:,}</code>  <i>(${usd:,.2f})</i>")
            sections.append("<blockquote>" + "\n".join(acct_lines) + "</blockquote>")

    us_market_block = build_us_market_section()
    if us_market_block:
        sections.append(us_market_block)

    if has_error:
        err_lines = ["⚠️ <b>확인 필요</b>"]
        if failed_steps:
            err_lines.append(f"• 실패 단계: {html.escape(', '.join(failed_steps))}")
        if failed_providers:
            err_lines.append(f"• 연동 오류: {html.escape(', '.join(failed_providers))}")
        if not portfolio:
            err_lines.append("• portfolio.json 파일을 찾지 못했습니다.")
        sections.append("<blockquote>" + "\n".join(err_lines) + "</blockquote>")

    footer_links = ['🔗 <a href="https://tiifosia.github.io/asset/">대시보드 열기 →</a>']
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    run_id = os.environ.get("GITHUB_RUN_ID", "").strip()
    if repo and run_id and has_error:
        run_url = html.escape(f"https://github.com/{repo}/actions/runs/{run_id}", quote=True)
        footer_links.append(f'<a href="{run_url}">실행 로그</a>')
    sections.append(" · ".join(footer_links))

    return "\n".join(sections), has_error


def send_message(token: str, chat_id: str, text: str) -> None:
    payload = json.dumps({
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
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

    is_test = env_flag("IS_TEST", default=False)
    if env_flag("TELEGRAM_ALREADY_SENT", default=False) and not is_test:
        print("Telegram notification skipped (already sent today in KST).")
        return 0

    text, has_error = build_message()
    try:
        send_message(token, chat_id, text)
        print(f"Sent Telegram notification (has_error={has_error}).")
        if not is_test:
            Path(".telegram_sent_marker").write_text("sent\n", encoding="utf-8")
    except Exception as exc:
        print(f"Warning: Telegram send failed ({exc}).", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
