"""
Standalone market monitoring script (US sector ETFs + Korean stocks).

Runs once (or on a schedule via cron/Task Scheduler) and, for each market
listed in MONITOR_MARKETS:
  1. Checks if any ticker moved beyond the alert threshold (%)
  2. Sends ONE chart image (Korean names, up = red / down = blue) whose caption
     is the summary of every ticker (movers in bold with ⚡), times in KST
  3. Sends ONE more message:
       kr — briefing: market indicators (코스피, 원/달러, 유가, 가스, 금리, 운임),
            stock signals (거래량 급증, 52주 신고/신저가), 공시 (DART_API_KEY, 실적 공시 🔔),
            실적·목표주가 news, PER/PBR table, other news
       us — sector news (yfinance + Google News)
  So each market = 2 Telegram messages.

Markets:
  kr — Korean Transport / Holdings / Energy stocks (KR_STOCKS in data/fetcher.py)
       News: Naver + NewsAPI + NewsData.io + yfinance (data/news_multi.py)
  us — 11 SPDR sector ETFs (SECTORS in data/fetcher.py)
       News: yfinance (data/news.py)

Required environment variables:
  TELEGRAM_TOKEN      — from @BotFather
  TELEGRAM_CHAT_ID    — channel/group/user chat ID

Optional environment variables:
  DART_API_KEY        — OpenDART key; adds today's/yesterday's 공시 to the KR briefing
  MONITOR_MARKETS     — comma list of markets to check (default: "kr,us")
  ALERT_THRESHOLD     — % move to trigger a US alert (default: 2.0)
  KR_ALERT_THRESHOLD  — % move to trigger a Korean alert (default: ALERT_THRESHOLD)
  ALERT_PERIOD        — yfinance period string (default: 1d)
  SEND_ALWAYS         — set to "1" to send even if no threshold is crossed

Usage:
  python monitor.py                       # both markets
  MONITOR_MARKETS=kr python monitor.py    # Korea only

  # Schedule examples (cron, server clock in KST):
  #   Korea (KRX 09:00–15:30 KST, every 30 min):
  #     */30 9-15 * * 1-5  cd /path/to/project && MONITOR_MARKETS=kr python monitor.py
  #   US (NYSE 09:30–16:00 ET ≈ 23:30–06:00 KST):
  #     */30 0-6 * * 2-6   cd /path/to/project && MONITOR_MARKETS=us python monitor.py
"""

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Auto-load .env.local, then .env (same order as app.py).
# UTF-8 first, CP949 fallback for Windows Korean locale.
for _name in (".env.local", ".env"):
    _env_path = Path(__file__).parent / _name
    if not _env_path.exists():
        continue
    try:
        _env_text = _env_path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        _env_text = _env_path.read_text(encoding="cp949")
    for line in _env_text.splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            os.environ.setdefault(k.strip(), v.strip())

from data.fetcher import (
    fetch_sector_performance, fetch_kr_performance, fetch_kr_history,
    fetch_macro_snapshot, compute_kr_signals, fetch_kr_valuation,
    SECTORS, KR_STOCKS, KR_NAME_KO, KR_SECTOR_KO, US_SECTOR_KO,
)
from data.disclosures import fetch_recent_disclosures
from data.news import fetch_sector_news, format_articles_for_telegram, dedupe_articles, reset_source_health, source_failure_note
from data.news_multi import fetch_all_sources_for_sector, fetch_google_news, fetch_earnings_valuation_news
from components.charts import performance_bar
from notifier import (
    build_kr_summary, build_us_summary, build_kr_briefing, send_chart, send_text, TELEGRAM_AVAILABLE,
)

ALERT_THRESHOLD    = float(os.environ.get("ALERT_THRESHOLD", "2.0"))
KR_ALERT_THRESHOLD = float(os.environ.get("KR_ALERT_THRESHOLD", str(ALERT_THRESHOLD)))
ALERT_PERIOD       = os.environ.get("ALERT_PERIOD", "1d")
SEND_ALWAYS        = os.environ.get("SEND_ALWAYS", "0") == "1"
MONITOR_MARKETS    = [
    m.strip().lower() for m in os.environ.get("MONITOR_MARKETS", "kr,us").split(",") if m.strip()
]

_PERIOD_LABEL_KO = {
    "1d": "1일", "5d": "1주", "1mo": "1개월", "3mo": "3개월",
    "6mo": "6개월", "ytd": "연초 이후", "1y": "1년",
}
KST = timezone(timedelta(hours=9))

# Korean news: articles per sector, and total in the Telegram digest
KR_NEWS_PER_SECTOR = 2      # other news per sector
KR_EARNINGS_NEWS_MAX = 6    # earnings / valuation headlines


def _send_chart_with_summary(df_chart, label_col: str, title: str, summary: str) -> None:
    """One message: chart image with the summary as caption. Falls back to text only."""
    try:
        fig = performance_bar(df_chart, label_col=label_col, title=title)
        height = max(500, len(df_chart) * 38 + 80)
        img_bytes = fig.to_image(format="png", width=900, height=height, scale=2)
        send_chart(img_bytes, caption=summary, parse_mode="Markdown")
        print("  Chart + summary sent.")
        return
    except Exception as e:
        print(f"  Chart send failed ({e}); sending summary as text.")
    _send_text_safe(summary, "Summary")


def _send_text_safe(message: str, what: str) -> None:
    if not message:
        print(f"  No {what} to send.")
        return
    try:
        send_text(message)
        print(f"  {what} sent.")
    except Exception as e:
        print(f"  {what} send failed: {e}")


# ── US market ────────────────────────────────────────────────────────────────
def run_us(period_label: str, ts: str) -> None:
    print(f"[US] Fetching sector ETF data (period={ALERT_PERIOD})…")
    df_perf = fetch_sector_performance(ALERT_PERIOD)
    if df_perf.empty:
        print("[US] No data returned. Check internet connection.")
        return

    movers = df_perf[df_perf["change_pct"].abs() >= ALERT_THRESHOLD]
    if not (SEND_ALWAYS or not movers.empty):
        print(f"[US] No sectors crossed ±{ALERT_THRESHOLD}%. Nothing sent.")
        return
    print(f"[US] Threshold ±{ALERT_THRESHOLD}% — {len(movers)} mover(s).")

    # 1. Chart + summary (one message)
    df_chart = df_perf.sort_values("change_pct", ascending=False).copy()
    df_chart["label"] = df_chart["ticker"].map(lambda t: f"{US_SECTOR_KO.get(t, t)} ({t})")
    summary = build_us_summary(df_perf, ALERT_THRESHOLD, period_label, ts, name_ko=US_SECTOR_KO)
    _send_chart_with_summary(df_chart, "label", f"미국 섹터 ETF 등락률 · {period_label}", summary)

    # 2. News (one message): biggest movers first, yfinance + Google News
    order = df_perf.reindex(df_perf["change_pct"].abs().sort_values(ascending=False).index)
    top_tickers = order["ticker"].head(4).tolist()
    reset_source_health()
    raw = fetch_sector_news(top_tickers, max_per_ticker=3)
    for t in top_tickers:
        for a in fetch_google_news(f"{SECTORS.get(t, t)} stocks", max_results=3, lang="en"):
            raw.append({**a, "ticker": t, "high_impact": False})
    articles = dedupe_articles(raw)[:8]
    news = format_articles_for_telegram(articles, name_map=US_SECTOR_KO, header="📰 *미국 섹터 뉴스*")
    failure_note = source_failure_note()
    if not news:
        news = "📰 *미국 섹터 뉴스*\n" + ("표시할 뉴스 없음" if failure_note else "최근 24시간 관련 뉴스 없음")
    if failure_note:
        news += f"\n\n{failure_note}"
    _send_text_safe(news, "US news")


# ── Korean market ────────────────────────────────────────────────────────────
def run_kr(period_label: str, ts: str) -> None:
    print(f"[KR] Fetching Korean stock data (period={ALERT_PERIOD})…")
    df_perf = fetch_kr_performance(ALERT_PERIOD)
    if df_perf.empty:
        print("[KR] No data returned. Check internet connection.")
        return

    movers = df_perf[df_perf["change_pct"].abs() >= KR_ALERT_THRESHOLD]
    if not (SEND_ALWAYS or not movers.empty):
        print(f"[KR] No stocks crossed ±{KR_ALERT_THRESHOLD}%. Nothing sent.")
        return
    print(f"[KR] Threshold ±{KR_ALERT_THRESHOLD}% — {len(movers)} mover(s).")

    # 1. Chart + summary (one message), Korean names, best → worst
    df_chart = df_perf.sort_values("change_pct", ascending=False).copy()
    df_chart["label"] = df_chart["ticker"].map(lambda t: KR_NAME_KO.get(t, t))
    summary = build_kr_summary(
        df_perf, KR_ALERT_THRESHOLD, period_label, ts, name_ko=KR_NAME_KO, sector_ko=KR_SECTOR_KO,
    )
    _send_chart_with_summary(df_chart, "label", f"한국 종목 등락률 · {period_label}", summary)

    # 2. Briefing (one message): indicators, signals, 공시, news
    try:
        macro = fetch_macro_snapshot()
    except Exception as e:
        print(f"  Macro fetch failed: {e}")
        macro = None
    try:
        signals = compute_kr_signals(fetch_kr_history("1y"))
    except Exception as e:
        print(f"  Signal calc failed: {e}")
        signals = []
    dart_enabled = bool(os.environ.get("DART_API_KEY", "").strip())
    codes = {t.split(".")[0]: KR_NAME_KO.get(t, t) for sec in KR_STOCKS.values() for t in sec}
    disclosures = fetch_recent_disclosures(codes) if dart_enabled else []

    # Valuation table (PER / PBR), sector order of KR_STOCKS
    valuation: list[tuple] = []
    try:
        df_val = fetch_kr_valuation().set_index("ticker")
        for sec, stocks in KR_STOCKS.items():
            for t in stocks:
                if t in df_val.index:
                    r = df_val.loc[t]
                    per = r["per"] if r["per"] == r["per"] else None   # NaN → None
                    pbr = r["pbr"] if r["pbr"] == r["pbr"] else None
                    valuation.append((KR_SECTOR_KO.get(sec, sec), KR_NAME_KO.get(t, t), per, pbr))
    except Exception as e:
        print(f"  Valuation fetch failed: {e}")

    # Earnings / valuation news first; the same story is not repeated below
    seen: list[str] = []
    reset_source_health()
    earnings = dedupe_articles(fetch_earnings_valuation_news(KR_NAME_KO), seen)[:KR_EARNINGS_NEWS_MAX]
    earnings_text = format_articles_for_telegram(earnings, header="*📊 실적·밸류에이션 뉴스*")

    # Other news: sectors with movers first, no story twice
    sectors = list(KR_STOCKS.keys())
    mover_sectors = movers["sector"].unique().tolist() if not movers.empty else []
    if mover_sectors and not SEND_ALWAYS:
        sectors = mover_sectors
    else:
        sectors = mover_sectors + [s for s in sectors if s not in mover_sectors]

    articles: list[dict] = []
    for sector in sectors:
        stocks = KR_STOCKS.get(sector, {})
        found = fetch_all_sources_for_sector(
            sector.lower(), ticker_names=stocks, ko_names={t: KR_NAME_KO[t] for t in stocks if t in KR_NAME_KO},
        )
        for a in dedupe_articles(found, seen)[:KR_NEWS_PER_SECTOR]:
            a = dict(a)
            a["ticker"] = KR_SECTOR_KO.get(sector, sector)
            articles.append(a)
    print(f"  Briefing: {0 if macro is None else len(macro)} indicators, {len(signals)} signals, "
          f"{len(disclosures)} filings, {len(earnings)} earnings news, {len(valuation)} valuations, "
          f"{len(articles)} news")
    news_text = format_articles_for_telegram(articles, header="*📰 기타 뉴스* (최근 24시간)")
    _send_text_safe(
        build_kr_briefing(
            macro, signals, disclosures, news_text, name_ko=KR_NAME_KO, dart_enabled=dart_enabled,
            valuation=valuation, earnings_text=earnings_text, failure_note=source_failure_note(),
        ),
        "Korean briefing",
    )


def main() -> None:
    if not TELEGRAM_AVAILABLE:
        print("ERROR: python-telegram-bot not installed. Run: pip install python-telegram-bot")
        sys.exit(1)

    period_label = _PERIOD_LABEL_KO.get(ALERT_PERIOD, ALERT_PERIOD)
    ts = datetime.now(KST).strftime("%Y-%m-%d %H:%M")
    print(f"[{ts} KST] Markets: {', '.join(MONITOR_MARKETS)}")

    runners = {"kr": run_kr, "us": run_us}
    unknown = [m for m in MONITOR_MARKETS if m not in runners]
    if unknown:
        print(f"WARNING: unknown market(s) ignored: {unknown} (use kr, us)")

    for market in MONITOR_MARKETS:
        if market in runners:
            runners[market](period_label, ts)


if __name__ == "__main__":
    main()
