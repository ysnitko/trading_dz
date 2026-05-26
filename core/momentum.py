def momentum_signal(candles, volume_threshold=1.4, lookback=3, vol_lookback=10):
    """
    Определяет импульс с учётом объёма.
    АДАПТИРОВАНО ДЛЯ БОКОВИКА (Сверхчувствительные настройки)
    """
    if len(candles) < max(lookback, vol_lookback) + 2:
        return "NEUTRAL"

    recent_price_candles = candles[-lookback-1:]
    closes = [c["close"] for c in recent_price_candles]

    recent_vol_candles = candles[-vol_lookback-2:]
    volumes = [c.get("volume", 0) for c in recent_vol_candles]

    price_change_pct = (closes[-1] - closes[0]) / closes[0] * 100
    last_candle_change = (closes[-1] - closes[-2]) / closes[-2] * 100

    avg_volume = sum(volumes[:-2]) / len(volumes[:-2]
                                         ) if len(volumes) > 2 else 1

    current_vol = volumes[-1]
    last_closed_vol = volumes[-2]

    volume_surge_current = current_vol / avg_volume if avg_volume > 0 else 1
    volume_surge_closed = last_closed_vol / avg_volume if avg_volume > 0 else 1
    max_volume_surge = max(volume_surge_current, volume_surge_closed)

    # ==========================================
    # ЛОГИКА ОПРЕДЕЛЕНИЯ ИМПУЛЬСА (ОПТИМИЗИРОВАННАЯ ПРОТИВ ФЛЭТА)
    # ==========================================

    # UP: Сильный импульс (Увеличили порог общего движения до 0.40%)
    if (price_change_pct > 0.40 and
        last_candle_change > 0.10 and         # Последняя свеча должна быть увереннее
            max_volume_surge >= volume_threshold):
        return "UP"

    # DOWN: Сильный дамп
    elif (price_change_pct < -0.40 and
          last_candle_change < -0.10 and
          max_volume_surge >= volume_threshold):
        return "DOWN"

    # 📈 WEAK_UP: Мягкий фильтр (Увеличили порог до 0.50% для надежности)
  #  elif (price_change_pct > 0.50 and
   #       last_candle_change >= -0.05 and     # Разрешаем микро-откат
    #      max_volume_surge >= 1.2):           # Чуть подняли требования к объему (было 1.1)
     #   return "WEAK_UP"

    # 📉 WEAK_DOWN: Мягкий фильтр для шортов
    # elif (price_change_pct < -0.50 and
     #     last_candle_change <= 0.05 and
      #    max_volume_surge >= 1.2):
       # return "WEAK_DOWN"
    # 📈 WEAK_UP: Мягкий фильтр (Золотая середина для средних трендов)
    elif (price_change_pct > 0.35 and         # Снизили с 0.50 до 0.35
          last_candle_change >= -0.05 and     # Разрешаем микро-откат
          max_volume_surge >= 1.15):          # Слегка ослабили требование к объему (было 1.2)
        return "WEAK_UP"

    # 📉 WEAK_DOWN: Мягкий фильтр для шортов
    elif (price_change_pct < -0.35 and        # Снизили с -0.50 до -0.35
          last_candle_change <= 0.05 and
          max_volume_surge >= 1.15):
        return "WEAK_DOWN"

    return "NEUTRAL"
