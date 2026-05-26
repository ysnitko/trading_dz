import os
import time
import asyncio
import requests
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import Updater, CommandHandler, CallbackContext, CallbackQueryHandler
from telegram.error import Conflict, NetworkError

from core.state import state
from config import TELEGRAM_TOKEN, CHAT_ID, PAIRS, MIN_ATR_RATIO, MIN_CONFIDENCE, ADX_WEAK_TREND
# 🔥 ИМПОРТИРУЕМ НОВЫЕ АСИНХРОННЫЕ ФУНКЦИИ
from core.exchange import get_futures_balance_async, close_position_async
from core.market_context import get_current_price, get_rsi, get_adx, get_atr, get_volatility_level
# Если используешь get_trend, замени на логику
from core.ai_cache import get_cached_ai

updater = None

# ===== ВСПОМОГАТЕЛЬНАЯ ФУНКЦИЯ ДЛЯ ЭКРАНИРОВАНИЯ MARKDOWN =====


def escape_markdown(text):
    """Экранирует специальные символы для Telegram Markdown"""
    special_chars = ['_', '*', '[', ']',
                     '(', ')', '~', '`', '>', '#', '+', '-', '=', '|', '{', '}', '.', '!']
    for char in special_chars:
        text = text.replace(char, f'\\{char}')
    return text


# ===== SEND MESSAGE (Улучшенный для Async) =====
def send_message(text):
    """
    Отправляет сообщение.
    Используем requests напрямую, чтобы асинхронный trader.py не блокировался об объект updater.
    """
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
        payload = {
            "chat_id": CHAT_ID,
            "text": text,
            "parse_mode": "Markdown",
            "disable_web_page_preview": True
        }
        # Делаем короткий таймаут, чтобы не тормозить Снайпера
        requests.post(url, json=payload, timeout=2)
    except Exception as e:
        print(f"[Telegram ERROR] Ошибка отправки сообщения: {e}")
        print(f"[Текст, который не ушел]:\n{text}")


# ===== BALANCE MESSAGE =====
def format_balance_message():
    # 🔥 ВЫЗЫВАЕМ АСИНХРОННУЮ ФУНКЦИЮ ЧЕРЕЗ asyncio.run
    balances = asyncio.run(get_futures_balance_async())
    if not balances:
        return "💰 Баланс пуст"

    msg = "*💰 ВАШ БАЛАНС:*\n\n"
    for coin, amount in balances.items():
        msg += f"`{coin}: {round(amount, 4)}`\n"
    return msg


# ===== PAIR STATUS MESSAGE =====
def get_pair_status(symbol):
    try:
        # 🔥 ВЫЗЫВАЕМ АСИНХРОННУЮ ФУНКЦИЮ ЧЕРЕЗ asyncio.run
        context = state.context_cache.get(symbol)
        if not context:
            return None

        base = symbol.split("/")[0]
        last_price = get_current_price(context)
        atr = get_atr(context)
        atr_ratio = (atr / last_price * 100) if last_price > 0 else 0
        adx = get_adx(context)
        rsi = get_rsi(context, "15m")
        momentum = context.get("momentum", "NEUTRAL")
        volatility = get_volatility_level(context)
        vwap = context.get("vwap", 0)
        vwap_signal = context.get("vwap_signal", "NEUTRAL")

        ai_data = get_cached_ai(base)
        signal = ai_data.get("signal", "HOLD") if isinstance(
            ai_data, dict) else "HOLD"
        confidence = ai_data.get(
            "confidence", 0) if isinstance(ai_data, dict) else 0

        atr_ready = atr_ratio >= MIN_ATR_RATIO
        adx_ready = adx >= ADX_WEAK_TREND
        rsi_ready = 30 <= rsi <= 70
        momentum_ready = momentum in ["UP", "WEAK_UP"]
        confidence_ready = confidence >= MIN_CONFIDENCE

        conditions_met = sum(
            [atr_ready, adx_ready, rsi_ready, confidence_ready])

        status = "Ready" if (conditions_met >= 4 and atr_ready and confidence_ready) else (
            "Closely" if conditions_met >= 2 else "Not ready")
        status_emoji = "✅" if status == "Ready" else (
            "⏳" if status == "Closely" else "❌")

        return {
            "symbol": symbol, "base": base, "price": last_price, "atr_ratio": atr_ratio,
            "atr_ready": atr_ready, "adx": adx, "adx_ready": adx_ready, "rsi": rsi,
            "rsi_ready": rsi_ready,
            "momentum": momentum, "momentum_ready": momentum_ready, "confidence": confidence,
            "confidence_ready": confidence_ready, "signal": signal, "volatility": volatility,
            "status": status, "status_emoji": status_emoji, "conditions_met": conditions_met,
            "vwap": vwap, "vwap_signal": vwap_signal
        }
    except Exception as e:
        print(f"Error getting status for {symbol}: {e}")
        return None


def format_status_message():
    balances = asyncio.run(get_futures_balance_async())
    usdt = balances.get("USDT", 0)

    msg = "🤖 *BOT STATUS*\n"
    msg += f"💰 *Баланс:* `${round(usdt, 2)}`\n"
    from config import MAX_POSITIONS
    msg += f"📊 *Позиции:* `{len(state.positions)} / {MAX_POSITIONS}`\n"

    # ==========================================
    # КОМПАКТНЫЙ ВЫВОД ОТКРЫТЫХ ПОЗИЦИЙ
    # ==========================================
    if state.positions:
        msg += "\n💼 *ОТКРЫТЫЕ СДЕЛКИ:*\n"
        for symbol, pos in state.positions.items():
            entry = pos["entry"]
            amount = pos["amount"]
            side = pos.get("side", "LONG")

            current_price = state.realtime_prices.get(symbol, entry)
            price_diff_pct = ((current_price - entry) / entry) * \
                100 if side == "LONG" else (
                    (entry - current_price) / entry) * 100
            roi_pct = price_diff_pct * 20

            profit_icon = "🟢" if roi_pct >= 0 else "🔴"
            side_icon = "📈" if side == "LONG" else "📉"

            # Проверяем, в безубытке ли позиция
            sl_str = f"`{pos['sl']:.4f}`"
            if pos.get("breakeven_activated", False):
                sl_str += " *(БУ)*"
            elif pos.get("step_trail_activated", False):
                sl_str += " *(В плюсе)*"

            msg += f"{profit_icon} *{escape_markdown(symbol)}* | {side_icon} {side} | `{roi_pct:+.2f}% ROE`\n"
            msg += f"🎯 *Вход:* `{entry:.4f}` ➡️ `{current_price:.4f}`\n"
            msg += f"🛡 *Стоп:* {sl_str} | Объем: `{amount:.4f}`\n\n"

    # ==========================================
    # "СВЕТОФОРНЫЙ" ВЫВОД РАДАРА (С СИНИМ SELL)
    # ==========================================
    msg += "🔭 *РАДАР (Ждут входа):*\n"

    longs = []
    shorts = []

    for pair in PAIRS:
        status = get_pair_status(pair)
        if not status or not status["adx_ready"] or status["signal"] == "HOLD":
            continue

        symbol_clean = escape_markdown(status['symbol'].replace(
            '/USDT', ''))  # Убираем /USDT для компактности
        ai_conf = status['confidence']

        # Определяем базовый цвет успеха в зависимости от направления сделки
        is_long = status["signal"] == "BUY"
        success_icon = "🟢" if is_long else "🔵"  # Синий для SELL!

        # Светофоры готовности
        mom_icon = success_icon if status["momentum_ready"] else "🔴"
        adx_icon = success_icon if status["adx_ready"] else "🔴"

        # Умный RSI с синим цветом для Шорта
        if is_long:
            rsi_icon = "🔴(wake)" if status["rsi"] > 70 else "🔴(down)" if status["rsi"] < 30 else success_icon
            ai_icon = f"BUY {success_icon}"
        else:  # SELL
            rsi_icon = "🔴(deep)" if status["rsi"] < 30 else "🔴(up)" if status["rsi"] > 70 else success_icon
            ai_icon = f"SELL {success_icon}"

        # Формируем строку радара
        line = f"{status['status_emoji']} *{symbol_clean}* `{status['price']:.4f}` | AI: {ai_icon} {ai_conf}% | Imp: {mom_icon} | ADX: {adx_icon} | RSI: {rsi_icon}\n"

        if is_long:
            longs.append(line)
        else:
            shorts.append(line)

    if not longs and not shorts:
        msg += "\n💤 _Сейчас на рынке флэт. ИИ не видит целей._"
    else:
        if longs:
            msg += "\n📈 *ПОКУПКА (LONG):*\n" + "".join(longs)
        if shorts:
            msg += "\n📉 *ПРОДАЖА (SHORT):*\n" + "".join(shorts)

    return msg


# ===== ATR MESSAGE =====


def format_atr_message():
    msg = "📊 *АНАЛИЗ РЫНКА (ATR & ADX):*\n🔥 `На радаре` | 🪚 `Пила (Флэт)` | 💤 `Спит`\n\n"
    atr_list = []
    missing_pairs = []

    for symbol in PAIRS:
        try:
            # 🔥 МГНОВЕННОЕ ЧТЕНИЕ ИЗ КЭША (без asyncio.run и зависаний)
            context = getattr(state, 'context_cache', {}).get(symbol)
            if not context:
                missing_pairs.append(symbol)
                continue

            # Берем актуальную цену из вебсокетов (самую быструю)
            last_price = state.realtime_prices.get(symbol)
            if not last_price:
                last_price = get_current_price(context)

            atr = get_atr(context)
            atr_ratio = (atr / last_price * 100) if last_price > 0 else 0

            atr_list.append(
                {"symbol": symbol, "atr_ratio": atr_ratio, "adx": get_adx(context)})

        except Exception as e:
            missing_pairs.append(symbol)

    atr_list.sort(key=lambda x: x["atr_ratio"], reverse=True)

    for data in atr_list:
        symbol_clean = escape_markdown(data['symbol'])
        is_atr_ok = data['atr_ratio'] >= MIN_ATR_RATIO
        is_adx_ok = data['adx'] >= ADX_WEAK_TREND
        icon = "🔥" if (is_atr_ok and is_adx_ok) else (
            "🪚" if is_atr_ok else "💤")
        msg += f"{icon} *{symbol_clean:<9}* | ATR: `{data['atr_ratio']:.3f}%` | ADX: `{data['adx']:.0f}`\n"

    if missing_pairs:
        msg += "\n💤 *ВОЛАТИЛЬНОСТЬ НИЖЕ ПОРОГА (Скрыты из памяти):*\n" + \
            f"`{escape_markdown(', '.join(missing_pairs))}`\n"
    return msg


def atr_command(update: Update, context: CallbackContext):
    """Отправляет топ волатильных монет с красивым оформлением"""
    # Сначала быстро отвечаем, что начали считать
    message = update.message.reply_text(
        "⏳ Рассчитываю волатильность (ATR) для всех монет...")

    try:
        # Вызываем твою готовую красивую функцию
        msg = format_atr_message()
        # Редактируем сообщение с готовым результатом
        message.edit_text(msg, parse_mode='Markdown')
    except Exception as e:
        message.edit_text(f"❌ Ошибка при расчете ATR: {e}")


def restart_command(update: Update, context: CallbackContext):
    update.message.reply_text("🔄 Перезапуск бота...")
    os._exit(0)


def balance_command(update: Update, context: CallbackContext):
    msg = format_balance_message()
    try:
        update.message.reply_text(msg, parse_mode='Markdown')
    except:
        update.message.reply_text(msg.replace('*', '').replace('`', ''))


def status_command(update: Update, context: CallbackContext):
    msg = format_status_message()

    # Создаем кнопки для каждой открытой позиции
    keyboard = []
    if state.positions:
        for symbol in state.positions.keys():
            keyboard.append([InlineKeyboardButton(
                f"❌ Закрыть {symbol}", callback_data=f"close_{symbol}")])

    # 🔥 НОВОЕ: Добавляем кнопку "Обновить" всегда, даже если нет позиций
    keyboard.append([InlineKeyboardButton(
        "🔄 Обновить статус", callback_data="refresh_status")])

    reply_markup = InlineKeyboardMarkup(keyboard)

    try:
        update.message.reply_text(
            msg, parse_mode='Markdown', reply_markup=reply_markup)
    except:
        update.message.reply_text(msg.replace(
            '*', '').replace('`', '').replace('_', ''), reply_markup=reply_markup)


def button_callback(update: Update, context: CallbackContext):
    """Обрабатывает нажатия на Inline-кнопки"""
    query = update.callback_query
    query.answer()  # Обязательно, чтобы кнопка перестала "мигать" загрузкой
    data = query.data

    # 🔥 НОВОЕ: Обработка кнопки Обновить
    if data == "refresh_status":
        new_msg = format_status_message()  # Формируем статус заново с новыми ценами
        try:
            # Обновляем текст текущего сообщения
            query.edit_message_text(
                text=new_msg, parse_mode='Markdown', reply_markup=query.message.reply_markup)
        except Exception as e:
            # Если цена не изменилась, Telegram выдаст ошибку "Message is not modified". Игнорируем.
            pass
        return

    if data.startswith("close_"):
        symbol = data.replace("close_", "")

        if symbol in state.positions:
            pos = state.positions[symbol]
            try:
                # Отправляем приказ на биржу асинхронно через run
                asyncio.run(close_position_async(
                    symbol, pos["side"], pos["amount"]))
                # Удаляем из памяти бота, чтобы Снайпер не сошел с ума
                state.positions.pop(symbol, None)
                query.edit_message_text(
                    text=f"✅ Позиция {symbol} успешно закрыта вручную!")
            except Exception as e:
                query.edit_message_text(
                    text=f"❌ Ошибка при закрытии {symbol}: {e}")
        else:
            query.edit_message_text(
                text=f"⚠️ Позиция {symbol} уже была закрыта ботом или не существует.")


def start_telegram_bot():
    global updater
    updater = Updater(token=TELEGRAM_TOKEN, use_context=True, request_kwargs={
        "read_timeout": 30, "connect_timeout": 30})
    dp = updater.dispatcher
    dp.add_handler(CommandHandler("balance", balance_command))
    dp.add_handler(CommandHandler("status", status_command))
    dp.add_handler(CommandHandler("restart", restart_command))
    dp.add_handler(CommandHandler("atr", atr_command))
    dp.add_handler(CallbackQueryHandler(button_callback))

    try:
        updater.start_polling(drop_pending_updates=True)
        print("✅ Telegram bot started")
        updater.bot.send_message(
            chat_id=CHAT_ID, text="🤖 Async Trading bot started\nSend /status for full analysis or /atr")
    except Exception as e:
        print(f"⚠ Telegram error: {e}")
