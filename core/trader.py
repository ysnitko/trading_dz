import asyncio
import time
import math
import websockets
import json
import traceback
import gzip
import threading
import aiohttp

# ⚠️ ВНИМАНИЕ: Функции биржи и контекста должны быть переписаны на aiohttp (async def)
from core.exchange import (
    amount_to_precision, get_min_qty, get_trading_fees,
    get_futures_balance_async, create_futures_order_async,
    close_position_async, get_symbol_info_async, modify_sl_async
)
from core.state import state
from core.market_context import (
    check_btc_drop, get_current_price,
    get_market_context_batch_async, get_rsi, get_adx, get_atr, get_market_context_async
)
from core.ai_model import ask_ai  # Твоя новая асинхронная функция
from core.momentum import momentum_signal
from core.filters import bitcoin_filter
from core.markets import load_markets
from services.telegram_bot import send_message
from core.recovery import restore_positions_async
from core.ai_cache import get_cached_ai, save_ai_result

from config import (
    BREAKEVEN_ACTIVATION, PAIRS, PARTIAL_TAKE_PROFIT_ACTIVATION, PARTIAL_TAKE_PROFIT_SIZE, SMART_STOP_CONFIG, MIN_CONFIDENCE, MAX_POSITIONS,
    COOLDOWN_CANDLES, DEFAULT_FEE, MAX_POSITION_SIZE_PCT,
    MIN_POSITION_USDT, MAX_POSITION_USDT, RISK_PER_TRADE_PCT,
    DAILY_LOSS_LIMIT, DAILY_TRADE_LIMIT, ADX_WEAK_TREND, BTC_CORRELATION_CHECK,
    BTC_DROP_LOOKBACK_MINUTES, BTC_DROP_THRESHOLD, AI_CACHE_SECONDS
)


def notify_tg(text):
    """Отправляет сообщение в ТГ в отдельном потоке, чтобы не тормозить Снайпера"""
    threading.Thread(target=send_message, args=(text,), daemon=True).start()
# =========================================================
# ЧАСТЬ 1: ДНЕВНЫЕ ЛИМИТЫ И СТАТИСТИКА
# =========================================================


def check_daily_limits():
    today = time.strftime("%Y-%m-%d")

    if state.daily_stats["date"] != today:
        state.daily_stats["date"] = today
        state.daily_stats["trades"] = 0
        state.daily_stats["pnl"] = 0.0
        state.daily_stats["losses"] = 0
        print(f"\n📅 NEW DAY: {today} - Statistics reset")
        return True

    if state.daily_stats["pnl"] <= -DAILY_LOSS_LIMIT:
        print(f"❌ DAILY LOSS LIMIT REACHED: ${state.daily_stats['pnl']:.2f}")
        return False

    if state.daily_stats["trades"] >= DAILY_TRADE_LIMIT:
        print(
            f"❌ DAILY TRADE LIMIT REACHED: {state.daily_stats['trades']} trades")
        return False

    return True


def update_daily_stats(profit, is_loss):
    state.daily_stats["trades"] += 1
    state.daily_stats["pnl"] += profit
    if is_loss:
        state.daily_stats["losses"] += 1


def check_spike(candles, lookback=5):
    if len(candles) < lookback + 1:
        return False
    avg_range = sum(candles[i]["high"] - candles[i]["low"]
                    for i in range(-lookback-1, -1)) / lookback
    current_range = candles[-1]["high"] - candles[-1]["low"]
    return current_range > avg_range * 2.5


def check_volume_filter(candles, lookback=20, multiplier=1.0):
    if len(candles) < lookback + 1:
        return False
    historical_volumes = [c["volume"] for c in candles[-(lookback+1):-1]]
    avg_volume = sum(historical_volumes) / lookback
    current_volume = candles[-1]["volume"]
    return current_volume > (avg_volume * multiplier)

# =========================================================
# ЧАСТЬ 2: МАТЕМАТИКА ПОЗИЦИЙ И РИСК-МЕНЕДЖМЕНТ
# =========================================================


def calculate_dynamic_pullback(candles, atr, adx, is_long=True):
    if len(candles) < 10:
        return atr * 0.25
    recent_candles = candles[-10:]
    wick_sizes = []

    for c in recent_candles:
        wick = min(c["open"], c["close"]) - \
            c["low"] if is_long else c["high"] - max(c["open"], c["close"])
        wick_sizes.append(wick)

    avg_wick = sum(wick_sizes) / len(wick_sizes) if wick_sizes else atr * 0.25
    pullback_dist = avg_wick * 0.80 if adx > 40 else avg_wick * 1.10
    return max(atr * 0.15, min(pullback_dist, atr * 0.60))


def smart_stop_loss(entry, atr, candles, is_long=True):
    """Широкий трендовый стоп-лосс по ATR"""
    # В тренде используем минимум 2.5 ATR для стопа, чтобы пересиживать флэты
    atr_multiplier = 2.5

    if is_long:
        base_stop = entry - atr * atr_multiplier
        # Ищем локальный минимум за последние 15 свечей (а не 6, как в скальпинге)
        if len(candles) >= 15:
            local_low = min(c["low"] for c in candles[-15:])
            base_stop = min(base_stop, local_low)

        min_stop = entry * \
            (1 - SMART_STOP_CONFIG.get("min_stop_distance", 1.0) / 100)
        max_stop = entry * \
            (1 - SMART_STOP_CONFIG.get("max_stop_distance", 3.0) / 100)
        base_stop = min(max(base_stop, max_stop), min_stop)
    else:
        base_stop = entry + atr * atr_multiplier
        if len(candles) >= 15:
            local_high = max(c["high"] for c in candles[-15:])
            base_stop = max(base_stop, local_high)

        min_stop = entry * \
            (1 + SMART_STOP_CONFIG.get("min_stop_distance", 1.0) / 100)
        max_stop = entry * \
            (1 + SMART_STOP_CONFIG.get("max_stop_distance", 3.0) / 100)
        base_stop = max(min(base_stop, max_stop), min_stop)

    return base_stop


def calculate_breakeven_price(entry, symbol, is_long=True):
    fee = state.fees.get(symbol, DEFAULT_FEE)
    total_cost_pct = (fee * 2) + 0.0003  # с учетом проскальзывания
    return entry * (1 + total_cost_pct) if is_long else entry * (1 - total_cost_pct)


def get_confidence_multiplier(confidence):
    """Возвращает множитель размера позиции на основе уверенности AI"""
    # Достаем пороги (убедись, что они импортированы из config в начале файла!)
    from config import CONFIDENCE_HIGH_THRESHOLD, CONFIDENCE_MEDIUM_THRESHOLD, CONFIDENCE_MULTIPLIERS
    if confidence >= CONFIDENCE_HIGH_THRESHOLD:
        return CONFIDENCE_MULTIPLIERS["HIGH"]
    elif confidence >= CONFIDENCE_MEDIUM_THRESHOLD:
        return CONFIDENCE_MULTIPLIERS["MEDIUM"]
    elif confidence >= MIN_CONFIDENCE:
        return CONFIDENCE_MULTIPLIERS["LOW"]
    return 0


def get_rsi_extreme_multiplier(rsi):
    """Возвращает множитель для RSI экстремумов"""
    from config import RSI_EXTREME_UPPER, RSI_EXTREME_LOWER, RSI_EXTREME_MULTIPLIER
    if rsi > RSI_EXTREME_UPPER or rsi < RSI_EXTREME_LOWER:
        print(
            f"   ⚠️ RSI extreme ({rsi:.1f}), reducing position by {(1 - RSI_EXTREME_MULTIPLIER) * 100:.0f}%")
        return RSI_EXTREME_MULTIPLIER
    return 1.0


def calculate_trade_amount(usdt_balance, last_price, stop_loss_price, symbol, markets, confidence=None, rsi=None):
    """КОНСЕРВАТИВНЫЙ расчёт размера позиции с ДИНАМИЧЕСКИМИ МНОЖИТЕЛЯМИ"""
    max_position_usdt = min(
        usdt_balance * MAX_POSITION_SIZE_PCT, MAX_POSITION_USDT)

    if max_position_usdt < MIN_POSITION_USDT:
        return 0

    risk_usdt = usdt_balance * (RISK_PER_TRADE_PCT / 100)
    stop_distance = abs(last_price - stop_loss_price)

    if stop_distance <= 0:
        return 0

    amount_by_risk = risk_usdt / stop_distance
    amount_by_limit = max_position_usdt / last_price
    base_amount = min(amount_by_risk, amount_by_limit)

    confidence_multiplier = 1.0
    if confidence is not None:
        confidence_multiplier = get_confidence_multiplier(confidence)
        if confidence_multiplier == 0:
            return 0

    rsi_multiplier = 1.0
    if rsi is not None:
        rsi_multiplier = get_rsi_extreme_multiplier(rsi)

    amount = base_amount * confidence_multiplier * rsi_multiplier

    market_info = markets.get(symbol)
    if market_info:
        step_size = market_info.get("stepSize", 0.001)
        amount = math.floor(amount / step_size) * step_size
        if amount <= 0:
            amount = step_size

    return amount


async def manage_position(pos, last_price, symbol, fee, resistance=None):
    """
    ДИНАМИЧЕСКИЙ RISK/REWARD (Scale-Out + Ступенчатый Трейлинг + ATR Trailing)
    """
    entry = pos["entry"]
    target_tp_price = pos["tp"]
    is_long = pos.get("side", "LONG") == "LONG"

    current_profit_pct = (last_price - entry) / entry * \
        100 if is_long else (entry - last_price) / entry * 100
    target_profit_pct = abs(target_tp_price - entry) / entry * 100

    action = False

    # 1. Защита по сопротивлению
    if resistance and resistance.get("price", 0) > 0:
        if is_long and last_price >= resistance["price"] * 1.001:
            print(f"   🏛️ Resistance reach: Close early at {last_price}")
            return "FULL_CLOSE"

    # 🔥 ЭТАП 1: ЧАСТИЧНАЯ ФИКСАЦИЯ ПРИБЫЛИ (На 50% пути)
    if current_profit_pct >= target_profit_pct * PARTIAL_TAKE_PROFIT_ACTIVATION and not pos.get("partial_closed", False):
        pos["partial_closed"] = True
        action = "PARTIAL_CLOSE"

    # 🔥 ЭТАП 2: БЕЗУБЫТОК (Вместе с фиксацией на 50% пути)
    if current_profit_pct >= target_profit_pct * BREAKEVEN_ACTIVATION and not pos.get("breakeven_activated", False):
        base_be_price = calculate_breakeven_price(entry, symbol, is_long)
        buffer_abs = entry * (fee * 2.2)
        new_sl = base_be_price + buffer_abs if is_long else base_be_price - buffer_abs

        if (is_long and new_sl > pos["sl"]) or (not is_long and new_sl < pos["sl"]):
            pos["sl"] = new_sl
            pos["breakeven_activated"] = True
            msg = f"🛡 *УМНЫЙ БЕЗУБЫТОК* {symbol}\nSL перенесен на `${new_sl:.4f}`"
            print(msg)
            asyncio.create_task(modify_sl_async(
                symbol, pos.get("side", "LONG"), new_sl))
            try:
                notify_tg(msg)
            except Exception:
                pass

    # 🔥 ЭТАП 3: СТУПЕНЧАТЫЙ ТРЕЙЛИНГ (Плюсовой стоп на 75% пути)
    step_trail_activation = target_profit_pct * 0.75
    if current_profit_pct >= step_trail_activation and not pos.get("step_trail_activated", False):
        # Рассчитываем цену, где был 50% профит
        profit_50_abs = entry * ((target_profit_pct * 0.50) / 100)
        step_sl = (entry + profit_50_abs) if is_long else (entry - profit_50_abs)

        if (is_long and step_sl > pos["sl"]) or (not is_long and step_sl < pos["sl"]):
            pos["sl"] = step_sl
            pos["step_trail_activated"] = True
            msg = f"🔐 *ЗАЩИТА ПРИБЫЛИ* {symbol}\nSL подтянут в ПЛЮС: `${step_sl:.4f}`"
            print(msg)
            asyncio.create_task(modify_sl_async(
                symbol, pos.get("side", "LONG"), step_sl))
            try:
                notify_tg(msg)
            except Exception:
                pass

    # 🔥 ЭТАП 4: АГРЕССИВНЫЙ ATR ТРЕЙЛИНГ (После 100% пути)
    if current_profit_pct >= target_profit_pct and not pos.get("tp_hit", False):
        pos["tp_hit"] = True
        msg = f"🎯 *ДИНАМИЧЕСКАЯ ЦЕЛЬ ПРОБИТА:* {symbol} (+{current_profit_pct:.2f}%)\nВключаю ATR трейлинг!"
        print(msg)
        try:
            notify_tg(msg)
        except Exception:
            pass

    # Если цель пробита, тянем стоп за ценой по волатильности
    if pos.get("tp_hit", False):
        atr = pos.get("atr", last_price * 0.005)
        # ОЧЕНЬ жесткий трейлинг после достижения цели (0.5 ATR)
        trail_dist_abs = atr * 0.5
        trail_stop = (
            last_price - trail_dist_abs) if is_long else (last_price + trail_dist_abs)

        if (is_long and trail_stop > pos["sl"]) or (not is_long and trail_stop < pos["sl"]):
            pos["sl"] = trail_stop
            asyncio.create_task(modify_sl_async(
                symbol, pos.get("side", "LONG"), trail_stop))

    # ПРОБИТИЕ СТОПА / ВЫХОД
    if (is_long and last_price <= pos["sl"]) or (not is_long and last_price >= pos["sl"]):
        return "FULL_CLOSE"

    return action


# =========================================================
# ЧАСТЬ 2: ГЛАЗА БОТА (ПРОЦЕСС WEBSOCKETS)
# =========================================================


async def poll_prices():
    """Слушает цены через REST API Dzengi (Запрос каждой монеты)"""
    print("📡 Подключение к потоку цен Dzengi (REST)...")
    url = "https://api-adapter.dzengi.com/api/v1/ticker/24hr"

    async with aiohttp.ClientSession() as session:
        print("✅ Поток цен Dzengi успешно запущен!")
        while True:
            for symbol in PAIRS:
                try:
                    # Запрашиваем цену конкретного символа
                    params = {"symbol": symbol}

                    async with session.get(url, params=params, timeout=5) as response:
                        data = await response.json()
                       # print(f"📦 Пришло от Dzengi: {data}")
                        # Если в ответе есть lastPrice (это значит вернулся dict, а не пустой list)
                        if "lastPrice" in data:
                            current_price = float(data.get("lastPrice", 0))

                            if current_price > 0:
                                state.realtime_prices[symbol] = current_price

                except asyncio.TimeoutError:
                    pass  # Таймаут
                except Exception as e:
                    # Не выводим ошибку, если просто нет такой пары
                    pass

                # Микропауза между запросами разных монет, чтобы не получить бан от биржи
                await asyncio.sleep(0.2)

            # Ждем полсекунды перед следующим опросом всех пар
            await asyncio.sleep(0.5)


# =========================================================
# ЧАСТЬ 4: РУКИ БОТА (ПРОЦЕСС ИСПОЛНЕНИЯ / СНАЙПЕР)
# =========================================================


async def execution_loop():
    """Работает 100 раз в секунду. Проверяет стопы, трейлинг и засады."""
    print("🔫 Снайпер (Execution Loop) заряжен.")

    while True:
        try:
            await asyncio.sleep(0.01)  # Не блокируем процессор (10мс)
            if not hasattr(state, 'realtime_prices'):
                continue

            # --- А. ПРОВЕРКА ОТКРЫТЫХ ПОЗИЦИЙ (Трейлинг, SL и Scale-Out) ---
            for symbol, pos in list(state.positions.items()):
                current_price = state.realtime_prices.get(symbol)
                if not current_price:
                    continue

                fee = state.fees.get(symbol, DEFAULT_FEE)
                action = await manage_position(pos, current_price, symbol, fee)

                # 🔥 ОБРАБОТКА ЧАСТИЧНОЙ ФИКСАЦИИ ПРИБЫЛИ
                if action == "PARTIAL_CLOSE":
                    # Считаем объем через переменную из конфига, а не просто делим на 2
                    partial_amount = pos["amount"] * PARTIAL_TAKE_PROFIT_SIZE
                    min_qty = get_min_qty(symbol)
                    safe_partial_amount = amount_to_precision(
                        symbol, partial_amount)

                    # Проверяем, не нарушаем ли мы лимиты биржи на минимальный объем
                    if safe_partial_amount >= min_qty and (pos["amount"] - safe_partial_amount) >= min_qty:
                        print(
                            f"💰 ЧАСТИЧНАЯ ФИКСАЦИЯ {symbol}: закрываем {safe_partial_amount} монет.")

                        profit_pct = ((current_price - pos["entry"]) / pos["entry"]) * 100 if pos["side"] == "LONG" else (
                            (pos["entry"] - current_price) / pos["entry"]) * 100

                        # Красиво пишем процент закрытия в ТГ (например "50%")
                        size_pct_str = f"{PARTIAL_TAKE_PROFIT_SIZE * 100:.0f}%"

                        notify_tg(
                            f"💰 *ЧАСТИЧНЫЙ ТЕЙК-ПРОФИТ* {symbol}\nВыставлена ЛИМИТКА на {size_pct_str} объема!\nОжидаемая Прибыль: `+{profit_pct * 20:.2f}%` (ROE)\nЦена: `${current_price:.4f}`")

                        # 🔥 ПРАВИЛЬНЫЙ ПОДХОД: Отправляем ЛИМИТНЫЙ ордер строго по текущей цене.
                        # Биржа закроет сделку ТОЛЬКО по этой цене или лучше. Защита от проскальзывания!
                        asyncio.create_task(close_position_async(
                            symbol, pos["side"], safe_partial_amount, order_type="LIMIT", limit_price=current_price))

                        # Обновляем оставшийся объем в памяти бота
                        pos["amount"] -= safe_partial_amount
                    else:
                        print(
                            f"⚠️ Невозможно закрыть {PARTIAL_TAKE_PROFIT_SIZE * 100:.0f}% по {symbol} (объем {safe_partial_amount} меньше минимального шага биржи). Ждем полного закрытия.")

                # ФИЗИЧЕСКОЕ ЗАКРЫТИЕ ВСЕЙ СДЕЛКИ (По стопу или тейку)
                elif action == "FULL_CLOSE":
                    print(
                        f"⚡ ПРОБОЙ СТОПА/ТРЕЙЛИНГА {symbol} по цене {current_price}!")

                    profit_pct = ((current_price - pos["entry"]) / pos["entry"]) * 100 if pos["side"] == "LONG" else (
                        (pos["entry"] - current_price) / pos["entry"]) * 100
                    pnl_icon = "🟢" if profit_pct > 0 else "🔴"
                    notify_tg(
                        f"⚡ *ПОЛНОЕ ЗАКРЫТИЕ* {symbol}\n{pnl_icon} Итог: `{profit_pct * 20:+.2f}%` (ROE)\nЦена выхода: `${current_price:.4f}`")

                    # Закрываем всё, что осталось
                    asyncio.create_task(close_position_async(
                        symbol, pos["side"], pos["amount"]))
                    state.positions.pop(symbol, None)
                    cooldown_multiplier = 3 if profit_pct < 0 else 1
                    cooldown_time = COOLDOWN_CANDLES * 300 * cooldown_multiplier
                    state.symbol_cooldown[symbol] = time.time() + cooldown_time

                    if cooldown_multiplier > 1:
                        print(
                            f"🛡️ Сработала защита от распила: {symbol} заблокирован на {COOLDOWN_CANDLES * 3} свечей ({cooldown_time / 60:.0f} минут).")

            # --- Б. ПРОВЕРКА ЗАСАД ("ПРУЖИНА") ---
            for symbol, pending in list(state.pending_orders.items()):
                current_price = state.realtime_prices.get(symbol)
                if not current_price:
                    continue

                if time.time() > pending["expires_at"]:
                    print(f"   💨 Время засады на {symbol} вышло. Отмена.")
                    state.pending_orders.pop(symbol)
                    continue

                target = pending["limit_price"]
                side = pending["side"]

                # Защита от падающего ножа
                if (side == "LONG" and current_price <= pending["sl"]) or (side == "SHORT" and current_price >= pending["sl"]):
                    print(
                        f"   🔪 Защита от падающего ножа! {symbol} пробил SL. Отмена.")
                    state.pending_orders.pop(symbol)
                    continue

                # Ждем касания целевой цены
                if pending["status"] == "WAITING":
                    if (side == "LONG" and current_price <= target) or (side == "SHORT" and current_price >= target):
                        print(
                            f"   🎯 Уровень {symbol} пробит (${current_price:.4f}). Ждем отскока!")
                        pending["status"] = "TRIGGERED"
                        # Даем 3 минуты на отскок
                        pending["expires_at"] = time.time() + 180

                # Ждем отскока (Подтверждение)
                elif pending["status"] == "TRIGGERED":
                    atr = pending.get("atr", target * 0.01)
                    bounce = max(atr * 0.10, target * 0.001)

                    # 🔥 ИСПРАВЛЕНИЕ: ЖЕСТКИЙ ЛИМИТ ОТСКОКА (Не более 0.4% от цены засады)
                    # Никаких привязок к ATR для max_bounce. Строгий процент!
                    max_bounce_abs = target * 0.004  # 0.4% движения цены

                    # 1. Сначала проверяем, не улетела ли цена СЛИШКОМ далеко (Защита от проскальзывания и шпилек)
                    if (side == "LONG" and current_price > target + max_bounce_abs) or \
                       (side == "SHORT" and current_price < target - max_bounce_abs):
                        print(
                            f"   🚀❌ {symbol} улетел слишком быстро (Прострел). Отменяем засаду во избежание покупки на хаях!")
                        state.pending_orders.pop(symbol)
                        continue

                    # 2. Нормальное подтверждение мягкого отскока
                    if (side == "LONG" and current_price > target + bounce) or \
                       (side == "SHORT" and current_price < target - bounce):
                        if len(state.positions) >= MAX_POSITIONS:
                            print(
                                f"   🛑 Снайпер отменил выстрел по {symbol}: достигнут лимит позиций ({MAX_POSITIONS})")
                            state.pending_orders.pop(symbol)
                            continue
                        print(
                            f"   🚀 ОТСКОК ПОДТВЕРЖДЕН (WS)! Бьем по рынку: {symbol}")

                        # 🔥 ДОБАВЛЯЕМ УВЕДОМЛЕНИЕ О ВХОДЕ
                        notify_tg(
                            f"🚀 *ВХОД В СДЕЛКУ* {symbol} ({side})\nЦена: `${current_price:.4f}`\nОбъем: `{pending['amount']}`\nЦель: `${pending['tp']:.4f}`\nСтоп: `${pending['sl']:.4f}`")

                        # =========================================================
                        # 🔥 ИСПРАВЛЕНИЕ: Безопасный вход с проверкой ответа биржи
                        # =========================================================
                        async def place_order_and_register(sym, s, amt, sl, tp, curr_price, atr_val):
                            order_side = "BUY" if s == "LONG" else "SELL"
                            res = await create_futures_order_async(
                                symbol=sym, side=order_side,
                                amount=amt, order_type="MARKET",
                                # 🔥 ИСПРАВЛЕНИЕ: Биржа не знает тейк, бот закроет сам!
                                stop_loss=sl, take_profit=None
                            )

                            # Если BingX вернул успешный ответ
                            if res:
                                # 🔥 ИСПРАВЛЕНИЕ: Берем реальную цену исполнения с биржи, если она есть
                                # Если биржа не вернула цену (бывает в REST API), используем текущую как запасную
                                real_entry_price = float(
                                    res.get("price", curr_price))
                                if real_entry_price == 0:  # Защита от кривых API ответов
                                    real_entry_price = curr_price

                                state.positions[sym] = {
                                    "side": s, "entry": real_entry_price, "amount": amt,
                                    "sl": sl, "tp": tp, "breakeven_activated": False,
                                    "tp_hit": False, "atr": atr_val
                                }

                                state.last_trade_time = time.time()
                                print(f"✅ ВХОД УСПЕШЕН НА БИРЖЕ: {sym}")
                            else:
                                notify_tg(
                                    f"❌ ОШИБКА БИРЖИ: Не удалось открыть сделку по {sym} (возможно не хватает маржи).")
                                print(f"❌ ОШИБКА БИРЖИ: {sym} отклонен.")

                        # Запускаем обертку в фоне (она сама дождется ответа и добавит позицию в state)
                        asyncio.create_task(place_order_and_register(
                            symbol, side, pending["amount"], pending["sl"], pending["tp"], current_price, pending.get(
                                "atr", 0)
                        ))

                        # Засаду удаляем в любом случае, так как она отработала
                        state.pending_orders.pop(symbol)
                        # =========================================================

        except Exception as e:
            print(f"❌ Ошибка Снайпера: {e}")
            traceback.print_exc()
            await asyncio.sleep(1)

# =========================================================
# ЧАСТЬ 5: МОЗГ БОТА (ПРОЦЕСС АНАЛИТИКИ И ИИ)
# =========================================================


async def analysis_loop():
    """Работает раз в 5 секунд. Скачивает свечи, дергает ИИ, расставляет засады."""
    print("🧠 Аналитик (Analysis Loop) запущен.")
    last_candle_time = {}
    while True:
        try:
            # 1. Проверки лимитов
            if not check_daily_limits():
                await asyncio.sleep(300)
                continue

            if len(state.positions) >= MAX_POSITIONS:
                await asyncio.sleep(5)
                continue

            markets = load_markets(PAIRS)
            balances = await get_futures_balance_async()
            if not balances:
                await asyncio.sleep(5)
                continue

            usdt_balance = balances.get("USDT", 0)

            # 2. Получение контекста BTC
            btc_context = await get_market_context_async("BTC/USDT")
            if not btc_context:
                await asyncio.sleep(5)
                continue
            btc_ok = bitcoin_filter(btc_context.get("candles_15m", []))
            btc_trend = "UP" if btc_ok else "DOWN"

            # 3. Пакетная загрузка контекста
            all_to_fetch = list(
                set(PAIRS + list(state.positions.keys()) + list(state.pending_orders.keys())))
            contexts = await get_market_context_batch_async(all_to_fetch)

            if not contexts:
                await asyncio.sleep(5)
                continue

            light_cache = {}
            for sym, ctx in contexts.items():
                # Берем все легкие данные
                safe_ctx = {k: v for k, v in ctx.items(
                ) if not k.startswith("candles_")}

                # 🔥 НОВОЕ: Считаем импульс прямо здесь и кладем как текст в кэш!
                if ctx.get("candles_15m"):
                    safe_ctx["momentum"] = momentum_signal(ctx["candles_15m"])
                else:
                    safe_ctx["momentum"] = "NEUTRAL"

                light_cache[sym] = safe_ctx

            state.context_cache = light_cache

            # 🔥 ИСПРАВЛЕНО: ПРОВЕРКА ЗАКРЫТИЯ 15-МИНУТНОЙ СВЕЧИ (ДЛЯ ТРЕНДА)
            new_candle = False
            first_pair = list(contexts.keys())[0]  # Берем любую монету

            # Проверяем массив 15-минутных свечей (склеенных в market_context.py)
            if contexts[first_pair].get("candles_15m"):
                candle_time = contexts[first_pair]["candles_15m"][-1]["timestamp"]

                # Создаем глобальную память для времени, если ее еще нет
                if not hasattr(state, 'global_candle_time'):
                    state.global_candle_time = 0

                # Сравниваем время последней 15-минутной свечи
                if state.global_candle_time != candle_time:
                    state.global_candle_time = candle_time
                    new_candle = True
                    print(
                        f"\n🕐 NEW 15M CANDLE: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(candle_time/1000))}")

            # 4. Вызов ИИ
            current_time = time.time()
            if new_candle or (state.ai_cache is None):
                print("🤖 CALLING AI...")
                ai_context_request = {"BTC": {"trend": btc_trend}}
                for pair, ctx in contexts.items():
                    if pair in state.positions or pair in state.pending_orders:
                        continue
                    # Экономим токены: отправляем ИИ только трендовые монеты
                    if ctx.get("adx", 25) >= ADX_WEAK_TREND or pair == "BTC/USDT":
                        ai_context_request[pair] = {
                            "15m": ctx["15m"], "1h": ctx.get("1h", {}), "adx": ctx.get("adx", 25),
                            "atr": ctx.get("atr", 0), "vwap": ctx.get("vwap", 0)
                        }

                ai_response = await ask_ai(ai_context_request)

                if ai_response and isinstance(ai_response, dict):
                    for base, data in ai_response.items():
                        if isinstance(data, dict):
                            save_ai_result(base, data)

                state.last_ai_call = current_time

            # 5. Анализ каждой монеты (ВОССТАНОВЛЕННАЯ ЛОГИКА)
            for symbol, context in contexts.items():
                if symbol in state.pending_orders or symbol in state.positions:
                    continue

                cooldown_until = state.symbol_cooldown.get(symbol, 0)
                if time.time() < cooldown_until:
                    continue

                base = symbol.split("/")[0]
                last_price = get_current_price(context)
                rsi = get_rsi(context, "15m")
                adx = get_adx(context)
                atr = get_atr(context)
                ema20 = context["15m"].get("ema20", last_price)
                ema50 = context["15m"].get("ema50", last_price)
                candles = context["candles_15m"]

                # 🔥 СУПЕР-ФИЛЬТР: Глобальный тренд Биткоина (Поводырь)
                btc_ctx = contexts.get("BTC/USDT", {})
                if btc_ctx and btc_ctx.get("candles_15m"):
                    btc_last_price = get_current_price(btc_ctx)
                    btc_ema50 = btc_ctx["15m"].get("ema50", btc_last_price)

                    if is_long and btc_last_price < btc_ema50:
                        print(
                            f"   🔕 {symbol} ПРОПУСК ЛОНГА: Биткоин в даунтренде (под EMA50). Торгуем только ШОРТ!")
                        state.last_valid_signal.pop(symbol, None)
                        continue
                    if not is_long and btc_last_price > btc_ema50:
                        print(
                            f"   🔕 {symbol} ПРОПУСК ШОРТА: Биткоин в аптренде (над EMA50). Торгуем только ЛОНГ!")
                        state.last_valid_signal.pop(symbol, None)
                        continue

                if not candles or len(candles) < 2:
                    continue

                    # =========================================================
                # 🔥 НОВАЯ ПРАВКА: ЖЕСТКИЙ АНТИ-ФЛЭТ ФИЛЬТР
                # =========================================================
                if adx < ADX_WEAK_TREND:
                    # Если на рынке боковик, сразу очищаем память старых сигналов и пропускаем монету
                    state.last_valid_signal.pop(symbol, None)
                    continue
                # =========================================================

                # Сигнал ИИ
                asset_data = get_cached_ai(base) if get_cached_ai(
                    base) else state.ai_cache.get(base, {})
                signal = asset_data.get("signal", "HOLD") if isinstance(
                    asset_data, dict) else "HOLD"
                confidence = asset_data.get(
                    "confidence", 0) if isinstance(asset_data, dict) else 0

                # =======================================================
                # ВОССТАНОВЛЕНО: ПАМЯТЬ СИГНАЛА ИИ
                # =======================================================
                if signal not in ["BUY", "SELL"]:
                    if symbol in state.last_valid_signal and state.last_valid_signal[symbol] in ["BUY", "SELL"]:
                        saved_price = state.last_valid_price.get(
                            symbol, last_price)
                        price_change = (
                            last_price - saved_price) / saved_price * 100
                        saved_signal = state.last_valid_signal[symbol]

                        if (saved_signal == "BUY" and price_change < -0.3) or (saved_signal == "SELL" and price_change > 0.3):
                            state.last_valid_signal.pop(symbol, None)
                            continue

                        signal = saved_signal
                        confidence = state.last_valid_confidence.get(
                            symbol, confidence)
                    else:
                        continue

                is_long = (signal == "BUY")
                side_str = "LONG" if is_long else "SHORT"
                momentum_result = momentum_signal(candles)

                # 🔥 НОВОЕ: ЖЕСТКИЙ ТРЕНД-ФИЛЬТР (Защита от входов против глобального тренда)
                if is_long and last_price < ema50:
                    # print(f"   🔕 {symbol} ПРОПУСК: Цена ниже EMA50 (Покупка на даунтренде запрещена)")
                    state.last_valid_signal.pop(symbol, None)
                    continue
                if not is_long and last_price > ema50:
                    # print(f"   🔕 {symbol} ПРОПУСК: Цена выше EMA50 (Шорт на аптренде запрещен)")
                    state.last_valid_signal.pop(symbol, None)
                    continue

                # Сохранение хорошего сигнала в память
                if signal == "BUY" and confidence >= MIN_CONFIDENCE and momentum_result in ["UP", "WEAK_UP"]:
                    state.last_valid_signal[symbol] = signal
                    state.last_valid_confidence[symbol] = confidence
                    state.last_valid_price[symbol] = last_price

                # =========================================================
                # ВОССТАНОВЛЕНО: BTC DROP ЗАЩИТА ТОЛЬКО ДЛЯ ЛОНГОВ
                # =========================================================
                if BTC_CORRELATION_CHECK:
                    # Запрещаем покупать, если биток падает.
                    # Но ШОРТИТЬ мы не запрещаем никогда! (Альты падают всегда)
                    if is_long and check_btc_drop(btc_context, BTC_DROP_LOOKBACK_MINUTES, BTC_DROP_THRESHOLD):
                        continue

                # ==========================================
                # ВОССТАНОВЛЕНО: УМНЫЙ ФИЛЬТР ПО VWAP
                # ==========================================
                vwap_signal = context.get("vwap_signal", "NEUTRAL")
                vwap_ok = True

                if signal == "BUY":
                    if vwap_signal == "OVERBOUGHT":
                        if not adx >= 35:
                            #   print(
                          #      f"   🔕 {symbol} ПРОПУСК: Цена ${last_price:.4f} слишком высоко над VWAP.")
                            vwap_ok = False
                elif signal == "SELL":
                    if vwap_signal == "OVERSOLD":
                        if not adx >= 35 and confidence < 80:
                          #  print(
                          #      f"   🔕 {symbol} ПРОПУСК: Цена ${last_price:.4f} слишком глубоко под VWAP.")
                            vwap_ok = False

                if not vwap_ok:
                    state.last_valid_signal.pop(symbol, None)
                    continue

                # =========================================================
                # ВОССТАНОВЛЕНО: FAST TRACK VS СТАНДАРТНЫЙ ПУТЬ
                # =========================================================
                filters_passed = False
                momentum_ok = False
                is_strong_momentum = False

                if is_long:
                    if momentum_result in ["UP", "WEAK_UP"]:
                        momentum_ok = True
                        is_strong_momentum = (momentum_result == "UP")
                else:  # SHORT
                    if momentum_result in ["DOWN", "WEAK_DOWN"]:
                        momentum_ok = True
                        is_strong_momentum = (momentum_result == "DOWN")

                if not momentum_ok:
                    # print(f"   🔕 {symbol} ПРОПУСК: Нет нужного импульса ({momentum_result})")
                    state.last_valid_signal.pop(symbol, None)
                    continue

                elif is_strong_momentum and confidence >= 75:
                    # FAST TRACK
                    if adx >= ADX_WEAK_TREND:
                        if (is_long and rsi < 70) or (not is_long and rsi > 30):
                            filters_passed = True
                        else:
                            print(
                                f"   🔕 {symbol} ПРОПУСК [FAST TRACK]: Рынок перегрет (RSI={rsi:.1f})")
                    else:
                        print(
                            f"   🔕 {symbol} ПРОПУСК [FAST TRACK]: ADX слишком слабый ({adx:.1f})")
                else:
                    # STANDARD
                    if adx >= ADX_WEAK_TREND:
                        if (is_long and rsi <= 70) or (not is_long and rsi >= 25):
                            filters_passed = True
                        else:
                            print(
                                f"   🔕 {symbol} ПРОПУСК [STANDARD]: Защита Анти-FOMO (RSI={rsi:.1f})")
                    else:
                        print(
                            f"   🔕 {symbol} ПРОПУСК [STANDARD]: ADX слишком слабый ({adx:.1f})")

                if not filters_passed:
                    state.last_valid_signal.pop(symbol, None)
                    continue

                if is_strong_momentum:
                    confidence += 5

                # Объемный фильтр
                if not check_volume_filter(candles, lookback=20, multiplier=1.3):
                   # print(
                   #     f"   🔕 {symbol} ПРОПУСК: ИИ сказал {signal}, но нет объемов (Флэт).")
                    state.last_valid_signal.pop(symbol, None)
                    continue

                if check_spike(candles):
                 #   print(
                   #     f"   🔕 {symbol} ПРОПУСК: Обнаружен аномальный шип цены (опасно).")
                    state.last_valid_signal.pop(symbol, None)
                    continue

                # Расчет стопа и тейка
                estimated_sl_price = smart_stop_loss(
                    last_price, atr, candles, is_long=is_long)
                estimated_tp_price = last_price + \
                    ((last_price - estimated_sl_price) * 1.5)

                # =========================================================
                # ВОССТАНОВЛЕНО: RISK/REWARD ПРОВЕРКА
                # =========================================================
                sl_dist = abs(last_price - estimated_sl_price)
                tp_dist = abs(estimated_tp_price - last_price)
                if sl_dist > 0:
                    risk_reward = tp_dist / sl_dist
                    if risk_reward < 1.5:
                       # print(
                       #     f"   🔕 {symbol} ПРОПУСК: Плохой Risk/Reward (1:{risk_reward:.1f})")
                        continue

                amount = calculate_trade_amount(
                    usdt_balance, last_price, estimated_sl_price, symbol, markets, confidence, rsi)
                if amount <= 0:
                    continue

                safe_amount = max(amount_to_precision(
                    symbol, amount), get_min_qty(symbol))

                # Устанавливаем засаду (Пружину)
                # 1. СНАЧАЛА Устанавливаем засаду (Пружину)
                # ТРЕНДОВЫЙ ВХОД: Пытаемся забрать монету чуть выгоднее рынка (на 0.2% ATR),
                # но не ждем глубокой просадки, иначе упустим тренд
                pullback_dist = atr * 0.20
                limit_price = last_price - pullback_dist if is_long else last_price + pullback_dist

                # 2. РАССЧИТЫВАЕМ СТОП И ТЕЙК ОТ ЦЕНЫ ЗАСАДЫ (limit_price)
                estimated_sl_price = smart_stop_loss(
                    limit_price, atr, candles, is_long=is_long)

                # Расстояние до стопа от точки входа
                sl_dist_actual = abs(limit_price - estimated_sl_price)

                if sl_dist_actual <= 0:
                    print(f"   ⚠️ {symbol} ПРОПУСК: Нулевой стоп-лосс")
                    continue

                # Жестко фиксируем Тейк-Профит с соотношением 1.5 к риску
                estimated_tp_price = limit_price + \
                    (sl_dist_actual * 1.5) if is_long else limit_price - \
                    (sl_dist_actual * 1.5)

                # 3. ТЕПЕРЬ СЧИТАЕМ ОБЪЕМ (исходя из цены засады и нового стопа)
                amount = calculate_trade_amount(
                    usdt_balance, limit_price, estimated_sl_price, symbol, markets, confidence, rsi)

                if amount <= 0:
                    continue

                safe_amount = max(amount_to_precision(
                    symbol, amount), get_min_qty(symbol))

                # Определяем время жизни ордера
                wait_time = 60 if adx > 35 else 180

                print(
                    f"   ✅ ALL CHECKS PASSED! Устанавливаем засаду на {symbol} ({side_str})")
                print(
                    f"   🎯 Вход: {limit_price:.4f} | ТП: {estimated_tp_price:.4f} | СЛ: {estimated_sl_price:.4f} | R:R: 1.5")

                state.pending_orders[symbol] = {
                    "status": "WAITING",
                    "side": side_str,
                    "amount": safe_amount,
                    "limit_price": limit_price,
                    "sl": estimated_sl_price,
                    "tp": estimated_tp_price,
                    "atr": atr,
                    "confidence": confidence,
                    "expires_at": time.time() + wait_time,
                    "base": base
                }

                if symbol in state.last_valid_signal:
                    state.last_valid_signal.pop(symbol, None)

            await asyncio.sleep(5)

        except Exception as e:
            print(f"❌ Ошибка Аналитика: {e}")
            traceback.print_exc()
            await asyncio.sleep(5)


# =========================================================
# ГЛАВНЫЙ ОРКЕСТРАТОР
# =========================================================

async def main():
    print("=" * 60)
    print("🚀 BINGX ASYNC HFT SCALPER STARTED")
    print("=" * 60)

    # 🔥 ДОБАВИТЬ ВОТ ЭТИ ДВЕ СТРОКИ:
    print("🔄 Загрузка спецификаций контрактов BingX...")
    await get_symbol_info_async("BTC/USDT")

    state.fees = get_trading_fees()
    state.realtime_prices = {}

    # Восстановление позиций при запуске
    print("🔄 Восстановление позиций...")
    await restore_positions_async()

    # Запускаем все процессы параллельно
    await asyncio.gather(
        poll_prices(),
        execution_loop(),
        analysis_loop()
    )

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n🛑 Бот остановлен пользователем.")
