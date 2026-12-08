"""Konkurs mantiqi: kartalar, e'lon qilish, yakunlash, obuna tekshiruvi."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramRetryAfter

import channels
import db
import state
from config import cfg
from keyboards import admin_link, btn, cut, e, kb, main_kb, num, urlbtn
from texts import SEP, t

log = logging.getLogger(__name__)


# ───────────── Kanal / obuna ─────────────
async def bot_is_admin(bot: Bot, chat_id) -> bool:
    try:
        m = await bot.get_chat_member(chat_id, bot.id)
        return m.status in ("creator", "administrator")
    except TelegramAPIError:
        return False


async def user_is_admin(bot: Bot, chat_id, uid: int) -> bool:
    try:
        m = await bot.get_chat_member(chat_id, uid)
        return m.status in ("creator", "administrator")
    except TelegramAPIError:
        return False


_chat_ids: dict[str, int] = {}


async def chat_num_id(bot: Bot, ch: str) -> int:
    """Kanalning raqamli ID si (ochiq kanal uchun @username bo'yicha bir marta so'raladi va eslab qolinadi)."""
    if channels.is_private(ch):
        return int(ch.split("|")[0])
    if ch not in _chat_ids:
        _chat_ids[ch] = (await bot.get_chat("@" + ch)).id
    return _chat_ids[ch]


async def _has_request(bot: Bot, ch: str, uid: int) -> bool:
    """Zayafka (join request) yuborgan, lekin hali qabul qilinmagan foydalanuvchi ham obuna bo'lgan hisoblanadi."""
    try:
        return db.has_join_request(await chat_num_id(bot, ch), uid)
    except TelegramAPIError:
        return False


def is_forced_chat(chat) -> bool:
    """Bu kanal biror majburiy obuna ro'yxatida (umumiy yoki faol konkurslarda) bormi?"""
    uname = (getattr(chat, "username", None) or "").lower()
    entries = list(db.get_forced())
    for r in db.q("SELECT forced FROM contests WHERE status='active'"):
        try:
            entries += json.loads(r["forced"] or "[]")
        except ValueError:
            pass
    for ch in entries:
        if channels.is_private(ch):
            if ch.startswith(f"{chat.id}|"):
                return True
        elif uname and ch.lower() == uname:
            return True
    return False


async def is_member(bot: Bot, ch: str, uid: int) -> bool:
    try:
        m = await bot.get_chat_member(channels.chat(ch), uid)
    except TelegramAPIError:
        return False
    if m.status in ("creator", "administrator", "member", "restricted"):
        return True
    if m.status == "left":
        return await _has_request(bot, ch, uid)
    return False


async def unsubscribed(bot: Bot, uid: int, extra: list[str] | None = None) -> list[str]:
    """Foydalanuvchi obuna bo'lmagan kanallar (umumiy + qo'shimcha)."""
    chans: list[str] = []
    if db.get_flag("forced_on"):
        chans += db.get_forced()
    for ch in extra or []:
        if ch not in chans:
            chans.append(ch)
    return [ch for ch in chans if not await is_member(bot, ch, uid)]


def forced_list_text(chs: list[str]) -> str:
    return "\n".join(f"📢 {channels.label(c)}" for c in chs)


# ───────────── Matnlar ─────────────
STATUS = {"active": "st_active", "full": "st_full", "ended": "st_ended", "cancel": "st_cancel"}


def status_label(st: str) -> str:
    return t(STATUS.get(st, "st_active"))


def deadline_text(c: dict) -> str:
    ts = int(c.get("end_ts") or 0)
    if not ts:
        return ""
    return datetime.fromtimestamp(ts, ZoneInfo(cfg.timezone)).strftime("%Y-%m-%d %H:%M")


def remaining_text(c: dict) -> str:
    """«⏳ Qoldi: 1 kun 3 soat 20 daqiqa» — muddat bo'lmasa yoki o'tib ketgan bo'lsa bo'sh."""
    ts = int(c.get("end_ts") or 0)
    left = ts - int(time.time())
    if not ts or left <= 0:
        return ""
    d, rem = divmod(left, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    parts = ([f"{d} kun"] if d else []) + ([f"{h} soat"] if h else []) + ([f"{m} daqiqa"] if m or not (d or h) else [])
    return "⏳ Qoldi: <b>" + " ".join(parts) + "</b>"


def _top_text(c: dict) -> str:
    """Postdagi jonli TOP-10 (ovozi borlar)."""
    if not isinstance(c.get("id"), int):
        return ""
    parts = [m for m in db.list_ovoz_participants(c["id"]) if m["votes"] > 0]
    if not parts:
        return ""
    parts.sort(key=lambda m: (-m["votes"], m["at"]))
    medals = ["🥇", "🥈", "🥉"]
    lines = [f"{medals[i] if i < 3 else str(i + 1) + '.'} {e(cut(db.user_label(m['user_id']), 24))} — <b>{num(m['votes'])}</b>"
             for i, m in enumerate(parts[:10])]
    return "🏆 <b>TOP-10 (jonli):</b>\n" + "\n".join(lines) + "\n\n"


_STATUS = {"active": "🟢 Faol", "full": "🛑 To‘ldi", "ended": "🏁 Yakunlandi", "cancel": "❌ Bekor qilindi"}
_NUM = ["1️⃣", "2️⃣", "3️⃣", "4️⃣", "5️⃣", "6️⃣"]


def all_forced(c: dict) -> list[str]:
    """Foydalanuvchi HAQIQATDA obuna bo'lishi shart bo'lgan kanallar: umumiy (agar yoqilgan) + shu konkursniki."""
    out = list(db.get_forced()) if db.get_flag("forced_on") else []
    for ch in c.get("forced") or []:
        if ch not in out:
            out.append(ch)
    return out


def _bar(done: int, total: int, width: int = 10) -> str:
    if total <= 0:
        return ""
    filled = min(width, int(done * width / total))
    return "▰" * filled + "▱" * (width - filled)


def _left_str(c: dict) -> str:
    ts = int(c.get("end_ts") or 0)
    left = ts - int(time.time())
    if not ts or left <= 0:
        return ""
    d, rem = divmod(left, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    return " ".join(([f"{d} kun"] if d else []) + ([f"{h} soat"] if h else []) + ([f"{m} daqiqa"] if m or not (d or h) else []))


def _time_block(c: dict) -> str:
    if not deadline_text(c):
        return ""
    s = t("card_deadline", date=deadline_text(c))
    if c["status"] == "active" and _left_str(c):
        s += f" • ⏳ <b>{_left_str(c)}</b>"
    return s + "\n"


def _forced_block(c: dict) -> str:
    chs = all_forced(c)
    if not chs:
        return ""
    lines = "\n".join(f'• <a href="{e(channels.url(ch))}">{e(channels.label(ch))}</a>' for ch in chs)
    return t("card_forced", n=len(chs)) + "\n" + lines + "\n\n"


def _steps(items: list[str]) -> str:
    return "📌 <b>Qanday qatnashiladi:</b>\n" + "\n".join(f"{_NUM[i]} {x}" for i, x in enumerate(items)) + "\n"


def _footer(c: dict) -> str:
    s = f"{SEP}\n\n" + t("card_date", date=c.get("created_at") or "—") + "\n" + t("card_id", id=c["id"]) + "\n\n"
    return s


def _ovoz_card_text(c: dict) -> str:
    cnt, mx = int(c.get("count", 0)), int(c.get("max") or 0)
    votes, tv = int(c.get("votes", 0)), int(c.get("target_votes") or 0)
    s = t("ov_card_head", name=e(c["title"])) + f"\n{SEP}\n\n"
    s += t("ov_card_prize") + "\n"
    s += f"📊 <b>Holat:</b> {_STATUS.get(c['status'], '—')}\n\n"
    s += f"👥 <b>Ishtirokchilar:</b> {num(cnt)}" + (f" / {num(mx)}" if mx > 0 else " ta") + "\n"
    s += t("ov_card_votes", votes=num(votes)) + "\n"
    if tv > 0:
        s += t("ov_card_target", target=num(tv)) + "\n"
        s += f"{_bar(votes, tv)} <b>{min(100, round(votes * 100 / tv))}%</b>\n"
    s += _time_block(c) + "\n"
    s += _top_text(c)
    s += _forced_block(c)
    steps = ["Ishtirokchi bo‘lish uchun <b>Qatnashish</b> tugmasini bosing",
             "Ovoz berish: ishtirokchi nomini bosing yoki uning shaxsiy havolasidan kiring — bot ochiladi"]
    if all_forced(c):
        steps.append("Ovoz berishdan oldin yuqoridagi kanallarga obuna bo‘ling")
    steps.append("Har kim faqat <b>1 marta</b> ovoz bera oladi")
    s += _steps(steps) + "\n" + _footer(c)
    tail = {"active": t("ov_card_cta"), "full": t("card_full"), "ended": t("card_end"), "cancel": t("card_bye")}
    return s + tail.get(c["status"], "")


def card_text(c: dict) -> str:
    if c.get("mode") == "ovoz":
        return _ovoz_card_text(c)
    mx, cnt = int(c.get("max") or 0), int(c.get("count", 0))
    ball = c.get("mode") == "ball"
    s = t("card_head", name=e(c["title"])) + f"\n{SEP}\n\n"
    s += t("card_prize", prize=e(c["prize"])) + "\n"
    if ball:
        s += t("card_mode_ball") + "\n"
    s += f"📊 <b>Holat:</b> {_STATUS.get(c['status'], '—')}\n\n"
    if mx > 0:   # limit bor — son, to'lish foizi va qolgan joy; limit yo'q — faqat son
        s += t("card_count", count=num(cnt), max=num(mx)) + "\n"
        s += f"{_bar(cnt, mx)} <b>{min(100, round(cnt * 100 / mx))}%</b>\n"
        s += t("card_left", left=num(max(0, mx - cnt))) + "\n"
    else:
        s += f"👥 <b>Ishtirokchilar:</b> {num(cnt)}\n"
    s += _time_block(c) + "\n"
    s += _forced_block(c)
    steps = []
    if all_forced(c):
        steps.append("Yuqoridagi kanallarga obuna bo‘ling")
    steps.append("Pastdagi <b>Ishtirok etish</b> tugmasini bosing")
    if ball:
        steps.append("Botga o‘tib <b>ballingizni</b> (butun son) yuboring — eng katta ball egasi g‘olib bo‘ladi")
    else:
        steps.append("G‘olib yakunda shu postda e’lon qilinadi")
    s += _steps(steps) + "\n" + _footer(c)
    tail = {"active": t("card_cta"), "full": t("card_full"), "ended": t("card_end"), "cancel": t("card_bye")}
    return s + tail.get(c["status"], "")


def _user_mention_html(uid: int) -> str:
    u = db.get_user(uid)
    if u.get("username"):
        return "@" + e(u["username"])
    return f'<a href="tg://user?id={uid}">{e(u.get("name") or f"ID {uid}")}</a>'


def result_text(c: dict) -> str:
    is_ovoz = c.get("mode") == "ovoz"
    s = (t("ov_res_title") if is_ovoz else t("res_title")) + f"\n{SEP}\n\n" + t("res_name", name=e(c["title"])) + "\n\n"
    if c.get("winner"):
        w = f'<a href="{e(db.user_link(c["winner"]))}">{e(db.user_label(c["winner"]))}</a>'
        if is_ovoz:
            w += f" — <b>{num(db.target_vote_count(c['id'], int(c['winner'])))}</b> ovoz"
        elif c.get("mode") == "ball":
            m = db.get_member(c["id"], int(c["winner"]))
            if m and m.get("num") is not None:
                w += f" — <b>{num(m['num'])}</b> ball"
        s += t("res_winner", winner=w) + "\n"
    else:
        s += t("res_none") + "\n"
    s += t("res_prize", prize=e(c["prize"])) + "\n\n"
    if is_ovoz:
        top = [m for m in db.list_ovoz_participants(c["id"]) if m["votes"] > 0]
        top.sort(key=lambda m: (-m["votes"], m["at"]))
        if top:
            medals = ["🥇", "🥈", "🥉"]
            s += "🏅 <b>TOP-3:</b>\n" + "\n".join(
                f"{medals[i]} {e(cut(db.user_label(m['user_id']), 24))} — <b>{num(m['votes'])}</b>" for i, m in enumerate(top[:3])) + "\n\n"
        s += f"👥 <b>Ishtirokchilar:</b> {num(c.get('count', 0))} ta\n"
        s += t("ov_card_votes", votes=num(c.get("votes", 0))) + "\n"
    else:
        s += t("res_count", count=num(c.get("count", 0))) + "\n"
    s += t("res_date", date=c.get("ended_at") or db.now_str()) + "\n"
    s += t("res_reason", reason=t("r_" + (c.get("reason") or "manual"))) + f"\n\n{SEP}\n"
    if c.get("winner"):
        s += t("res_congrats")
    return s


def vote_link(bot_username: str, cid: int, uid: int) -> str:
    return f"https://t.me/{bot_username}?start=vote_{cid}_{uid}"


def card_kb(c: dict, bot_username: str):
    rows = []
    if c.get("mode") == "ovoz":
        if c["status"] == "active":
            if isinstance(c.get("id"), int):
                for m in db.list_ovoz_participants(c["id"]):
                    lbl = f"{cut(db.user_label(m['user_id']), 24)} ({m['votes']})"
                    if bot_username:
                        # Ismni bosganda foydalanuvchi botga o'tadi va ovoz u yerda beriladi
                        rows.append([urlbtn(lbl, vote_link(bot_username, c["id"], m["user_id"]), "primary")])
                    else:
                        rows.append([btn(lbl, f"ovvote:{c['id']}:{m['user_id']}", "primary")])
            rows.append([btn(t("ov_join_btn"), f"ovjoin:{c['id']}", "success"),
                         btn(t("ov_results_btn"), f"ovres:{c['id']}", "primary")])
            if bot_username:
                rows.append([urlbtn(t("ov_link_btn"), f"https://t.me/{bot_username}?start=link_{c['id']}", "success")])
            for ch in all_forced(c):
                rows.append([urlbtn(channels.label(ch), channels.url(ch), "primary")])
        return kb(rows) if rows else None

    if c["status"] == "active":
        lbl = t("card_join_grp") if c["chat_type"] == "group" else t("card_join")
        if c["chat_type"] == "group":
            rows.append([btn(lbl, f"cjoin:{c['id']}", "success")])
        if bot_username:
            rows.append([urlbtn(lbl, f"https://t.me/{bot_username}?start=join_{c['id']}", "success")])
    for ch in all_forced(c):
        rows.append([urlbtn(channels.label(ch), channels.url(ch), "primary")])
    return kb(rows) if rows else None


def post_link(c: dict) -> str:
    if c.get("post_mid"):
        if c.get("chat"):
            return f"https://t.me/{c['chat']}/{c['post_mid']}"
        pc = str(c.get("post_chat") or c.get("chat_id") or "")
        if pc.startswith("-100"):
            return f"https://t.me/c/{pc[4:]}/{c['post_mid']}"
    return "—"


# ───────────── Kanalga e'lon ─────────────
async def publish_contest(bot: Bot, c: dict) -> bool:
    try:
        m = await bot.send_message(c["chat_id"], card_text(c), reply_markup=card_kb(c, state.bot_username))
    except TelegramAPIError as ex:
        log.warning("publish failed: %s", ex)
        return False
    db.update_contest(c["id"], post_chat=c["chat_id"], post_mid=m.message_id)
    return True


async def refresh_post(bot: Bot, c: dict) -> None:
    c = db.get_contest(c["id"]) or c
    if not c.get("post_mid"):
        return
    text = card_text(c) if c["status"] in ("active", "cancel") else result_text(c)
    try:
        await bot.edit_message_text(text, chat_id=c["post_chat"], message_id=c["post_mid"],
                                    reply_markup=card_kb(c, state.bot_username))
    except TelegramBadRequest:
        pass  # matn o'zgarmagan yoki xabar o'chirilgan
    except TelegramRetryAfter:
        _dirty.add(int(c["id"]))   # Telegram cheklovi — keyingi aylanishda qayta uriniladi
    except TelegramAPIError as ex:
        log.warning("refresh failed: %s", ex)


# ───────────── Postni sekin-asta yangilash (ko'p ovozda Telegram cheklovidan saqlaydi) ─────────────
_dirty: set[int] = set()


def request_refresh(cid: int) -> None:
    """Postni darhol emas, fon vazifa orqali (har ~15 soniyada) yangilashga navbatga qo'yadi."""
    _dirty.add(int(cid))


async def refresh_worker(bot: Bot) -> None:
    last_full = 0.0
    while True:
        try:
            await asyncio.sleep(15)
            now = time.time()
            if now - last_full >= 300:   # har 5 daqiqada: «Qoldi: ...» vaqti yangilansin
                last_full = now
                for r in db.q("SELECT id FROM contests WHERE mode='ovoz' AND status='active' AND end_ts>0"):
                    _dirty.add(int(r["id"]))
            batch = list(_dirty)
            _dirty.difference_update(batch)
            for cid in batch:
                c = db.get_contest(cid)
                if c and c["status"] == "active":
                    await refresh_post(bot, c)
                await asyncio.sleep(1.5)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("refresh_worker xatosi")


# ───────────── Soxta ovozdan himoya ─────────────
async def check_fraud(bot: Bot, c: dict, target: int) -> bool:
    """Bitta ishtirokchiga 1 daqiqada `ov_fraud_limit` dan ko'p ovoz kelsa battleni pauzaga qo'yadi va adminlarga xabar beradi."""
    limit = db.get_int("ov_fraud_limit")
    if limit <= 0 or c.get("paused"):
        return False
    n = db.votes_recent(c["id"], target, 60)
    if n < limit:
        return False
    db.update_contest(c["id"], paused=1)
    db.log(0, "ovoz_fraud_pause", f"#{c['id']} target={target} {n}/daq")
    text = (f"🚨 <b>Shubhali ovoz sakrashi!</b>\n\n🗳 Battle: <b>{e(c['title'])}</b> (#{c['id']})\n"
            f"👤 Ishtirokchi: {e(db.user_label(target))}\n⚡️ 1 daqiqada <b>{n}</b> ta ovoz keldi (limit: {limit}).\n\n"
            "Ovoz berish avtomatik <b>to‘xtatildi</b>. Ovozlarni tekshiring (CSV) — hammasi toza bo‘lsa, «Davom ettirish» ni bosing.")
    rows = [[btn("▶️ Davom ettirish", f"a:ovpause:{c['id']}", "success")],
            [btn("📋 Battle kartasi", f"a:ovc:{c['id']}", "primary")]]
    admins = set(cfg.admin_ids) | {int(a["user_id"]) for a in db.list_admins()}
    for uid in admins:
        try:
            await bot.send_message(uid, text, reply_markup=kb(rows))
        except TelegramAPIError:
            pass
    owner = int(c.get("owner") or 0)
    if owner and owner not in admins:
        try:
            await bot.send_message(owner, f"⏸ <b>{e(c['title'])}</b>: shubhali ovoz sakrashi aniqlandi, ovoz berish vaqtincha to‘xtatildi. "
                                          "Admin tekshiradi.")
        except TelegramAPIError:
            pass
    return True


# ───────────── Obunani bekor qilganlarning ovozini hisobdan chiqarish ─────────────
async def _member_state(bot: Bot, ch: str, uid: int):
    """True — a'zo, False — a'zo emas, None — noma'lum (Telegram xatosi: ovoz O'CHIRILMAYDI)."""
    try:
        m = await bot.get_chat_member(channels.chat(ch), uid)
    except TelegramRetryAfter as ex:
        await asyncio.sleep(ex.retry_after + 1)
        return None
    except TelegramAPIError:
        return None
    if m.status in ("creator", "administrator", "member", "restricted"):
        return True
    if m.status == "left":
        return await _has_request(bot, ch, uid)
    return False


async def purge_unsubscribed(bot: Bot, c: dict) -> dict:
    """Battle uchun majburiy kanallardan (umumiy + battle) chiqib ketgan ovoz beruvchilarning ovozini o'chiradi.
    Xavfsizlik: bot kanalda admin bo'lmasa — umuman hech narsa o'chirilmaydi."""
    chans = list(dict.fromkeys((db.get_forced() if db.get_flag("forced_on") else []) + list(c["forced"])))
    res = {"checked": 0, "removed": 0, "unknown": 0, "channels": len(chans), "no_admin": []}
    if not chans:
        return res
    for ch in chans:
        if not await bot_is_admin(bot, channels.chat(ch)):
            res["no_admin"].append(ch)
    if res["no_admin"]:
        return res
    to_remove: list[int] = []
    for v in db.list_votes(c["id"]):
        uid = int(v["voter_id"])
        res["checked"] += 1
        bad = False
        for ch in chans:
            st = await _member_state(bot, ch, uid)
            if st is None:
                res["unknown"] += 1
            elif st is False:
                bad = True
                break
        if bad:
            to_remove.append(uid)
        await asyncio.sleep(0.06)   # Telegram: soniyasiga ~30 so'rov
    res["removed"] = db.remove_voter_votes(c["id"], to_remove)
    db.log(0, "ovoz_purge", f"#{c['id']} removed={res['removed']} checked={res['checked']}")
    return res


def ovoz_voters_chunks(c: dict) -> list[str]:
    """Ovoz battle yakunida g'olib va kim kimga ovoz bergani (@username) xabar(lar)ini tuzadi."""
    cid = c["id"]
    parts = db.list_ovoz_participants(cid)
    parts.sort(key=lambda m: (-m["votes"], m["at"]))
    by_target = db.voters_by_target(cid)

    head = t("ov_res_title") + f"\n{SEP}\n\n" + t("res_name", name=e(c["title"])) + "\n\n"
    if c.get("winner"):
        win_id = int(c["winner"])
        win_votes = db.target_vote_count(cid, win_id)
        head += f"🥇 <b>G‘olib:</b> {_user_mention_html(win_id)} (<b>{num(win_votes)}</b> ta ovoz)\n"
    else:
        head += t("res_none") + "\n"
    head += t("res_prize", prize=e(c["prize"])) + "\n"
    head += t("ov_card_votes", votes=num(c.get("votes", 0))) + "\n"
    head += t("res_reason", reason=t("r_" + (c.get("reason") or "manual"))) + "\n"
    head += t("res_date", date=c.get("ended_at") or db.now_str()) + f"\n\n{SEP}\n"

    if not parts:
        return [head + "😔 Hech kim qatnashmagan."]

    head += t("ov_voters_head") + "\n"
    chunks: list[str] = []
    cur = head

    for idx, m in enumerate(parts, 1):
        uid = int(m["user_id"])
        voters = by_target.get(uid, [])
        v_str = ", ".join(_user_mention_html(vid) for vid in voters) if voters else t("ov_no_voters")
        block = f"\n<b>{idx}.</b> {_user_mention_html(uid)} — <b>{num(m['votes'])}</b> ta ovoz\n└ Ovoz berganlar: {v_str}\n"
        if len(cur) + len(block) <= 3900:
            cur += block
        elif len(block) <= 3900:
            chunks.append(cur)
            cur = block.lstrip("\n")
        else:
            # Juda ko'p ovoz beruvchi bo'lsa bo'lib yuboramiz
            if cur.strip():
                chunks.append(cur)
            prefix = f"<b>{idx}.</b> {_user_mention_html(uid)} — <b>{num(m['votes'])}</b> ta ovoz\n└ Ovoz berganlar: "
            line = prefix
            for vi, vid in enumerate(voters):
                item = (", " if vi > 0 else "") + _user_mention_html(vid)
                if len(line) + len(item) > 3900:
                    chunks.append(line)
                    line = "└ (davomi): " + _user_mention_html(vid)
                else:
                    line += item
            cur = line + "\n"
    if cur.strip():
        chunks.append(cur)
    return chunks


async def winner_post(bot: Bot, c: dict) -> None:
    chat = c.get("post_chat") or c["chat_id"]
    try:
        if c.get("mode") == "ovoz":
            for chunk in ovoz_voters_chunks(c):
                await bot.send_message(chat, chunk)
            return
        if not c.get("winner"):
            await bot.send_message(chat, t("wp_none", name=e(c["title"])))
            return
        un = cfg.admin_username
        who = f'<a href="{admin_link()}">{"@" + e(un) if un else "Admin"}</a>'
        s = t("wp_title") + f"\n{SEP}\n\n" + t("wp_name", name=e(c["title"])) + "\n\n"
        s += t("wp_winner", link=db.user_link(c["winner"]), winner=e(db.user_label(c["winner"]))) + "\n"
        s += t("wp_prize", prize=e(c["prize"])) + "\n" + t("wp_count", count=num(c["count"])) + "\n"
        s += t("wp_date", date=c.get("ended_at") or db.now_str()) + f"\n\n{SEP}\n" + t("wp_note", bot=who)
        await bot.send_message(chat, s)
    except TelegramAPIError as ex:
        log.warning("winner_post failed: %s", ex)


async def finish_contest(bot: Bot, c: dict, reason: str = "manual", repick: bool = False,
                         already_claimed: bool = False) -> dict:
    """Konkursni yakunlaydi: g'olibni aniqlaydi, postni yangilaydi, g'olibga xabar yuboradi."""
    if not repick and not already_claimed:
        if not db.claim_finish(c["id"]):
            return db.get_contest(c["id"]) or c
    prev = int(c.get("winner") or 0)
    win = None if repick else (prev or None)
    if not win:
        win = db.pick_winner(c, exclude=prev if repick else 0)
    db.update_contest(c["id"], status="ended", winner=win or 0, reason=reason, ended_at=db.now_str())
    c = db.get_contest(c["id"])

    if c.get("post_mid"):
        try:
            await bot.edit_message_text(result_text(c), chat_id=c["post_chat"], message_id=c["post_mid"])
        except TelegramAPIError:
            pass
    await winner_post(bot, c)

    if win:
        if not repick or win != prev:
            db.add_points(win, "wins", db.get_int("pts_win"))
        try:
            await bot.send_message(win, t("c_you_win", name=e(c["title"]), prize=e(c["prize"])),
                                   reply_markup=main_kb(win))
        except TelegramAPIError:
            if c.get("owner"):
                try:
                    await bot.send_message(c["owner"], f"⚠️ G‘olibga xabar yuborib bo‘lmadi: {e(db.user_label(win))}")
                except TelegramAPIError:
                    pass
    return c


async def auto_stop(bot: Bot, c: dict, reason: str = "limit") -> dict:
    if not db.claim_finish(c["id"]):
        return db.get_contest(c["id"]) or c
    c = await finish_contest(bot, c, reason, already_claimed=True)
    msg = t("r_votes") if reason == "votes" else (t("card_full") if reason == "limit" else t("r_time"))
    if c.get("owner"):
        try:
            await bot.send_message(c["owner"], f"🛑 <b>{e(c['title'])}</b>\n\n{msg}\n\n{t('c_end_auto')}")
        except TelegramAPIError:
            pass
    return c
