def get_trend(indicators: dict, min_distance_pct: float = 0.1) -> str:
    """
    Определяет тренд на основе EMA.
    min_distance_pct: минимальное расстояние между EMA в процентах для защиты от флэта.
    """
    # Безопасное извлечение данных (вернет None, если ключа нет)
    price = indicators.get("close")
    ema20 = indicators.get("ema20")
    ema50 = indicators.get("ema50")

    # Если каких-то данных не хватает - лучше отсидеться в боковике
    if None in (price, ema20, ema50):
        return "SIDEWAYS"

    # Считаем "раскрытие веера" скользящих
    ema_distance_pct = abs(ema20 - ema50) / price * 100

    # UP: Цена выше быстрой EMA, быстрая выше медленной, веер раскрыт
    if price > ema20 > ema50 and ema_distance_pct > min_distance_pct:
        return "UP"

    # DOWN: Цена ниже быстрой EMA, быстрая ниже медленной, веер раскрыт
    if price < ema20 < ema50 and ema_distance_pct > min_distance_pct:
        return "DOWN"

    return "SIDEWAYS"  # Линии сплелись или цена застряла между ними
