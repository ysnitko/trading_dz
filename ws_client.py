import asyncio
import websockets
import json
from core.state import state


async def listen_prices(symbols):
    """Фоновая задача, которая слушает цены по вебсокету"""
    uri = "wss://open-api-swap.bingx.com/swap-market"  # Проверь актуальный WSS эндпоинт BingX

    async with websockets.connect(uri) as websocket:
        # 1. Подписываемся на нужные монеты
        for symbol in symbols:
            bingx_symbol = symbol.replace("/", "-")
            sub_msg = {
                "id": f"sub_{bingx_symbol}",
                "reqType": "sub",
                "dataType": f"{bingx_symbol}@ticker"  # Получаем тикер (цену)
            }
            await websocket.send(json.dumps(sub_msg))
            print(f"📡 WS Подписка оформлена: {symbol}")

        # 2. Бесконечно слушаем поток данных
        while True:
            try:
                message = await websocket.recv()
                data = json.loads(message)

                # Обработка ping-pong (обязательно для WS, чтобы не отключили)
                if "ping" in data:
                    await websocket.send(json.dumps({"pong": data["ping"]}))
                    continue

                # Записываем последнюю цену в State
                # "c" обычно означает close/current price
                if "data" in data and "c" in data["data"]:
                    symbol = data["dataType"].split("@")[0].replace("-", "/")
                    price = float(data["data"]["c"])

                    # 🔥 ВОТ ОНО! Цена обновляется в памяти мгновенно
                    state.realtime_prices[symbol] = price

            except Exception as e:
                print(f"❌ WS Ошибка: {e}")
                await asyncio.sleep(5)
                break  # Выходим, чтобы внешний цикл переподключился
