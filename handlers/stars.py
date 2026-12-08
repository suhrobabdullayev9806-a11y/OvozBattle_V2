"""⭐ Stars: referal orqali ishlash, yechish so'rovi, admin tasdig'i, isbot kanal va admin sozlamalari."""
from __future__ import annotations

import logging
import math
import re
from datetime import datetime
from urllib.parse import quote
from zoneinfo import ZoneInfo

from aiogram import F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

import backup
import channels
import db
import services as sv
import state as appstate
from config import cfg
from keyboards import back_row, btn, e, kb, num, pager, urlbtn
from texts import t
from utils import normalize_channel, show

router = Router(name="stars")
log = logging.getLogger(__name__)

WL_PER = 5
STATUS_ICON = {"pending": "⏳ Kutilmoqda", "paid": "✅ To‘langan", "rejected": "❌ Rad etilgan"}


class StarWd(StatesGroup):
    amount = State()


class StarAdmin(StatesGroup):
    value = State()
    proof = State()


def fmt(v: float) -> str:
    """12.0 -> '12', 0.5 -> '0.5'"""
    return (f"{float(v):.2f}".rstrip("0").rstrip(".")) or "0"


def ref_link(uid: int) -> str:
    return f"https://t.me/{appstate.bot_username}?start=sref_{uid}"


def _is_admin(ev) -> bool:
    return ev.from_user is not None and db.is_admin(ev.from_user.id)


def _who(u) -> str:
    return ("@" + u.username) if u.username else u.full_name


# ═════════════ Referal: yangi foydalanuvchi uchun mukofot ═════════════
async def register_ref(bot, uid: int, referrer: int) -> bool:
    """Yangi (24 soat ichida kelgan), majburiy obunadan o'tgan foydalanuvchi uchun taklif qilganga ⭐ beradi.
    Har bir foydalanuvchi uchun faqat bir marta; o'zini-o'zi taklif qilish hisobga olinmaydi."""
    if not db.get_flag("stars_on"):
        return False
    price = db.get_float("star_ref_price")
    if price <= 0 or referrer == uid:
        return False
    ref_user = db.q1("SELECT * FROM users WHERE id=?", (referrer,))
    if not ref_user or ref_user.get("banned"):
        return False
    u = db.get_user(uid)
    try:
        joined = datetime.strptime(u["joined"], "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo(cfg.timezone))
    except (ValueError, KeyError, TypeError):
        return False
    if (datetime.now(ZoneInfo(cfg.timezone)) - joined).total_seconds() > 86400:
        return False   # eski foydalanuvchi — yangi taklif emas
    cap = db.get_int("star_ref_daily")
    if cap > 0 and db.star_ref_today(referrer) >= cap:
        return False
    if not db.star_credit_ref(referrer, uid, price):
        return False
    db.log(referrer, "star_ref", f"+{fmt(price)} user={uid}")
    try:
        await bot.send_message(referrer, f"🎉 <b>Yangi taklif!</b> +{fmt(price)} ⭐\n"
                                         f"💰 Balansingiz: <b>{fmt(db.wallet(referrer)['balance'])} ⭐</b>")
    except TelegramAPIError:
        pass
    return True


# ═════════════ Foydalanuvchi: Stars sahifasi ═════════════
async def home_page(ev):
    uid = ev.from_user.id
    if not db.get_flag("stars_on"):
        return await show(ev, "⭐ <b>Stars</b> bo‘limi vaqtincha o‘chirilgan.", [back_row()])
    w = db.wallet(uid)
    price, mn = db.get_float("star_ref_price"), db.get_int("star_min_withdraw")
    link = ref_link(uid) if appstate.bot_username else "—"
    text = (
        "⭐ <b>STARS ISHLASH</b>\n━━━━━━━━━━━━━━━━━━━━\n\n"
        f"💰 <b>Balans:</b> {fmt(w['balance'])} ⭐\n"
        f"📈 <b>Jami topilgan:</b> {fmt(w['earned'])} ⭐\n"
        f"✅ <b>Yechib olingan:</b> {fmt(w['withdrawn'])} ⭐\n"
        f"👥 <b>Takliflaringiz:</b> {num(db.star_ref_count(uid))} ta\n\n"
        f"🎁 <b>1 ta taklif uchun:</b> {fmt(price)} ⭐\n"
        f"📤 <b>Minimal yechish:</b> {mn} ⭐\n\n"
        "📌 <b>Qanday ishlanadi:</b>\n"
        "1️⃣ Shaxsiy havolangizni do‘stlaringizga yuboring\n"
        "2️⃣ Do‘stingiz havola orqali botga kirib, majburiy kanallarga obuna bo‘lsa — sizga ⭐ qo‘shiladi\n"
        "3️⃣ Yetarli bo‘lganda «Stars yechish» ni bosing\n\n"
        f"🔗 <b>Sizning havolangiz:</b>\n<code>{e(link)}</code>\n\n"
        "ℹ️ Faqat <b>yangi</b> foydalanuvchilar hisoblanadi, har biri faqat bir marta."
    )
    share = f"https://t.me/share/url?url={quote(link)}&text={quote('⭐ Botga qo‘shiling va Stars ishlang!')}"
    rows = [[btn("📤 Stars yechish", "st:wd", "success"), btn("📜 Tarix", "st:hist", "primary")]]
    if appstate.bot_username:
        rows.append([urlbtn("📨 Do‘stlarga yuborish", share, "success")])
    rows.append(back_row())
    await show(ev, text, rows)


@router.callback_query(F.data == "st:home")
async def cb_home(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await c.answer()
    await home_page(c)


@router.callback_query(F.data == "st:hist")
async def cb_hist(c: CallbackQuery):
    await c.answer()
    lines = []
    for r in db.user_withdrawals(c.from_user.id, 10):
        lines.append(f"#{r['id']} • <b>{fmt(r['amount'])} ⭐</b> • {STATUS_ICON.get(r['status'], r['status'])}\n🕐 {r['created_at']}")
    text = "📜 <b>Yechish tarixi</b>\n\n" + ("\n\n".join(lines) if lines else "Hali yechish so‘rovlari yo‘q.")
    await show(c, text, [[btn(t("back"), "st:home", "primary")]])


# ═════════════ Foydalanuvchi: Stars yechish ═════════════
def _avail(uid: int) -> int:
    return int(math.floor(db.wallet(uid)["balance"] + 1e-9))


async def _wd_precheck(c: CallbackQuery) -> int | None:
    """Yechishga ruxsat bormi? Yo'q bo'lsa sababini ko'rsatib None qaytaradi, bor bo'lsa — mavjud butun miqdor."""
    if not db.get_flag("stars_on"):
        await c.answer("⭐ Stars bo‘limi vaqtincha o‘chirilgan.", show_alert=True)
        return None
    if not c.from_user.username:
        await c.answer("❌ Profilingizda @username yo‘q.\nTelegram → Sozlamalar → Username bo‘limida o‘rnating va qayta urinib ko‘ring.",
                       show_alert=True)
        return None
    pend = db.pending_withdrawal(c.from_user.id)
    if pend:
        await c.answer(f"⏳ Sizda kutilayotgan so‘rov bor (#{pend['id']}). Admin ko‘rib chiqquncha kuting.", show_alert=True)
        return None
    avail, mn = _avail(c.from_user.id), db.get_int("star_min_withdraw")
    if avail < mn:
        await c.answer(f"❌ Yechish uchun kamida {mn} ⭐ kerak.\nBalansingiz: {fmt(db.wallet(c.from_user.id)['balance'])} ⭐", show_alert=True)
        return None
    return avail


@router.callback_query(F.data == "st:wd")
async def cb_wd(c: CallbackQuery, state: FSMContext):
    await state.clear()
    avail = await _wd_precheck(c)
    if avail is None:
        return
    await c.answer()
    await state.set_state(StarWd.amount)
    mn = db.get_int("star_min_withdraw")
    await show(c, f"📤 <b>Stars yechish</b>\n\n💰 Mavjud: <b>{avail} ⭐</b>\n📉 Minimal: <b>{mn} ⭐</b>\n\n"
                  "Qancha ⭐ yechmoqchisiz? Butun son yuboring:",
               [[btn(f"Hammasini yechish ({avail} ⭐)", "st:wdall", "success")], [btn(t("cancel"), "st:home", "danger")]])


async def _confirm_page(ev, state: FSMContext, uid: int, username: str, amount: int):
    await state.update_data(amount=amount)
    left = db.wallet(uid)["balance"] - amount
    text = (f"📤 <b>Yechishni tasdiqlang</b>\n\n⭐ Miqdor: <b>{amount} ⭐</b>\n👤 Profil: <b>@{e(username)}</b>\n"
            f"💰 Qoladigan balans: <b>{fmt(left)} ⭐</b>\n\n"
            "So‘rov adminga yuboriladi. To‘lab berilgach sizga xabar keladi va isbot kanalga e’lon qilinadi.")
    await show(ev, text, [[btn("✅ Tasdiqlash", "st:wdok", "success"), btn(t("cancel"), "st:home", "danger")]])


@router.callback_query(F.data == "st:wdall")
async def cb_wdall(c: CallbackQuery, state: FSMContext):
    avail = await _wd_precheck(c)
    if avail is None:
        return
    await c.answer()
    await _confirm_page(c, state, c.from_user.id, c.from_user.username, avail)


@router.message(StarWd.amount, F.text)
async def msg_wd_amount(m: Message, state: FSMContext):
    back = kb([[btn(t("cancel"), "st:home", "danger")]])
    if not m.from_user.username:
        return await m.answer("❌ Profilingizda @username yo‘q. Avval uni o‘rnating.", reply_markup=back)
    raw = (m.text or "").strip()
    avail, mn = _avail(m.from_user.id), db.get_int("star_min_withdraw")
    if not raw.isdigit():
        return await m.answer("❌ Faqat butun son yuboring. Masalan: <code>50</code>", reply_markup=back)
    amt = int(raw)
    if amt < mn:
        return await m.answer(f"❌ Minimal yechish: <b>{mn} ⭐</b>", reply_markup=back)
    if amt > avail:
        return await m.answer(f"❌ Balansingiz yetmaydi. Mavjud: <b>{avail} ⭐</b>", reply_markup=back)
    await _confirm_page(m, state, m.from_user.id, m.from_user.username, amt)


@router.callback_query(F.data == "st:wdok")
async def cb_wd_ok(c: CallbackQuery, state: FSMContext):
    amount = (await state.get_data()).get("amount")
    if not amount:
        await c.answer("⌛ Sessiya tugagan. Qaytadan boshlang.", show_alert=True)
        return await home_page(c)
    avail = await _wd_precheck(c)
    if avail is None:
        return
    if amount > avail:
        await c.answer(f"❌ Balansingiz yetmaydi. Mavjud: {avail} ⭐", show_alert=True)
        return await home_page(c)
    u = c.from_user
    wid = db.create_withdrawal(u.id, u.username, float(amount))
    if not wid:
        return await c.answer("❌ Balansingiz yetmaydi.", show_alert=True)
    await state.clear()
    db.log(u.id, "star_withdraw", f"#{wid} {amount}")
    await c.answer("✅ So‘rov yuborildi!")
    await show(c, f"✅ <b>So‘rov #{wid} qabul qilindi</b>\n\n⭐ Miqdor: <b>{amount} ⭐</b>\n👤 Profil: <b>@{e(u.username)}</b>\n\n"
                  "Admin tekshirib to‘lab bergach, sizga xabar keladi.", [back_row()])
    await _notify_admins(c.bot, db.get_withdrawal(wid))


# ═════════════ Adminga xabar va tasdiqlash ═════════════
def _wd_admin_text(r: dict) -> str:
    uid = int(r["user_id"])
    w = db.wallet(uid)
    return (f"📤 <b>Stars yechish so‘rovi #{r['id']}</b>\n━━━━━━━━━━━━━━━━━━━━\n\n"
            f"👤 Profil: <b>@{e(r['username'])}</b> (<a href=\"tg://user?id={uid}\">ID {uid}</a>)\n"
            f"⭐ Miqdor: <b>{fmt(r['amount'])} ⭐</b>\n"
            f"💰 Qolgan balans: {fmt(w['balance'])} ⭐ • Jami topgan: {fmt(w['earned'])} ⭐\n"
            f"👥 Takliflari: {db.star_ref_count(uid)} ta (oxirgi 24 soatda: {db.star_ref_today(uid)})\n"
            f"🕐 So‘ralgan: {r['created_at']}")


async def _notify_admins(bot, r: dict) -> None:
    rows = [[btn("✅ To‘landi", f"stw:ok:{r['id']}", "success"), btn("❌ Rad etish", f"stw:no:{r['id']}", "danger")]]
    for aid in backup.admin_targets():
        try:
            await bot.send_message(aid, _wd_admin_text(r), reply_markup=kb(rows))
        except TelegramAPIError:
            pass


def _proof_target():
    ch = (db.get_setting("proof_chat") or "").strip()
    if not ch:
        return None
    return int(ch) if ch.lstrip("-").isdigit() else ch


def _proof_link() -> str:
    link = (db.get_setting("proof_link") or "").strip()
    if link:
        return link
    ch = (db.get_setting("proof_chat") or "").strip()
    return f"https://t.me/{ch.lstrip('@')}" if ch.startswith("@") else ""


async def post_proof(bot, r: dict) -> str:
    """«To‘lab berildi» postini isbot kanalga yuboradi. Qaytaradi: adminga ko'rsatiladigan holat matni."""
    target = _proof_target()
    if target is None:
        return "⚠️ Isbot kanal sozlanmagan — post yuborilmadi."
    link = _proof_link()
    text = ("✅ <b>TO‘LAB BERILDI</b>\n━━━━━━━━━━━━━━━━━━━━\n\n"
            f"🆔 So‘rov: <b>#{r['id']}</b>\n"
            f"👤 Profil: @{e(r['username'])}\n"
            f"⭐ Miqdor: <b>{fmt(r['amount'])} ⭐</b>\n"
            f"🕐 So‘ralgan: {r['created_at']}\n"
            f"✅ To‘langan: {r['done_at']}\n")
    if link:
        text += f"\n📢 Kanal: {e(link)}"
    if appstate.bot_username:
        text += f"\n🤖 Bot: @{e(appstate.bot_username)}"
    try:
        await bot.send_message(target, text)
        return "📢 Isbot kanalga yuborildi."
    except TelegramAPIError as ex:
        log.warning("isbot kanalga yuborilmadi: %s", ex)
        return f"⚠️ Isbot kanalga yuborib bo‘lmadi ({e(str(ex)[:80])}). Botning kanaldagi huquqlarini tekshiring."


async def _resolve(bot, admin, wid: int, ok: bool):
    """So'rovni yopadi (faqat bir marta), foydalanuvchiga xabar beradi, to'langan bo'lsa isbot kanalga post yuboradi."""
    row = db.resolve_withdrawal(wid, ok, admin.id)
    if not row:
        return None, ""
    db.log(admin.id, "star_paid" if ok else "star_reject", f"#{wid} {fmt(row['amount'])}")
    note = ""
    if ok:
        note = await post_proof(bot, row)
        msg = (f"✅ <b>To‘lab berildi!</b>\n\n🆔 So‘rov #{wid}\n⭐ Miqdor: <b>{fmt(row['amount'])} ⭐</b>\n"
               f"👤 Profil: @{e(row['username'])}")
    else:
        msg = (f"❌ <b>So‘rov #{wid} rad etildi.</b>\n\n⭐ {fmt(row['amount'])} ⭐ balansingizga qaytarildi.\n"
               "Savol bo‘lsa admin bilan bog‘laning.")
    try:
        await bot.send_message(int(row["user_id"]), msg)
    except TelegramAPIError:
        pass
    return row, note


@router.callback_query(F.data.regexp(r"^stw:(ok|no):\d+$"))
async def cb_stw(c: CallbackQuery):
    if not _is_admin(c):
        return await c.answer(t("not_admin"), show_alert=True)
    _, act, wid = c.data.split(":")
    row, note = await _resolve(c.bot, c.from_user, int(wid), act == "ok")
    if not row:
        return await c.answer("ℹ️ Bu so‘rov allaqachon ko‘rib chiqilgan.", show_alert=True)
    await c.answer("✅ To‘landi deb belgilandi" if act == "ok" else "❌ Rad etildi")
    mark = (f"\n\n✅ <b>To‘landi</b> — {e(_who(c.from_user))}\n{note}" if act == "ok"
            else f"\n\n❌ <b>Rad etildi</b> — {e(_who(c.from_user))}\n⭐ Balansga qaytarildi.")
    try:
        await c.message.edit_text(c.message.html_text + mark, reply_markup=None)
    except TelegramAPIError:
        await c.message.answer(mark.strip())


@router.callback_query(F.data.regexp(r"^stl:(ok|no):\d+:(pending|paid|rejected):\d+$"))
async def cb_stl(c: CallbackQuery):
    """Ro'yxatdagi tugmalar: bajarib, ro'yxatni qayta chizadi."""
    if not _is_admin(c):
        return await c.answer(t("not_admin"), show_alert=True)
    _, act, wid, status, page = c.data.split(":")
    row, note = await _resolve(c.bot, c.from_user, int(wid), act == "ok")
    if not row:
        await c.answer("ℹ️ Bu so‘rov allaqachon ko‘rib chiqilgan.", show_alert=True)
    else:
        await c.answer(("✅ To‘landi. " + re.sub(r"<[^>]+>", "", note)) if act == "ok" else "❌ Rad etildi", show_alert=act == "ok" and "⚠️" in note)
    await wl_page(c, status, int(page))


# ═════════════ Admin: Stars paneli ═════════════
async def admin_home(ev):
    tot = db.star_totals()
    on = db.get_flag("stars_on")
    cap = db.get_int("star_ref_daily")
    proof = db.get_setting("proof_chat") or "—"
    link = db.get_setting("proof_link") or _proof_link() or "—"
    pending = db.count_withdrawals("pending")
    text = (
        "⭐ <b>Stars boshqaruvi</b>\n━━━━━━━━━━━━━━━━━━━━\n\n"
        f"🔘 Holat: <b>{'yoqilgan' if on else 'o‘chirilgan'}</b>\n"
        f"🎁 Referal narxi: <b>{fmt(db.get_float('star_ref_price'))} ⭐</b> (1 ta yangi, obuna bo‘lgan taklif uchun)\n"
        f"📤 Minimal yechish: <b>{db.get_int('star_min_withdraw')} ⭐</b>\n"
        f"🛡 Kunlik taklif limiti (bir kishiga): <b>{cap if cap else 'cheksiz'}</b>\n"
        f"📢 Isbot kanal: <b>{e(proof)}</b>\n"
        f"🔗 Postdagi kanal havolasi: {e(link)}\n\n"
        f"👥 Jami takliflar: <b>{num(tot['refs'])}</b>\n"
        f"💰 Foydalanuvchilar balansi: <b>{fmt(tot['balance'])} ⭐</b>\n"
        f"✅ To‘langan jami: <b>{fmt(tot['paid'])} ⭐</b>\n"
        f"⏳ Kutilayotgan so‘rovlar: <b>{pending}</b>"
    )
    rows = [
        [btn("🔴 Stars’ni o‘chirish" if on else "🟢 Stars’ni yoqish", "sa:tog", "danger" if on else "success")],
        [btn("✏️ Referal narxi", "sa:set:star_ref_price", "primary"), btn("✏️ Minimal yechish", "sa:set:star_min_withdraw", "primary")],
        [btn("✏️ Kunlik limit", "sa:set:star_ref_daily", "primary")],
        [btn("📢 Isbot kanal", "sa:proof", "success"), btn("🔗 Kanal havolasi", "sa:set:proof_link", "primary")],
        [btn(f"⏳ Kutilayotgan ({pending})", "sa:wl:pending:0", "success"), btn("✅ To‘langanlar", "sa:wl:paid:0", "primary")],
        [btn(t("back"), "a:menu", "primary")],
    ]
    await show(ev, text, rows)


@router.callback_query(F.data == "sa:home")
async def cb_sa_home(c: CallbackQuery, state: FSMContext):
    if not _is_admin(c):
        return await c.answer(t("not_admin"), show_alert=True)
    await state.clear()
    await c.answer()
    await admin_home(c)


@router.callback_query(F.data == "sa:tog")
async def cb_sa_tog(c: CallbackQuery):
    if not _is_admin(c):
        return await c.answer(t("not_admin"), show_alert=True)
    new = db.toggle_flag("stars_on")
    db.log(c.from_user.id, "stars_toggle", str(new))
    await c.answer("🟢 Yoqildi" if new else "🔴 O‘chirildi")
    await admin_home(c)


PROMPTS = {
    "star_ref_price": "🎁 <b>Referal narxi</b>\n\n1 ta yangi (obuna bo‘lgan) taklif uchun necha ⭐ berilsin?\nMasalan: <code>1</code> yoki <code>0.5</code> (0 = o‘chirish)",
    "star_min_withdraw": "📤 <b>Minimal yechish</b>\n\nEng kamida necha ⭐ yechish mumkin? Butun son yuboring. Masalan: <code>50</code>",
    "star_ref_daily": "🛡 <b>Kunlik limit</b>\n\nBir foydalanuvchi sutkada ko‘pi bilan nechta taklif uchun ⭐ olsin? (<code>0</code> = cheksiz)",
    "proof_link": "🔗 <b>Kanal havolasi</b>\n\nIsbot postlarida yoziladigan kanal havolasini yuboring.\nMasalan: <code>https://t.me/kanal_nomi</code> yoki <code>@kanal_nomi</code>\n(<code>0</code> — tozalash)",
}


@router.callback_query(F.data.regexp(r"^sa:set:(star_ref_price|star_min_withdraw|star_ref_daily|proof_link)$"))
async def cb_sa_set(c: CallbackQuery, state: FSMContext):
    if not _is_admin(c):
        return await c.answer(t("not_admin"), show_alert=True)
    key = c.data.split(":")[2]
    await c.answer()
    await state.set_state(StarAdmin.value)
    await state.update_data(key=key)
    await show(c, PROMPTS[key], [[btn(t("cancel"), "sa:home", "danger")]])


@router.message(StarAdmin.value, F.text)
async def msg_sa_value(m: Message, state: FSMContext):
    if not _is_admin(m):
        return
    key = (await state.get_data()).get("key", "")
    raw = (m.text or "").strip()
    back = kb([[btn(t("cancel"), "sa:home", "danger")]])
    bad = lambda txt="❌ Noto‘g‘ri qiymat. Qaytadan yuboring.": m.answer(txt, reply_markup=back)  # noqa: E731
    if key == "proof_link":
        if raw in ("0", "-"):
            val = ""
        else:
            mm = re.search(r"https?://t\.me/\S+", raw)
            ch = normalize_channel(raw)
            if mm:
                val = mm.group()
            elif ch:
                val = f"https://t.me/{ch}"
            else:
                return await bad("❌ Havola noto‘g‘ri. Masalan: <code>https://t.me/kanal_nomi</code>")
    elif key == "star_ref_price":
        try:
            v = float(raw.replace(",", "."))
        except ValueError:
            return await bad("❌ Son yuboring. Masalan: <code>1</code> yoki <code>0.5</code>")
        if not 0 <= v <= 1000:
            return await bad("❌ 0 dan 1000 gacha bo‘lishi kerak.")
        val = fmt(round(v, 2))
    else:
        if not raw.isdigit() or int(raw) > 10_000_000 or (key == "star_min_withdraw" and int(raw) < 1):
            return await bad("❌ Butun son yuboring" + (" (kamida 1)." if key == "star_min_withdraw" else "."))
        val = int(raw)
    db.set_setting(key, val)
    db.log(m.from_user.id, "setting", f"{key}={val}")
    await state.clear()
    await m.answer("✅ Saqlandi")
    await admin_home(m)


@router.callback_query(F.data == "sa:proof")
async def cb_sa_proof(c: CallbackQuery, state: FSMContext):
    if not _is_admin(c):
        return await c.answer(t("not_admin"), show_alert=True)
    await c.answer()
    await state.set_state(StarAdmin.proof)
    await show(c, "📢 <b>Isbot kanal</b>\n\nBot kanalda <b>admin</b> bo‘lishi va xabar yubora olishi shart.\n\nQuyidagilardan birini yuboring:\n"
                  "• ochiq kanal: <code>@kanal_nomi</code>\n• kanaldan istalgan xabarni <b>forward</b> qiling\n"
                  "• yopiq kanal: <code>-100123456789 https://t.me/+AbCd...</code> (ID va havola)\n\nTo‘lab berilganda post shu kanalga chiqadi.",
               [[btn(t("cancel"), "sa:home", "danger")]])


@router.message(StarAdmin.proof)
async def msg_sa_proof(m: Message, state: FSMContext):
    if not _is_admin(m):
        return
    back = kb([[btn(t("cancel"), "sa:home", "danger")]])
    fo = getattr(m, "forward_origin", None)
    fchat = getattr(fo, "chat", None) if fo else None
    text = m.text or ""
    link = ""
    try:
        if fchat is not None and getattr(fchat, "type", "") in ("channel", "supergroup"):
            info = await m.bot.get_chat(fchat.id)
        else:
            priv = channels.find_private(text)
            if priv:
                info = await m.bot.get_chat(priv[0])
                link = priv[1]
            else:
                ch = normalize_channel(text)
                if not ch:
                    return await m.answer("❌ Kanalni aniqlab bo‘lmadi. @username yuboring yoki kanaldan xabar forward qiling.", reply_markup=back)
                info = await m.bot.get_chat("@" + ch)
    except TelegramAPIError:
        return await m.answer("❌ Kanal topilmadi yoki bot unda yo‘q. Avval botni kanalga admin qiling.", reply_markup=back)
    if info.type not in ("channel", "supergroup", "group") or not await sv.bot_is_admin(m.bot, info.id):
        return await m.answer("❌ Bot bu kanalda admin emas. Admin qilib, qayta yuboring.", reply_markup=back)
    try:
        await m.bot.send_message(info.id, "✅ Isbot kanali ulandi. Bu yerga «To‘lab berildi» postlari yuboriladi.")
    except TelegramAPIError:
        return await m.answer("❌ Bot kanalga xabar yubora olmadi. «Xabarlarni yuborish» huquqini bering.", reply_markup=back)
    if info.username:
        db.set_setting("proof_chat", "@" + info.username)
        db.set_setting("proof_link", f"https://t.me/{info.username}")
        extra = ""
    else:
        db.set_setting("proof_chat", str(info.id))
        if link:
            db.set_setting("proof_link", link)
        extra = "" if link or db.get_setting("proof_link") else "\n\nℹ️ Yopiq kanal: postda yoziladigan havolani «🔗 Kanal havolasi» tugmasi orqali kiriting."
    db.log(m.from_user.id, "proof_chat", str(info.id))
    await state.clear()
    await m.answer(f"✅ Isbot kanal ulandi: <b>{e(info.title or info.username or info.id)}</b>{extra}")
    await admin_home(m)


# ─── So'rovlar ro'yxati ───
def _wd_line(r: dict) -> str:
    s = f"<b>#{r['id']}</b> • @{e(r['username'])} • <b>{fmt(r['amount'])} ⭐</b>\n🕐 {r['created_at']}"
    if r["status"] != "pending" and r.get("done_at"):
        s += f"\n{STATUS_ICON.get(r['status'], '')}: {r['done_at']}"
    return s


async def wl_page(ev, status: str, page: int):
    total = db.count_withdrawals(status)
    pages = max(1, -(-total // WL_PER))
    page = min(max(page, 0), pages - 1)
    items = db.list_withdrawals(status, WL_PER, page * WL_PER)
    title = {"pending": "⏳ Kutilayotgan so‘rovlar", "paid": "✅ To‘langanlar", "rejected": "❌ Rad etilganlar"}[status]
    text = f"{title} ({total})\n\n" + ("\n\n".join(_wd_line(r) for r in items) if items else "Bo‘sh.")
    rows = []
    if status == "pending":
        for r in items:
            rows.append([btn(f"✅ #{r['id']} to‘landi", f"stl:ok:{r['id']}:{status}:{page}", "success"),
                         btn(f"❌ #{r['id']}", f"stl:no:{r['id']}:{status}:{page}", "danger")])
    if pages > 1:
        rows.append(pager(f"sa:wl:{status}", page, pages))
    rows.append([btn("⏳", "sa:wl:pending:0", "primary"), btn("✅", "sa:wl:paid:0", "primary"), btn("❌", "sa:wl:rejected:0", "primary")])
    rows.append([btn(t("back"), "sa:home", "primary")])
    await show(ev, text, rows)


@router.callback_query(F.data.regexp(r"^sa:wl:(pending|paid|rejected):\d+$"))
async def cb_sa_wl(c: CallbackQuery):
    if not _is_admin(c):
        return await c.answer(t("not_admin"), show_alert=True)
    _, _, status, page = c.data.split(":")
    await c.answer()
    await wl_page(c, status, int(page))
