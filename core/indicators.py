import pandas as pd
import ta
import math
from datetime import datetime, timezone


def apply_indicators(candles):
    # Жесткая защита от пустых данных и слишком коротких списков
    if not candles or len(candles) < 55:
        return {}

    try:
        df = pd.DataFrame(candles)

        # Если DataFrame пустой по какой-то причине
        if df.empty:
            return {}

        # Применяем индикаторы (отключаем fillna=True внутри ta, чтобы не ловить ошибки, если что-то пойдет не так)
        df["rsi"] = ta.momentum.RSIIndicator(df["close"], window=9).rsi()
        df["ema20"] = ta.trend.EMAIndicator(
            df["close"], window=20).ema_indicator()
        df["ema50"] = ta.trend.EMAIndicator(
            df["close"], window=50).ema_indicator()
        df["adx"] = ta.trend.ADXIndicator(
            df["high"], df["low"], df["close"], window=14
        ).adx()

        # 🔥 ЗАЩИТА ОТ NaN: заменяем все пустые значения на 0
        df.fillna(0, inplace=True)

        # 🔥 ИСПРАВЛЕНИЕ PANDAS ERROR:
        # Убеждаемся, что в датафрейме после всех манипуляций реально есть данные
        if len(df) == 0:
            return {}

        # Берем последнюю строку безопасно
        last = df.iloc[-1]

        return {
            "timestamp": int(last["timestamp"]),
            "open": float(last["open"]),
            "high": float(last["high"]),
            "low": float(last["low"]),
            "close": float(last["close"]),
            "volume": float(last["volume"]),
            "rsi": float(last["rsi"]),
            "ema20": float(last["ema20"]),
            "ema50": float(last["ema50"]),
            "adx": float(last["adx"]),
        }
    except IndexError:
        # Если pandas все равно ругнется на out of bounds, просто игнорируем монету
        print("⚠️ Предупреждение: Pandas IndexError при расчете индикаторов. Монета пропущена.")
        return {}
    except Exception as e:
        print(f"⚠️ Ошибка расчета индикаторов: {e}")
        return {}


def calculate_atr(candles, period=14):
    """
    Расчет ATR по стандарту TradingView (с использованием сглаживания Уайлдера)
    """
    if not candles or len(candles) < period:
        return 0

    df = pd.DataFrame(candles)

    # Библиотека ta считает ATR по правильной формуле Уайлдера
    atr_series = ta.volatility.AverageTrueRange(
        high=df["high"],
        low=df["low"],
        close=df["close"],
        window=period
    ).average_true_range()

    # Берем последнее значение. Если там NaN (из-за нехватки истории) - возвращаем 0
    atr_val = atr_series.iloc[-1]

    if pd.isna(atr_val) or math.isinf(atr_val):
        return 0

    return float(atr_val)


def calculate_vwap(candles):
    """
    True Daily Volume Weighted Average Price (VWAP)
    Сбрасывается в начале каждого торгового дня (00:00 UTC).
    ВНИМАНИЕ: Для корректной работы во второй половине дня, 
    массив candles должен содержать минимум 288 свечей (для 5m таймфрейма).
    """
    if not candles:
        return 0

    last_candle = candles[-1]
    last_ts = last_candle.get("timestamp", 0)

    if last_ts > 1e11:
        last_ts /= 1000.0

    current_day = datetime.fromtimestamp(last_ts, tz=timezone.utc).date()

    total_value = 0
    total_volume = 0

    for candle in reversed(candles):
        c_ts = candle.get("timestamp", 0)

        if c_ts > 1e11:
            c_ts /= 1000.0

        candle_day = datetime.fromtimestamp(c_ts, tz=timezone.utc).date()

        if candle_day != current_day:
            break

        typical_price = (candle["high"] + candle["low"] + candle["close"]) / 3
        volume = candle.get("volume", 0)

        total_value += typical_price * volume
        total_volume += volume

    if total_volume == 0:
        return 0

    return total_value / total_volume


def get_vwap_signal(current_price, vwap):
    """
    Возвращает сигнал на основе VWAP.
    Синхронизировано с AI промптом: отклонение 1.2% (1.012 / 0.988)
    """
    if not vwap or vwap == 0:
        return "NEUTRAL"

    # 🔥 ИСПРАВЛЕНО НА 1.2%
    if current_price > vwap * 1.012:
        return "OVERBOUGHT"

    elif current_price < vwap * 0.988:
        return "OVERSOLD"

    return "NEUTRAL"


def resample_candles(candles_15m, target_timeframe):
    """
    Склеивает 5-минутные свечи в старшие таймфреймы.
    """
    if not candles_15m or len(candles_15m) == 0:
        return []

    try:
        df = pd.DataFrame(candles_15m)
        if df.empty:
            return []

        df['datetime'] = pd.to_datetime(df['timestamp'], unit='ms')
        df.set_index('datetime', inplace=True)

        logic = {
            'open': 'first',
            'high': 'max',
            'low': 'min',
            'close': 'last',
            'volume': 'sum',
            'timestamp': 'first'
        }

        # Ресемплинг и дроп NaN (когда не было торгов)
        resampled = df.resample(target_timeframe).agg(logic).dropna()

        # Если после склейки не осталось ни одной целой свечи
        if resampled.empty:
            return []

        return resampled.to_dict('records')
    except Exception:
        return []
