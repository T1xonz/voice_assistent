import argparse
import asyncio
import logging
from datetime import UTC, datetime
from functools import partial

from .config import Settings
from .speech import Speech


async def run(config: Settings) -> None:
    token = config.telegram_token.get_secret_value()
    credentials = config.gigachat_credentials.get_secret_value()
    if not token or not credentials:
        raise SystemExit("Заполни TELEGRAM_TOKEN и GIGACHAT_CREDENTIALS в файле .env.")

    from aiogram import Bot, Dispatcher
    from gigachat import GigaChat
    from redis.asyncio import Redis

    from .bot import Dialog, make_router, send_reminder
    from .delivery import Delivery, run_loop
    from .miniapp import mini_app
    from .storage import Storage
    from .understanding import Understanding

    def clock() -> datetime:
        return datetime.now(UTC)

    speech = await asyncio.to_thread(Speech, config)
    redis = Redis.from_url(config.redis_url, decode_responses=True, protocol=2, socket_timeout=5)
    async with (
        redis,
        Bot(token) as bot,
        GigaChat(
            credentials=credentials,
            scope=config.gigachat_scope,
            model=config.gigachat_model,
            ca_bundle_file=config.gigachat_ca_bundle_file,
            verify_ssl_certs=True,
            timeout=30,
        ) as client,
    ):
        store = Storage(redis)
        await store.ensure_group()
        dialog = Dialog(store, Understanding(client), speech, config.app_timezone, clock)
        delivery = Delivery(store, partial(send_reminder, bot), clock)
        dispatcher = Dispatcher()
        dispatcher.include_router(make_router(dialog))
        stop = asyncio.Event()
        async with mini_app(config, bot, store, clock), asyncio.TaskGroup() as tasks:
            tasks.create_task(run_loop(delivery.schedule_due, stop))
            tasks.create_task(run_loop(delivery.consume, stop))
            try:
                await dispatcher.start_polling(bot, allowed_updates=["message"], close_bot_session=False)
            finally:
                stop.set()
                await dialog.wait_until_idle()


def main() -> None:
    parser = argparse.ArgumentParser(description="Текстовые напоминания для Telegram с голосовым вводом")
    parser.add_argument("--prepare-models", action="store_true", help="скачать и проверить речевые модели")
    args = parser.parse_args()
    for name in ("aiogram.event", "httpx", "gigachat"):
        logging.getLogger(name).setLevel(logging.WARNING)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    config = Settings()
    if args.prepare_models:
        transcript = Speech(config).prepare()
        print(f"Модели готовы: {config.gigaam_model} и {config.silero_model}.")
        print(f"Распознано из пробного голосового: {transcript}")
    else:
        try:
            asyncio.run(run(config))
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
