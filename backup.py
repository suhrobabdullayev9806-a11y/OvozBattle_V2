"""Bazani avtomatik saqlash va tiklash.

* Har N soatda (admin sozlaydi) `data/backups/` ga zaxira nusxa olinadi (oxirgi 14 tasi saqlanadi).
* Zaxira Telegram orqali bosh adminlarga fayl qilib yuboriladi — server o'chib/yo'qolib ketsa ham baza qoladi.
* Bot ishga tushganda baza fayli yo'q bo'lsa, oxirgi zaxiradan avtomatik tiklanadi.
* Bot ishga tushganda adminlarga holat hisoboti yuboriladi (foydalanuvchilar, konkurslar, battlelar soni).
"""
from __future__ import annotations

import asyncio
import glob
import logging
import os
import shutil
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import aiohttp
from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.types import FSInputFile

import db
from config import cfg

log = logging.getLogger("backup")
KEEP = 14
_restored_mid = 0   # kanaldan tiklangan xabar ID si — keyingi zaxirada tozalanadi
TG_LIMIT = 49 * 1024 * 1024


def backup_dir() -> str:
    d = os.path.join(os.path.dirname(cfg.db_path) or ".", "backups")
    os.makedirs(d, exist_ok=True)
    return d


def list_backups() -> list[str]:
    return sorted(glob.glob(os.path.join(backup_dir(), "bot_*.db")), reverse=True)


def make_backup(tag: str = "auto") -> str:
    stamp = datetime.now(ZoneInfo(cfg.timezone)).strftime("%Y%m%d_%H%M%S")
    path = os.path.join(backup_dir(), f"bot_{stamp}_{tag}.db")
    db.backup_to(path)
    db.set_setting("last_backup", int(time.time()))
    for old in list_backups()[KEEP:]:
        try:
            os.remove(old)
        except OSError:
            pass
    return path


def auto_restore_if_missing() -> str | None:
    """Baza fayli yo'q (masalan, yangi serverga ko'chirilgan), lekin zaxira bor bo'lsa — tiklaydi.
    db.conn() dan OLDIN chaqiriladi."""
    if os.path.exists(cfg.db_path):
        return None
    for path in list_backups():
        if db.validate_db(path):
            os.makedirs(os.path.dirname(cfg.db_path) or ".", exist_ok=True)
            shutil.copyfile(path, cfg.db_path)
            log.warning("Baza zaxiradan tiklandi: %s", path)
            return path
    return None


def info() -> dict:
    last = int(db.get_setting("last_backup") or 0)
    size = os.path.getsize(cfg.db_path) if os.path.exists(cfg.db_path) else 0
    return {"size": size, "count": len(list_backups()), "last": last,
            "last_str": datetime.fromtimestamp(last, ZoneInfo(cfg.timezone)).strftime("%Y-%m-%d %H:%M") if last else "—"}


async def send_backup(bot: Bot, path: str, chat_ids: list[int], caption: str = "") -> int:
    if os.path.getsize(path) > TG_LIMIT:
        for cid in chat_ids:
            try:
                await bot.send_message(cid, "⚠️ Zaxira fayli 50 MB dan katta — Telegram orqali yuborib bo‘lmadi. "
                                            f"Serverdagi nusxa: <code>{path}</code>")
            except TelegramAPIError:
                pass
        return 0
    sent = 0
    s = db.stats()
    cap = caption or (f"💾 <b>Baza zaxirasi</b>\n👥 Foydalanuvchilar: <b>{s['users']}</b>\n"
                      f"🎉 Konkurs/battle: <b>{s['contests']}</b> • 🗳 Ovozlar: <b>{s['votes_total']}</b>")
    for cid in chat_ids:
        try:
            await bot.send_document(cid, FSInputFile(path, filename=os.path.basename(path)), caption=cap)
            sent += 1
        except TelegramAPIError as ex:
            log.warning("zaxira %s ga yuborilmadi: %s", cid, ex)
    return sent


def _channel_id():
    ch = cfg.backup_channel
    if not ch:
        return None
    return int(ch) if ch.lstrip("-").isdigit() else ch


async def send_to_channel(bot: Bot, path: str) -> bool:
    """Zaxirani yopiq kanalga yuboradi va QADAYDI (pin). Eski zaxira xabari o'chiriladi — kanalda doim bitta (oxirgi) nusxa.
    Render kabi vaqtinchalik diskli hostingda baza yo'qolsa, bot shu kanaldan o'zi tiklanadi."""
    ch = _channel_id()
    if ch is None or not os.path.exists(path) or os.path.getsize(path) > TG_LIMIT:
        return False
    s = db.stats()
    cap = (f"💾 Avtomatik zaxira • {datetime.now(ZoneInfo(cfg.timezone)).strftime('%Y-%m-%d %H:%M')}\n"
           f"👥 {s['users']} • 🎉 {s['contests']} • 🗳 {s['votes_total']}")
    try:
        m = await bot.send_document(ch, FSInputFile(path, filename="bot_latest.db"), caption=cap, disable_notification=True)
    except TelegramAPIError as ex:
        log.warning("zaxira kanalga yuborilmadi: %s", ex)
        return False
    try:
        await bot.pin_chat_message(ch, m.message_id, disable_notification=True)
    except TelegramAPIError as ex:
        log.warning("zaxirani qadab bo'lmadi (botga 'Xabarlarni qadash' huquqi kerak): %s", ex)
        return True
    global _restored_mid
    olds = {int(db.get_setting("bk_chan_mid") or 0), _restored_mid} - {0, m.message_id}
    db.set_setting("bk_chan_mid", m.message_id)
    _restored_mid = 0
    for old in olds:
        try:
            await bot.delete_message(ch, old)
        except TelegramAPIError:
            pass
    return True


async def restore_from_channel(bot: Bot) -> str | None:
    """Baza fayli yo'q bo'lsa — zaxira kanalida qadalgan oxirgi xabardan tiklaydi."""
    ch = _channel_id()
    if ch is None or os.path.exists(cfg.db_path):
        return None
    try:
        chat = await bot.get_chat(ch)
        pm = getattr(chat, "pinned_message", None)
        doc = getattr(pm, "document", None)
        if not doc:
            log.warning("Zaxira kanalida qadalgan zaxira topilmadi")
            return None
        global _restored_mid
        tmp = os.path.join(backup_dir(), "_from_channel.db")
        await bot.download(doc, destination=tmp)
        if not db.validate_db(tmp):
            log.warning("Kanaldagi zaxira fayli yaroqsiz")
            return None
        os.makedirs(os.path.dirname(cfg.db_path) or ".", exist_ok=True)
        shutil.copyfile(tmp, cfg.db_path)
        _restored_mid = pm.message_id
        log.warning("Baza zaxira kanalidan tiklandi")
        return tmp
    except Exception:
        log.exception("kanaldan tiklashda xato")
        return None


def admin_targets() -> list[int]:
    return list(cfg.admin_ids)   # faqat bosh adminlar (baza maxfiy ma'lumot)


async def startup_report(bot: Bot, me, restored: str | None) -> None:
    """Bot ishga tushganda: baza qaysi bot uchun ekanini yozib qo'yadi va adminlarga holatni yuboradi."""
    prev = db.get_setting("bot_id")
    warn = ""
    if not prev:
        db.set_setting("bot_id", me.id)
    elif str(prev) != str(me.id):
        warn = ("\n\n⚠️ <b>Diqqat:</b> bu baza boshqa bot (token) uchun yaratilgan edi. "
                "Agar bu xato bo‘lsa, botni to‘xtatib, to‘g‘ri tokenni kiriting.")
    s, i = db.stats(), info()
    text = (f"🤖 <b>@{me.username} ishga tushdi</b>\n"
            f"{'♻️ Baza zaxiradan tiklandi.' if restored else '✅ Baza saqlangan holda yuklandi.'}\n\n"
            f"👥 Foydalanuvchilar: <b>{s['users']}</b>\n🎉 Konkurs/battle: <b>{s['contests']}</b> "
            f"(faol <b>{s['active']}</b>)\n🗳 Ovozlar: <b>{s['votes_total']}</b>\n"
            f"💾 Oxirgi zaxira: <b>{i['last_str']}</b>{warn}")
    for cid in admin_targets():
        try:
            await bot.send_message(cid, text)
        except TelegramAPIError:
            pass


async def worker(bot: Bot) -> None:
    """Muddat kelganda zaxira oladi va (yoqilgan bo'lsa) adminlarga yuboradi."""
    while True:
        try:
            hours = max(1, db.get_int("backup_hours"))
            if time.time() - int(db.get_setting("last_backup") or 0) >= hours * 3600:
                path = await asyncio.to_thread(make_backup, "auto")
                if db.get_flag("backup_send"):
                    await send_backup(bot, path, admin_targets())
                await send_to_channel(bot, path)
                log.info("Zaxira olindi: %s", path)
        except Exception:
            log.exception("backup worker xatosi")
        await asyncio.sleep(60)


async def self_ping() -> None:
    """Render (bepul) 15 daqiqa trafik bo'lmasa uxlatib qo'yadi — o'z /health manzilini har 10 daqiqada ochib turadi."""
    url = cfg.self_url
    if not url:
        return
    target = url.rstrip("/") + "/health"
    log.info("Self-ping yoqildi: %s", target)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20)) as s:
        while True:
            await asyncio.sleep(600)
            try:
                async with s.get(target) as r:
                    await r.read()
            except Exception as ex:   # tarmoq xatosi — keyingi safar qayta uriniladi
                log.debug("self-ping xato: %s", ex)


async def daily_worker(bot: Bot) -> None:
    """Har kuni 09:00 (TIMEZONE) dan keyin birinchi tekshiruvda adminlarga qisqa hisobot yuboradi."""
    while True:
        try:
            if db.get_flag("daily_report"):
                now = datetime.now(ZoneInfo(cfg.timezone))
                today = now.strftime("%Y-%m-%d")
                if now.hour >= 9 and db.get_setting("last_daily") != today:
                    db.set_setting("last_daily", today)
                    s = db.stats()
                    text = (f"☀️ <b>Kunlik hisobot</b> • {today}\n\n"
                            f"👥 Yangi foydalanuvchilar (24 s): <b>{s['new24']}</b> (jami {s['users']})\n"
                            f"🔥 Faollar (24 s): <b>{s['act24']}</b>\n"
                            f"🗳 Ovozlar (24 s): <b>{s['votes24']}</b> (jami {s['votes_total']})\n"
                            f"🎉 Faol konkurs/battle: <b>{s['active']}</b> • yakunlangan: <b>{s['ended']}</b>\n"
                            f"🚫 Botni bloklaganlar: <b>{s['blocked']}</b>")
                    for cid in admin_targets():
                        try:
                            await bot.send_message(cid, text)
                        except TelegramAPIError:
                            pass
        except Exception:
            log.exception("daily_worker xatosi")
        await asyncio.sleep(300)
