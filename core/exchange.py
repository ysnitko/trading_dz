import json
import time
import hmac
import hashlib
import urllib.parse
import math
import asyncio
import aiohttp
from typing import Optional, Dict, Union, Any

# Импортируем ключи Dzengi
from config import DZENGI_API_KEY, DZENGI_API_SECRET, DZENGI_API_BASE, PAIRS, DEFAULT_LEVERAGE

last_error_time = 0

# =========================================================
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ DZENGI
# =========================================================


def sign(params: Dict) -> str:
    """Генерирует HMAC SHA256 подпись в стиле Binance/Dzengi"""
    query_string = urllib.parse.urlencode(sorted(params.items()))
    signature = hmac.new(
        DZENGI_API_SECRET.encode("utf-8"),
        query_string.encode("utf-8"),
        hashlib.sha256
    ).hexdigest()
    return signature


async def private_request_async(path: str, params: Dict = None, method: str = "GET", retries: int = 3) -> Dict:
    """Асинхронный приватный запрос с подписью"""
    if params is None:
        params = {}

    headers = {"X-MBX-APIKEY": DZENGI_API_KEY}

    async with aiohttp.ClientSession() as session:
        for attempt in range(retries):
            try:
                payload = params.copy()
                payload["timestamp"] = int(time.time() * 1000)
                payload["recvWindow"] = 5000

                # 1. Генерируем подпись из отсортированных параметров
                signature = sign(payload)

                # 2. ВАЖНО: Сортируем сам payload по алфавиту перед сборкой URL
                sorted_payload = dict(sorted(payload.items()))

                # 3. Добавляем подпись в конец (она не участвует в сортировке)
                sorted_payload["signature"] = signature

                # 4. Собираем правильный URL
                encoded_query = urllib.parse.urlencode(sorted_payload)
                url = f"{DZENGI_API_BASE}{path}?{encoded_query}"

                if method.upper() == "GET":
                    async with session.get(url, headers=headers, timeout=15) as r:
                        r.raise_for_status()
                        return await r.json()
                elif method.upper() == "DELETE":
                    async with session.delete(url, headers=headers, timeout=15) as r:
                        r.raise_for_status()
                        return await r.json()
                else:
                    async with session.post(url, headers=headers, timeout=15) as r:
                        r.raise_for_status()
                        return await r.json()

            except aiohttp.ClientResponseError as e:
                print(
                    f"❌ DZENGI REQUEST ERROR {path} (Попытка {attempt+1}): {e.status} {e.message}, url={url}")
                # Если 403, возможно проблема с IP или правами
                if e.status == 403:
                    print(
                        "⚠️ ВНИМАНИЕ: Ошибка 403! Проверьте, привязан ли IP в настройках API ключа Dzengi и есть ли права на Margin/Trade.")
                await asyncio.sleep(2)
            except Exception as e:
                print(
                    f"❌ DZENGI REQUEST ERROR {path} (Попытка {attempt+1}): {e}")
                await asyncio.sleep(2)
    return {}


async def public_request_async(path: str, params: Dict = None, retries: int = 5) -> Dict:
    """Асинхронный публичный запрос с защитой от 429 ошибки (Rate Limit)"""
    url = f"{DZENGI_API_BASE}{path}"
    async with aiohttp.ClientSession() as session:
        for attempt in range(retries):
            try:
                # 🔥 Добавляем микропаузу перед КАЖДЫМ публичным запросом,
                # чтобы гарантированно не превышать 10 запросов в секунду (0.1с на запрос)
                await asyncio.sleep(0.15)

                async with session.get(url, params=params, timeout=15) as r:
                    # Если биржа всё равно ругается на спам (429), ждем дольше
                    if r.status == 429:
                        wait_time = 2 * (attempt + 1)
                        print(
                            f"⏳ [429] Биржа Dzengi просит притормозить. Ждем {wait_time}с...")
                        await asyncio.sleep(wait_time)
                        continue

                    r.raise_for_status()
                    return await r.json()

            except asyncio.TimeoutError:
                await asyncio.sleep(1)
            except Exception as e:
                print(f"❌ PUBLIC ERROR {path}: {e}")
                await asyncio.sleep(1)
    return {}


# =========================================================
# БАЛАНСЫ
# =========================================================


async def get_futures_balance_async() -> Dict[str, float]:
    """Получает баланс аккаунта в Dzengi"""
    data = await private_request_async("/api/v2/account")
    balances = {}

    if "balances" in data:
        for b in data["balances"]:
            asset = b.get("asset")
            free = float(b.get("free", 0))
            if free > 0:
                balances[asset] = free
    return balances

# =========================================================
# СВЕЧИ (Klines)
# =========================================================


async def fetch_candles_async(symbol: str, timeframe: str, limit: int = 120) -> list:
    """Скачивает свечи с Dzengi"""
    # Dzengi обычно использует обычный слеш или 그대로, например BTC/USD или BTC/USDT
    params = {"symbol": symbol, "interval": timeframe, "limit": limit}
    data = await public_request_async("/api/v1/klines", params=params)

    candles = []
    if isinstance(data, list):
        for k in data:
            try:
                candles.append({
                    "timestamp": int(k[0]),
                    "open": float(k[1]),
                    "high": float(k[2]),
                    "low": float(k[3]),
                    "close": float(k[4]),
                    "volume": float(k[5])
                })
            except (ValueError, TypeError, IndexError):
                continue
    return candles

# =========================================================
# ИНФО О СИМВОЛАХ И ОКРУГЛЕНИЯ
# =========================================================
_exchange_info_cache = None


async def get_symbol_info_async(symbol: str) -> Optional[Dict]:
    global _exchange_info_cache
    if not _exchange_info_cache:
        res = await public_request_async("/api/v1/exchangeInfo")
        if res and "symbols" in res:
            _exchange_info_cache = {s["symbol"]: s for s in res["symbols"]}
    return _exchange_info_cache.get(symbol)


def get_symbol_info(symbol: str) -> Optional[Dict]:
    if _exchange_info_cache:
        return _exchange_info_cache.get(symbol)
    return None


def amount_to_precision(symbol: str, amount: float) -> float:
    info = get_symbol_info(symbol)
    precision = 4  # Дефолт
    if info:
        # У Dzengi шаг задается фильтром LOT_SIZE
        for f in info.get("filters", []):
            if f.get("filterType") == "LOT_SIZE":
                step_size = float(f.get("stepSize", 0.0001))
                precision = int(round(-math.log10(step_size)))
                break
    return round(amount, precision)


def get_min_qty(symbol: str) -> float:
    info = get_symbol_info(symbol)
    if info:
        for f in info.get("filters", []):
            if f.get("filterType") == "LOT_SIZE":
                return float(f.get("minQty", 0.0001))
    return 0.0001


def price_to_precision(symbol: str, price: float) -> float:
    info = get_symbol_info(symbol)
    precision = 2
    if info:
        for f in info.get("filters", []):
            if f.get("filterType") == "PRICE_FILTER":
                tick_size = float(f.get("tickSize", 0.01))
                precision = int(round(-math.log10(tick_size)))
                break
    return round(float(price), precision)

# =========================================================
# ОРДЕРА И ПОЗИЦИИ (Режим Левередж Dzengi)
# =========================================================


async def create_futures_order_async(symbol: str, side: str, amount: float, order_type: str = "MARKET", price: float = None, stop_loss: float = None, take_profit: float = None):
    """
    Отправляет маржинальный ордер на Dzengi.
    Огромный плюс: можно передать SL и TP сразу в теле запроса!
    """
    safe_quantity = amount_to_precision(symbol, amount)

    params = {
        "symbol": symbol,
        "side": side,  # BUY или SELL
        "type": order_type,
        "quantity": safe_quantity,
        "leverage": DEFAULT_LEVERAGE  # Настройка плеча
    }

    if order_type == "LIMIT" and price:
        params["price"] = price_to_precision(symbol, price)

    if stop_loss:
        params["stopLoss"] = price_to_precision(symbol, stop_loss)
    if take_profit:
        params["takeProfit"] = price_to_precision(symbol, take_profit)

    return await private_request_async("/api/v2/order", params=params, method="POST")


async def close_position_async(symbol, position_side, amount, order_type="MARKET", limit_price=None):
    """Закрытие позиции: отправка ордера в противоположную сторону"""
    order_side = "SELL" if position_side == "LONG" else "BUY"
    return await create_futures_order_async(symbol, order_side, amount, order_type, limit_price)


async def get_position_async(symbol: str) -> Optional[Union[Dict, str]]:
    """Получает активные левередж-позиции по символу"""
    try:
        data = await private_request_async("/api/v2/tradingPositions")
        if isinstance(data, list):
            for p in data:
                if p.get("symbol") == symbol:
                    # Адаптируем ответ Dzengi к формату BingX (ожидаемому ботом)
                    return {
                        "symbol": symbol,
                        "positionAmt": float(p.get("quantity", 0)),
                        "avgPrice": float(p.get("openPrice", 0)),
                        "positionSide": "LONG" if p.get("type") == "BUY" else "SHORT"
                    }
            return []
    except Exception:
        pass
    return "ERROR"


async def modify_sl_async(symbol: str, position_side: str, new_sl_price: float):
    """
    Обновление Стоп-Лосса. В Dzengi это делается специальным эндпоинтом 
    обновления позиции или перестановкой ордера.
    """
    pos_data = await get_position_async(symbol)
    if not pos_data or pos_data == "ERROR":
        return False

    params = {
        "symbol": symbol,
        "stopLoss": price_to_precision(symbol, new_sl_price)
    }
    # Dzengi API использует специальный метод для апдейта левередж-ордера (update)
    res = await private_request_async("/api/v2/order", params=params, method="PUT")
    return bool(res)


def get_trading_fees() -> Dict[str, float]:
    fees = {}
    for pair in PAIRS:
        fees[pair] = 0.0005  # Средняя комиссия (проверьте актуальную)
    return fees
