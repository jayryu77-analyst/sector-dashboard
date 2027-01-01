"""
Multi-source news fetcher: yfinance + Naver + NewsAPI + NewsData.io.
All articles filtered to last 24 hours and sector-relevant keywords.
"""

import html
import os
import re
import requests
from datetime import datetime, timedelta, timezone

from data.news import utc_now, dedupe_articles, news_source, KST, SKIPPED, HIGH_IMPACT_KEYWORDS

# ── Keywords ────────────────────────────────────────────────────────────────
TRANSPORT_KEYWORDS = {
    "en": ["shipping", "freight", "forwarding", "logistics", "airlines", "transport", "HMM", "glovis", "korean air", "cj logistics", "pan ocean"],
    "ko": ["운송", "항공", "해운", "물류", "글로비스", "대한항공", "대한통운", "택배", "HMM", "팬오션", "현대글로비스", "한진"],
}

HOLDINGS_KEYWORDS = {
    "en": ["conglomerate", "holding", "trading company", "diversified", "business portfolio", "SK", "Samsung", "LG", "CJ", "LS", "Hanwha", "HD Hyundai"],
    "ko": ["지주회사", "지배구조", "밸류업", "복합기업", "홀딩스", "삼성물산", "한화", "LG", "LS", "CJ", "SK", "HD현대", "HD", "포스코인터내셔널", "LX인터내셔널", "상사"],
}

ENERGY_KEYWORDS = {
    "en": ["energy", "power", "renewable", "electricity", "gas", "utilities", "refinery", "oil", "lng", "kepco", "kogas", "s-oil", "sk innovation"],
    "ko": ["에너지", "전력", "가스", "재생에너지", "발전", "정유", "유가", "정제마진", "LNG", "SK이노베이션", "에쓰오일", "S-Oil", "한국전력", "한전", "가스공사", "전기요금", "GS칼텍스"],
}

ALL_KEYWORDS = {
    "transport": TRANSPORT_KEYWORDS,
    "holdings": HOLDINGS_KEYWORDS,
    "energy": ENERGY_KEYWORDS,
}


# Short tokens like "SK", "LG", "HD" appear in many unrelated headlines,
# so they never count as a match on their own.
_AMBIGUOUS = {"sk", "lg", "ls", "cj", "hd", "gs", "gas", "oil", "power", "energy", "발전", "가스", "전망", "상사"}


# After a 2-letter group name: optional particle/"그룹", then no more letters.
_SHORT_NAME_TAIL = r"(?![a-z])(?:그룹|㈜|은|는|이|가|의|와|과|도|를|을|에)?(?![a-z가-힣])"


def _relevance(title: str, sector: str, company_names: list[str]) -> int:
    """
    Relevance score of a headline for a sector.
      +3 per company name found (e.g. "현대글로비스", "Korean Air")
      +1 per specific sector keyword (ambiguous short words ignored)
    """
    t = (title or "").lower()
    score = 0
    for name in company_names:
        n = name.lower()
        if len(n) <= 2:
            # 2-letter group names (SK, LG, LS, CJ, GS): need a word boundary
            # "SK는", "SK그룹" count; "SK이노베이션", "LG전자", "SKT" don't.
            if re.search(rf"(?<![a-z가-힣]){re.escape(n)}{_SHORT_NAME_TAIL}", t):
                score += 3
        elif n in t:
            score += 3
    kws = ALL_KEYWORDS.get(sector, {})
    for kw in kws.get("en", []) + kws.get("ko", []):
        k = kw.lower()
        if k in _AMBIGUOUS or k in (c.lower() for c in company_names):
            continue
        if k in t:
            score += 1
    return score


def _naver_source(url: str) -> str:
    """Short source label from an article URL (Naver gives no publisher name)."""
    m = re.match(r"https?://(?:www\.|m\.|news\.)?([^/]+)", url or "")
    return m.group(1) if m else "Naver"


# Naver search policy from 2027-01-25: max 20 per page, start ≤ 181, no
# sort=date, 5,000 calls a day. From that day we read NAVER_PAGES pages in
# relevance order and sort by time ourselves. Test with NAVER_POLICY=new / old.
NAVER_POLICY_DATE = datetime(2027, 1, 25, tzinfo=KST)
NAVER_PAGES = 3


def _naver_new_policy() -> bool:
    forced = os.environ.get("NAVER_POLICY", "").strip()
    if forced in ("new", "old"):
        return forced == "new"
    return datetime.now(KST) >= NAVER_POLICY_DATE


def _naver_page(params: dict, client_id: str, client_secret: str) -> tuple[list[dict], str | None]:
    """One Naver request → (articles, error)."""
    from email.utils import parsedate_to_datetime

    try:
        resp = requests.get(
            "https://openapi.naver.com/v1/search/news.json",
            headers={"X-Naver-Client-Id": client_id, "X-Naver-Client-Secret": client_secret},
            params=params,
            timeout=10,
        )
        if resp.status_code != 200:
            return [], f"HTTP {resp.status_code}"
        items = resp.json().get("items", [])
    except Exception as e:
        return [], type(e).__name__

    articles = []
    for item in items:
        # Naver returns HTML-encoded titles
        title = html.unescape(re.sub(r"<[^>]+>", "", item.get("title", "")))
        url_item = item.get("originallink") or item.get("link", "")
        published = None
        try:
            # Naver format: "Mon, 07 Apr 2026 10:30:00 +0900"
            published = (parsedate_to_datetime(item.get("pubDate", ""))
                         .astimezone(timezone.utc).replace(tzinfo=None))
        except Exception:
            pass
        articles.append({
            "title": title,
            "url": url_item,
            "source": _naver_source(url_item),
            "published": published,
        })
    return articles, None


@news_source("네이버")
def fetch_naver_news(query: str, max_results: int = 10):
    """
    Newest articles from the Naver News Search API.
    Requires NAVER_CLIENT_ID and NAVER_CLIENT_SECRET environment variables.
    Returns list of {title, url, published, source} dicts.
    """
    client_id = os.environ.get("NAVER_CLIENT_ID", "").strip()
    client_secret = os.environ.get("NAVER_CLIENT_SECRET", "").strip()
    if not client_id or not client_secret:
        return [], SKIPPED

    if not _naver_new_policy():
        return _naver_page({"query": query, "sort": "date", "display": max_results}, client_id, client_secret)

    found: dict[str, dict] = {}
    error = None
    for page in range(NAVER_PAGES):
        items, error = _naver_page({"query": query, "display": 20, "start": 1 + 20 * page}, client_id, client_secret)
        for a in items:
            found.setdefault(a["url"], a)
        if error or len(items) < 20:
            break
    newest = sorted(found.values(), key=lambda a: a["published"] or datetime.min, reverse=True)
    return newest[:max_results], error


@news_source("구글 뉴스")
def fetch_google_news(query: str, max_results: int = 10, lang: str = "ko"):
    """
    Google News RSS search (no API key needed), last day only.
    lang "ko" → Korean edition, "en" → US edition.
    Returns list of {title, url, published (naive UTC), source} dicts.
    """
    import xml.etree.ElementTree as ET
    from email.utils import parsedate_to_datetime

    if lang == "ko":
        edition = {"hl": "ko", "gl": "KR", "ceid": "KR:ko"}
    else:
        edition = {"hl": "en-US", "gl": "US", "ceid": "US:en"}
    articles = []
    try:
        resp = requests.get(
            "https://news.google.com/rss/search",
            params={"q": f"{query} when:1d", **edition},
            headers={"User-Agent": "Mozilla/5.0 (sector-dashboard)"},
            timeout=10,
        )
        if resp.status_code != 200:
            return [], f"HTTP {resp.status_code}"
        root = ET.fromstring(resp.content)
        for item in root.iter("item"):
            title = html.unescape(item.findtext("title") or "").strip()
            source = (item.findtext("source") or "").strip()
            # Google appends " - 언론사" to every title; keep it in `source` only
            if source and title.endswith(f" - {source}"):
                title = title[: -len(source) - 3].strip()
            published = None
            try:
                published = (parsedate_to_datetime(item.findtext("pubDate") or "")
                             .astimezone(timezone.utc).replace(tzinfo=None))
            except Exception:
                pass
            articles.append({
                "title": title,
                "url": (item.findtext("link") or "").strip(),
                "source": source or "Google News",
                "published": published,
            })
            if len(articles) >= max_results:
                break
    except Exception as e:
        return articles, type(e).__name__
    return articles, None


@news_source("NewsAPI")
def fetch_newsapi_news(query: str, max_results: int = 10):
    """
    Fetch news from NewsAPI.org.
    Requires NEWSAPI_KEY environment variable.
    """
    api_key = os.environ.get("NEWSAPI_KEY", "").strip()
    if not api_key:
        return [], SKIPPED

    articles = []
    try:
        url = "https://newsapi.org/v2/everything"
        params = {
            "q": query,
            "sortBy": "publishedAt",
            "language": "en",
            "pageSize": max_results,
            "apiKey": api_key,
        }
        resp = requests.get(url, params=params, timeout=10)
        if resp.status_code != 200:
            return [], f"HTTP {resp.status_code}"
        data = resp.json()
        for item in data.get("articles", []):
            pub_str = item.get("publishedAt", "")
            published = None
            if pub_str:
                try:
                    published = datetime.fromisoformat(pub_str.replace("Z", "+00:00")).replace(tzinfo=None)
                except Exception:
                    pass
            articles.append({
                "title": item.get("title", ""),
                "url": item.get("url", ""),
                "source": item.get("source", {}).get("name", "NewsAPI"),
                "published": published,
            })
    except Exception as e:
        return articles, type(e).__name__
    return articles, None


@news_source("NewsData")
def fetch_newsdata_news(query: str, max_results: int = 10):
    """
    Fetch news from NewsData.io (supports Korean + English).
    Requires NEWSDATA_KEY environment variable.
    """
    api_key = os.environ.get("NEWSDATA_KEY", "").strip()
    if not api_key:
        return [], SKIPPED

    articles = []
    try:
        url = "https://newsdata.io/api/1/news"
        params = {
            "q": query,
            "sortby": "publish_date",
            "language": "en,ko",
            "max": max_results,
            "apikey": api_key,
        }
        resp = requests.get(url, params=params, timeout=10)
        if resp.status_code != 200:
            return [], f"HTTP {resp.status_code}"
        data = resp.json()
        for item in data.get("results", []):
            pub_str = item.get("pubDate", "")
            published = None
            if pub_str:
                try:
                    published = datetime.fromisoformat(pub_str.replace("Z", "+00:00")).replace(tzinfo=None)
                except Exception:
                    pass
            articles.append({
                "title": item.get("title", ""),
                "url": item.get("link", ""),
                "source": item.get("source_id", "NewsData.io"),
                "published": published,
            })
    except Exception as e:
        return articles, type(e).__name__
    return articles, None


@news_source("yfinance")
def fetch_yfinance_news(ticker: str, max_results: int = 5):
    """Wrapper around yfinance news fetch."""
    import yfinance as yf
    from data.news import _parse_item

    articles = []
    try:
        raw_news = yf.Ticker(ticker).news or []
        for i, item in enumerate(raw_news[:max_results]):
            parsed = _parse_item(item, ticker)
            if parsed:
                articles.append({
                    "title": parsed["title"],
                    "url": parsed["url"],
                    "source": parsed["source"] or "yfinance",
                    "published": parsed["published"],
                    "ticker": ticker,
                })
    except Exception as e:
        return articles, type(e).__name__
    return articles, None


def fetch_all_sources_for_sector(
    sector: str,
    ticker_names: dict[str, str] | None = None,
    max_per_source: int = 5,
    ko_names: dict[str, str] | None = None,
    min_score: int = 2,
) -> list[dict]:
    """
    Fetch news for a sector from all available sources (last 24h):
    Naver, Google News (no key), NewsAPI, NewsData.io, yfinance.
    sector:       "transport", "holdings", or "energy"
    ticker_names: {ticker: English name} for the sector's stocks
    ko_names:     {ticker: Korean name}; used for Naver searches and matching
    min_score:    minimum relevance (a company name = 3, a keyword = 1);
                  headlines below it are dropped as unrelated.
    Returns up to 15 articles, most relevant first, duplicates removed.
    """
    cutoff = utc_now() - timedelta(hours=24)
    ticker_names = ticker_names or {}
    ko_names = ko_names or {}
    tickers = list(ticker_names.keys())
    company_ko = [ko_names[t] for t in tickers if t in ko_names]
    company_en = [ticker_names[t] for t in tickers]
    company_names = company_ko + company_en

    all_articles: list[dict] = []

    # ── Naver + Google News: one search per Korean company name ────────────
    # (Naver has no OR search; Google News needs no API key, so Korean news
    #  arrives even when no news keys are set.)
    search_terms = company_ko or ALL_KEYWORDS.get(sector, {}).get("ko", [])[:3]
    for term in search_terms:
        all_articles.extend(fetch_naver_news(term, max_per_source))
        # Quote short names ("SK", "LG") so Google matches the exact word
        all_articles.extend(fetch_google_news(f'"{term}"' if len(term) <= 3 else term, max_per_source))

    # ── NewsAPI / NewsData.io: English company names, OR query ─────────────
    if company_en:
        query = " OR ".join(f'"{n}"' for n in company_en[:6])
        all_articles.extend(fetch_newsapi_news(query, max_per_source))
        all_articles.extend(fetch_newsdata_news(query, max_per_source))

    # ── yfinance (ticker-specific) ───────────────────────────────────────
    for ticker in tickers:
        all_articles.extend(fetch_yfinance_news(ticker, max_per_source))

    # ── Keep last 24h + relevant only ───────────────────────────────────
    scored = []
    for a in all_articles:
        pub = a.get("published")
        if not pub or pub < cutoff or not a.get("title"):
            continue
        score = _relevance(a["title"], sector, company_names)
        if score < min_score:
            continue
        a = dict(a)
        a["score"] = score
        a.setdefault("high_impact", any(kw in a["title"].lower() for kw in HIGH_IMPACT_KEYWORDS))
        scored.append(a)

    # Most relevant first, then newest; then drop repeated stories
    scored.sort(key=lambda a: (a["score"], a["published"]), reverse=True)
    return dedupe_articles(scored)[:15]


# ── Earnings / valuation news (Telegram briefing) ────────────────────────────
EARNINGS_VALUATION_KEYWORDS = [
    "실적", "영업이익", "매출", "순이익", "어닝", "컨센서스", "잠정",
    "목표주가", "목표가", "투자의견", "밸류에이션", "per", "pbr", "저평가",
    "배당", "주주환원", "밸류업", "자사주",
]


def _matched_company(title: str, ko_names: dict[str, str]) -> str | None:
    """Korean name of the first company in ko_names that the headline names."""
    t = (title or "").lower()
    # Longest names first, so "SK이노베이션" wins over "SK"
    for name in sorted(ko_names.values(), key=len, reverse=True):
        n = name.lower()
        if len(n) <= 2:
            if re.search(rf"(?<![a-z가-힣]){re.escape(n)}{_SHORT_NAME_TAIL}", t):
                return name
        elif n in t:
            return name
    return None


def fetch_earnings_valuation_news(ko_names: dict[str, str], max_per_query: int = 15) -> list[dict]:
    """
    Last-24h headlines about earnings, target prices, valuation or shareholder
    returns of the given companies ({ticker: Korean name}).
    Each article gets "company" = the Korean name it mentions.
    Uses Google News (no key) and Naver (if keys set). Newest first, deduped.
    """
    cutoff = utc_now() - timedelta(hours=24)
    names = list(dict.fromkeys(ko_names.values()))
    topic = "(실적 OR 영업이익 OR 목표주가 OR 투자의견 OR 밸류에이션 OR 배당)"
    raw: list[dict] = []
    # Google News OR query, ~6 companies per request
    for i in range(0, len(names), 6):
        group = " OR ".join(f'"{n}"' for n in names[i:i + 6])
        raw.extend(fetch_google_news(f"({group}) {topic}", max_per_query))
    for n in names:
        raw.extend(fetch_naver_news(f"{n} 실적", 5))

    out = []
    for a in raw:
        pub = a.get("published")
        title = a.get("title", "")
        if not pub or pub < cutoff:
            continue
        company = _matched_company(title, ko_names)
        if not company or not any(k in title.lower() for k in EARNINGS_VALUATION_KEYWORDS):
            continue
        out.append({**a, "company": company, "ticker": company, "high_impact": False})
    out.sort(key=lambda a: a["published"], reverse=True)
    return dedupe_articles(out)


def clear_news_cache() -> None:
    """Forget cached news (also cached failures) so the next call fetches again."""
    for f in (fetch_naver_news, fetch_google_news, fetch_newsapi_news,
              fetch_newsdata_news, fetch_yfinance_news):
        f.clear()
