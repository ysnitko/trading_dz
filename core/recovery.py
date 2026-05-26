import time
import asyncio
from core.state import state
from core.exchange import get_futures_balance_async, get_position_async
from core.market_context import get_market_context_async
from services.telegram_bot import send_message
from config import PAIRS, SMART_STOP_CONFIG


async def restore_positions_async():
    """
    Восстанавливает открытые фьючерсные контракты (позиции) после перезапуска бота (Асинхронно)
    """
    print("\n🔍 Checking for positions to restore...")

    restored = 0
    skipped = 0

    for symbol in PAIRS:
        # 🔥 ВЫЗЫВАЕМ АСИНХРОННО
        pos_data = await get_position_async(symbol)

        await asyncio.sleep(0.3)

        if not isinstance(pos_data, dict):
            skipped += 1
            continue

        amount = float(pos_data.get("positionAmt", 0))
        if amount == 0:
            skipped += 1
            continue

        if symbol in state.positions:
            print(f"⚠️ Position {symbol} already in memory, skipping restore")
            skipped += 1
            continue

        entry_price = float(pos_data.get("avgPrice", 0))
        pos_side = pos_data.get("positionSide", "LONG")
        is_long = (pos_side == "LONG")

        # 🔥 ВЫЗЫВАЕМ АСИНХРОННО
        context = await get_market_context_async(symbol, use_cache=True)
        last_price = context["15m"]["close"] if context else entry_price
        atr = context["atr"] if context else entry_price * 0.01

        if atr is None or atr == 0:
            print(f"⚠️ Invalid ATR for {symbol}, using default")
            atr = entry_price * 0.01

        min_stop_pct = SMART_STOP_CONFIG.get("min_stop_distance", 0.9)
        max_stop_pct = SMART_STOP_CONFIG.get("max_stop_distance", 1.5)

        atr_percent = (atr / entry_price) * 100
        stop_percent = atr_percent * 2

        if stop_percent < min_stop_pct:
            stop_percent = min_stop_pct
        elif stop_percent > max_stop_pct:
            stop_percent = max_stop_pct

        if is_long:
            sl_price = entry_price * (1 - stop_percent / 100)
        else:
            sl_price = entry_price * (1 + stop_percent / 100)

        tp_price = entry_price * \
            (1 + 0.02) if is_long else entry_price * (1 - 0.02)

        state.positions[symbol] = {
            "entry": entry_price,
            "amount": abs(amount),
            "side": pos_side,
            "sl": sl_price,
            "tp": tp_price,
            "opened_at": time.time(),
            "max_price": last_price,
            "min_price": last_price,
            "emergency_sl_set": True,
            "breakeven_activated": False,
            "restored": True
        }

        risk_usdt = abs(entry_price - sl_price) * abs(amount)

        print(f"✅ RESTORED {symbol} ({pos_side}):")
        print(f"   Amount: {abs(amount):.4f}")
        print(f"   Entry: ${entry_price:.4f}")
        print(f"   Stop Loss: ${sl_price:.4f}")
        print(f"   Risk: ${risk_usdt:.2f}")

        restored += 1

    print(f"\n📊 Restore summary:")
    print(f"   ✅ Restored: {restored} positions")
    print(f"   ⚠️ Skipped: {skipped}")
    print(f"   📈 Total positions in memory: {len(state.positions)}")

    return restored

# Ниже оставляем вспомогательные функции без изменений


def validate_restored_positions():
    invalid_count = 0
    for symbol, pos in list(state.positions.items()):
        if not pos.get("restored", False):
            continue
        required_fields = ["entry", "amount",
                           "sl", "opened_at", "max_price", "side"]
        missing = [f for f in required_fields if f not in pos]
        if missing:
            del state.positions[symbol]
            invalid_count += 1
            continue
        is_long = pos.get("side", "LONG") == "LONG"
        if is_long and pos["sl"] >= pos["entry"]:
            del state.positions[symbol]
            invalid_count += 1
            continue
        if not is_long and pos["sl"] <= pos["entry"]:
            del state.positions[symbol]
            invalid_count += 1
            continue
        if pos["amount"] <= 0:
            del state.positions[symbol]
            invalid_count += 1
            continue
    return invalid_count


def update_restored_position(symbol, updates):
    if symbol in state.positions and state.positions[symbol].get("restored", False):
        state.positions[symbol].update(updates)
        return True
    return False


def mark_position_as_active(symbol):
    if symbol in state.positions and state.positions[symbol].get("restored", False):
        state.positions[symbol]["restored"] = False
        return True
    return False
