from config import MIN_ATR_RATIO
from core.exchange import fetch_candles_async  # 🔥 ИСПОЛЬЗУЕМ АСИНХРОННУЮ ФУНКЦИЮ
from core.indicators import apply_indicators, calculate_atr, calculate_vwap, get_vwap_signal, resample_candles
import time
import asyncio
from typing import Optional, Dict, Any
from core.state import state

# Кэш для контекста (опционально, чтобы не дёргать API каждый раз)
_context_cache = {}
_cache_ttl = 30  # секунд


async def get_market_context_async(symbol: str, use_cache: bool = True, bypass_filter: bool = False) -> Optional[Dict[str, Any]]:
    # 1. Проверка кэша
    if use_cache and symbol in _context_cache:
        cached_data, cached_time = _context_cache[symbol]
        if time.time() - cached_time < _cache_ttl:
            return cached_data

    try:
        # === ОПТИМИЗАЦИЯ: ШАГ 1 (БЫСТРЫЙ ПРОВЕРКА) ===
        # 🔥 AWAIT: Ждем данные от биржи асинхронно
        candles_5m = await fetch_candles_async(symbol, "5m", 150)
       # print(f"Свечи 5m для {symbol}: Найдено {len(candles_5m)} шт.")
        if not candles_5m or len(candles_5m) < 55:
            return None

        # Считаем ATR немедленно (математика, не блокирует)
        atr = calculate_atr(candles_5m)
        last_price = candles_5m[-1]["close"]

        atr_ratio_pct = (atr / last_price) * 100 if last_price > 0 else 0

        # Если волатильность ниже порога — СБРАСЫВАЕМ сразу
        if not bypass_filter and symbol != "BTC/USDT" and atr_ratio_pct < MIN_ATR_RATIO and symbol not in state.positions:
            return None

        # === ОПТИМИЗАЦИЯ: ШАГ 2 (ПОЛНАЯ ЗАГРУЗКА И СКЛЕЙКА) ===
        # 🔥 Склеиваем локально за микросекунды!
        candles_15m = resample_candles(candles_5m, '15min')
        candles_1h = resample_candles(candles_5m, '1h')

        # 4h запрашиваем отдельно (🔥 AWAIT)
        candles_4h = await fetch_candles_async(symbol, "4h", 250)

        # Проверки на наличие свечей
        if not candles_15m or len(candles_15m) < 50:
            return None

        # --- Расчет индикаторов ---
        try:
            ind_5m = apply_indicators(candles_5m)
            ind_15m = apply_indicators(candles_15m)
            ind_1h = apply_indicators(candles_1h) if candles_1h else {}
            ind_4h = apply_indicators(candles_4h) if candles_4h else {}
        except Exception as e:
            print(f"❌ Error applying indicators for {symbol}: {e}")
            return None

        # Расчет изменений цены
        change_5m = 0
        if len(candles_5m) > 1:
            close_prev = candles_5m[-2]["close"]
            if close_prev > 0:
                change_5m = (last_price - close_prev) / close_prev * 100

        # Собираем контекст
        adx = ind_15m.get("adx", 25)
        ind_5m["change"] = change_5m

        # =========================================================
        # 🔥 СЧИТАЕМ EMA 50 И 200 ДЛЯ 4H ТРЕНДА
        # =========================================================
        if candles_4h and len(candles_4h) >= 200:
            ind_4h["ema50"] = calculate_simple_ema(candles_4h, 50)
            ind_4h["ema200"] = calculate_simple_ema(candles_4h, 200)
        else:
            ind_4h["ema50"] = 0
            ind_4h["ema200"] = 0

        context = {
            "5m": ind_5m,
            "15m": ind_15m,
            "1h": ind_1h,
            "4h": ind_4h,
            "candles_5m": candles_5m,
            "candles_15m": candles_15m,
            "candles_1h": candles_1h,
            "candles_4h": candles_4h,
            "atr": atr,
            "adx": adx
        }

        # VWAP и Уровни
        vwap = calculate_vwap(candles_5m)
        context["vwap"] = vwap
        context["vwap_signal"] = get_vwap_signal(last_price, vwap)

        try:
            nearest_levels = get_nearest_support_resistance(
                last_price, candles_5m, lookback=50)
            context["support"] = nearest_levels["support"]
            context["resistance"] = nearest_levels["resistance"]
            context["market_structure"] = get_market_structure(candles_5m)
            context["volume_profile"] = get_volume_profile(
                candles_5m, lookback=50)
        except Exception as e:
            pass  # Игнорируем ошибки расчета уровней для скорости

        if use_cache:
            _context_cache[symbol] = (context, time.time())

        return context

    except Exception as e:
        print(f"❌ Error getting market context for {symbol}: {e}")
        return None


def clear_cache():
    """Очищает кэш контекста"""
    global _context_cache
    _context_cache.clear()
    print("🗑️ Market context cache cleared")


# 🔥 ИСПРАВЛЕНИЕ: Последовательная загрузка без спама (защита от 429 на Dzengi)
async def get_market_context_batch_async(symbols, use_cache=True):
    """
    Последовательный сбор контекста (чтобы не превышать лимиты Dzengi)
    """
    contexts = {}

    for symbol in symbols:
        try:
            # Загружаем монеты по очереди
            result = await get_market_context_async(symbol, use_cache)
            if result:
                contexts[symbol] = result

            # 🔥 Микропауза между загрузкой разных монет
            await asyncio.sleep(0.3)

        except Exception as e:
            print(f"❌ Ошибка загрузки контекста для {symbol}: {e}")

    return contexts


# =========================================================
# ВСПОМОГАТЕЛЬНЫЕ ФУНКЦИИ ДЛЯ КОНТЕКСТА (БЕЗ ИЗМЕНЕНИЙ)
# =========================================================
# ⚠️ ДАЛЕЕ ИДУТ ТВОИ МАТЕМАТИЧЕСКИЕ ФУНКЦИИ В ТОЧНОСТИ КАК В ТВОЕМ ФАЙЛЕ
# Они остаются синхронными, так как не делают запросов к сети:


def get_current_price(context):
    if context and "5m" in context:
        return context["5m"].get("close", 0)
    return 0


def get_rsi(context, timeframe="5m"):
    if context and timeframe in context:
        return context[timeframe].get("rsi", 50)
    return 50


def get_adx(context):
    if context:
        return context.get("adx", 25)
    return 25


def get_atr(context):
    if context:
        return context.get("atr", 0)
    return 0


def get_trend_strength(context):
    adx = get_adx(context)
    if adx >= 40:
        return "STRONG"
    elif adx >= 25:
        return "MODERATE"
    else:
        return "WEAK"


def is_trend_aligned(context, btc_trend):
    if not context or not btc_trend:
        return True
    if "4h" not in context:
        return True
    ind_4h = context["4h"]
    ema20 = ind_4h.get("ema20", 0)
    ema50 = ind_4h.get("ema50", 0)
    if ema20 > ema50:
        symbol_trend = "UP"
    elif ema20 < ema50:
        symbol_trend = "DOWN"
    else:
        symbol_trend = "SIDEWAYS"
    if btc_trend == "UP" and symbol_trend == "UP":
        return True
    elif btc_trend == "DOWN" and symbol_trend == "DOWN":
        return True
    return False


def get_volatility_level(context):
    atr = get_atr(context)
    price = get_current_price(context)
    if price == 0:
        return "MEDIUM"
    atr_percent = (atr / price) * 100
    if atr_percent > 1.5:
        return "HIGH"
    elif atr_percent > 0.5:
        return "MEDIUM"
    else:
        return "LOW"


def calculate_simple_ema(candles, period):
    if not candles or len(candles) < period:
        return 0
    multiplier = 2 / (period + 1)
    ema = sum(c['close'] for c in candles[:period]) / period
    for candle in candles[period:]:
        ema = (candle['close'] - ema) * multiplier + ema
    return ema


def find_swing_points(candles, lookback=20, sensitivity=5):
    if len(candles) < lookback:
        return {"highs": [], "lows": []}
    highs, lows = [], []
    closes = [c["close"] for c in candles]
    highs_price = [c["high"] for c in candles]
    lows_price = [c["low"] for c in candles]

    for i in range(sensitivity, len(candles) - sensitivity):
        is_high = True
        for j in range(-sensitivity, sensitivity + 1):
            if j == 0:
                continue
            if highs_price[i] <= highs_price[i + j]:
                is_high = False
                break
        if is_high:
            highs.append(highs_price[i])

        is_low = True
        for j in range(-sensitivity, sensitivity + 1):
            if j == 0:
                continue
            if lows_price[i] >= lows_price[i + j]:
                is_low = False
                break
        if is_low:
            lows.append(lows_price[i])

    return {"highs": highs[-5:], "lows": lows[-5:]}


def get_nearest_support_resistance(price, candles, lookback=50):
    if len(candles) < lookback:
        return {"support": {"price": 0, "strength": "weak"}, "resistance": {"price": 0, "strength": "weak"}}
    swing = find_swing_points(candles, lookback=lookback, sensitivity=3)
    supports = [low for low in swing["lows"] if low < price]
    resistances = [high for high in swing["highs"] if high > price]
    fallback_support = min(c["low"] for c in candles[-lookback:])
    fallback_resistance = max(c["high"] for c in candles[-lookback:])
    nearest_support = max(supports) if supports else fallback_support
    nearest_resistance = min(
        resistances) if resistances else fallback_resistance

    support_strength, resistance_strength = "weak", "weak"
    for low in swing["lows"]:
        if abs(low - nearest_support) / price < 0.005:
            support_strength = "medium" if support_strength == "weak" else "strong"
    for high in swing["highs"]:
        if abs(high - nearest_resistance) / price < 0.005:
            resistance_strength = "medium" if resistance_strength == "weak" else "strong"

    return {
        "support": {"price": nearest_support, "strength": support_strength},
        "resistance": {"price": nearest_resistance, "strength": resistance_strength}
    }


def get_market_structure(candles):
    if len(candles) < 20:
        return "SIDEWAYS"
    swing = find_swing_points(candles[-50:], lookback=50, sensitivity=3)
    if len(swing["highs"]) < 2 or len(swing["lows"]) < 2:
        return "SIDEWAYS"
    first_high, last_high = swing["highs"][0], swing["highs"][-1]
    first_low, last_low = swing["lows"][0], swing["lows"][-1]

    if last_high > first_high and last_low > first_low:
        return "UPTREND"
    if last_high < first_high and last_low < first_low:
        return "DOWNTREND"
    return "SIDEWAYS"


def get_volume_profile(candles, lookback=50):
    if len(candles) < lookback:
        return {"high_volume_node": 0, "low_volume_node": 0}
    price_range = max(c["high"] for c in candles[-lookback:]) - \
        min(c["low"] for c in candles[-lookback:])
    if price_range == 0:
        return {"high_volume_node": 0, "low_volume_node": 0}

    bin_size = price_range / 10
    volume_by_price = {}
    for candle in candles[-lookback:]:
        typical_price = (candle["high"] + candle["low"] + candle["close"]) / 3
        bin_index = int(
            (typical_price - min(c["low"] for c in candles[-lookback:])) / bin_size)
        bin_index = min(bin_index, 9)
        volume_by_price[bin_index] = volume_by_price.get(
            bin_index, 0) + candle.get("volume", 0)

    if not volume_by_price:
        return {"high_volume_node": 0, "low_volume_node": 0}
    max_volume_bin = max(volume_by_price, key=volume_by_price.get)
    min_volume_bin = min(volume_by_price, key=volume_by_price.get)

    high_volume_price = min(
        c["low"] for c in candles[-lookback:]) + (max_volume_bin + 0.5) * bin_size
    low_volume_price = min(
        c["low"] for c in candles[-lookback:]) + (min_volume_bin + 0.5) * bin_size

    return {"high_volume_node": high_volume_price, "low_volume_node": low_volume_price}


def check_btc_drop(btc_context, lookback_minutes=15, drop_threshold=-0.5):
    if not btc_context or "candles_5m" not in btc_context:
        return False
    candles = btc_context["candles_5m"]
    lookback_candles = max(1, lookback_minutes // 5)
    if len(candles) < lookback_candles + 1:
        return False

    price_now = candles[-1]["close"]
    price_before = candles[-(lookback_candles + 1)]["close"]
    change_pct = (price_now - price_before) / price_before * 100

    if change_pct <= drop_threshold:
        print(
            f"   ⚠️ BTC DROP DETECTED: {change_pct:.2f}% in {lookback_minutes}min → BLOCKING BUYS")
        return True
    return False


def check_btc_pump(btc_context, lookback_minutes=15, pump_threshold=0.5):
    if not btc_context or "candles_5m" not in btc_context:
        return False
    candles = btc_context["candles_5m"]
    lookback_candles = max(1, lookback_minutes // 5)
    if len(candles) < lookback_candles + 1:
        return False

    price_now = candles[-1]["close"]
    price_before = candles[-(lookback_candles + 1)]["close"]
    change_pct = (price_now - price_before) / price_before * 100

    if change_pct >= pump_threshold:
        print(
            f"   ⚠️ BTC PUMP DETECTED: +{change_pct:.2f}% in {lookback_minutes}min → BLOCKING SHORTS")
        return True
    return False
