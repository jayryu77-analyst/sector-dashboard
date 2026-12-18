"""
Fetch recent news headlines via yfinance.
Handles both old (pre-1.0) and new (1.x) yfinance news item structures.
All public functions return only articles published within the last 24 hours.
"""

import yfinance as yf
import streamlit as st
import re
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))


def utc_now() -> datetime:
    """Current time as naive UTC. All `published` values are naive UTC."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def to_kst(dt: datetime | None) -> datetime | None:
    """Naive-UTC datetime → naive KST datetime (for display)."""
    if dt is None:
        return None
    return dt.replace(tzinfo=timezone.utc).astimezone(KST).replace(tzinfo=None)


def _norm_title(title: str) -> str:
    """Lower-case title without brackets/punctuation/spaces, for duplicate checks."""
    t = re.sub(r"\[[^\]]*\]|\([^)]*\)|<[^>]*>", " ", title or "")
    return re.sub(r"[\W_]+", "", t.lower())


def _bigrams(s: str) -> set[str]:
    return {s[i:i + 2] for i in range(len(s) - 1)} or {s}


def is_duplicate_title(title: str, seen: list[str], threshold: float = 0.6) -> bool:
    """True if `title` is (nearly) the same headline as one already in `seen` (normalized titles)."""
    norm = _norm_title(title)
    if not norm:
        return True
    grams = _bigrams(norm)
    for other in seen:
        if norm == other or (len(norm) > 12 and (norm in other or other in norm)):
            return True
        og = _bigrams(other)
        if len(grams & og) / len(grams | og) >= threshold:
            return True
    return False


def dedupe_articles(articles: list[dict], seen: list[str] | None = None) -> list[dict]:
    """
    Drop repeated stories (same URL or near-identical headline), keeping order.
    Pass the same `seen` list across calls to dedupe across sectors.
    """
    seen = seen if seen is not None else []
    seen_urls: set[str] = set()
    out = []
    for a in articles:
        url = (a.get("url") or "").split("?")[0].rstrip("/")
        if url and url in seen_urls:
            continue
        if is_duplicate_title(a.get("title", ""), seen):
            continue
        if url:
            seen_urls.add(url)
        seen.append(_norm_title(a.get("title", "")))
        out.append(a)
    return out

# Event words only: sector words (운송, 에너지 …) are used for relevance in
# news_multi.py, not here, otherwise almost every headline gets a 🔔.
HIGH_IMPACT_KEYWORDS = [
    # English
    "earnings", "dividend", "buyback", "merger", "acquisition",
    "rate hike", "rate cut", "recession", "tariff",
    "guidance", "downgrade", "upgrade",
    "contract", "joint venture",
    # Korean
    "실적", "어닝", "배당", "자사주", "합병", "인수", "매각", "분할",
    "수주", "공시", "계약", "유상증자", "상장", "목표가", "밸류업",
]


def _parse_item(item: dict, ticker: str) -> dict | None:
    """Parse a yfinance news item regardless of API version."""
    title, url, source, published = "", "", "", None

    if "content" in item:                        # yfinance 1.x
        c = item["content"]
        title = c.get("title", "")
        for url_key in ("canonicalUrl", "clickThroughUrl"):
            if c.get(url_key, {}).get("url"):
                url = c[url_key]["url"]
                break
        source = (c.get("provider") or {}).get("displayName", "")
        pub_str = c.get("pubDate", "")
        if pub_str:
            try:
                published = datetime.fromisoformat(pub_str.replace("Z", "+00:00")).replace(tzinfo=None)
            except Exception:
                pass
    else:                                        # legacy format
        title = item.get("title", "")
        url = item.get("link", "") or item.get("url", "")
        source = item.get("publisher", "") or item.get("source", "")
        pub_ts = item.get("providerPublishTime", 0)
        if pub_ts:
            try:
                published = datetime.fromtimestamp(int(pub_ts), timezone.utc).replace(tzinfo=None)
            except Exception:
                pass

    if not title:
        return None

    high_impact = any(kw in title.lower() for kw in HIGH_IMPACT_KEYWORDS)
    return {
        "ticker": ticker,
        "title": title,
        "url": url,
        "published": published,
        "high_impact": high_impact,
        "source": source,
    }


def _is_recent(article: dict, hours: int = 24) -> bool:
    pub = article.get("published")
    if not pub:
        return False
    return pub >= utc_now() - timedelta(hours=hours)


@st.cache_data(ttl=600)
def fetch_sector_news(tickers: list[str], max_per_ticker: int = 5) -> list[dict]:
    """
    Fetch news for the given tickers published in the last 24 hours.
    Returns list of article dicts sorted by (high_impact desc, publish time desc).
    """
    articles = []
    cutoff = utc_now() - timedelta(hours=24)

    for ticker in tickers:
        try:
            raw_news = yf.Ticker(ticker).news or []
            count = 0
            for item in raw_news:
                if count >= max_per_ticker:
                    break
                parsed = _parse_item(item, ticker)
                if parsed and parsed["published"] and parsed["published"] >= cutoff:
                    articles.append(parsed)
                    count += 1
        except Exception:
            pass

    articles.sort(key=lambda x: (x["high_impact"], x["published"] or datetime.min), reverse=True)
    return dedupe_articles(articles)


def fetch_all_sector_news(kr_stocks: dict[str, dict[str, str]], max_per_ticker: int = 3) -> dict[str, list[dict]]:
    """
    Fetch last-24h news for all stocks grouped by sector.
    kr_stocks: {sector_name: {ticker: name, ...}}
    Returns: {sector_name: [article, ...]}
    """
    result = {}
    for sector, stocks in kr_stocks.items():
        tickers = list(stocks.keys())
        result[sector] = fetch_sector_news(tickers, max_per_ticker=max_per_ticker)
    return result


def _md_safe(text: str) -> str:
    """Remove characters that break Telegram (legacy) Markdown."""
    return re.sub(r"[*_`\[\]]", "", text or "").strip()


def format_articles_for_telegram(
    articles: list[dict],
    name_map: dict | None = None,
    header: str = "📰 *주요 뉴스*",
) -> str:
    """
    Format articles as one compact Telegram Markdown message.
    Each article: label + linked headline, then source · time (KST).
    """
    if not articles:
        return ""
    lines = [header, ""]
    for a in articles:
        flag = "🔔 " if a.get("high_impact") else ""
        pub = to_kst(a.get("published"))
        ts = pub.strftime("%m/%d %H:%M") if pub else ""
        label = _md_safe((name_map or {}).get(a.get("ticker"), a.get("ticker") or ""))
        title = _md_safe(a.get("title", ""))
        head = f"[{title}]({a['url']})" if a.get("url") else title
        lines.append(f"{flag}*{label}* | {head}" if label else f"{flag}{head}")
        meta = " · ".join(x for x in (_md_safe(a.get("source", "")), ts) if x)
        if meta:
            lines.append(f"   _{meta}_")
    return "\n".join(lines)
