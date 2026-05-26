from dataclasses import dataclass, field
import time


@dataclass
class BotState:
    # Простые числа
    loss_streak: int = 0
    last_trade_time: float = 0.0
    last_ai_call: float = 0.0

    # AI кэш
    ai_cache: dict = None

    # Словари (в dataclass их нужно создавать через field, чтобы они не дублировались)
    positions: dict = field(default_factory=dict)
    symbol_cooldown: dict = field(default_factory=dict)
    pending_orders: dict = field(default_factory=dict)
    fees: dict = field(default_factory=dict)

    # 🔥 ИСПРАВЛЕНИЕ: Добавили словарь для вебсокета, чтобы IDE не ругалась
    realtime_prices: dict = field(default_factory=dict)
    context_cache: dict = field(default_factory=dict)
    # Кэш хороших сигналов
    last_valid_signal: dict = field(default_factory=dict)
    last_valid_confidence: dict = field(default_factory=dict)
    last_valid_price: dict = field(default_factory=dict)

    # Дневная статистика
    daily_stats: dict = field(default_factory=lambda: {
        "date": time.strftime("%Y-%m-%d"),
        "trades": 0,
        "pnl": 0.0,
        "losses": 0
    })


# Создаем единственный объект состояния (Singleton),
# к которому будут обращаться все файлы бота
state = BotState()
