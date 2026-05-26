from core.exchange import get_symbol_info


def load_markets(pairs):
    """
    Обертка для загрузки рынков.
    Берет данные из единого, умного кэша в exchange.py, 
    чтобы избежать двойных запросов к API и рассинхронизации.
    """
    markets_temp = {}

    for symbol in pairs:
        # get_symbol_info внутри exchange.py сама запросит API, если нужно,
        # и сама закэширует результат на 24 часа.
        info = get_symbol_info(symbol)

        if info:
            markets_temp[symbol] = info

    return markets_temp


def get_symbol_info_legacy(symbol: str) -> dict:
    """Для обратной совместимости, если где-то еще используется"""
    return get_symbol_info(symbol) or {}
