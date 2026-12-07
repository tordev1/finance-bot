"""
Личный финансовый бот для Telegram — управление кнопками.

Меню: ➕ Поступление · ➖ Расход · 💰 Баланс · 📊 Отчёты · 🏧 Наличные · ↩️ Отменить
Два кошелька: 💳 Карта и 💵 Наличные. Поступления и расходы привязаны к одному из них.
Снятие наличных с карты — перевод между кошельками, а не расход.

Переменные окружения:
  BOT_TOKEN  токен от @BotFather
  OWNER_ID   ваш Telegram ID (узнать: отправьте боту /id)
  DB_PATH    путь к SQLite-базе (по умолчанию finance.db)
  TZ_NAME    часовой пояс (по умолчанию Asia/Tashkent)
API-ключ Anthropic не нужен.

Запуск: pip install -r requirements.txt && python bot.py
"""
import asyncio
import logging
import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

logging.basicConfig(level=logging.INFO)

BOT_TOKEN = os.environ["BOT_TOKEN"]
OWNER_ID = int(os.getenv("OWNER_ID", "0"))
DB_PATH = os.getenv("DB_PATH", "finance.db")
TZ = ZoneInfo(os.getenv("TZ_NAME", "Asia/Tashkent"))
CUR = "сум"

# ------------------------------------------------------------------ константы

BTN_IN = "➕ Поступление"
BTN_OUT = "➖ Расход"
BTN_BAL = "💰 Баланс"
BTN_REP = "📊 Отчёты"
BTN_CASH = "🏧 Наличные"
BTN_UNDO = "↩️ Отменить"
MENU_BUTTONS = {BTN_IN, BTN_OUT, BTN_BAL, BTN_REP, BTN_CASH, BTN_UNDO}

ACC = {"card": "💳 Карта", "cash": "💵 Наличные"}
CATS = {
    "income": ["Зарплата", "Продажи", "Перевод", "Прочее"],
    "expense": ["Еда", "Транспорт", "Связь", "Аренда", "Покупки", "Прочее"],
}
TITLES = {"today": "за сегодня", "week": "за 7 дней", "month": "с начала месяца"}

main_kb = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text=BTN_IN), KeyboardButton(text=BTN_OUT)],
        [KeyboardButton(text=BTN_BAL), KeyboardButton(text=BTN_REP)],
        [KeyboardButton(text=BTN_CASH), KeyboardButton(text=BTN_UNDO)],
    ],
    resize_keyboard=True,
)


def ikb(rows):
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=t, callback_data=d) for t, d in row] for row in rows]
    )


class Form(StatesGroup):
    amount = State()


# --- parse start
NUM = re.compile(
    r"^\s*(\d+(?:[ \u00a0.]\d{3})*(?:[.,]\d+)?)"
    r"(?:\s*(млн|миллион\w*|тыс\w*|к|k))?(?=\s|$)\s*(.*)$",
    re.I | re.S,
)
GROUPED = re.compile(r"\d+(?:[ \u00a0.]\d{3})+")


def parse_amount(text):
    """'35к' | '1млн' | '35.000' | '60 000 обед' | '1,5 млн' -> (сумма, комментарий)"""
    m = NUM.match(text)
    if not m:
        return None
    raw, unit = m.group(1), (m.group(2) or "").lower()
    if not unit and GROUPED.fullmatch(raw):
        num = float(re.sub(r"[ \u00a0.]", "", raw))  # 35.000 / 2 000 000 -> целое
    else:
        num = float(re.sub(r"[ \u00a0]", "", raw).replace(",", "."))  # 1.5 млн, 1,5 млн
    if unit.startswith("м"):
        num *= 1_000_000
    elif unit:
        num *= 1000
    amount = int(round(num))
    return (amount, m.group(3).strip()) if amount > 0 else None


# --- parse end

# ---------------------------------------------------------------- база данных


def run(sql, args=(), fetch=False):
    with closing(sqlite3.connect(DB_PATH)) as con:
        con.row_factory = sqlite3.Row
        cur = con.execute(sql, args)
        rows = cur.fetchall() if fetch else None
        con.commit()
        return rows


def init_db():
    run(
        """CREATE TABLE IF NOT EXISTS ops(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            kind TEXT NOT NULL,      -- income | expense | withdraw | deposit
            amount INTEGER NOT NULL,
            account TEXT,            -- card | cash (для income/expense)
            category TEXT,
            note TEXT
        )"""
    )


def fmt(n):
    return f"{n:,}".replace(",", ".")  # 35000 -> 35.000, 1000000 -> 1.000.000


def balances():
    card = cash = 0
    for r in run("SELECT kind, account, SUM(amount) s FROM ops GROUP BY kind, account", fetch=True):
        k, a, s = r["kind"], r["account"], r["s"]
        if k == "income":
            if a == "cash":
                cash += s
            else:
                card += s
        elif k == "expense":
            if a == "cash":
                cash -= s
            else:
                card -= s
        elif k == "withdraw":  # карта -> наличные
            card -= s
            cash += s
        elif k == "deposit":  # наличные -> карта
            cash -= s
            card += s
    return card, cash


def balance_text():
    card, cash = balances()
    text = (
        "💰 Баланс\n\n"
        f"💳 Карта: {fmt(card)} {CUR}\n"
        f"💵 Наличные: {fmt(cash)} {CUR}\n"
        "━━━━━━━━━━\n"
        f"Всего: {fmt(card + cash)} {CUR}"
    )
    if card < 0 or cash < 0:
        text += "\n\n⚠️ Остаток отрицательный — проверьте записи (/undo отменит последнюю)."
    return text


def now():
    """Текущее время в TZ (без tzinfo — так хранится в базе)."""
    return datetime.now(TZ).replace(tzinfo=None)


def period_start(name):
    now_ = now()
    if name == "today":
        return now_.replace(hour=0, minute=0, second=0, microsecond=0)
    if name == "week":
        return now_ - timedelta(days=7)
    return now_.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def report_text(name):
    since = period_start(name).strftime("%Y-%m-%d %H:%M:%S")
    rows = run(
        "SELECT kind, account, category, SUM(amount) s FROM ops WHERE ts >= ? "
        "GROUP BY kind, account, category",
        (since,),
        fetch=True,
    )
    income = {"card": 0, "cash": 0}
    expense = {"card": 0, "cash": 0}
    in_cats, out_cats = {}, {}
    withdrawn = deposited = 0
    for r in rows:
        k, a, c, s = r["kind"], r["account"] or "card", r["category"] or "Прочее", r["s"]
        if k == "income":
            income[a] += s
            in_cats[c] = in_cats.get(c, 0) + s
        elif k == "expense":
            expense[a] += s
            out_cats[c] = out_cats.get(c, 0) + s
        elif k == "withdraw":
            withdrawn += s
        elif k == "deposit":
            deposited += s

    ti, te = sum(income.values()), sum(expense.values())
    lines = [
        f"📊 Отчёт {TITLES[name]}",
        "",
        f"➕ Поступления: {fmt(ti)} {CUR}",
        f"   💳 {fmt(income['card'])} · 💵 {fmt(income['cash'])}",
        f"➖ Расходы: {fmt(te)} {CUR}",
        f"   💳 {fmt(expense['card'])} · 💵 {fmt(expense['cash'])}",
        f"📈 Итог: {fmt(ti - te)} {CUR}",
        "",
        f"🏧 Снято с карты в наличные: {fmt(withdrawn)}",
    ]
    if deposited:
        lines.append(f"🏦 Внесено наличными на карту: {fmt(deposited)}")
    if out_cats:
        lines += ["", "Расходы по категориям:"]
        lines += [f"• {c}: {fmt(s)}" for c, s in sorted(out_cats.items(), key=lambda x: -x[1])]
    if in_cats:
        lines += ["", "Поступления по категориям:"]
        lines += [f"• {c}: {fmt(s)}" for c, s in sorted(in_cats.items(), key=lambda x: -x[1])]
    return "\n".join(lines)


def ops_lines(name):
    """Все операции за период (новые сверху) вместе с комментариями."""
    since = period_start(name).strftime("%Y-%m-%d %H:%M:%S")
    rows = run("SELECT * FROM ops WHERE ts >= ? ORDER BY id DESC", (since,), fetch=True)
    return [f"{r['ts'][8:10]}.{r['ts'][5:7]} {r['ts'][11:16]}  {describe(r)}" for r in rows]


def report_parts(name, limit=3800):
    """Сводка + список операций, разбитый на сообщения (лимит Telegram — 4096 символов)."""
    lines = ops_lines(name)
    parts = [report_text(name)]
    if not lines:
        return parts
    parts[0] += "\n\n🧾 Операции:"
    for line in lines:
        if len(parts[-1]) + len(line) + 1 > limit:
            parts.append("🧾 Операции (продолжение):")
        parts[-1] += "\n" + line
    return parts


REPORT_KB = ikb([[("Сегодня", "rep:today"), ("7 дней", "rep:week"), ("Месяц", "rep:month")]])


async def safe_edit(c: CallbackQuery, text, kb=None):
    try:
        await c.message.edit_text(text, reply_markup=kb)
    except TelegramBadRequest:
        pass  # текст не изменился


# ------------------------------------------------------------------- роутеры

public = Router()
owner = Router()
owner.message.filter(F.from_user.id == OWNER_ID)
owner.callback_query.filter(F.from_user.id == OWNER_ID)


@public.message(Command("id"))
async def cmd_id(m: Message):
    await m.answer(f"Ваш Telegram ID: {m.from_user.id}")


@owner.message(CommandStart())
async def cmd_start(m: Message, state: FSMContext):
    await state.clear()
    await m.answer("Выберите действие кнопкой 👇", reply_markup=main_kb)


@owner.message(Command("undo"))
@owner.message(F.text == BTN_UNDO)
async def undo(m: Message, state: FSMContext):
    await state.clear()
    rows = run("SELECT * FROM ops ORDER BY id DESC LIMIT 1", fetch=True)
    if not rows:
        await m.answer("Нечего отменять.", reply_markup=main_kb)
        return
    r = rows[0]
    run("DELETE FROM ops WHERE id = ?", (r["id"],))
    await m.answer(f"↩️ Удалена запись: {describe(r)}\n\n{balance_text()}", reply_markup=main_kb)


def describe(r):
    amount = fmt(r["amount"])
    note = f" — {r['note']}" if r["note"] else ""
    if r["kind"] == "income":
        return f"➕ {amount} {CUR} → {ACC[r['account']]} · {r['category']}{note}"
    if r["kind"] == "expense":
        return f"➖ {amount} {CUR} ← {ACC[r['account']]} · {r['category']}{note}"
    if r["kind"] == "withdraw":
        return f"🏧 {amount} {CUR}: карта → наличные"
    return f"🏦 {amount} {CUR}: наличные → карта"


@owner.message(Command("backup"))
async def backup(m: Message):
    """Отправляет владельцу копию базы."""
    with closing(sqlite3.connect(DB_PATH)) as src, closing(sqlite3.connect(":memory:")) as dst:
        src.backup(dst)
        data = dst.serialize()
    name = f"finance_{now():%Y-%m-%d_%H%M}.db"
    await m.answer_document(BufferedInputFile(data, filename=name), caption="🗄 Резервная копия базы")


@owner.message(Command("balance"))
@owner.message(F.text == BTN_BAL)
async def show_balance(m: Message, state: FSMContext):
    await state.clear()
    await m.answer(balance_text(), reply_markup=main_kb)


@owner.message(Command("report"))
@owner.message(F.text == BTN_REP)
async def show_reports(m: Message, state: FSMContext):
    await state.clear()
    await m.answer("За какой период отчёт?", reply_markup=REPORT_KB)


@owner.callback_query(F.data.startswith("rep:"))
async def report_cb(c: CallbackQuery):
    name = c.data.split(":")[1]
    parts = report_parts(name)
    await safe_edit(c, parts[0], REPORT_KB)
    for extra in parts[1:]:
        await c.message.answer(extra)
    await c.answer()


# --- поступление / расход: кошелёк -> категория -> сумма


@owner.message(F.text.in_({BTN_IN, BTN_OUT}))
async def pick_account(m: Message, state: FSMContext):
    await state.clear()
    kind = "income" if m.text == BTN_IN else "expense"
    title = "➕ Поступление" if kind == "income" else "➖ Расход"
    await m.answer(
        f"{title}\nВыберите кошелёк:",
        reply_markup=ikb(
            [
                [(ACC["card"], f"acc:{kind}:card"), (ACC["cash"], f"acc:{kind}:cash")],
                [("Отмена", "cancel")],
            ]
        ),
    )


@owner.callback_query(F.data.startswith("acc:"))
async def pick_category(c: CallbackQuery, state: FSMContext):
    _, kind, account = c.data.split(":")
    await state.update_data(kind=kind, account=account)
    cats = CATS[kind]
    buttons = [(name, f"cat:{i}") for i, name in enumerate(cats)]
    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    rows.append([("Отмена", "cancel")])
    title = "➕ Поступление" if kind == "income" else "➖ Расход"
    await safe_edit(c, f"{title} · {ACC[account]}\nВыберите категорию:", ikb(rows))
    await c.answer()


@owner.callback_query(F.data.startswith("cat:"))
async def ask_amount(c: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    if "kind" not in data:
        await safe_edit(c, "Сессия сброшена. Начните заново кнопкой в меню.")
        await c.answer()
        return
    category = CATS[data["kind"]][int(c.data.split(":")[1])]
    await state.update_data(category=category)
    await state.set_state(Form.amount)
    title = "➕ Поступление" if data["kind"] == "income" else "➖ Расход"
    await safe_edit(
        c,
        f"{title} · {ACC[data['account']]} · {category}\n\n"
        "Введите сумму (можно с комментарием):\n"
        "35к\n1млн\n35к такси",
        ikb([[("Отмена", "cancel")]]),
    )
    await c.answer()


# --- наличные: снять с карты / внести на карту


@owner.message(F.text == BTN_CASH)
async def cash_menu(m: Message, state: FSMContext):
    await state.clear()
    await m.answer(
        "🏧 Операции с наличными:",
        reply_markup=ikb(
            [
                [("🏧 Снял с карты", "mv:withdraw")],
                [("🏦 Внёс на карту", "mv:deposit")],
                [("Отмена", "cancel")],
            ]
        ),
    )


@owner.callback_query(F.data.startswith("mv:"))
async def ask_move_amount(c: CallbackQuery, state: FSMContext):
    kind = c.data.split(":")[1]
    await state.update_data(kind=kind, account=None, category=None)
    await state.set_state(Form.amount)
    title = "🏧 Снятие с карты → наличные" if kind == "withdraw" else "🏦 Внесение наличных → карта"
    await safe_edit(c, f"{title}\n\nВведите сумму:\n500000\n500к", ikb([[("Отмена", "cancel")]]))
    await c.answer()


@owner.callback_query(F.data == "cancel")
async def cancel_cb(c: CallbackQuery, state: FSMContext):
    await state.clear()
    await safe_edit(c, "Отменено.")
    await c.answer()


# --- ввод суммы


@owner.message(Form.amount, F.text, ~F.text.in_(MENU_BUTTONS))
async def got_amount(m: Message, state: FSMContext):
    parsed = parse_amount(m.text)
    if not parsed:
        await m.answer("Не понял сумму. Примеры: 35к, 1млн, 35к такси")
        return
    amount, note = parsed
    data = await state.get_data()
    run(
        "INSERT INTO ops(ts, kind, amount, account, category, note) VALUES (?,?,?,?,?,?)",
        (
            now().strftime("%Y-%m-%d %H:%M:%S"),
            data["kind"],
            amount,
            data.get("account"),
            data.get("category"),
            note or None,
        ),
    )
    await state.clear()
    row = {
        "kind": data["kind"],
        "amount": amount,
        "account": data.get("account"),
        "category": data.get("category"),
        "note": note,
    }
    await m.answer(f"✅ Записано:\n{describe(row)}\n\n{balance_text()}", reply_markup=main_kb)


@owner.message(F.text)
async def fallback(m: Message):
    await m.answer("Выберите действие кнопкой 👇", reply_markup=main_kb)


async def main():
    init_db()
    if not OWNER_ID:
        logging.warning("OWNER_ID не задан: бот ответит только на /id")
    bot = Bot(BOT_TOKEN)
    dp = Dispatcher()
    dp.include_router(public)
    dp.include_router(owner)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
