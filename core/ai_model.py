from config import ADX_STRONG_TREND, ADX_WEAK_TREND, MIN_ATR_RATIO, PAIRS
import json
import re
import asyncio  # Используем asyncio вместо time для фонового ожидания
import aiohttp  # Используем aiohttp вместо блокирующего requests
from config import DEEPSEEK_API_KEY, DEEPSEEK_BASE_URL
from services.telegram_bot import send_message


def clean_ai_response(text):
    """Очистка ответа AI от форматирования markdown, тегов think и исправление JSON"""
    text = text.strip()

    # 1. Вырезаем теги <think>
    text = re.sub(r'<think>.*?</think>', '', text, flags=re.DOTALL).strip()

    # 2. Убираем markdown
    text = text.replace("```json", "").replace("```", "")

    # 3. Находим начало JSON
    start = text.find("{")
    if start != -1:
        text = text[start:]
    else:
        return "{}"

    # 4. Убираем запятые перед закрывающими скобками
    text = re.sub(r',\s*([\]}])', r'\1', text)

    # 4.5 Убираем лишние кавычки после чисел (болезнь DeepSeek)
    text = re.sub(r'(\d+)"\s*\}', r'\1}', text)
    text = re.sub(r'(\d+)"\s*\]', r'\1]', text)

    # 🔥 ИСПРАВЛЕНИЕ: 5. Отрезаем ЛИШНИЕ закрывающие скобки с конца (фикс ошибки Extra data)
    while text.count("}") > text.count("{") and text.endswith("}"):
        text = text[:-1]

    # 6. Дописываем НЕДОСТАЮЩИЕ скобки (если ответ оборвался)
    open_braces = text.count("{")
    close_braces = text.count("}")
    if open_braces > close_braces:
        missing_braces = open_braces - close_braces
        text += "}" * missing_braces

    return text.strip()


def build_pairs_prompt(market_data):
    """Сжатый промпт: пре-фильтр отсекает мертвые монеты для экономии токенов"""
    pairs_text = ""
    for symbol, data in market_data.items():
        if symbol == "BTC":
            continue

        adx = float(data.get('adx') or 0)

        if adx < ADX_WEAK_TREND:
            continue
        rsi = float(data['15m'].get('rsi') or 50)

        atr = float(data.get('atr') or 0)
        close_price = float(data['15m'].get('close') or 1)
        atr_ratio = (atr / close_price) * 100
        if atr_ratio < MIN_ATR_RATIO:
            continue

        base = symbol.split("/")[0]

        # Извлекаем только то, что реально нужно нейросети для принятия решения
        change = float(data['15m'].get('change') or 0)
        ema20 = float(data['15m'].get('ema20') or close_price)
        ema50 = float(data['15m'].get('ema50') or close_price)
        vwap = float(data.get('vwap') or close_price)

        # 🔥 ЭКОНОМИЯ ТОКЕНОВ: Убрали S, R, HVN и 1hR (минус ~30 символов на каждую пару!)
        pairs_text += f"{base}: P{close_price:.4f}|Δ{change:+.2f}%|RSI:{rsi:.0f}|EMA{ema20:.4f}/{ema50:.4f}|ADX:{adx:.0f}|ATR:{atr:.4f}|VWAP:{vwap:.4f}\n"

    return pairs_text


# 🔥 ТЕПЕРЬ ФУНКЦИЯ АСИНХРОННАЯ И ИСПОЛЬЗУЕТ AIOHTTP
async def ask_ai(market_data):
    btc_trend = market_data.get("BTC", {}).get("trend", "UNKNOWN")
    pairs_prompt = build_pairs_prompt(market_data)

    if not pairs_prompt.strip():
        print("   💤 Рынок мертв (ADX < 25). Пропускаем запрос к ИИ для экономии токенов.")
        # Если рынок мертв, принудительно возвращаем HOLD для ВСЕХ пар из конфига
        return {symbol.split("/")[0]: {"signal": "HOLD", "confidence": 0, "stop_loss_pct": 0, "take_profit_pct": 0} for symbol in PAIRS}

    # НОВЫЙ ПРОМПТ ДЛЯ ТРЕНДОВОЙ ТОРГОВЛИ
    system_prompt = f"""Role: 15m/1H Crypto Trend Follower AI. Target: Catch massive 3-10% moves.
Output ONLY raw JSON. No markdown, prose, or explanations.
Omit assets that don't fit criteria. If none fit, output {{}}.

CRITICAL RULES FOR TREND FOLLOWING:
1. TREND ALIGNMENT: Only BUY if price is ABOVE EMA50. Only SELL if price is BELOW EMA50.
2. ADX (Trend Strength): 
   - <{ADX_WEAK_TREND}: Flat/choppy market -> STRICT HOLD. OMIT ASSET.
   - {ADX_WEAK_TREND}-{ADX_STRONG_TREND}: Developing trend -> Max confidence (c) 75.
   - >{ADX_STRONG_TREND}: Extremely strong trend -> Target zone, 'c' 80-95.
3. RSI (Momentum): 
   - BUY only if RSI is between 50 and 75 (bullish momentum, not overbought).
   - SELL only if RSI is between 25 and 50 (bearish momentum, not oversold).
4. VWAP: Ignore minor VWAP deviations. Focus on the macro trend (EMA50) and ADX.

Format example (use BUY or SELL). DO NOT include sl/tp:
{{"ASSET_1":{{"s":"BUY","c":85}}, "ASSET_2":{{"s":"SELL","c":75}}}}"""

    user_prompt = f"BTC Trend: {btc_trend}\nNo shorting strong alts if BTC is UP.\n\nData:\n{pairs_prompt}"

    headers = {
        "Authorization": f"Bearer {DEEPSEEK_API_KEY}",
        "Content-Type": "application/json"
    }

    data = {
        "model": "deepseek-chat",
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt}
        ],
        "temperature": 0.1,
        "max_tokens": 1500
    }

    max_retries = 3

    # 🔥 Открываем асинхронную сессию
    async with aiohttp.ClientSession() as session:
        for attempt in range(max_retries):
            try:
                # Отправляем неблокирующий запрос к DeepSeek
                async with session.post(DEEPSEEK_BASE_URL, headers=headers, json=data, timeout=30) as response:
                    response.raise_for_status()

                    # Ожидаем JSON ответ асинхронно
                    result = await response.json()

                    if "choices" not in result:
                        print("⚠️ Отсутствует ключ 'choices' в ответе DeepSeek.")
                        return {}

                    raw_content = result["choices"][0]["message"].get(
                        "content", "")

                    print("\n👀 ОТВЕТ ИИ (АНАЛИЗ):")
                    print(f"{raw_content}")
                    print("="*40 + "\n")

                    if not raw_content or not raw_content.strip():
                        print("   💤 Нейросеть промолчала. Возвращаем {}.")
                        return {}

                    content = clean_ai_response(raw_content)

                    if not content:
                        print("⚠️ Ошибка очистки ответа. Возвращаем {}.")
                        return {}

                    try:
                        parsed = json.loads(content)
                    except json.JSONDecodeError as e:
                        print(
                            f"⚠️ ИИ вернул невалидный JSON (Попытка {attempt + 1}/{max_retries}): {e}\nContent: {content}")
                        if attempt < max_retries - 1:
                            await asyncio.sleep(2)  # 🔥 Асинхронный сон
                            continue
                        else:
                            return {}

                    # ==========================================
                    # ВОССТАНОВЛЕНИЕ ФОРМАТА ДЛЯ TRADER.PY
                    # ==========================================
                    final_result = {}
                    for symbol in market_data.keys():
                        if symbol == "BTC":
                            continue

                        base = symbol.split("/")[0]

                        if base in parsed and isinstance(parsed[base], dict) and parsed[base].get("s") in ["BUY", "SELL"]:
                            final_result[base] = {
                                "signal": parsed[base]["s"],
                                "confidence": float(parsed[base].get("c", 60)),
                                "stop_loss_pct": 1.0,
                                "take_profit_pct": 1.5
                            }
                        else:
                            final_result[base] = {
                                "signal": "HOLD",
                                "confidence": 0,
                                "stop_loss_pct": 0,
                                "take_profit_pct": 0
                            }

                    return final_result

            except asyncio.TimeoutError:
                print(
                    f"   ⚠️ Таймаут DeepSeek (Попытка {attempt + 1}/{max_retries}).")
                if attempt < max_retries - 1:
                    await asyncio.sleep(2)  # 🔥 Асинхронный сон
                    continue
                return {}

            except aiohttp.ClientError as e:
                print(
                    f"   ❌ Ошибка сети DeepSeek (Попытка {attempt + 1}/{max_retries}): {e}.")
                if attempt < max_retries - 1:
                    await asyncio.sleep(2)  # 🔥 Асинхронный сон
                    continue
                return {}

            except Exception as e:
                error_text = f"❌ <b>Критическая ошибка ИИ (Парсинг):</b>\n<code>{e}</code>"
                print(error_text)
                return {}

    return {}
