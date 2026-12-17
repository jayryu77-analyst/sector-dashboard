"""
Standalone market monitoring script (US sector ETFs + Korean stocks).

Runs once (or on a schedule via cron/Task Scheduler) and, for each market
listed in MONITOR_MARKETS:
  1. Checks if any ticker moved beyond the alert threshold (%)
  2. Sends a Telegram text alert with movers
  3. Sends the performance bar chart as a PNG image
  4. Sends recent news headlines (high-impact / keyword-matched first)

Markets:
  kr — Korean Transport / Holdings / Energy stocks (KR_STOCKS in data/fetcher.py)
       News: Naver + NewsAPI + NewsData.io + yfinance (data/news_multi.py)
  us — 11 SPDR sector ETFs (SECTORS in data/fetcher.py)
       News: yfinance (data/news.py)

Required environment variables:
  TELEGRAM_TOKEN      — from @BotFather
  TELEGRAM_CHAT_ID    — channel/group/user chat ID

Optional environment variables:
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
from datetime import datetime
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
    fetch_sector_performance, fetch_kr_performance,
    PERIOD_OPTIONS, KR_STOCKS, KR_TICKER_NAME, KR_NAME_KO, KR_SECTOR_KO,
)
from data.news import fetch_sector_news, format_articles_for_telegram
from data.news_multi import fetch_all_sources_for_sector
from components.charts import performance_bar
from notifier import notify_sector_moves, notify_kr_moves, send_chart, send_text, TELEGRAM_AVAILABLE

ALERT_THRESHOLD    = float(os.environ.get("ALERT_THRESHOLD", "2.0"))
KR_ALERT_THRESHOLD = float(os.environ.get("KR_ALERT_THRESHOLD", str(ALERT_THRESHOLD)))
ALERT_PERIOD       = os.environ.get("ALERT_PERIOD", "1d")
SEND_ALWAYS        = os.environ.get("SEND_ALWAYS", "0") == "1"
MONITOR_MARKETS    = [
    m.strip().lower() for m in os.environ.get("MONITOR_MARKETS", "kr,us").split(",") if m.strip()
]

_PERIOD_LABEL = {v: k for k, v in PERIOD_OPTIONS.items()}

# Korean news: articles per sector, and total in the Telegram digest
KR_NEWS_PER_SECTOR = 3


def _send_chart_safe(df_perf, label_col: str, caption: str) -> None:
    try:
        fig = performance_bar(df_perf, label_col=label_col)
        img_bytes = fig.to_image(format="png", width=900, height=max(500, len(df_perf) * 35))
        send_chart(img_bytes, caption=caption)
        print("  Chart image sent.")
    except Exception as e:
        print(f"  Chart send failed: {e}")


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

    print(f"[US] Threshold ±{ALERT_THRESHOLD}% — {len(movers)} mover(s):")
    for _, row in movers.iterrows():
        print(f"  {row['ticker']:5s} {row['change_pct']:+.2f}%  {row['name']}")

    # 1. Text alert
    try:
        if notify_sector_moves(df_perf, threshold=ALERT_THRESHOLD, period_label=period_label):
            print("  Text alert sent.")
    except Exception as e:
        print(f"  Text alert failed: {e}")

    # 2. Chart
    _send_chart_safe(df_perf, "name", f"US Sector Performance — {period_label} ({ts})")

    # 3. News (top 4 sectors by move)
    top_tickers = df_perf["ticker"].head(4).tolist()
    articles = fetch_sector_news(top_tickers, max_per_ticker=2)[:6]
    _send_text_safe(format_articles_for_telegram(articles), "US news")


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

    print(f"[KR] Threshold ±{KR_ALERT_THRESHOLD}% — {len(movers)} mover(s):")
    for _, row in movers.iterrows():
        print(f"  {row['ticker']:10s} {row['change_pct']:+.2f}%  {row['name']} ({row['sector']})")

    # 1. Text alert (grouped by sector, Korean names)
    try:
        sent = notify_kr_moves(
            df_perf, threshold=KR_ALERT_THRESHOLD, period_label=period_label,
            name_ko=KR_NAME_KO, sector_ko=KR_SECTOR_KO,
        )
        if sent:
            print("  Text alert sent.")
    except Exception as e:
        print(f"  Text alert failed: {e}")

    # 2. Chart (all Korean stocks, best → worst)
    df_chart = df_perf.sort_values("change_pct", ascending=False).copy()
    df_chart["label"] = df_chart["ticker"].map(lambda t: KR_TICKER_NAME.get(t, t))
    _send_chart_safe(df_chart, "label", f"Korea Stocks — {period_label} ({ts})")

    # 3. News: only sectors that have movers (all sectors if SEND_ALWAYS)
    sectors = movers["sector"].unique().tolist() if not movers.empty else list(KR_STOCKS.keys())
    articles: list[dict] = []
    for sector in sectors:
        found = fetch_all_sources_for_sector(sector.lower(), ticker_names=KR_STOCKS.get(sector))
        for a in found[:KR_NEWS_PER_SECTOR]:
            a = dict(a)
            a.setdefault("high_impact", False)
            # Articles from Naver/NewsAPI have no ticker → label them with the sector
            a["ticker"] = a.get("ticker") or KR_SECTOR_KO.get(sector, sector)
            articles.append(a)
    _send_text_safe(format_articles_for_telegram(articles, name_map=KR_NAME_KO), "Korean news")


def main() -> None:
    if not TELEGRAM_AVAILABLE:
        print("ERROR: python-telegram-bot not installed. Run: pip install python-telegram-bot")
        sys.exit(1)

    period_label = _PERIOD_LABEL.get(ALERT_PERIOD, ALERT_PERIOD)
    ts = datetime.now().strftime("%Y-%m-%d %H:%M")
    print(f"[{ts}] Markets: {', '.join(MONITOR_MARKETS)}")

    runners = {"kr": run_kr, "us": run_us}
    unknown = [m for m in MONITOR_MARKETS if m not in runners]
    if unknown:
        print(f"WARNING: unknown market(s) ignored: {unknown} (use kr, us)")

    for market in MONITOR_MARKETS:
        if market in runners:
            runners[market](period_label, ts)


if __name__ == "__main__":
    main()
