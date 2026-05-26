import time
import copy
from config import AI_CACHE_SECONDS
from core.state import state


def save_ai_result(symbol, result):
    """Сохраняет ответ ИИ с отметкой времени"""

    # 🔥 ИСПРАВЛЕНИЕ: Если кэш еще не создан, создаем его
    if state.ai_cache is None:
        state.ai_cache = {}

    # print(f"   💾 AI CACHE SAVED: {symbol}")

    # Сохраняем глубокую копию, чтобы избежать проблем со ссылками
    state.ai_cache[symbol] = {
        "result": copy.deepcopy(result),
        "time": time.time()
    }


def get_cached_ai(symbol):
    """Отдает кэш, если он жив, и сам за собой убирает мусор"""

    # 🔥 ИСПРАВЛЕНИЕ: Если кэша еще нет, возвращаем None
    if state.ai_cache is None:
        state.ai_cache = {}
        return None

    data = state.ai_cache.get(symbol)

    if not data:
        return None

    # Проверка на "протухание" (TTL)
    if time.time() - data["time"] > AI_CACHE_SECONDS:
        # Уборка мусора: удаляем старый кэш из памяти
        del state.ai_cache[symbol]
        return None

    # Возвращаем копию, чтобы никто не мог случайно изменить данные в самом кэше
    return copy.deepcopy(data["result"])
