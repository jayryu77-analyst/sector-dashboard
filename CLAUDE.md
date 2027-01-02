# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project Overview

A Streamlit dashboard with two markets:

- **Korea (KRX, default view):** Transport, Holdings and Energy stocks (`KR_STOCKS`), price performance, PER/PBR valuation (pykrx → yfinance fallback), and multi-source Korean news.
- **US:** the 11 S&P 500 SPDR sector ETFs (`SECTORS`).

Market data comes from yfinance. Telegram is used for alerts, both from the dashboard sidebar and from the standalone `monitor.py` script (which covers both markets).

## Commands

```bash
# Install dependencies
pip install -r requirements.txt

# Run the dashboard
streamlit run app.py

# Run standalone monitor (Telegram alert + chart + news), both markets
python monitor.py

# Only one market
MONITOR_MARKETS=kr python monitor.py
MONITOR_MARKETS=us python monitor.py
```

## Architecture

```
app.py              # Streamlit UI — all page layout lives here (US view + Korea view)
data/
  fetcher.py        # yfinance/pykrx calls + @st.cache_data wrappers
                    #   US: SECTORS, fetch_sector_history/performance
                    #   KR: KR_STOCKS, KR_NAME_KO, KR_SECTOR_KO, fetch_kr_history/performance, fetch_kr_valuation
  news.py           # yfinance .news fetch, HIGH_IMPACT_KEYWORDS, format_articles_for_telegram()
  news_multi.py     # Korean sector news: Naver + Google News RSS (no key) + NewsAPI + NewsData.io + yfinance, last 24h, relevance-filtered
  disclosures.py    # OpenDART 공시 for KR_STOCKS (needs DART_API_KEY; skipped without it)
components/
  charts.py         # Pure Plotly figure builders — no Streamlit calls, no side effects
notifier.py         # Telegram helpers: send_text, send_chart, notify_sector_moves (US), notify_kr_moves (KR)
monitor.py          # Standalone script: per market → fetch → alert → chart image → news
.env.example        # Template for .env (copy to .env, never commit real keys)
requirements.txt
```

**Data flow:**
- `app.py` calls `fetch_kr_performance()` / `fetch_sector_performance()` (and `*_history`) → chart builders → `st.plotly_chart()`
- `monitor.py` calls the same fetch functions, then `notifier.py` helpers to push to Telegram
  - Each market sends 2 Telegram messages: (1) bar chart (Korean names, up = red / down = blue) with the summary of every ticker as caption (movers ≥ threshold bold + ⚡, time in KST), (2) `kr`: briefing from `notifier.build_kr_briefing` (indicators `MACRO_TICKERS`, signals `compute_kr_signals` = volume spike / 52-week high-low, DART 공시 (earnings filings 🔔 first), 실적·목표주가 news `news_multi.fetch_earnings_valuation_news`, PER/PBR table `fetch_kr_valuation`, other news; empty sections say so) · `us`: news message
  - `kr`: news from `news_multi.fetch_all_sources_for_sector()` (Naver searched per Korean company name, unrelated headlines dropped by `_relevance`, repeats removed with `news.dedupe_articles` across sectors)
  - `us`: Korean sector names (`US_SECTOR_KO`), yfinance news for the 4 biggest movers
- Both paths are independent; `monitor.py` is meant to be scheduled (cron / Windows Task Scheduler). See the docstring at the top of `monitor.py` for KST schedule examples.

**Caching:** `@st.cache_data` on fetch functions (prices 5 min, valuation 1 h, market caps 6 h). Force-cleared by the sidebar "🔄 Force Refresh" button. When called from `monitor.py` (no Streamlit session) the cache falls back to in-memory for that run only.

## Environment Variables

Credentials are read **only** from `.env.local` / `.env` (or `st.secrets` on Streamlit Cloud), never typed into the UI. Both `app.py` and `monitor.py` read `.env.local` first, then `.env` (UTF-8, CP949 fallback).

| Variable | Required | Description |
|---|---|---|
| `TELEGRAM_TOKEN` | For alerts | Bot token from @BotFather |
| `TELEGRAM_CHAT_ID` | For alerts | Channel/group/user ID (e.g. `@mychannel` or numeric) |
| `MONITOR_MARKETS` | Optional | Markets for `monitor.py`: `kr`, `us` or `kr,us` (default `kr,us`) |
| `ALERT_THRESHOLD` | Optional | % move to trigger a US alert, default `2.0` |
| `KR_ALERT_THRESHOLD` | Optional | % move to trigger a Korean alert, default = `ALERT_THRESHOLD` |
| `ALERT_PERIOD` | Optional | yfinance period string, default `1d` |
| `SEND_ALWAYS` | Optional | Set `1` to send even when no threshold crossed |
| `NAVER_CLIENT_ID` / `NAVER_CLIENT_SECRET` | Optional | Naver News Search API (Korean news) |
| `NEWSAPI_KEY` | Optional | newsapi.org key |
| `NEWSDATA_KEY` | Optional | newsdata.io key |
| `DART_API_KEY` | Optional | OpenDART key: adds 공시 to the Korean briefing |

Missing news keys are fine: that source is simply skipped. A source that has a key (or needs none) but fails is counted by `data.news.news_source` and shown as a "⚠️ 뉴스를 다 받지 못했어요" line in the dashboard and Telegram (`reset_source_health()` before a group of fetches, `source_failure_note()` after). Error text is only an HTTP code or exception name, never the message, which can contain an API key.

Naver switches by itself on 2027-01-25 (KST) from `sort=date` to 3 relevance pages of 20, sorted by time in code. Test either mode with `NAVER_POLICY=new` / `old`.

## Key Constants

- `SECTORS` in [data/fetcher.py](data/fetcher.py) — US ticker → sector name (11 SPDR ETFs)
- `KR_STOCKS` in [data/fetcher.py](data/fetcher.py) — `{sector: {ticker: English name}}` for Transport / Holdings / Energy (`.KS` tickers)
- `KR_NAME_KO`, `KR_SECTOR_KO`, `US_SECTOR_KO` in [data/fetcher.py](data/fetcher.py) — Korean display names used in Telegram alerts
- `UP_COLOR`, `DOWN_COLOR`, `KO_FONT` in [components/charts.py](components/charts.py) — Korean colour convention and fonts with Korean glyphs
- News `published` times are naive UTC everywhere; convert with `data.news.to_kst()` for display
- `MACRO_TICKERS` in [data/fetcher.py](data/fetcher.py) — market indicators in the Korean briefing (코스피, 원/달러, WTI, 브렌트, 천연가스, 미 10년물, BDRY)
- `PERIOD_OPTIONS` in [data/fetcher.py](data/fetcher.py) — UI labels → yfinance period strings
- `HIGH_IMPACT_KEYWORDS` in [data/news.py](data/news.py) — flags news as high-impact (🔔)
- `TRANSPORT_KEYWORDS`, `HOLDINGS_KEYWORDS`, `ENERGY_KEYWORDS` in [data/news_multi.py](data/news_multi.py) — sector relevance ranking for Korean news

## Extending the Dashboard

- **Add a Korean stock:** add it to `KR_STOCKS` and `KR_NAME_KO` in `data/fetcher.py`. The dashboard and `monitor.py` pick it up automatically.
- **Add a Korean sector:** add a new key to `KR_STOCKS` and `KR_SECTOR_KO`, add a matching `<SECTOR>_KEYWORDS` entry to `ALL_KEYWORDS` in `data/news_multi.py` (key = sector name lowercased), and add a news expander in the Korea news section of `app.py`.
- **New chart:** add a builder function in `components/charts.py` (returns `go.Figure`), call it in `app.py`
- **New data source:** add a `@st.cache_data`-decorated function in `data/fetcher.py`
- **Multi-page app:** create a `pages/` directory; each `pages/N_Name.py` becomes a nav item automatically
- **Chart to image (for Telegram):** use `fig.to_image(format="png")` — requires `kaleido` package

## Notes

- `.github/workflows/run-monitor.yml` runs `monitor.py` once on GitHub (manual "Run workflow" button only, `SEND_ALWAYS=1`); secrets `TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID` (+ optional `DART_API_KEY` and news keys). It installs `fonts-nanum` so Korean chart labels render.
- Compliance notice: `COMPLIANCE_NOTICE` in `notifier.py` is added to every Telegram message at send time (`with_notice`) and shown at the bottom of every dashboard view. Anything public must carry it; send only through `send_text` / `send_chart`.
- Telegram messages use Markdown; `notifier` retries as plain text if a news title breaks Markdown parsing.
