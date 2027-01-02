"""
Telegram notification module.

Uses a dedicated thread+event-loop to avoid conflicts with
Streamlit's own asyncio event loop.
"""

import os
import asyncio
import threading
import pandas as pd

try:
    from telegram import Bot
    TELEGRAM_AVAILABLE = True
except ImportError:
    TELEGRAM_AVAILABLE = False


# Compliance notice (컴플라이언스 고지): shown on every public surface. Same wording
# as the news-clipping channel. Added here, at the moment of sending, so every
# Telegram message carries it whichever function built the text.
COMPLIANCE_NOTICE = (
    "본 게시물은 기업 공시 및 뉴스 등 공개된 정보를 공유하기 위한 것으로, "
    "투자 권유를 목적으로 하지 않습니다. 최종 투자 판단과 책임은 투자자 본인에게 있습니다."
)


def with_notice(message: str, limit: int) -> str:
    """Append the compliance notice. An over-long message is cut (at a line break), never the notice."""
    tail = "\n\n" + COMPLIANCE_NOTICE
    room = limit - len(tail)
    if len(message) > room:
        cut = message.rfind("\n", 0, room - 1)
        message = message[:cut if cut > 0 else room - 2].rstrip() + "\n…"
    return message + tail


def _run_coroutine(coro):
    """Run an async coroutine safely from any context (including Streamlit)."""
    result = [None]
    exc = [None]

    def _target():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            result[0] = loop.run_until_complete(coro)
        except Exception as e:
            exc[0] = e
        finally:
            loop.close()

    t = threading.Thread(target=_target, daemon=True)
    t.start()
    t.join(timeout=30)
    if exc[0]:
        raise exc[0]
    return result[0]


def _get_credentials():
    token = os.environ.get("TELEGRAM_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token:
        raise ValueError("TELEGRAM_TOKEN is not set.")
    if not chat_id:
        raise ValueError("TELEGRAM_CHAT_ID is not set.")
    return token, chat_id


async def _async_send_text(token: str, chat_id: str, message: str) -> None:
    async with Bot(token=token) as bot:
        try:
            await bot.send_message(
                chat_id=chat_id,
                text=message,
                parse_mode="Markdown",
            )
        except Exception as e:
            # News titles can contain *, _ or [ which break Telegram Markdown.
            # Retry once as plain text so the message still goes out.
            if "parse" not in str(e).lower() and "entit" not in str(e).lower():
                raise
            await bot.send_message(chat_id=chat_id, text=message)


async def _async_send_photo(
    token: str, chat_id: str, image_bytes: bytes, caption: str, parse_mode: str | None = None,
) -> None:
    import io
    async with Bot(token=token) as bot:
        try:
            await bot.send_photo(
                chat_id=chat_id,
                photo=io.BytesIO(image_bytes),
                caption=caption,
                parse_mode=parse_mode,
            )
        except Exception as e:
            if not parse_mode or ("parse" not in str(e).lower() and "entit" not in str(e).lower()):
                raise
            await bot.send_photo(chat_id=chat_id, photo=io.BytesIO(image_bytes), caption=caption)


def send_text(message: str) -> None:
    """Send a plain text / Markdown message to Telegram."""
    if not TELEGRAM_AVAILABLE:
        raise RuntimeError("python-telegram-bot not installed.")
    token, chat_id = _get_credentials()
    _run_coroutine(_async_send_text(token, chat_id, with_notice(message, MESSAGE_LIMIT)))


# Telegram limits: photo captions, text messages
CAPTION_LIMIT = 1024
MESSAGE_LIMIT = 4096


def send_chart(
    image_bytes: bytes, caption: str = "Sector Dashboard Chart", parse_mode: str | None = None,
) -> None:
    """Send a PNG image to Telegram. Pass parse_mode="Markdown" for a formatted caption."""
    if not TELEGRAM_AVAILABLE:
        raise RuntimeError("python-telegram-bot not installed.")
    token, chat_id = _get_credentials()
    _run_coroutine(_async_send_photo(
        token, chat_id, image_bytes, with_notice(caption, CAPTION_LIMIT), parse_mode,
    ))


# ── Daily summaries (monitor.py): always sent, Korean, one line per stock ───
def _arrow(v: float) -> str:
    # Korean convention: red = up, blue = down
    return "🔴" if v > 0 else "🔵" if v < 0 else "⚪"


def build_kr_summary(
    df_perf: pd.DataFrame,
    threshold: float,
    period_label: str,
    ts: str,
    name_ko: dict[str, str] | None = None,
    sector_ko: dict[str, str] | None = None,
) -> str:
    """
    Korean-stock summary for a chart caption: every stock, grouped by sector,
    best first. Stocks at or beyond ±threshold are bold with a ⚡.
    """
    name_ko = name_ko or {}
    sector_ko = sector_ko or {}
    n_movers = int((df_perf["change_pct"].abs() >= threshold).sum())
    status = f"⚡ ±{threshold:g}% 이상 {n_movers}종목" if n_movers else f"±{threshold:g}% 이상 움직인 종목 없음"
    lines = [f"🇰🇷 *한국 종목* | {period_label} | {ts} KST", status]
    for sector, grp in df_perf.groupby("sector", sort=False):
        lines.append(f"\n*[{sector_ko.get(sector, sector)}]*")
        for _, row in grp.sort_values("change_pct", ascending=False).iterrows():
            v = row["change_pct"]
            name = name_ko.get(row["ticker"], row.get("name", row["ticker"]))
            pct = f"{v:+.2f}%"
            if abs(v) >= threshold:
                lines.append(f"{_arrow(v)} *{name} {pct}* ⚡")
            else:
                lines.append(f"{_arrow(v)} {name} {pct}")
    return "\n".join(lines)[:CAPTION_LIMIT]


def build_us_summary(
    df_perf: pd.DataFrame,
    threshold: float,
    period_label: str,
    ts: str,
    name_ko: dict[str, str] | None = None,
) -> str:
    """US sector-ETF summary for a chart caption (Korean sector names)."""
    name_ko = name_ko or {}
    n_movers = int((df_perf["change_pct"].abs() >= threshold).sum())
    status = f"⚡ ±{threshold:g}% 이상 {n_movers}섹터" if n_movers else f"±{threshold:g}% 이상 움직인 섹터 없음"
    lines = [f"🇺🇸 *미국 섹터 ETF* | {period_label} | {ts} KST", status, ""]
    for _, row in df_perf.sort_values("change_pct", ascending=False).iterrows():
        v = row["change_pct"]
        name = name_ko.get(row["ticker"], row.get("name", row["ticker"]))
        text = f"{name}({row['ticker']}) {v:+.2f}%"
        lines.append(f"{_arrow(v)} *{text}* ⚡" if abs(v) >= threshold else f"{_arrow(v)} {text}")
    return "\n".join(lines)[:CAPTION_LIMIT]


def _build_alert_message(df_perf: pd.DataFrame, threshold: float, period_label: str) -> str | None:
    movers = df_perf[df_perf["change_pct"].abs() >= threshold]
    if movers.empty:
        return None

    gainers = movers[movers["change_pct"] > 0].sort_values("change_pct", ascending=False)
    losers  = movers[movers["change_pct"] < 0].sort_values("change_pct")

    lines = [f"📊 *Sector Alert* — {period_label}\n"]
    if not gainers.empty:
        lines.append("🟢 *Top Gainers*")
        for _, row in gainers.iterrows():
            name = row.get("name", row["ticker"])
            lines.append(f"  {row['ticker']} ({name}): *+{row['change_pct']:.2f}%*")
    if not losers.empty:
        lines.append("\n🔴 *Top Losers*")
        for _, row in losers.iterrows():
            name = row.get("name", row["ticker"])
            lines.append(f"  {row['ticker']} ({name}): *{row['change_pct']:.2f}%*")
    return "\n".join(lines)


def notify_sector_moves(
    df_perf: pd.DataFrame,
    threshold: float = 2.0,
    period_label: str = "1 Month",
) -> bool:
    """Send alert if any row in df_perf has |change_pct| >= threshold. Returns True if sent."""
    if not TELEGRAM_AVAILABLE:
        raise RuntimeError("python-telegram-bot not installed.")
    message = _build_alert_message(df_perf, threshold, period_label)
    if message is None:
        return False
    send_text(message)
    return True


# ── Korean market alert ──────────────────────────────────────────────────────
def _build_kr_alert_message(
    df_perf: pd.DataFrame,
    threshold: float,
    period_label: str,
    name_ko: dict[str, str] | None = None,
    sector_ko: dict[str, str] | None = None,
) -> str | None:
    """
    Korean-stock alert grouped by sector.
    df_perf needs columns: ticker, name, sector, current_price, change_pct.
    """
    movers = df_perf[df_perf["change_pct"].abs() >= threshold]
    if movers.empty:
        return None

    name_ko = name_ko or {}
    sector_ko = sector_ko or {}
    lines = [f"🇰🇷 *한국 종목 알림* — {period_label} (기준 ±{threshold:g}%)"]
    for sector, grp in movers.groupby("sector", sort=False):
        grp = grp.sort_values("change_pct", ascending=False)
        lines.append(f"\n*[{sector_ko.get(sector, sector)}]*")
        for _, row in grp.iterrows():
            icon = "🟢" if row["change_pct"] > 0 else "🔴"
            name = name_ko.get(row["ticker"], row.get("name", row["ticker"]))
            price = f"{row['current_price']:,.0f}원"
            lines.append(f"{icon} {name}: *{row['change_pct']:+.2f}%* ({price})")
    return "\n".join(lines)


def notify_kr_moves(
    df_perf: pd.DataFrame,
    threshold: float = 2.0,
    period_label: str = "1 Day",
    name_ko: dict[str, str] | None = None,
    sector_ko: dict[str, str] | None = None,
) -> bool:
    """Send a Korean-stock alert if any stock crossed the threshold. Returns True if sent."""
    if not TELEGRAM_AVAILABLE:
        raise RuntimeError("python-telegram-bot not installed.")
    message = _build_kr_alert_message(df_perf, threshold, period_label, name_ko, sector_ko)
    if message is None:
        return False
    send_text(message)
    return True


# ── Briefing message (monitor.py, 2nd message per market) ───────────────────
TEXT_LIMIT = 4000  # Telegram allows 4096 characters per message


def _fmt_macro_value(ticker: str, last: float) -> str:
    if ticker == "^TNX":
        return f"{last:.2f}%"
    if ticker in ("^KS11", "KRW=X"):
        return f"{last:,.1f}"
    return f"{last:,.2f}"


def build_kr_briefing(
    macro=None,
    signals: list[dict] | None = None,
    disclosures: list[dict] | None = None,
    news_text: str = "",
    name_ko: dict[str, str] | None = None,
    dart_enabled: bool = False,
    valuation: list[tuple] | None = None,
    earnings_text: str = "",
    failure_note: str = "",
) -> str:
    """
    One Markdown message: market indicators, unusual stock activity, 공시,
    earnings/valuation news, valuation table, other news.
    valuation: [(sector label, stock name, per, pbr), ...] in display order.
    Every section is always shown, with a short note when it has nothing,
    so an empty section is never mistaken for a failed run.
    failure_note: news sources that could not be fetched (source_failure_note()).
    """
    from data.news import _md_safe

    name_ko = name_ko or {}
    lines = ["📋 *시장·종목 브리핑*", ""]

    lines.append("*📌 시장 지표* (전일 대비)")
    if macro is not None and len(macro):
        for _, r in macro.iterrows():
            v = r["change_pct"]
            lines.append(f"{_arrow(v)} {r['name']} {_fmt_macro_value(r['ticker'], r['last'])} ({v:+.2f}%)")
    else:
        lines.append("데이터를 받지 못했어요")

    lines += ["", "*🔎 종목 시그널* (거래량 급증 · 52주 신고/신저가)"]
    if signals:
        for s in signals:
            lines.append(f"• {name_ko.get(s['ticker'], s['ticker'])}: {s['text']}")
    else:
        lines.append("특이 신호 없음")

    lines += ["", "*📑 공시* (오늘·어제, DART)"]
    if not dart_enabled:
        lines.append("DART\\_API\\_KEY를 등록하면 공시가 표시돼요")
    elif disclosures:
        for d in disclosures[:10]:
            date = f"{d['date'][4:6]}/{d['date'][6:]}" if len(d.get("date", "")) == 8 else ""
            flag = "🔔" if d.get("important") else "•"
            lines.append(f"{flag} *{_md_safe(d['name'])}* [{_md_safe(d['title'].replace('[', '(').replace(']', ')'))}]({d['url']}) _{date}_")
        if len(disclosures) > 10:
            lines.append(f"  … 외 {len(disclosures) - 10}건")
    else:
        lines.append("새 공시 없음")

    none_text = "표시할 뉴스 없음" if failure_note else "최근 24시간 관련 뉴스 없음"
    if failure_note:
        lines += ["", failure_note]
    lines += ["", earnings_text or f"*📊 실적·밸류에이션 뉴스*\n{none_text}"]

    lines += ["", "*💰 밸류에이션* (PER / PBR, 배)"]
    if valuation:
        current = None
        row_items: list[str] = []
        for sector, name, per, pbr in valuation:
            if sector != current:
                if row_items:
                    lines.append(" · ".join(row_items))
                lines.append(f"_{sector}_")
                current, row_items = sector, []
            per_s = f"{per:.1f}" if per else "-"
            pbr_s = f"{pbr:.2f}" if pbr else "-"
            row_items.append(f"{name} {per_s}/{pbr_s}")
        if row_items:
            lines.append(" · ".join(row_items))
    else:
        lines.append("데이터를 받지 못했어요")

    lines += ["", news_text or f"*📰 기타 뉴스*\n{none_text}"]
    return "\n".join(lines)[:TEXT_LIMIT]
