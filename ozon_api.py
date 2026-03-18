"""Ozon API — поиск и получение цены с множественными fallback-стратегиями."""
import asyncio
import json
import logging
import re
from typing import Optional

import aiohttp

logger = logging.getLogger(__name__)

_TIMEOUT = aiohttp.ClientTimeout(total=20)

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ru-RU,ru;q=0.9",
    "x-o3-app-name": "ozon-front",
    "x-o3-app-version": "3.0.0",
    "x-o3-device-type": "desktop",
    "Referer": "https://www.ozon.ru/",
    "Origin": "https://www.ozon.ru",
}

_SEARCH_URLS = [
    "https://www.ozon.ru/api/composer-api.bx/page/json/v2",
    "https://www.ozon.ru/api/entrypoint-api.bx/page/json/v2",
]

_SEARCH_KEYS = {
    "searchresultsv2", "tilegrid", "searchresults",
    "catalogproducts", "productlist", "verticalprodductsnippet",
    "searchtile", "cms-search", "productgrid",
}


# ── Утилиты ──────────────────────────────────────────────────────

def _to_float(v) -> Optional[float]:
    if isinstance(v, (int, float)) and 50 < v < 15_000_000:
        # Если очень большое — копейки
        return round(v / 100, 2) if v > 100_000 else float(v)
    if isinstance(v, str):
        clean = re.sub(r"[^\d.]", "", v.replace(",", "."))
        try:
            f = float(clean.split(".")[0]) if clean.count(".") > 1 else float(clean)
            if 50 < f < 15_000_000:
                return f
        except ValueError:
            pass
    return None


def _deep_price(obj, depth=0) -> Optional[float]:
    """Рекурсивно ищет числовую цену в любой вложенной структуре."""
    if depth > 9:
        return None
    if isinstance(obj, dict):
        # Сначала прямые совпадения
        for k in ("price", "finalPrice", "salePrice", "cardPrice",
                  "minPrice", "priceWithCard", "basePrice", "currentPrice"):
            v = obj.get(k)
            if v is not None:
                p = _to_float(v)
                if p:
                    return p
        for k, v in obj.items():
            if "price" in k.lower():
                p = _to_float(v)
                if p:
                    return p
        for v in obj.values():
            p = _deep_price(v, depth + 1)
            if p:
                return p
    elif isinstance(obj, list):
        for item in obj:
            p = _deep_price(item, depth + 1)
            if p:
                return p
    return None


def _deep_find(obj, key: str, depth=0):
    """Рекурсивный поиск значения по ключу."""
    if depth > 8:
        return None
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            r = _deep_find(v, key, depth + 1)
            if r:
                return r
    elif isinstance(obj, list):
        for item in obj:
            r = _deep_find(item, key, depth + 1)
            if r:
                return r
    return None


# ── Парсинг одного товара ─────────────────────────────────────────

def _parse_item(item: dict) -> Optional[dict]:
    # ID
    pid = None
    for f in ("id", "sku", "itemId", "productId", "skuId"):
        v = item.get(f)
        if v:
            pid = str(v)
            break
    if not pid:
        return None

    # Название
    name = None
    for f in ("name", "title", "displayName", "shortName"):
        v = item.get(f)
        if isinstance(v, str) and v.strip():
            name = v.strip()
            break
    if not name:
        v = _deep_find(item, "title") or _deep_find(item, "name")
        if v and isinstance(v, str):
            name = v.strip()
    if not name:
        name = f"Товар Ozon #{pid}"

    # Цена
    price = _deep_price(item)
    if not price:
        return None

    # URL
    link = (
        (item.get("action") or {}).get("link")
        or item.get("link")
        or item.get("url")
        or f"/product/{pid}/"
    )
    if not str(link).startswith("http"):
        link = "https://www.ozon.ru" + str(link).split("?")[0]

    brand = item.get("brand") or item.get("brandName") or ""
    if isinstance(brand, dict):
        brand = brand.get("name", "")

    return {
        "id": pid,
        "name": name[:120],
        "brand": str(brand)[:60],
        "price": price,
        "url": link,
        "marketplace": "ozon",
    }


# ── Парсинг widgetStates ──────────────────────────────────────────

def _items_from_widget(data: dict) -> list:
    for path in (
        ("items",),
        ("products",),
        ("data", "items"),
        ("data", "products"),
        ("searchResults", "items"),
    ):
        obj = data
        for key in path:
            obj = (obj or {}).get(key)
        if isinstance(obj, list) and obj:
            return obj
    return []


def _parse_widgets(widget_states: dict) -> list:
    results = []
    seen = set()
    for key, raw in widget_states.items():
        if not any(sk in key.lower() for sk in _SEARCH_KEYS):
            continue
        try:
            data = json.loads(raw) if isinstance(raw, str) else raw
        except Exception:
            continue
        for item in _items_from_widget(data):
            parsed = _parse_item(item)
            if parsed and parsed["id"] not in seen:
                seen.add(parsed["id"])
                results.append(parsed)
    return results


# ── Regex fallback ────────────────────────────────────────────────

def _regex_fallback(text: str) -> list:
    results = []
    seen = set()
    # Ищем пары id + цена
    for pid, price_raw in re.findall(
        r'"(?:sku|id)"\s*:\s*(\d{4,12}).{0,1000}?"(?:price|finalPrice|salePrice)"\s*:\s*"?([\d\s]{2,9})"?',
        text
    )[:25]:
        if pid in seen:
            continue
        p = _to_float(price_raw.replace(" ", ""))
        if p:
            seen.add(pid)
            results.append({
                "id": pid,
                "name": f"Товар Ozon #{pid}",
                "brand": "",
                "price": p,
                "url": f"https://www.ozon.ru/product/{pid}/",
                "marketplace": "ozon",
            })
    return results


# ── Публичный интерфейс ───────────────────────────────────────────

async def search(query: str, limit: int = 10) -> list:
    query_enc = query.replace(" ", "+")
    search_paths = [
        f"/search/?text={query_enc}&sorting=price&from_global=true",
        f"/search/?text={query_enc}&sorting=price",
        f"/category/shiny-i-diski-8268/?text={query_enc}&sorting=price",  # шины
    ]

    raw_text = ""
    data = {}

    for base_url in _SEARCH_URLS:
        if data:
            break
        for path in search_paths:
            try:
                url = f"{base_url}?url={path}"
                async with aiohttp.ClientSession(headers=_HEADERS) as session:
                    async with session.get(url, timeout=_TIMEOUT) as r:
                        if r.status != 200:
                            continue
                        raw_text = await r.text()
                        try:
                            data = json.loads(raw_text)
                            if data.get("widgetStates"):
                                break
                        except Exception:
                            pass
            except Exception as e:
                logger.warning("Ozon search %s: %s", base_url, e)

    if not raw_text:
        return []

    results = []

    # Стратегия 1: widgetStates
    if data.get("widgetStates"):
        results = _parse_widgets(data["widgetStates"])

    # Стратегия 2: regex
    if not results:
        results = _regex_fallback(raw_text)

    if results:
        logger.info("Ozon: %d товаров по «%s»", len(results), query)
        return sorted(results, key=lambda x: x["price"])[:limit]

    logger.warning("Ozon: ничего по «%s»", query)
    return []


async def get_price(product_id: str) -> Optional[float]:
    for base_url in _SEARCH_URLS:
        try:
            url = f"{base_url}?url=/product/{product_id}/"
            async with aiohttp.ClientSession(headers=_HEADERS) as session:
                async with session.get(url, timeout=_TIMEOUT) as r:
                    if r.status != 200:
                        continue
                    raw = await r.text()
            try:
                data = json.loads(raw)
                for key, val in data.get("widgetStates", {}).items():
                    if "price" not in key.lower() and "product" not in key.lower():
                        continue
                    try:
                        wd = json.loads(val) if isinstance(val, str) else val
                        p = _deep_price(wd)
                        if p:
                            return p
                    except Exception:
                        pass
            except Exception:
                pass
            # Regex fallback
            for pr in re.findall(
                r'"(?:price|finalPrice|salePrice)"\s*:\s*"?([\d\s]{3,9})"?', raw
            )[:10]:
                p = _to_float(pr.replace(" ", ""))
                if p:
                    return p
        except Exception as e:
            logger.warning("Ozon get_price %s: %s", product_id, e)
    return None


def extract_ozon_id_from_url(url: str) -> Optional[str]:
    """Извлекает ID товара из ссылки Ozon."""
    m = re.search(r"ozon\.ru/product/[^/]+-(\d+)", url)
    if m:
        return m.group(1)
    m = re.search(r"ozon\.ru/product/(\d+)", url)
    if m:
        return m.group(1)
    m = re.search(r"/(\d{6,12})/?$", url.rstrip("/"))
    if m:
        return m.group(1)
    return None


async def get_product_by_id(product_id: str) -> Optional[dict]:
    """Получить данные товара Ozon по ID."""
    for base_url in _SEARCH_URLS:
        try:
            url = f"{base_url}?url=/product/{product_id}/"
            async with aiohttp.ClientSession(headers=_HEADERS) as session:
                async with session.get(url, timeout=_TIMEOUT) as r:
                    if r.status != 200:
                        continue
                    raw = await r.text()
            try:
                data = json.loads(raw)
                ws = data.get("widgetStates", {})
                for key, val in ws.items():
                    if "webProductHeading" in key or "productTitle" in key:
                        try:
                            wd = json.loads(val) if isinstance(val, str) else val
                            name = wd.get("title") or wd.get("name") or ""
                            if name:
                                price = _deep_price(ws)
                                if price:
                                    return {
                                        "id": product_id,
                                        "name": str(name)[:120],
                                        "brand": "",
                                        "price": price,
                                        "url": f"https://www.ozon.ru/product/{product_id}/",
                                        "marketplace": "ozon",
                                    }
                        except Exception:
                            pass
            except Exception:
                pass
        except Exception as e:
            logger.warning("Ozon get_product_by_id %s: %s", product_id, e)
    return None
