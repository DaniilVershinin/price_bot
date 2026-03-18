"""Работа с API Wildberries."""
import asyncio
import logging
from typing import Optional
import aiohttp

logger = logging.getLogger(__name__)

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "*/*",
    "Accept-Language": "ru-RU,ru;q=0.9",
}
_DEST = "-1257786"


def _parse_price(item: dict) -> Optional[float]:
    for size in item.get("sizes", []):
        raw = size.get("price", {}).get("total", 0)
        if raw and raw > 0:
            return raw / 100
    return None


async def search(query: str, limit: int = 10) -> list[dict]:
    """Поиск на WB. Возвращает список товаров, отсортированных по цене."""
    params = {
        "query": query,
        "resultset": "catalog",
        "limit": str(limit),
        "sort": "priceup",
        "lang": "ru",
        "locale": "ru",
        "curr": "rub",
        "dest": _DEST,
        "appType": "1",
    }
    try:
        async with aiohttp.ClientSession(headers=_HEADERS) as session:
            async with session.get(
                "https://search.wb.ru/exactmatch/ru/common/v5/search",
                params=params,
                timeout=aiohttp.ClientTimeout(total=15),
            ) as r:
                if r.status != 200:
                    logger.warning("WB search HTTP %s", r.status)
                    return []
                data = await r.json(content_type=None)
    except Exception as e:
        logger.error("WB search error: %s", e)
        return []

    result = []
    for item in data.get("data", {}).get("products", []):
        price = _parse_price(item)
        if not price:
            continue
        pid = str(item["id"])
        result.append({
            "id": pid,
            "name": item.get("name", ""),
            "brand": item.get("brand", ""),
            "price": price,
            "url": f"https://www.wildberries.ru/catalog/{pid}/detail.aspx",
            "marketplace": "wb",
        })
    return sorted(result, key=lambda x: x["price"])


async def get_price(product_id: str) -> Optional[float]:
    """Получить актуальную цену товара по ID."""
    params = {"appType": "1", "curr": "rub", "dest": _DEST, "nm": product_id}
    try:
        async with aiohttp.ClientSession(headers=_HEADERS) as session:
            async with session.get(
                "https://card.wb.ru/cards/v2/detail",
                params=params,
                timeout=aiohttp.ClientTimeout(total=15),
            ) as r:
                if r.status != 200:
                    return None
                data = await r.json(content_type=None)
        items = data.get("data", {}).get("products", [])
        return _parse_price(items[0]) if items else None
    except Exception as e:
        logger.error("WB price error pid=%s: %s", product_id, e)
        return None
