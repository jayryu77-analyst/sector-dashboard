"""
Korean corporate disclosures (공시) from OpenDART for the stocks in KR_STOCKS.

Needs a free OpenDART key in DART_API_KEY (https://opendart.fss.or.kr → 인증키 신청).
Without the key every function returns [] and the briefing simply skips 공시.
"""

import os
from datetime import datetime, timedelta, timezone

import requests

KST = timezone(timedelta(hours=9))
_LIST_URL = "https://opendart.fss.or.kr/api/list.json"


def fetch_recent_disclosures(
    stock_codes: dict[str, str],
    days: int = 1,
    max_pages: int = 30,
) -> list[dict]:
    """
    Filings of the given companies over the last `days` days (KST, today included).
    stock_codes: {6-digit code: display name}, e.g. {"003490": "대한항공"}
    Returns [{code, name, title, filer, date, url}] newest first.
    """
    api_key = os.environ.get("DART_API_KEY", "").strip()
    if not api_key or not stock_codes:
        return []

    today = datetime.now(KST)
    params = {
        "crtfc_key": api_key,
        "bgn_de": (today - timedelta(days=days)).strftime("%Y%m%d"),
        "end_de": today.strftime("%Y%m%d"),
        "page_count": 100,
        "corp_cls": "Y",  # KOSPI only (all KR_STOCKS are KOSPI) → fewer pages
    }
    found: list[dict] = []
    page, total_pages = 1, 1
    # Listing without corp_code returns every company's filings; page through
    # them and keep ours (stock_code is in each row).
    while page <= min(total_pages, max_pages):
        try:
            resp = requests.get(_LIST_URL, params={**params, "page_no": page}, timeout=10)
            data = resp.json()
        except Exception as e:
            print(f"  DART request failed: {e}")
            break
        if data.get("status") != "000":
            if data.get("status") != "013":  # 013 = no data
                print(f"  DART error {data.get('status')}: {data.get('message')}")
            break
        total_pages = int(data.get("total_page", 1) or 1)
        for row in data.get("list", []):
            code = (row.get("stock_code") or "").strip()
            if code in stock_codes:
                found.append({
                    "code": code,
                    "name": stock_codes[code],
                    "title": " ".join((row.get("report_nm") or "").split()),
                    "filer": row.get("flr_nm", ""),
                    "date": row.get("rcept_dt", ""),
                    "url": f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={row.get('rcept_no', '')}",
                })
        page += 1
    found.sort(key=lambda r: (r["date"], r["url"]), reverse=True)
    return found
