"""Wildberries API — поиск и получение цены."""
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
    "Accept": "*/*",
    "Accept-Language": "ru-RU,ru;q=0.9",
    "Origin": "https://www.wildberries.ru",
    "Referer": "https://www.wildberries.ru/",
}

# Дефолтный регион — Москва
_DEST = "-1257786"

# Несколько версий search API — пробуем по очереди
_SEARCH_ENDPOINTS = [
    "https://search.wb.ru/exactmatch/ru/common/v5/search",
    "https://search.wb.ru/exactmatch/ru/common/v4/search",
    "https://search.wb.ru/exactmatch/ru/common/v9/search",
]

_CARD_ENDPOINTS = [
    "https://card.wb.ru/cards/v2/detail",
    "https://card.wb.ru/cards/detail",
    "https://card.wb.ru/cards/v1/detail",
]


def _extract_price(item: dict) -> Optional[float]:
    """
    Извлекает цену из объекта товара WB.
    Пробует все известные поля — API периодически меняет структуру.
    """
    # 1) Прямые поля на уровне товара (kopecks → rubles)
    for field in ("salePriceU", "priceU", "salePrice", "price"):
        v = item.get(field)
        if v and isinstance(v, (int, float)) and v > 0:
            # Если значение > 10000 — скорее всего копейки
            return round(v / 100, 2) if v > 10000 else float(v)

    # 2) Через sizes[]
    for size in item.get("sizes", []):
        price_obj = size.get("price", {}) or {}
        for subfield in ("total", "basic", "product", "salePrice"):
            v = price_obj.get(subfield)
            if v and isinstance(v, (int, float)) and v > 0:
                return round(v / 100, 2) if v > 10000 else float(v)

    # 3) Поле extended
    extended = item.get("extended", {}) or {}
    for field in ("basicSalePrice", "clientSalePrice", "basicPrice"):
        v = extended.get(field)
        if v and isinstance(v, (int, float)) and v > 0:
            return round(v / 100, 2) if v > 10000 else float(v)

    # 4) Поле log
    log = item.get("log", {}) or {}
    v = log.get("price")
    if v and isinstance(v, (int, float)) and v > 0:
        return round(v / 100, 2) if v > 10000 else float(v)

    return None


def _build_search_params(query: str, limit: int) -> dict:
    return {
        "query": query,
        "resultset": "catalog",
        "limit": str(limit),
        "sort": "priceup",
        "suppressSpellcheck": "false",
        "lang": "ru",
        "locale": "ru",
        "curr": "rub",
        "dest": _DEST,
        "appType": "1",
        "spp": "30",
    }


async def search(query: str, limit: int = 10) -> list:
    """
    Поиск на WB. Пробует несколько endpoint'ов.
    Возвращает список отсортированных по цене товаров.
    """
    params = _build_search_params(query, limit + 4)  # берём с запасом

    last_error = ""
    for endpoint in _SEARCH_ENDPOINTS:
        try:
            async with aiohttp.ClientSession(headers=_HEADERS) as session:
                async with session.get(
                    endpoint, params=params, timeout=_TIMEOUT
                ) as r:
                    if r.status != 200:
                        last_error = f"HTTP {r.status}"
                        continue
                    data = await r.json(content_type=None)

            products_raw = data.get("data", {}).get("products", [])
            if not products_raw:
                last_error = "пустой список products"
                continue

            results = []
            for item in products_raw:
                price = _extract_price(item)
                if not price:
                    continue
                pid = str(item.get("id", ""))
                if not pid:
                    continue
                brand = item.get("brand", "") or ""
                name = item.get("name", "") or ""
                results.append({
                    "id": pid,
                    "name": name[:120],
                    "brand": brand[:60],
                    "price": price,
                    "url": f"https://www.wildberries.ru/catalog/{pid}/detail.aspx",
                    "marketplace": "wb",
                })

            if not results:
                last_error = "товары есть, но цены не распознаны"
                logger.debug("WB: первый товар RAW = %s", json.dumps(products_raw[0] if products_raw else {}, ensure_ascii=False)[:500])
                continue

            logger.info("WB: найдено %d товаров по «%s»", len(results), query)
            return sorted(results, key=lambda x: x["price"])[:limit]

        except asyncio.TimeoutError:
            last_error = "таймаут"
        except Exception as e:
            last_error = str(e)
            logger.warning("WB search endpoint %s: %s", endpoint, e)

    logger.error("WB search «%s» — все endpoint'ы не ответили: %s", query, last_error)
    return []


async def get_price(product_id: str) -> Optional[float]:
    """Получить актуальную цену конкретного товара по ID."""
    params = {
        "appType": "1",
        "curr": "rub",
        "dest": _DEST,
        "nm": str(product_id),
        "spp": "30",
    }
    for endpoint in _CARD_ENDPOINTS:
        try:
            async with aiohttp.ClientSession(headers=_HEADERS) as session:
                async with session.get(
                    endpoint, params=params, timeout=_TIMEOUT
                ) as r:
                    if r.status != 200:
                        continue
                    data = await r.json(content_type=None)
            items = data.get("data", {}).get("products", [])
            if not items:
                continue
            price = _extract_price(items[0])
            if price:
                return price
        except asyncio.TimeoutError:
            pass
        except Exception as e:
            logger.warning("WB get_price pid=%s endpoint=%s: %s", product_id, endpoint, e)
    return None


def extract_wb_id_from_url(url: str) -> Optional[str]:
    """Извлекает ID товара из ссылки WB."""
    m = re.search(r"wildberries\.ru/catalog/(\d+)", url)
    if m:
        return m.group(1)
    m = re.search(r"/(\d{6,12})/detail", url)
    if m:
        return m.group(1)
    return None


async def get_product_by_id(product_id: str) -> Optional[dict]:
    """Получить данные товара по ID (для обработки вставленной ссылки)."""
    params = {
        "appType": "1", "curr": "rub", "dest": _DEST,
        "nm": str(product_id), "spp": "30",
    }
    for endpoint in _CARD_ENDPOINTS:
        try:
            async with aiohttp.ClientSession(headers=_HEADERS) as session:
                async with session.get(endpoint, params=params, timeout=_TIMEOUT) as r:
                    if r.status != 200:
                        continue
                    data = await r.json(content_type=None)
            items = data.get("data", {}).get("products", [])
            if not items:
                continue
            item = items[0]
            price = _extract_price(item)
            if not price:
                continue
            return {
                "id": str(product_id),
                "name": item.get("name", f"Товар WB #{product_id}"),
                "brand": item.get("brand", ""),
                "price": price,
                "url": f"https://www.wildberries.ru/catalog/{product_id}/detail.aspx",
                "marketplace": "wb",
            }
        except Exception as e:
            logger.warning("WB get_product_by_id %s: %s", product_id, e)
    return None
