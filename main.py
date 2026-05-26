import threading
import asyncio
import server
# Импортируем новую асинхронную функцию main из trader.py
from core.trader import main as trader_main
from services.telegram_bot import start_telegram_bot


if __name__ == "__main__":
    print("🚀 Trading bot starting...")

    # HTTP сервер запускаем в отдельном фоновом потоке
    threading.Thread(target=server.start_server, daemon=True).start()

    # Telegram бота запускаем в отдельном фоновом потоке
    threading.Thread(target=start_telegram_bot, daemon=True).start()

    # Асинхронный торговый движок (Снайпер) забирает на себя главный поток
    try:
        asyncio.run(trader_main())
    except KeyboardInterrupt:
        print("\n🛑 Бот остановлен пользователем.")
