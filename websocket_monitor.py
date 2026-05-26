# websocket_monitor.py
import asyncio
import websockets
import json

async def subscribe_prices(symbols):
    """Подписка на цены в реальном времени через WebSocket"""
    uri = "wss://api-adapter.dzengi.com/ws"
    
    async with websockets.connect(uri) as websocket:
        # Подписка на несколько пар
        for symbol in symbols:
            subscribe_msg = {
                "method": "subscribe",
                "params": [f"{symbol}@ticker"],
                "id": 1
            }
            await websocket.send(json.dumps(subscribe_msg))
        
        # Получение обновлений
        while True:
            response = await websocket.recv()
            data = json.loads(response)
            
            # Обновляем позиции в реальном времени
            update_position_pnl(data)
            
            # Отправляем в дашборд через Socket.IO
            socketio.emit('price_update', data)