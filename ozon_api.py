"""Работа с API Ozon."""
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
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ru-RU,ru;q=0.9",
    "x-o3-app-name": "ozon-front",
    "x-o3-app-version": "2.96.0",
    "x-o3-device-type": "desktop",
    "Referer": "https://www.ozon.ru/",
}


def _extract_price(product: dict) -> Optional[float]:
    """Извлечь цену из объекта товара Ozon (несколько возможных форматов)."""
    # Формат 1: mainState → atom → price
    for state in product.get("mainState", []):
        for atom in state.get("atom", []):
            price_data = atom.get("priceV2", {}) or atom.get("price", {})
            if price_data:
                raw = (
                    price_data.get("price", "")
                    or price_data.get("minSalePrice", "")
                    or ""
                )
                # Цена в строке вида "1 234 ₽" или "1234.00"
                digits = "".join(c for c in str(raw) if c.isdigit() or c == ".")
                try:
                    return float(digits)
                except ValueError:
                    continue
    # Формат 2: прямые поля
    for field in ("finalPrice", "price", "salePrice"):
        raw = product.get(field)
        if raw:
            digits = "".join(c for c in str(raw) if c.isdigit() or c == ".")
            try:
                return float(digits) if digits else None
            except ValueError:
                pass
    return None


async def search(query: str, limit: int = 10) -> list[dict]:
    """Поиск на Ozon. Возвращает список товаров, отсортированных по цене."""
    url = "https://www.ozon.ru/api/composer-api.bx/page/json/v2"
    params = {
        "url": f"/search/?text={query}&sorting=price&from_global=true",
    }
    try:
        async with aiohttp.ClientSession(headers=_HEADERS) as session:
            async with session.get(
                url, params=params, timeout=aiohttp.ClientTimeout(total=15)
            ) as r:
                if r.status != 200:
                    logger.warning("Ozon search HTTP %s", r.status)
                    return []
                data = await r.json(content_type=None)
    except Exception as e:
        logger.error("Ozon search error: %s", e)
        return []

    # Ozon возвращает данные в widgetStates → searchResultsV2
    widget_states = data.get("widgetStates", {})
    products_raw = []

    for key, value in widget_states.items():
        if "searchResultsV2" in key or "tileGrid" in key:
            try:
                import json
                items_data = json.loads(value) if isinstance(value, str) else value
                products_raw = items_data.get("items", [])
                if products_raw:
                    break
            except Exception:
                continue

    result = []
    seen_ids = set()

    for item in products_raw:
        try:
            pid = str(item.get("id") or item.get("sku") or "")
            if not pid or pid in seen_ids:
                continue
            seen_ids.add(pid)

            # Название
            name = (
                item.get("name")
                or item.get("title")
                or _find_nested(item, "title")
                or "Товар Ozon"
            )

            # Цена
            price = _extract_price(item)
            if not price:
                # Попробуем достать из вложенных структур
                price = _find_price_deep(item)
            if not price or price <= 0:
                continue

            # URL
            link = item.get("action", {}).get("link") or item.get("link") or f"/product/{pid}/"
            if not link.startswith("http"):
                link = "https://www.ozon.ru" + link

            result.append({
                "id": pid,
                "name": str(name)[:120],
                "brand": item.get("brand", ""),
                "price": price,
                "url": link,
                "marketplace": "ozon",
            })
        except Exception:
            continue

    return sorted(result, key=lambda x: x["price"])[:limit]


def _find_nested(obj: dict, key: str):
    """Рекурсивный поиск значения по ключу."""
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            found = _find_nested(v, key)
            if found:
                return found
    elif isinstance(obj, list):
        for item in obj:
            found = _find_nested(item, key)
            if found:
                return found
    return None


def _find_price_deep(obj, depth: int = 0) -> Optional[float]:
    """Рекурсивно ищет числовую цену в объекте."""
    if depth > 6:
        return None
    if isinstance(obj, dict):
        for k, v in obj.items():
            if "price" in k.lower() and isinstance(v, (int, float)) and v > 0:
                return float(v)
            if "price" in k.lower() and isinstance(v, str):
                digits = "".join(c for c in v if c.isdigit() or c == ".")
                try:
                    val = float(digits)
                    if val > 0:
                        return val
                except ValueError:
                    pass
            result = _find_price_deep(v, depth + 1)
            if result:
                return result
    elif isinstance(obj, list):
        for item in obj:
            result = _find_price_deep(item, depth + 1)
            if result:
                return result
    return None


async def get_price(product_id: str) -> Optional[float]:
    """Получить актуальную цену товара Ozon по ID."""
    url = "https://www.ozon.ru/api/composer-api.bx/page/json/v2"
    params = {"url": f"/product/{product_id}/"}
    try:
        async with aiohttp.ClientSession(headers=_HEADERS) as session:
            async with session.get(
                url, params=params, timeout=aiohttp.ClientTimeout(total=15)
            ) as r:
                if r.status != 200:
                    return None
                data = await r.json(content_type=None)

        widget_states = data.get("widgetStates", {})
        for key, value in widget_states.items():
            if "webPrice" in key or "price" in key.lower():
                try:
                    import json
                    price_data = json.loads(value) if isinstance(value, str) else value
                    price = _find_price_deep(price_data)
                    if price and price > 0:
                        return price
                except Exception:
                    continue
        return None
    except Exception as e:
        logger.error("Ozon price error pid=%s: %s", product_id, e)
        return None
