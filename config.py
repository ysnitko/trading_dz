import os
from dotenv import load_dotenv

load_dotenv()
TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
CHAT_ID = os.getenv("CHAT_ID")

DZENGI_API_KEY = os.getenv("Dzengi_API_KEY")
DZENGI_API_SECRET = os.getenv("Dzengi_API_SECRET")
DZENGI_API_BASE = os.getenv("Dzengi_API_BASE")

DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY")
DEEPSEEK_BASE_URL = "https://api.deepseek.com/chat/completions"

DEFAULT_LEVERAGE = 20

if not DZENGI_API_KEY or not DZENGI_API_SECRET or not DZENGI_API_BASE:
    print("[CONFIG WARNING] API_KEY или API_SECRET не заданы!")

if not DEEPSEEK_API_KEY:
    print("[CONFIG WARNING] DEEPSEEK_API_KEY не задан!")

if not TELEGRAM_TOKEN or not CHAT_ID:
    print("[CONFIG WARNING] TELEGRAM_TOKEN или CHAT_ID не заданы!")

# Trading Configuration
INTERVAL = 15

# Trading Pairs
PAIRS = [
    "AVAX/USDT",
    "UNI/USDT",
    # "SOL/USDT",
    # "FET/USDT",
    # "INJ/USDT",
    # "ORDI/USDT",
    # "RENDER/USDT",
    # "SOL/USDT",      # Высочайшая ликвидность, отличные тренды
    # "AVAX/USDT",     # Очень технично ходит за SOL
    # "SUI/USDT",      # Отличная волатильность (ATR)
    # "TIA/USDT",      # Дает сильные безоткатные движения
    # "DOGE/USDT",     # Мем-коин, дает гигантские импульсы
    # "1000PEPE/USDT",  # Отлично работает с вашей логикой "Засад"
    "LINK/USDT"    # Классика, уважает уровни и скользящие
]


# Risk Management
MIN_CONFIDENCE = 70
# MIN_POSITION = 0.001
MAX_POSITIONS = 1
COOLDOWN_CANDLES = 4
TRADE_COOLDOWN = 300
DEFAULT_FEE = 0.0005
MIN_ATR_RATIO = 0.4

# ==========================================
# КОНФИГУРАЦИЯ "ТЕСТОВЫЙ ДЕПОЗИТ $37" (Плечо 20X)
# ==========================================
# Ограничиваем объем, чтобы маржа на сделку не превышала $0.50 - $0.75
# Максимум 40% от депо (это ~$14.8 USDT объема)
MAX_POSITION_SIZE_PCT = 0.40
MIN_POSITION_USDT = 10.0             # Минимальный биржевой объем
MAX_POSITION_USDT = 20.0            # Жесткий потолок объема сделки

# Защита капитала
# Риск 2% ($0.74), но по факту будет меньше из-за потолка объема
RISK_PER_TRADE_PCT = 2.0
DAILY_LOSS_LIMIT = 1.5              # Жесткий стоп бота на сегодня при убытке в $1.50
# Для тестов достаточно 5 сделок в день, чтобы оценить логику
DAILY_TRADE_LIMIT = 20
MAX_CONSECUTIVE_LOSSES = 2          # 2 лося подряд = стоп торгов до следующих суток

SMART_STOP_CONFIG = {
    # Отключаем ранний безубыток, он мешает тренду развиваться
    "early_breakeven": False,
    # Цель 3% чистого движения (ROE 150% при 50x плече)
    "take_profit_target": 3.0,
    "min_stop_distance": 1.0,     # Минимальный стоп 1% от цены
    "max_stop_distance": 3.0,     # Максимальный стоп 3% от цены
    "trailing_activation": 1.5,   # Включаем трейлинг только после 1.5% профита
    # Держим стоп на расстоянии 0.8% от пика цены (широкий шаг)
    "trailing_distance": 0.8,
}

# MAX_CYCLE_GAP = 600

# AI Configuration
AI_CACHE_SECONDS = 600


TIMEZONE_OFFSET = 3  # для Беларуси (UTC+3)

# Множители размера позиции в зависимости от уверенности AI
CONFIDENCE_MULTIPLIERS = {
    "HIGH": 1.0,    # confidence >= 80 → +50% к позиции
    "MEDIUM": 1.0,  # confidence 65-79 → стандарт
    "LOW": 0.5,     # confidence 50-64 → -50% к позиции
}

# Пороги уверенности для определения уровня
CONFIDENCE_HIGH_THRESHOLD = 80
CONFIDENCE_MEDIUM_THRESHOLD = 65

# RSI extreme уменьшает позицию
RSI_EXTREME_MULTIPLIER = 0.7  # Уменьшаем на 30% при RSI > 75 или < 25
RSI_EXTREME_UPPER = 75
RSI_EXTREME_LOWER = 25

# Correlation Filter
BTC_CORRELATION_CHECK = True
BTC_DROP_THRESHOLD = -0.5  # -0.5% за 15 минут
BTC_DROP_LOOKBACK_MINUTES = 15

# Dynamic TP
# USE_DYNAMIC_TP = True
# TP_BUFFER_PCT = 0.2  # 0.2% ниже уровня сопротивления

ADX_STRONG_TREND = 40
ADX_WEAK_TREND = 25

# ==========================================
# ДИНАМИЧЕСКОЕ УПРАВЛЕНИЕ ПОЗИЦИЕЙ (SCALE-OUT & BREAKEVEN)
# ==========================================
# При прохождении какого % пути до Тейк-Профита активировать частичную фиксацию?
# 0.50 означает 50% пути.
PARTIAL_TAKE_PROFIT_ACTIVATION = 0.35

# Какую часть позиции закрывать при частичной фиксации?
# 0.50 означает закрытие 50% объема сделки.
PARTIAL_TAKE_PROFIT_SIZE = 0.50

# При прохождении какого % пути до Тейк-Профита переводить стоп-лосс в Безубыток?
# 0.50 означает 50% пути. Рекомендуется ставить равным или чуть больше PARTIAL_TAKE_PROFIT_ACTIVATION.
BREAKEVEN_ACTIVATION = 0.35
