def bitcoin_filter(btc_candles, lookback=4):
    """
    Фильтр падения BTC. Проверяет последние 'lookback' свечей (20 мин).
    """
    if not btc_candles or len(btc_candles) < lookback:
        return True

    # Цена закрытия текущей свечи
    close_now = btc_candles[-1]["close"]
    # Цена открытия свечи 20 минут назад
    open_past = btc_candles[-lookback]["open"]

    # Общее падение за 20 минут
    change_total = (close_now - open_past) / open_past * 100
    
    # Падение на текущей 5-минутке
    change_current = (close_now - btc_candles[-1]["open"]) / btc_candles[-1]["open"] * 100

    # Если биток рухнул резко сейчас ИЛИ медленно сполз за 20 минут
    if change_current < -0.5 or change_total < -0.8:
        print(f"⚠️ BTC FILTER TRIGGERED: Current {change_current:.2f}%, Total {change_total:.2f}%")
        return False

    return True