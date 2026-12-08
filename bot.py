"""OVOZ BATL BOT (Python / aiogram 3) — ishga tushirish fayli.

Ishga tushirish:   python bot.py
"""
import asyncio
import logging
import os
import sys

from aiohttp import web
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand

import backup
import db
import services as sv
import state
from config import cfg
from handlers import admin, contests, fallback, stars, user

log = logging.getLogger("bot")


async def expiry_worker(bot: Bot) -> None:
    """Vaqti tugagan konkurslarni har 10 soniyada tekshirib, yakunlaydi."""
    while True:
        try:
            for c in db.expired_contests():
                log.info("Konkurs #%s vaqti tugadi", c["id"])
                await sv.auto_stop(bot, c, "time")
        except Exception:
            log.exception("expiry_worker xatosi")
        await asyncio.sleep(10)


async def start_health_server() -> web.AppRunner | None:
    """Render (Web Service) $PORT ni tinglovchi server talab qiladi. /health va / ga 200 qaytaradi.
    PORT berilmagan bo'lsa (lokal ishga tushirish) — o'chiq."""
    port = os.getenv("PORT")
    if not port:
        return None

    async def ok(_request: web.Request) -> web.Response:
        return web.Response(text="OK")

    app = web.Application()
    app.router.add_get("/", ok)
    app.router.add_get("/health", ok)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(port)).start()
    log.info("🌐 Health server :%s da ishlayapti", port)
    return runner


def build_dispatcher() -> Dispatcher:
    dp = Dispatcher(storage=MemoryStorage())
    gate = user.Gate()
    dp.message.outer_middleware(gate)
    dp.callback_query.outer_middleware(gate)
    dp.include_routers(user.router, contests.router, admin.router, stars.router, fallback.router)
    return dp


async def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    health_runner = await start_health_server()   # birinchi — Render portni tezda ko'rsin
    if not cfg.token or "PASTE" in cfg.token:
        sys.exit("❌ .env faylida BOT_TOKEN ni kiriting (.env.example dan nusxa oling).")
    if not cfg.admin_ids:
        sys.exit("❌ .env faylida ADMIN_IDS ni kiriting.")
    bot = Bot(cfg.token, default=DefaultBotProperties(parse_mode=ParseMode.HTML, link_preview_is_disabled=True))
    restored = backup.auto_restore_if_missing()   # baza yo'q bo'lsa avval serverdagi zaxiradan,
    if not restored:
        restored = await backup.restore_from_channel(bot)   # u ham yo'q bo'lsa — Telegram zaxira kanalidan tiklaydi
    db.conn()
    me = await bot.get_me()
    state.bot_username = me.username or ""
    await bot.delete_webhook(drop_pending_updates=False)
    await bot.set_my_commands([BotCommand(command="start", description="Asosiy menyu"),
                               BotCommand(command="cancel", description="Bekor qilish"),
                               BotCommand(command="admin", description="Admin panel")])
    log.info("🤖 @%s ishga tushdi", state.bot_username)
    await backup.startup_report(bot, me, restored)
    worker = asyncio.create_task(expiry_worker(bot))
    bk_worker = asyncio.create_task(backup.worker(bot))
    extra = [asyncio.create_task(sv.refresh_worker(bot)),
             asyncio.create_task(backup.daily_worker(bot)),
             asyncio.create_task(backup.self_ping())]
    dp = build_dispatcher()
    try:
        await dp.start_polling(bot, allowed_updates=["message", "callback_query", "channel_post", "chat_join_request", "chat_member"])
    finally:
        worker.cancel()
        bk_worker.cancel()
        for tk in extra:
            tk.cancel()
        try:
            path = backup.make_backup("exit")   # to'xtashda oxirgi holatni saqlab qo'yamiz
            await asyncio.wait_for(backup.send_to_channel(bot, path), 20)   # Render qayta deploy bo'lsa ham yo'qolmasin
        except Exception:
            log.exception("chiqishdagi zaxira olinmadi")
        await bot.session.close()
        if health_runner:
            await health_runner.cleanup()


if __name__ == "__main__":
    asyncio.run(main())
