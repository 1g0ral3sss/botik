"""STUDYVERSE — образовательный Telegram-бот (aiogram 3 + SQLite + Telegram Stars)."""
import asyncio
import aiohttp
import csv
import glob
import hashlib
import io
import json
import logging
import os
import random
import re
import string
import sys
import time
from datetime import datetime, timedelta
from math import isqrt
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import aiosqlite
from aiogram import BaseMiddleware, Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError, TelegramRetryAfter
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (BotCommand, BufferedInputFile, CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup,
                           LabeledPrice, Message, PreCheckoutQuery)
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from dotenv import load_dotenv
from aiogram.client.session.middlewares.base import BaseRequestMiddleware
from i18n import COMMANDS, CUR_LANG, CUR_UID, FORCE_RU, LANGS, esc, raw, translate

load_dotenv()
TOKEN = os.getenv("BOT_TOKEN", "")
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", "").replace(" ", "").split(",") if x.strip().isdigit()}
DB_PATH = os.getenv("DB_PATH", "studyverse.db")
TZ_NAME = os.getenv("TZ_NAME", "Europe/Kyiv")
STARS_MONTH = int(os.getenv("STARS_MONTH", "100"))
STARS_YEAR = int(os.getenv("STARS_YEAR", "600"))
SUPPORT = os.getenv("SUPPORT_CONTACT", "администратору бота")

XP_ANSWER, XP_FINISH, XP_PERFECT, XP_DAILY, XP_WEEKLY, XP_BATTLE = 10, 20, 30, 50, 150, 30
MAX_BONUS_PER_DAY = 10      # защита от накрутки: сколько раз в день можно получить бонус за тест
MAX_BATTLE_XP_PER_DAY = 5   # сколько побед в день дают XP
XP_MODES = {"test", "exam", "train", "marathon", "mistakes"}
MODE_NAMES = {"test": "Тест", "exam": "Контрольная", "train": "Тренировка", "marathon": "Марафон",
              "mistakes": "Работа над ошибками", "battle": "Битва", "daily": "Задание дня",
              "weekly": "Недельный челлендж", "tournament": "Турнир", "custom": "Свой тест"}
PLANS = {"month": (30, STARS_MONTH, "1 месяц"), "year": (365, STARS_YEAR, "1 год")}
LEITNER_DAYS = [0, 1, 2, 4, 8, 16, 30]

CATS = {"exact": "🔬 Точные науки", "humanities": "📜 Гуманитарные науки",
        "natural": "🌿 Естественные науки и другие"}
DEFAULT_SUBJECTS = [
    ("exact", "Математика", "📐"), ("exact", "Алгебра", "➗"), ("exact", "Геометрия", "📏"),
    ("exact", "Физика", "⚛️"), ("exact", "Химия", "🧪"), ("exact", "Информатика", "💻"),
    ("humanities", "Украинский язык", "🇺🇦"), ("humanities", "Украинская литература", "📖"),
    ("humanities", "История Украины", "🏰"), ("humanities", "Всемирная история", "🌍"),
    ("humanities", "География", "🗺"), ("humanities", "Зарубежная литература", "📚"),
    ("natural", "Биология", "🧬"), ("natural", "Основы здоровья", "❤️"),
    ("natural", "Гражданское образование", "🏛"), ("natural", "Искусство", "🎨"),
    ("natural", "Другие школьные дисциплины", "📘"),
]
ACH = {"first_test": ("🏆", "Первый тест"), "streak3": ("🔥", "3 дня подряд"),
       "streak7": ("🔥", "7 дней подряд"), "wins10": ("⚡", "10 побед"),
       "perfect": ("💯", "Без единой ошибки"), "tests10": ("📝", "10 тестов"),
       "tests50": ("📚", "50 тестов"), "lvl5": ("⭐", "Уровень 5"), "lvl10": ("🌟", "Уровень 10"),
       "clan": ("🛡", "Участник клана")}
TITLES = ["Новичок", "Ученик", "Исследователь знаний", "Знаток", "Эксперт", "Мастер", "Легенда"]
LEAGUES = [(1, "🥉 Бронза"), (5, "🥈 Серебро"), (10, "🥇 Золото"), (15, "💠 Платина"), (20, "💎 Алмаз")]
THEMES = ["🎓", "🚀", "🦊", "🐉", "🌌", "🔥", "🧠", "👑"]

BOT: Bot = None
BOT_USERNAME = ""
DB: aiosqlite.Connection = None
log = logging.getLogger("studyverse")
r = Router()

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT, name TEXT, grade INTEGER,
 xp INTEGER DEFAULT 0, weekly_xp INTEGER DEFAULT 0, tests_done INTEGER DEFAULT 0,
 correct_total INTEGER DEFAULT 0, answered_total INTEGER DEFAULT 0, wins INTEGER DEFAULT 0,
 streak INTEGER DEFAULT 0, last_active TEXT, premium_until INTEGER DEFAULT 0, banned INTEGER DEFAULT 0,
 clan_id INTEGER, theme TEXT DEFAULT '🎓', fact_on INTEGER DEFAULT 1, created INTEGER);
CREATE TABLE IF NOT EXISTS subjects(id INTEGER PRIMARY KEY AUTOINCREMENT, category TEXT,
 name TEXT UNIQUE, emoji TEXT DEFAULT '📘');
CREATE TABLE IF NOT EXISTS topics(id INTEGER PRIMARY KEY AUTOINCREMENT, subject_id INTEGER,
 grade INTEGER, name TEXT, lang TEXT DEFAULT 'ru', UNIQUE(subject_id, grade, name, lang));
CREATE TABLE IF NOT EXISTS questions(id INTEGER PRIMARY KEY AUTOINCREMENT, topic_id INTEGER,
 text TEXT, options TEXT, answer INTEGER, explanation TEXT DEFAULT '', difficulty INTEGER DEFAULT 1,
 active INTEGER DEFAULT 1);
CREATE INDEX IF NOT EXISTS ix_q_topic ON questions(topic_id);
CREATE TABLE IF NOT EXISTS cards(id INTEGER PRIMARY KEY AUTOINCREMENT, topic_id INTEGER, front TEXT, back TEXT);
CREATE TABLE IF NOT EXISTS user_cards(user_id INTEGER, card_id INTEGER, box INTEGER DEFAULT 0,
 due INTEGER DEFAULT 0, PRIMARY KEY(user_id, card_id));
CREATE TABLE IF NOT EXISTS materials(id INTEGER PRIMARY KEY AUTOINCREMENT, subject_id INTEGER,
 grade INTEGER, title TEXT, text TEXT);
CREATE TABLE IF NOT EXISTS facts(id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS sessions(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, mode TEXT,
 items TEXT, idx INTEGER DEFAULT 0, correct INTEGER DEFAULT 0, started INTEGER, deadline INTEGER DEFAULT 0,
 finished INTEGER DEFAULT 0, meta TEXT DEFAULT '{}', wrong TEXT DEFAULT '[]', fin_day TEXT, bonus INTEGER DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_s_user ON sessions(user_id, finished);
CREATE TABLE IF NOT EXISTS answers(user_id INTEGER, question_id INTEGER, topic_id INTEGER, ok INTEGER, ts INTEGER);
CREATE INDEX IF NOT EXISTS ix_a_user ON answers(user_id);
CREATE TABLE IF NOT EXISTS rewarded(user_id INTEGER, question_id INTEGER, day TEXT,
 PRIMARY KEY(user_id, question_id, day));
CREATE TABLE IF NOT EXISTS achievements(user_id INTEGER, key TEXT, ts INTEGER, PRIMARY KEY(user_id, key));
CREATE TABLE IF NOT EXISTS challenges(user_id INTEGER, kind TEXT, period TEXT, score INTEGER, total INTEGER,
 secs INTEGER, sid INTEGER, PRIMARY KEY(user_id, kind, period));
CREATE TABLE IF NOT EXISTS challenge_items(kind TEXT, period TEXT, items TEXT, PRIMARY KEY(kind, period));
CREATE TABLE IF NOT EXISTS battles(id INTEGER PRIMARY KEY AUTOINCREMENT, p1 INTEGER, p2 INTEGER, items TEXT,
 s1 INTEGER DEFAULT 0, s2 INTEGER DEFAULT 0, t1 INTEGER DEFAULT 0, t2 INTEGER DEFAULT 0,
 done1 INTEGER DEFAULT 0, done2 INTEGER DEFAULT 0, sid1 INTEGER, sid2 INTEGER, status TEXT,
 created INTEGER, winner INTEGER, fin_day TEXT);
CREATE TABLE IF NOT EXISTS clans(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT UNIQUE, owner INTEGER,
 xp INTEGER DEFAULT 0, code TEXT UNIQUE);
CREATE TABLE IF NOT EXISTS tournaments(id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT, items TEXT,
 start INTEGER, end INTEGER, max_players INTEGER DEFAULT 100, status TEXT DEFAULT 'open');
CREATE TABLE IF NOT EXISTS tournament_results(tid INTEGER, user_id INTEGER, score INTEGER, secs INTEGER,
 sid INTEGER, PRIMARY KEY(tid, user_id));
CREATE TABLE IF NOT EXISTS custom_tests(id INTEGER PRIMARY KEY AUTOINCREMENT, owner INTEGER, title TEXT,
 items TEXT, created INTEGER);
CREATE TABLE IF NOT EXISTS payments(charge_id TEXT PRIMARY KEY, user_id INTEGER, plan TEXT, stars INTEGER, ts INTEGER);
CREATE TABLE IF NOT EXISTS translated(kind TEXT, src_id INTEGER, lang TEXT, dst_id INTEGER, PRIMARY KEY(kind, src_id, lang));
CREATE TABLE IF NOT EXISTS admins(id INTEGER PRIMARY KEY, added_by INTEGER, ts INTEGER);
CREATE TABLE IF NOT EXISTS imports(id INTEGER PRIMARY KEY AUTOINCREMENT, ts INTEGER, admin_id INTEGER, filename TEXT,
 questions INTEGER DEFAULT 0, cards INTEGER DEFAULT 0, materials INTEGER DEFAULT 0, facts INTEGER DEFAULT 0,
 skipped INTEGER DEFAULT 0, rolled_back INTEGER DEFAULT 0);
"""


# ───────────────────────────── База данных ─────────────────────────────
MIGRATIONS = [("users", "lang", "TEXT"), ("topics", "lang", "TEXT DEFAULT 'ru'"),
              ("materials", "lang", "TEXT DEFAULT 'ru'"), ("facts", "lang", "TEXT DEFAULT 'ru'"),
              ("tournaments", "lang", "TEXT DEFAULT 'ru'"), ("battles", "lang", "TEXT DEFAULT 'ru'"),
              ("questions", "only_ch", "INTEGER DEFAULT 0"), ("questions", "import_id", "INTEGER DEFAULT 0"),
              ("cards", "import_id", "INTEGER DEFAULT 0")]


async def ensure_columns():
    for table, col, ddl in MIGRATIONS:
        cols = [r["name"] for r in await q(f"PRAGMA table_info({table})")]
        if col not in cols:
            await DB.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")
    await DB.commit()
    # уникальность темы должна учитывать язык: «Планета Земля» бывает и в ru, и в uk
    row = await q1("SELECT sql FROM sqlite_master WHERE type='table' AND name='topics'")
    if row and "UNIQUE(subject_id, grade, name, lang)" not in row["sql"]:
        await DB.executescript(
            "BEGIN;"
            "CREATE TABLE topics_new(id INTEGER PRIMARY KEY AUTOINCREMENT, subject_id INTEGER, grade INTEGER, "
            "name TEXT, lang TEXT DEFAULT 'ru', UNIQUE(subject_id, grade, name, lang));"
            "INSERT INTO topics_new(id,subject_id,grade,name,lang) "
            "SELECT id,subject_id,grade,name,COALESCE(lang,'ru') FROM topics;"
            "DROP TABLE topics;"
            "ALTER TABLE topics_new RENAME TO topics;"
            "COMMIT;")
        await DB.commit()


async def init_db():
    global DB
    DB = await aiosqlite.connect(DB_PATH, timeout=30)
    DB.row_factory = aiosqlite.Row
    try:  # на сетевых дисках хостингов WAL может зависать, поэтому обычный режим
        await DB.execute("PRAGMA journal_mode=DELETE")
    except Exception as e:
        print("PRAGMA warning:", e, flush=True)
    await DB.executescript(SCHEMA)
    await DB.commit()
    await ensure_columns()


async def q(sql, args=()):
    async with DB.execute(sql, args) as cur:
        return [dict(r) for r in await cur.fetchall()]


async def q1(sql, args=()):
    async with DB.execute(sql, args) as cur:
        r = await cur.fetchone()
        return dict(r) if r else None


async def ex(sql, args=()):
    cur = await DB.execute(sql, args)
    await DB.commit()
    res = SimpleNamespace(lastrowid=cur.lastrowid, rowcount=cur.rowcount)
    await cur.close()
    return res


# ───────────────────────────── Утилиты ─────────────────────────────
def now():
    return int(time.time())


def tz():
    return ZoneInfo(TZ_NAME)


def today():
    return datetime.now(tz()).strftime("%Y-%m-%d")


def week_key():
    y, w, _ = datetime.now(tz()).isocalendar()
    return f"{y}-W{w:02d}"


def level_of(xp):
    return 1 + isqrt(max(xp, 0) // 50)


def lvl_floor(lv):
    return 50 * (lv - 1) ** 2


def lvl_next(lv):
    return 50 * lv * lv


def title_of(lv):
    return TITLES[min((lv - 1) // 3, len(TITLES) - 1)]


def league_of(lv):
    name = LEAGUES[0][1]
    for start, n in LEAGUES:
        if lv >= start:
            name = n
    return name


def bar(p, w=10):
    k = max(0, min(w, round(p * w)))
    return "█" * k + "░" * (w - k)


def kb(*rows):
    out = []
    for row in rows:
        out.append([InlineKeyboardButton(text=t, url=d) if d.startswith("http")
                    else InlineKeyboardButton(text=t, callback_data=d) for t, d in row])
    return InlineKeyboardMarkup(inline_keyboard=out)


def grid(pairs, n=2):
    return [pairs[i:i + n] for i in range(0, len(pairs), n)]


BACK = [("⬅️ Меню", "m:home")]


async def show(t, text, markup=None):
    if len(text) > 3300:
        text = text[:3290] + "…"
    if isinstance(t, CallbackQuery):
        try:
            await t.message.edit_text(text, reply_markup=markup)
        except TelegramBadRequest as e:
            if "not modified" in str(e):
                return
            await t.message.answer(text, reply_markup=markup)
    else:
        await t.answer(text, reply_markup=markup)


async def send(uid, text, markup=None):
    try:
        await BOT.send_message(uid, text, reply_markup=markup)
        return True
    except TelegramRetryAfter as e:
        await asyncio.sleep(e.retry_after)
        return await send(uid, text, markup)
    except (TelegramForbiddenError, TelegramBadRequest):
        return False


LANG = {}


async def lang_of(uid):
    l = LANG.get(uid)
    if l is None:
        row = await q1("SELECT lang FROM users WHERE id=?", (uid,))
        l = (row or {}).get("lang") or "ru"
        LANG[uid] = l
    return l


def sn(text):
    """Перевод названий предметов и т.п., которые выводятся внутри esc()."""
    return translate(text, CUR_LANG.get())


def is_premium(u):
    return u["premium_until"] > now()


async def get_user(uid):
    return await q1("SELECT * FROM users WHERE id=?", (uid,))


async def ensure_user(tu):
    await ex("INSERT OR IGNORE INTO users(id,username,name,created) VALUES(?,?,?,?)",
             (tu.id, tu.username, tu.full_name, now()))
    await ex("UPDATE users SET username=?, name=? WHERE id=?", (tu.username, tu.full_name, tu.id))


async def add_xp(uid, amount):
    """Начисляет XP. Возвращает (старый_уровень, новый_уровень)."""
    u = await get_user(uid)
    old = level_of(u["xp"])
    if amount <= 0:
        return old, old
    await ex("UPDATE users SET xp=xp+?, weekly_xp=weekly_xp+? WHERE id=?", (amount, amount, uid))
    await ex("UPDATE clans SET xp=xp+? WHERE id=(SELECT clan_id FROM users WHERE id=?)", (amount, uid))
    return old, level_of(u["xp"] + amount)


async def touch_streak(uid):
    u = await get_user(uid)
    t = today()
    if u["last_active"] == t:
        return
    y = (datetime.now(tz()).date() - timedelta(days=1)).isoformat()
    streak = u["streak"] + 1 if u["last_active"] == y else 1
    await ex("UPDATE users SET streak=?, last_active=? WHERE id=?", (streak, t, uid))


async def check_ach(uid, perfect=False):
    u = await get_user(uid)
    lv = level_of(u["xp"])
    conds = {"first_test": u["tests_done"] >= 1, "streak3": u["streak"] >= 3, "streak7": u["streak"] >= 7,
             "wins10": u["wins"] >= 10, "perfect": perfect, "tests10": u["tests_done"] >= 10,
             "tests50": u["tests_done"] >= 50, "lvl5": lv >= 5, "lvl10": lv >= 10,
             "clan": bool(u["clan_id"])}
    new = []
    for k, ok in conds.items():
        if ok and (await ex("INSERT OR IGNORE INTO achievements VALUES(?,?,?)", (uid, k, now()))).rowcount:
            new.append(k)
    return "".join(f"\n🎉 Новое достижение: {ACH[k][0]} <b>{ACH[k][1]}</b>" for k in new)


def lvl_text(old, new):
    return f"\n🆙 <b>Новый уровень: {new}!</b>" if new > old else ""


# ───────────────────────────── Вопросы и сессии ─────────────────────────────
def qrow(r):
    r["options"] = json.loads(r["options"])
    return r


async def get_questions(ids):
    if not ids:
        return []
    rows = await q(f"SELECT * FROM questions WHERE id IN ({','.join('?' * len(ids))})", list(ids))
    m = {r["id"]: qrow(r) for r in rows}
    return [m[i] for i in ids if i in m]


async def pick(n, topic_id=0, subject_id=0, grade=0, difficulty=0, topic_ids=None, lang=None):
    sql = "SELECT q.id FROM questions q JOIN topics t ON t.id=q.topic_id WHERE q.active=1 AND q.only_ch=0 AND t.lang=?"
    args = [lang or CUR_LANG.get()]
    if topic_id:
        sql += " AND q.topic_id=?"; args.append(topic_id)
    if topic_ids:
        sql += f" AND q.topic_id IN ({','.join('?' * len(topic_ids))})"; args += list(topic_ids)
    if subject_id:
        sql += " AND t.subject_id=?"; args.append(subject_id)
    if grade:
        sql += " AND t.grade=?"; args.append(grade)
    if difficulty:
        sql += " AND q.difficulty=?"; args.append(difficulty)
    sql += " ORDER BY RANDOM() LIMIT ?"
    args.append(n)
    return [r["id"] for r in await q(sql, args)]


async def new_session(uid, mode, qids, meta=None, secs=0):
    items = []
    for r in await get_questions(qids):
        order = list(range(len(r["options"])))
        random.shuffle(order)
        items.append([r["id"], order])
    cur = await ex("INSERT INTO sessions(user_id,mode,items,started,deadline,meta) VALUES(?,?,?,?,?,?)",
                   (uid, mode, json.dumps(items), now(), now() + secs if secs else 0, json.dumps(meta or {})))
    return cur.lastrowid


async def get_session(sid):
    s = await q1("SELECT * FROM sessions WHERE id=?", (sid,))
    if s:
        s["items"], s["meta"], s["wrong"] = json.loads(s["items"]), json.loads(s["meta"]), json.loads(s["wrong"])
    return s


async def render_q(s):
    idx = s["idx"]
    qid, order = s["items"][idx]
    r = (await get_questions([qid]))[0]
    head = f"<b>{MODE_NAMES.get(s['mode'], 'Тест')} · вопрос {idx + 1}/{len(s['items'])}</b>"
    if s["deadline"]:
        head += f"  ⏱ до {datetime.fromtimestamp(s['deadline'], tz()).strftime('%H:%M:%S')}"
    text = f"{head}\n\n{esc(r['text'])}\n\n"
    letters = "ABCDEF"
    for p, oi in enumerate(order):
        text += f"<b>{letters[p]}.</b> {esc(r['options'][oi])}\n"
    rows = [[(letters[p], f"a:{s['id']}:{idx}:{p}") for p in range(len(order))]]
    if s["mode"] in XP_MODES or s["mode"] == "custom":
        rows.append([("⏹ Завершить досрочно", f"f:{s['id']}")])
    return text, kb(*rows)


async def show_session(t, s):
    while s["idx"] < len(s["items"]) and not await get_questions([s["items"][s["idx"]][0]]):
        await ex("UPDATE sessions SET idx=idx+1 WHERE id=?", (s["id"],))  # вопрос удалён администратором
        s["idx"] += 1
    if s["idx"] >= len(s["items"]):
        return await end_session(t, s["id"])
    text, markup = await render_q(s)
    await show(t, text, markup)


async def start_session(t, uid, mode, qids, meta=None, secs=0):
    if not qids:
        return await show(t, "😕 Для этой темы пока нет вопросов. Попробуй другую тему.",
                          kb([("⬅️ В обучение", "m:learn")]))
    sid = await new_session(uid, mode, qids, meta, secs)
    await show_session(t, await get_session(sid))
    return sid


async def end_session(t, sid):
    res = await finish_session(sid)
    if res:
        await show(t, *res)


async def finish_session(sid):
    done = await ex("UPDATE sessions SET finished=1, fin_day=? WHERE id=? AND finished=0", (today(), sid))
    if not done.rowcount:
        return None
    s = await get_session(sid)
    uid, mode = s["user_id"], s["mode"]
    total = len(s["items"])
    answered = min(s["idx"], total)
    correct = s["correct"]
    secs = max(1, now() - s["started"])
    mark = round(correct / total * 12) if total else 0
    lines = [f"🏁 <b>{MODE_NAMES.get(mode, 'Тест')}: готово</b>",
             f"Результат: <b>{correct}/{total}</b> · оценка <b>{max(mark, 1 if correct else 0)}/12</b>",
             f"Время: {secs // 60}:{secs % 60:02d}"]
    xp_total, perfect = s["meta"].get("xp", 0), False
    old_lv, new_lv = 0, 0
    if mode != "custom":
        await ex("UPDATE users SET tests_done=tests_done+1, answered_total=answered_total+?, "
                 "correct_total=correct_total+? WHERE id=?", (answered, correct, uid))
        await touch_streak(uid)
    if mode in XP_MODES and answered >= min(5, total) and xp_total > 0:
        cnt = (await q1("SELECT COUNT(*) c FROM sessions WHERE user_id=? AND fin_day=? AND bonus=1",
                        (uid, today())))["c"]
        if cnt < MAX_BONUS_PER_DAY:
            perfect = correct == total and total >= 5
            b = XP_FINISH + (XP_PERFECT if perfect else 0)
            xp_total += b
            await ex("UPDATE sessions SET bonus=1 WHERE id=?", (sid,))
            old_lv, new_lv = await add_xp(uid, b)
            lines.append(f"✨ Бонус за тест: +{XP_FINISH} XP" + (f" и +{XP_PERFECT} XP за все ответы без ошибок" if perfect else ""))
        else:
            lines.append("ℹ️ Дневной лимит бонусов за тесты исчерпан.")
    if mode in XP_MODES:
        lines.append(f"Всего XP за сессию: <b>+{xp_total}</b>")
    if mode in ("daily", "weekly"):
        period = s["meta"].get("period")
        await ex("UPDATE challenges SET score=?, secs=? WHERE user_id=? AND kind=? AND period=?",
                 (correct, secs, uid, mode, period))
        if answered == total:
            reward = XP_DAILY if mode == "daily" else XP_WEEKLY
            old_lv, new_lv = await add_xp(uid, reward)
            lines.append(f"🎁 Награда: <b>+{reward} XP</b>")
        else:
            lines.append("⚠️ Награда выдаётся только за полностью пройденное задание.")
    if mode == "tournament":
        tid = s["meta"]["tid"]
        await ex("UPDATE tournament_results SET score=?, secs=? WHERE tid=? AND user_id=?", (correct, secs, tid, uid))
        place = (await q1("SELECT COUNT(*)+1 p FROM tournament_results WHERE tid=? AND score>=0 AND "
                          "(score>? OR (score=? AND secs<?))", (tid, correct, correct, secs)))["p"]
        lines.append(f"🏟 Твоё место в турнире сейчас: <b>{place}</b>")
    if mode == "battle":
        lines.append(await battle_done(s["meta"]["bid"], s["meta"]["side"], correct, secs, uid))
    lines.append(lvl_text(old_lv, new_lv).strip())
    lines.append((await check_ach(uid, perfect)).strip())
    if s["wrong"] and mode not in ("tournament", "daily", "weekly", "battle"):
        lines.append("\n<b>📝 Разбор ошибок</b>")
        for r in await get_questions(s["wrong"][:8]):
            lines.append(f"❌ {esc(r['text'])}\n✅ <b>{esc(r['options'][r['answer']])}</b>"
                         + (f"\n💡 {esc(r['explanation'])}" if r["explanation"] else ""))
    rows = []
    if s["meta"].get("retry"):
        rows.append([("🔁 Ещё раз", s["meta"]["retry"])])
    rows.append(BACK)
    return "\n".join(x for x in lines if x), kb(*rows)


@r.callback_query(F.data.startswith("a:"))
async def cb_answer(c: CallbackQuery):
    _, sid, idx, pos = c.data.split(":")
    sid, idx, pos = int(sid), int(idx), int(pos)
    uid = c.from_user.id
    s = await get_session(sid)
    if not s or s["user_id"] != uid or s["finished"] or s["idx"] != idx:
        return await c.answer("Этот вопрос уже закрыт")
    if s["deadline"] and now() > s["deadline"]:
        await c.answer("⏱ Время вышло!")
        return await end_session(c, sid)
    got = await ex("UPDATE sessions SET idx=idx+1 WHERE id=? AND idx=? AND finished=0", (sid, idx))
    if not got.rowcount:
        return await c.answer()
    await c.answer()
    qid, order = s["items"][idx]
    rows_ = await get_questions([qid])
    if not rows_:
        return await show_session(c, await get_session(sid))
    qr = rows_[0]
    ok = order[pos] == qr["answer"]
    meta, wrong, gained = s["meta"], s["wrong"], 0
    if not ok:
        wrong.append(qid)
    if qr["topic_id"]:
        await ex("INSERT INTO answers VALUES(?,?,?,?,?)", (uid, qid, qr["topic_id"], int(ok), now()))
    if ok and s["mode"] in XP_MODES:
        if (await ex("INSERT OR IGNORE INTO rewarded VALUES(?,?,?)", (uid, qid, today()))).rowcount:
            gained = XP_ANSWER
            await add_xp(uid, gained)
            meta["xp"] = meta.get("xp", 0) + gained
    await ex("UPDATE sessions SET correct=correct+?, wrong=?, meta=? WHERE id=?",
             (int(ok), json.dumps(wrong), json.dumps(meta), sid))
    letters = "ABCDEF"
    cp = order.index(qr["answer"])
    fb = ("✅ <b>Верно!</b>" + (f" +{gained} XP" if gained else "")) if ok else \
        f"❌ <b>Неверно.</b> Правильный ответ: <b>{letters[cp]}. {esc(qr['options'][qr['answer']])}</b>"
    if qr["explanation"] and s["mode"] not in ("tournament",):
        fb += f"\n\n💡 {esc(qr['explanation'])}"
    nxt = ("➡️ Дальше", f"n:{sid}") if idx + 1 < len(s["items"]) else ("🏁 Завершить", f"f:{sid}")
    await show(c, f"{esc(qr['text'])}\n\n{fb}", kb([nxt]))


@r.callback_query(F.data.startswith("n:"))
async def cb_next(c: CallbackQuery):
    s = await get_session(int(c.data[2:]))
    if not s or s["user_id"] != c.from_user.id or s["finished"]:
        return await c.answer("Сессия завершена")
    await c.answer()
    if s["deadline"] and now() > s["deadline"]:
        return await end_session(c, s["id"])
    await show_session(c, s)


@r.callback_query(F.data.startswith("f:"))
async def cb_finish(c: CallbackQuery):
    s = await get_session(int(c.data[2:]))
    if not s or s["user_id"] != c.from_user.id:
        return await c.answer()
    await c.answer()
    await end_session(c, s["id"])


# ───────────────────────────── Экраны ─────────────────────────────
def main_kb():
    pairs = [("📖 Обучение", "m:learn"), ("⚔️ Битва знаний", "m:battle"), ("📅 Задание дня", "m:daily"),
             ("🏆 Рейтинг", "m:rating"), ("🃏 Карточки", "m:cards"), ("🛡 Кланы", "m:clans"),
             ("📊 Моя статистика", "m:stats"), ("👤 Мой профиль", "m:profile")]
    return kb(*grid(pairs, 2), [("👑 Premium — открыть дополнительные возможности", "m:premium")])


def grade_kb(prefix):
    return kb(*grid([(str(g), f"{prefix}:{g}") for g in range(5, 12)], 4))


async def scr_home(t):
    u = await get_user(t.from_user.id)
    lv = level_of(u["xp"])
    await show(t, f"🎓 <b>STUDYVERSE</b> — твоя вселенная знаний\n\n{u['theme']} {esc(u['name'])} · {u['grade']} класс\n"
                  f"Уровень {lv} · {u['xp']} XP · 🔥 серия: {u['streak']} дн.\n\nВыбери раздел:", main_kb())


async def scr_learn(t):
    empty = not (await q1("SELECT COUNT(*) c FROM topics WHERE lang=?", (CUR_LANG.get(),)))["c"]
    await show(t, ("📭 На выбранном языке пока нет учебных материалов. Загляни позже!\n\n" if empty else "")
               + "📖 <b>Обучение</b>\nВыбери направление:", kb(
        *grid([(v, f"cat:{k}") for k, v in CATS.items()], 1),
        [("📝 Контрольная", "m:exam"), ("📚 Библиотека", "m:lib")],
        [("🎯 Слабые темы", "weak:show"), ("⭐ Доп. режимы", "m:extra")],
        [("🛠 Конструктор тестов", "m:builder"), ("🏫 Сменить класс", "m:grade")], BACK))


async def subj_buttons(prefix, cat=None, grade=0):
    rows = await q("SELECT * FROM subjects" + (" WHERE category=?" if cat else "") + " ORDER BY id", (cat,) if cat else ())
    return grid([(f"{s['emoji']} {s['name']}", f"{prefix}:{s['id']}" + (f":{grade}" if grade else "")) for s in rows], 2)


@r.callback_query(F.data.startswith("cat:"))
async def cb_cat(c: CallbackQuery):
    await c.answer()
    u = await get_user(c.from_user.id)
    cat = c.data[4:]
    await show(c, f"<b>{CATS.get(cat, '')}</b>\nВыбери предмет ({u['grade']} класс):",
               kb(*await subj_buttons("sub", cat, u["grade"]), [("⬅️ Назад", "m:learn")]))


@r.callback_query(F.data.startswith("sub:"))
async def cb_subject(c: CallbackQuery):
    await c.answer()
    _, sid, g = c.data.split(":")
    sid, g = int(sid), int(g)
    s = await q1("SELECT * FROM subjects WHERE id=?", (sid,))
    tops = await q("SELECT t.id, t.name, (SELECT COUNT(*) FROM questions q WHERE q.topic_id=t.id AND q.active=1) n "
                   "FROM topics t WHERE t.subject_id=? AND t.grade=? AND t.lang=? ORDER BY t.id", (sid, g, CUR_LANG.get()))
    text = f"{s['emoji']} <b>{esc(sn(s['name']))}</b> · {g} класс" + "\n"
    text += "Выбери тему:" if tops else "Для этого класса тем пока нет."
    gr = [(f"•{x}•" if x == g else str(x), f"sub:{sid}:{x}") for x in range(5, 12)]
    await show(c, text, kb(*grid([(f"{x['name']} ({x['n']})", f"top:{x['id']}") for x in tops], 1),
                           [("🎲 Тест по всему предмету", f"gos:{sid}:{g}")], gr,
                           [("⬅️ Назад", f"cat:{s['category']}")]))


def test_label(n, lang):
    """Подпись кнопки теста с реальным числом вопросов (не больше 10) и верным склонением."""
    one, few = n % 10 == 1 and n % 100 != 11, 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14
    if lang == "en":
        return f"🧪 Test ({n} question{'' if n == 1 else 's'})"
    if lang == "uk":
        return f"🧪 Тест ({n} {'питання' if one or few else 'питань'})"
    return f"🧪 Тест ({n} {'вопрос' if one else 'вопроса' if few else 'вопросов'})"


@r.callback_query(F.data.startswith("top:"))
async def cb_topic(c: CallbackQuery):
    await c.answer()
    t = await q1("SELECT t.*, s.name sname FROM topics t JOIN subjects s ON s.id=t.subject_id WHERE t.id=?",
                 (int(c.data[4:]),))
    n = min(10, (await q1("SELECT COUNT(*) c FROM questions WHERE topic_id=? AND active=1 AND only_ch=0", (t["id"],)))["c"])
    rows = [[(test_label(n, CUR_LANG.get()), f"go:{t['id']}")]] if n else []
    await show(c, f"📌 <b>{esc(t['name'])}</b>\n{esc(sn(t['sname']))} · {t['grade']} класс",
               kb(*rows, [("📇 Карточки по теме", f"cc:{t['id']}")],
                  [("⬅️ К темам", f"sub:{t['subject_id']}:{t['grade']}")]))


@r.callback_query(F.data.startswith("go:"))
async def cb_go(c: CallbackQuery):
    await c.answer()
    tid = int(c.data[3:])
    await start_session(c, c.from_user.id, "test", await pick(10, topic_id=tid), {"retry": f"go:{tid}"})


@r.callback_query(F.data.startswith("gos:"))
async def cb_gos(c: CallbackQuery):
    await c.answer()
    _, sid, g = c.data.split(":")
    await start_session(c, c.from_user.id, "test", await pick(10, subject_id=int(sid), grade=int(g)),
                        {"retry": c.data})


# --- Контрольная ---
@r.callback_query(F.data == "m:exam")
async def scr_exam(c):
    await c.answer()
    await show(c, "📝 <b>Подготовка к контрольной</b>\nВыбери предмет:", kb(*await subj_buttons("ex2"), [("⬅️ Назад", "m:learn")]))


@r.callback_query(F.data.startswith("ex2:"))
async def cb_ex2(c: CallbackQuery):
    await c.answer()
    u = await get_user(c.from_user.id)
    sid = int(c.data[4:])
    tops = await q("SELECT id, name FROM topics WHERE subject_id=? AND grade=? AND lang=?", (sid, u["grade"], CUR_LANG.get()))
    await show(c, f"Выбери тему ({u['grade']} класс):",
               kb([("🎲 Все темы", f"ex3:{sid}:0")], *grid([(x["name"], f"ex3:{sid}:{x['id']}") for x in tops], 1),
                  [("⬅️ Назад", "m:exam")]))


@r.callback_query(F.data.startswith("ex3:"))
async def cb_ex3(c: CallbackQuery):
    await c.answer()
    _, sid, tid = c.data.split(":")
    await show(c, "Выбери сложность:", kb(
        [("🟢 Лёгкая", f"ex4:{sid}:{tid}:1"), ("🟡 Средняя", f"ex4:{sid}:{tid}:2")],
        [("🔴 Сложная", f"ex4:{sid}:{tid}:3"), ("🎲 Смешанная", f"ex4:{sid}:{tid}:0")], [("⬅️ Назад", f"ex2:{sid}")]))


@r.callback_query(F.data.startswith("ex4:"))
async def cb_ex4(c: CallbackQuery):
    await c.answer()
    sid, tid, d = map(int, c.data.split(":")[1:])
    u = await get_user(c.from_user.id)
    ids = await pick(15, topic_id=tid, subject_id=sid, grade=0 if tid else u["grade"], difficulty=d)
    per = {1: 70, 2: 55, 3: 45, 0: 55}[d]
    await start_session(c, u["id"], "exam", ids, {"retry": c.data}, secs=per * len(ids))


# --- Слабые темы и доп. режимы ---
async def weak_topics(uid, limit=5):
    return await q("SELECT t.id, t.name, s.name sname, t.grade, COUNT(*) n, SUM(a.ok) ok FROM answers a "
                   "JOIN topics t ON t.id=a.topic_id JOIN subjects s ON s.id=t.subject_id WHERE a.user_id=? AND t.lang=? AND t.grade>0 "
                   "GROUP BY t.id HAVING n>=3 AND 1.0*ok/n<0.75 ORDER BY 1.0*ok/n LIMIT ?", (uid, CUR_LANG.get(), limit))


@r.callback_query(F.data == "weak:show")
async def cb_weak(c: CallbackQuery):
    await c.answer()
    w = await weak_topics(c.from_user.id)
    if not w:
        return await show(c, "🎯 <b>Слабые темы</b>\n\nПока слабых тем нет: либо ты отвечаешь отлично, либо данных мало "
                             "(нужно хотя бы 3 ответа по теме).", kb([("⬅️ Назад", "m:learn")]))
    text = "🎯 <b>Твои слабые темы</b>\n\n" + "\n".join(
        f"• {esc(sn(x['sname']))} · {esc(x['name'])} ({x['grade']} кл.) — {round(100 * x['ok'] / x['n'])}%" for x in w)
    await show(c, text, kb([("💪 Тренировать слабые темы", "weak:go")], [("⬅️ Назад", "m:learn")]))


@r.callback_query(F.data == "weak:go")
async def cb_weak_go(c: CallbackQuery):
    await c.answer()
    w = await weak_topics(c.from_user.id)
    await start_session(c, c.from_user.id, "train", await pick(10, topic_ids=[x["id"] for x in w]) if w else [],
                        {"retry": "weak:go"})


async def scr_extra(t):
    await show(t, "⭐ <b>Дополнительные режимы</b> (Premium)\n\n🏃 Марафон — 30 вопросов подряд\n"
                  "🔧 Работа над ошибками — вопросы, на которых ты ошибался\n"
                  "🧩 Персональная подборка — вопросы из твоих слабых тем",
               kb([("🏃 Марафон", "x:marathon")], [("🔧 Работа над ошибками", "x:mistakes")],
                  [("🧩 Персональная подборка", "x:pick")], [("⬅️ Назад", "m:learn")]))


@r.callback_query(F.data.startswith("x:"))
async def cb_extra(c: CallbackQuery):
    u = await get_user(c.from_user.id)
    if not is_premium(u):
        await c.answer()
        return await premium_wall(c)
    await c.answer()
    mode = c.data[2:]
    if mode == "marathon":
        ids = await pick(30, grade=u["grade"]) or await pick(30)
        return await start_session(c, u["id"], "marathon", ids, {"retry": c.data})
    if mode == "mistakes":
        rows = await q("SELECT DISTINCT a.question_id id FROM answers a JOIN questions qq ON qq.id=a.question_id "
                       "JOIN topics tt ON tt.id=qq.topic_id AND tt.lang=? "
                       "WHERE a.user_id=? AND a.ok=0 AND qq.active=1 ORDER BY RANDOM() LIMIT 15", (CUR_LANG.get(), u["id"]))
        if not rows:
            return await show(c, "🎉 Ошибок для разбора пока нет!", kb([("⬅️ Назад", "m:extra")]))
        return await start_session(c, u["id"], "mistakes", [x["id"] for x in rows], {"retry": c.data})
    w = await weak_topics(u["id"], 5)
    if not w:
        return await show(c, "Пока недостаточно данных для подборки — пройди несколько тестов.", kb([("⬅️ Назад", "m:extra")]))
    await start_session(c, u["id"], "train", await pick(15, topic_ids=[x["id"] for x in w]), {"retry": c.data})


async def premium_wall(t):
    await show(t, "👑 Эта функция доступна в <b>STUDYVERSE Premium</b>.", kb([("👑 Узнать о Premium", "m:premium")], BACK))


# --- Смена класса и регистрация ---
@r.callback_query(F.data == "m:grade")
async def scr_grade(c):
    await c.answer()
    await show(c, "Выбери свой класс:", grade_kb("g"))


@r.callback_query(F.data.startswith("g:"))
async def cb_grade(c: CallbackQuery, state: FSMContext):
    await c.answer()
    u = await get_user(c.from_user.id)
    first = u["grade"] is None
    await ex("UPDATE users SET grade=? WHERE id=?", (int(c.data[2:]), c.from_user.id))
    data = await state.get_data()
    await state.clear()
    if first and data.get("payload") and await handle_payload(c.from_user.id, data["payload"]):
        return
    await scr_home(c)


# --- Библиотека материалов ---
@r.callback_query(F.data == "m:lib")
async def scr_lib(c):
    await c.answer()
    await show(c, "📚 <b>Библиотека материалов</b>\nВыбери предмет:", kb(*await subj_buttons("lib"), BACK))


@r.callback_query(F.data.startswith("lib:"))
async def cb_lib(c: CallbackQuery):
    await c.answer()
    sid = int(c.data[4:])
    rows = await q("SELECT id,title,grade FROM materials WHERE subject_id=? AND lang=? ORDER BY grade,id", (sid, CUR_LANG.get()))
    await show(c, "Материалы:" if rows else "По этому предмету материалов пока нет.",
               kb(*grid([(f"{x['grade']} кл. · {x['title']}", f"mat:{x['id']}") for x in rows], 1), [("⬅️ Назад", "m:lib")]))


@r.callback_query(F.data.startswith("mat:"))
async def cb_mat(c: CallbackQuery):
    await c.answer()
    m = await q1("SELECT * FROM materials WHERE id=?", (int(c.data[4:]),))
    await show(c, f"📄 <b>{esc(m['title'])}</b>\n\n{esc(m['text'])}", kb([("⬅️ Назад", f"lib:{m['subject_id']}")]))


# ───────────────────────────── Карточки ─────────────────────────────
async def scr_cards(t):
    uid = t.from_user.id
    due = (await q1("SELECT COUNT(*) c FROM user_cards WHERE user_id=? AND due<=?", (uid, now())))["c"]
    await show(t, f"🃏 <b>Карточки</b>\nФормулы, даты, термины и правила.\n\n🔁 К повторению сейчас: <b>{due}</b>\n"
                  "Забытые карточки возвращаются чаще, выученные — реже.",
               kb([("▶️ Начать / повторить", "cc:0")], [("📚 Библиотека материалов", "m:lib")], BACK))


@r.callback_query(F.data.startswith("cc:"))
async def cb_card_next(c: CallbackQuery):
    await c.answer()
    await card_next(c, int(c.data[3:]))


async def card_next(c, tid):
    uid = c.from_user.id
    u = await get_user(uid)
    topic_sql = " AND c.topic_id=?" if tid else ""
    targs = (tid,) if tid else ()
    lang = CUR_LANG.get()
    card = await q1("SELECT c.* FROM cards c JOIN topics tl ON tl.id=c.topic_id AND tl.lang=? "
                    "JOIN user_cards uc ON uc.card_id=c.id AND uc.user_id=? "
                    f"WHERE uc.due<=?{topic_sql} ORDER BY uc.due LIMIT 1", (lang, uid, now()) + targs)
    if not card and tid:
        card = await q1("SELECT c.* FROM cards c LEFT JOIN user_cards uc ON uc.card_id=c.id AND uc.user_id=? "
                        "WHERE uc.card_id IS NULL AND c.topic_id=? ORDER BY RANDOM() LIMIT 1", (uid, tid))
    if not card and not tid:
        card = await q1("SELECT c.* FROM cards c JOIN topics t ON t.id=c.topic_id AND t.grade=? AND t.lang=? LEFT JOIN user_cards uc "
                        "ON uc.card_id=c.id AND uc.user_id=? WHERE uc.card_id IS NULL ORDER BY RANDOM() LIMIT 1", (u["grade"], lang, uid))
        card = card or await q1("SELECT c.* FROM cards c JOIN topics tl ON tl.id=c.topic_id AND tl.lang=? "
                                "LEFT JOIN user_cards uc ON uc.card_id=c.id AND uc.user_id=? "
                                "WHERE uc.card_id IS NULL ORDER BY RANDOM() LIMIT 1", (lang, uid))
    if not card:
        return await show(c, "✅ Все карточки пока повторены. Возвращайся позже!", kb([("⬅️ К карточкам", "m:cards")]))
    await show(c, f"🃏 <b>Карточка</b>\n\n{esc(card['front'])}", kb([("👁 Показать ответ", f"cs:{card['id']}:{tid}")],
                                                                    [("⏹ Закончить", "m:cards")]))


@r.callback_query(F.data.startswith("cs:"))
async def cb_card_show(c: CallbackQuery):
    await c.answer()
    _, cid, tid = c.data.split(":")
    card = await q1("SELECT * FROM cards WHERE id=?", (int(cid),))
    await show(c, f"🃏 <b>{esc(card['front'])}</b>\n\n➡️ {esc(card['back'])}",
               kb([("✅ Знаю", f"ck:{cid}:{tid}:1"), ("❌ Забыл", f"ck:{cid}:{tid}:0")]))


@r.callback_query(F.data.startswith("ck:"))
async def cb_card_know(c: CallbackQuery):
    _, cid, tid, know = c.data.split(":")
    uid = c.from_user.id
    row = await q1("SELECT box FROM user_cards WHERE user_id=? AND card_id=?", (uid, int(cid)))
    box = min((row["box"] if row else 0) + 1, 6) if know == "1" else 0
    await ex("INSERT OR REPLACE INTO user_cards VALUES(?,?,?,?)", (uid, int(cid), box, now() + LEITNER_DAYS[box] * 86400))
    await c.answer()
    await card_next(c, int(tid))


# ───────────────────────────── Профиль и статистика ─────────────────────────────
async def scr_profile(t):
    uid = t.from_user.id
    u = await get_user(uid)
    lv = level_of(u["xp"])
    fl, nx = lvl_floor(lv), lvl_next(lv)
    acc = round(100 * u["correct_total"] / u["answered_total"]) if u["answered_total"] else 0
    ach = await q("SELECT key FROM achievements WHERE user_id=? ORDER BY ts DESC", (uid,))
    clan = await q1("SELECT name FROM clans WHERE id=?", (u["clan_id"],)) if u["clan_id"] else None
    prem = f"👑 Premium до {datetime.fromtimestamp(u['premium_until'], tz()).strftime('%d.%m.%Y')}" if is_premium(u) else "Free"
    last = " · ".join(f"{ACH[a['key']][0]} {ACH[a['key']][1]}" for a in ach[:3]) or "пока нет"
    text = (f"{u['theme']} <b>{esc(u['name'])}</b>\nУровень {lv} · {title_of(lv)} · {league_of(lv)}\n"
            f"{prem} · {u['grade']} класс" + (f" · 🛡 {esc(clan['name'])}" if clan else "") + "\n\n"
            f"Опыт: {u['xp']} / {nx} XP\n{bar((u['xp'] - fl) / (nx - fl))}\n\n"
            f"📝 Тестов: <b>{u['tests_done']}</b>   🎯 Точность: <b>{acc}%</b>   🏅 Достижений: <b>{len(ach)}/{len(ACH)}</b>\n"
            f"🔥 Серия: <b>{u['streak']}</b> дн.   ⚡ Побед: <b>{u['wins']}</b>\n\n"
            f"<b>Последние достижения:</b>\n{last}")
    fact = "🔔 Факт дня: вкл" if u["fact_on"] else "🔕 Факт дня: выкл"
    await show(t, text, kb([("🏅 Все достижения", "ach:all")], [(fact, "fact:toggle"), ("🎨 Оформление", "theme:menu")],
                           [("🌐 Язык обучения", "lg:menu")], BACK))


@r.callback_query(F.data == "ach:all")
async def cb_ach(c: CallbackQuery):
    await c.answer()
    have = {a["key"] for a in await q("SELECT key FROM achievements WHERE user_id=?", (c.from_user.id,))}
    await show(c, "🏅 <b>Достижения</b>\n\n" + "\n".join(
        f"{'✅' if k in have else '🔒'} {v[0]} {v[1]}" for k, v in ACH.items()), kb([("⬅️ Профиль", "m:profile")]))


@r.callback_query(F.data == "fact:toggle")
async def cb_fact_toggle(c: CallbackQuery):
    await c.answer()
    await ex("UPDATE users SET fact_on=1-fact_on WHERE id=?", (c.from_user.id,))
    await scr_profile(c)


@r.callback_query(F.data == "theme:menu")
async def cb_theme_menu(c: CallbackQuery):
    await c.answer()
    u = await get_user(c.from_user.id)
    if not is_premium(u):
        return await premium_wall(c)
    await show(c, "🎨 <b>Оформление профиля</b>\nВыбери значок:", kb(*grid([(x, f"theme:{x}") for x in THEMES], 4), [("⬅️ Профиль", "m:profile")]))


@r.callback_query(F.data.startswith("theme:") & (F.data != "theme:menu"))
async def cb_theme(c: CallbackQuery):
    await c.answer()
    u = await get_user(c.from_user.id)
    if is_premium(u) and c.data[6:] in THEMES:
        await ex("UPDATE users SET theme=? WHERE id=?", (c.data[6:], u["id"]))
    await scr_profile(c)


async def scr_stats(t):
    uid = t.from_user.id
    u = await get_user(uid)
    acc = round(100 * u["correct_total"] / u["answered_total"]) if u["answered_total"] else 0
    w = await weak_topics(uid, 3)
    text = (f"📊 <b>Моя статистика</b>\n\nТестов: {u['tests_done']}\nОтветов: {u['answered_total']} "
            f"(верных {u['correct_total']})\nТочность: {acc}%\nXP: {u['xp']} · за неделю: {u['weekly_xp']}\n"
            f"Серия: {u['streak']} дн.")
    if w:
        text += "\n\n🎯 <b>Слабые темы:</b>\n" + "\n".join(f"• {esc(x['name'])} — {round(100 * x['ok'] / x['n'])}%" for x in w)
    lock = "" if is_premium(u) else " ⭐"
    await show(t, text, kb([("🎯 Слабые темы", "weak:show")], [(f"📈 Аналитика по предметам{lock}", "st:subj")],
                           [(f"📜 История результатов{lock}", "st:hist")], BACK))


@r.callback_query(F.data.startswith("st:"))
async def cb_st(c: CallbackQuery):
    await c.answer()
    u = await get_user(c.from_user.id)
    if not is_premium(u):
        if c.data == "st:hist":     # в Free доступна краткая история (5 записей)
            return await show_history(c, u, 5, True)
        return await premium_wall(c)
    if c.data == "st:hist":
        return await show_history(c, u, 25, False)
    rows = await q("SELECT s.name, COUNT(*) n, SUM(a.ok) ok FROM answers a JOIN topics t ON t.id=a.topic_id "
                   "JOIN subjects s ON s.id=t.subject_id WHERE a.user_id=? GROUP BY s.id ORDER BY n DESC", (u["id"],))
    days = await q("SELECT strftime('%d.%m', ts, 'unixepoch') d, COUNT(*) n, SUM(ok) ok FROM answers WHERE user_id=? "
                   "AND ts>? GROUP BY d ORDER BY MIN(ts)", (u["id"], now() - 7 * 86400))
    text = "📈 <b>Подробная аналитика</b>\n\n<b>По предметам:</b>\n"
    text += "\n".join(f"{esc(sn(x['name']))}: {bar(x['ok'] / x['n'], 8)} {round(100 * x['ok'] / x['n'])}% ({x['n']})" for x in rows) or "нет данных"
    text += "\n\n<b>Последние 7 дней:</b>\n" + ("\n".join(f"{d['d']}: {d['ok']}/{d['n']} верно" for d in days) or "нет данных")
    await show(c, text, kb([("⬅️ Статистика", "m:stats")]))


async def show_history(c, u, limit, teaser):
    rows = await q("SELECT mode, correct, items, started FROM sessions WHERE user_id=? AND finished=1 AND mode!='custom' "
                   "ORDER BY id DESC LIMIT ?", (u["id"], limit))
    text = "📜 <b>История результатов</b>\n\n" + ("\n".join(
        f"{datetime.fromtimestamp(x['started'], tz()).strftime('%d.%m %H:%M')} · {MODE_NAMES.get(x['mode'], x['mode'])}: "
        f"{x['correct']}/{len(json.loads(x['items']))}" for x in rows) or "пока пусто")
    if teaser:
        text += "\n\n⭐ В Premium — расширенная история (25 последних результатов)."
    await show(c, text, kb([("⬅️ Статистика", "m:stats")]))


# ───────────────────────────── Рейтинг ─────────────────────────────
async def scr_rating(t, mode="w"):
    uid = t.from_user.id
    u = await get_user(uid)
    col = "weekly_xp" if mode in ("w", "l") else "xp"
    where, args = "banned=0", []
    title = {"w": "за неделю", "a": "за всё время", "l": "в моей лиге"}[mode]
    if mode == "l":
        lv = level_of(u["xp"])
        starts = [s for s, _ in LEAGUES]
        lo = max(s for s in starts if s <= lv)
        nxt = [s for s in starts if s > lv]
        where += " AND xp>=?"; args.append(lvl_floor(lo))
        if nxt:
            where += " AND xp<?"; args.append(lvl_floor(nxt[0]))
        title += f" ({league_of(lv)})"
    rows = await q(f"SELECT id,name,theme,{col} v FROM users WHERE {where} AND {col}>0 ORDER BY {col} DESC LIMIT 10", args)
    medals = ["🥇", "🥈", "🥉"] + ["▫️"] * 7
    text = f"🏆 <b>Рейтинг {title}</b>\n\n" + ("\n".join(
        f"{medals[i]} {i + 1}. {x['theme']} {esc(x['name'][:20])} — {x['v']} XP" + (" ← ты" if x["id"] == uid else "")
        for i, x in enumerate(rows)) or "Пока никого. Стань первым!")
    place = (await q1(f"SELECT COUNT(*)+1 p FROM users WHERE {where} AND {col}>?", args + [u[col]]))["p"]
    text += f"\n\nТвоё место: <b>{place}</b> ({u[col]} XP)\n<i>Недельный рейтинг обновляется каждый понедельник.</i>"
    await show(t, text, kb([("📅 Неделя", "r:w"), ("🌍 Всё время", "r:a"), ("🏅 Лига", "r:l")], BACK))


@r.callback_query(F.data.startswith("r:"))
async def cb_rating(c: CallbackQuery):
    await c.answer()
    await scr_rating(c, c.data[2:])


# ───────────────────────────── Задание дня / недельный челлендж ─────────────────────────────
def pl(period):
    return f"{period}:{CUR_LANG.get()}"


async def challenge_items(kind, period, n):
    row = await q1("SELECT items FROM challenge_items WHERE kind=? AND period=?", (kind, period))
    if row:
        return json.loads(row["items"])
    ids = [x["id"] for x in await q("SELECT qq.id FROM questions qq JOIN topics t ON t.id=qq.topic_id "
                                    "WHERE qq.active=1 AND qq.only_ch=0 AND t.lang=? ORDER BY qq.id", (period.rsplit(":", 1)[-1],))]
    items = random.Random(f"{kind}{period}").sample(ids, min(n, len(ids)))
    if items:
        await ex("INSERT OR IGNORE INTO challenge_items VALUES(?,?,?)", (kind, period, json.dumps(items)))
    return items


async def scr_daily(t):
    uid = t.from_user.id

    async def st(kind, period):
        r_ = await q1("SELECT score,total FROM challenges WHERE user_id=? AND kind=? AND period=?", (uid, kind, pl(period)))
        if not r_:
            return "не пройдено"
        return "в процессе / не завершено" if r_["score"] < 0 else f"результат {r_['score']}/{r_['total']}"
    text = (f"📅 <b>Испытание дня</b> ({today()})\n5 вопросов, одинаковых для всех. Награда: +{XP_DAILY} XP\n"
            f"Статус: {await st('daily', today())}\n\n"
            f"🏆 <b>Недельный челлендж</b> ({week_key()})\n15 вопросов. Награда: +{XP_WEEKLY} XP\n"
            f"Статус: {await st('weekly', week_key())}")
    await show(t, text, kb([("▶️ Испытание дня", "ch:daily")], [("▶️ Недельный челлендж", "ch:weekly")],
                           [("🏅 Топ дня", "cht:daily"), ("🏅 Топ недели", "cht:weekly")], BACK))


@r.callback_query(F.data.startswith("ch:"))
async def cb_challenge(c: CallbackQuery):
    await c.answer()
    kind = c.data[3:]
    uid = c.from_user.id
    period = pl(today() if kind == "daily" else week_key())
    items = await challenge_items(kind, period, 5 if kind == "daily" else 15)
    if not items:
        return await show(c, "Пока нет вопросов для задания.", kb(BACK))
    ins = await ex("INSERT OR IGNORE INTO challenges VALUES(?,?,?,-1,?,0,0)", (uid, kind, period, len(items)))
    if not ins.rowcount:
        row = await q1("SELECT * FROM challenges WHERE user_id=? AND kind=? AND period=?", (uid, kind, period))
        s = await get_session(row["sid"]) if row["sid"] else None
        if s and not s["finished"]:
            return await show_session(c, s)
        return await show(c, "✅ Ты уже проходил это задание. Следующее — в новом периоде!", kb([("⬅️ Назад", "m:daily")]))
    sid = await new_session(uid, kind, items, {"period": period})
    await ex("UPDATE challenges SET sid=? WHERE user_id=? AND kind=? AND period=?", (sid, uid, kind, period))
    await show_session(c, await get_session(sid))


@r.callback_query(F.data.startswith("cht:"))
async def cb_challenge_top(c: CallbackQuery):
    await c.answer()
    kind = c.data[4:]
    period = pl(today() if kind == "daily" else week_key())
    rows = await q("SELECT u.name, u.theme, ch.score, ch.total, ch.secs FROM challenges ch JOIN users u ON u.id=ch.user_id "
                   "WHERE ch.kind=? AND ch.period=? AND ch.score>=0 ORDER BY ch.score DESC, ch.secs ASC LIMIT 10", (kind, period))
    text = f"🏅 <b>Топ {'дня' if kind == 'daily' else 'недели'}</b>\n\n" + ("\n".join(
        f"{i + 1}. {x['theme']} {esc(x['name'][:20])} — {x['score']}/{x['total']} · {x['secs']} c" for i, x in enumerate(rows))
        or "Пока никто не прошёл.")
    await show(c, text, kb([("⬅️ Назад", "m:daily")]))


# ───────────────────────────── Битвы и турниры ─────────────────────────────
async def scr_battle(t):
    await show(t, "⚔️ <b>Битва знаний</b>\nДва игрока отвечают на одинаковые вопросы. Побеждает тот, кто набрал больше "
                  f"баллов (при равенстве — тот, кто быстрее). Победа: +{XP_BATTLE} XP.",
               kb([("🎲 Найти соперника", "b:find")], [("👥 Позвать друга", "b:inv")], [("🏟 Турниры", "tr:list")], BACK))


async def battle_play(c, uid, bid):
    b = await q1("SELECT * FROM battles WHERE id=?", (bid,))
    side = 1 if b and b["p1"] == uid else 2 if b and b["p2"] == uid else 0
    if not side:
        return await show(c, "Эта битва тебе недоступна.", kb(BACK))
    if b[f"done{side}"]:
        return await show(c, "Ты уже сыграл эту битву. Результат придёт, когда соперник закончит.", kb(BACK))
    if b[f"sid{side}"]:
        s = await get_session(b[f"sid{side}"])
        if s and not s["finished"]:
            return await show_session(c, s)
    sid = await new_session(uid, "battle", json.loads(b["items"]), {"bid": bid, "side": side})
    await ex(f"UPDATE battles SET sid{side}=? WHERE id=?", (sid, bid))
    await show_session(c, await get_session(sid))


@r.callback_query(F.data == "b:find")
async def cb_bfind(c: CallbackQuery):
    await c.answer()
    uid = c.from_user.id
    u = await get_user(uid)
    row = await q1("SELECT id FROM battles WHERE status='wait' AND p2 IS NULL AND p1!=? AND created>? AND lang=? ORDER BY id LIMIT 1",
                   (uid, now() - 86400, CUR_LANG.get()))
    if row and (await ex("UPDATE battles SET p2=?, status='play' WHERE id=? AND p2 IS NULL", (uid, row["id"]))).rowcount:
        return await battle_play(c, uid, row["id"])
    ids = await pick(7, grade=u["grade"]) or await pick(7)
    if len(ids) < 3:
        return await show(c, "Пока слишком мало вопросов для битвы.", kb(BACK))
    cur = await ex("INSERT INTO battles(p1,items,status,created,lang) VALUES(?,?,?,?,?)", (uid, json.dumps(ids), "wait", now(), CUR_LANG.get()))
    await battle_play(c, uid, cur.lastrowid)


@r.callback_query(F.data == "b:inv")
async def cb_binv(c: CallbackQuery):
    await c.answer()
    uid = c.from_user.id
    u = await get_user(uid)
    ids = await pick(7, grade=u["grade"]) or await pick(7)
    if len(ids) < 3:
        return await show(c, "Пока слишком мало вопросов для битвы.", kb(BACK))
    cur = await ex("INSERT INTO battles(p1,items,status,created,lang) VALUES(?,?,?,?,?)", (uid, json.dumps(ids), "invite", now(), CUR_LANG.get()))
    link = f"https://t.me/{BOT_USERNAME}?start=b{cur.lastrowid}"
    await c.message.answer(f"👥 Отправь другу эту ссылку, чтобы он принял вызов:\n{link}")
    await battle_play(c, uid, cur.lastrowid)


@r.callback_query(F.data.startswith("b:play:"))
async def cb_bplay(c: CallbackQuery):
    await c.answer()
    await battle_play(c, c.from_user.id, int(c.data[7:]))


async def battle_done(bid, side, score, secs, uid):
    await ex(f"UPDATE battles SET s{side}=?, t{side}=?, done{side}=1 WHERE id=?", (score, secs, bid))
    b = await q1("SELECT * FROM battles WHERE id=?", (bid,))
    if not (b["done1"] and b["done2"]):
        return "⏳ Ждём, пока соперник пройдёт битву. Я пришлю результат."
    if (b["s1"], -b["t1"]) > (b["s2"], -b["t2"]):
        win = b["p1"]
    elif (b["s1"], -b["t1"]) < (b["s2"], -b["t2"]):
        win = b["p2"]
    else:
        win = 0
    await ex("UPDATE battles SET status='done', winner=?, fin_day=? WHERE id=?", (win, today(), bid))
    xp_note = ""
    if win:
        n = (await q1("SELECT COUNT(*) c FROM battles WHERE winner=? AND fin_day=?", (win, today())))["c"]
        if n <= MAX_BATTLE_XP_PER_DAY:
            await ex("UPDATE users SET wins=wins+1 WHERE id=?", (win,))
            await add_xp(win, XP_BATTLE)
            xp_note = f" +{XP_BATTLE} XP"
    names = {x["id"]: x["name"] for x in await q("SELECT id,name FROM users WHERE id IN (?,?)", (b["p1"], b["p2"]))}

    def text_for(me):
        opp = b["p2"] if me == b["p1"] else b["p1"]
        ms, os_ = (b["s1"], b["s2"]) if me == b["p1"] else (b["s2"], b["s1"])
        res = "🤝 Ничья!" if not win else ("🏆 <b>Победа!</b>" + xp_note if win == me else "😔 Поражение")
        return f"⚔️ <b>Битва завершена</b>\n{res}\nТы: {ms} · {esc(names.get(opp, 'Соперник'))}: {os_}"
    other = b["p2"] if uid == b["p1"] else b["p1"]
    await send(other, text_for(other), kb(BACK))
    return text_for(uid)


async def tr_list(t):
    rows = await q("SELECT * FROM tournaments WHERE status='open' AND end>? AND lang=? ORDER BY id DESC LIMIT 8", (now(), CUR_LANG.get()))
    await show(t, "🏟 <b>Турниры</b>\n" + ("Выбери турнир:" if rows else "Сейчас активных турниров нет."),
               kb(*grid([(f"🏟 {x['title']}", f"tr:{x['id']}") for x in rows], 1), [("⬅️ Назад", "m:battle")]))


@r.callback_query(F.data.startswith("tr:"))
async def cb_tr(c: CallbackQuery):
    await c.answer()
    arg = c.data[3:]
    if arg == "list":
        return await tr_list(c)
    tid = int(arg)
    t = await q1("SELECT * FROM tournaments WHERE id=?", (tid,))
    cnt = (await q1("SELECT COUNT(*) c FROM tournament_results WHERE tid=?", (tid,)))["c"]
    top = await q("SELECT u.name, r.score, r.secs FROM tournament_results r JOIN users u ON u.id=r.user_id "
                  "WHERE r.tid=? AND r.score>=0 ORDER BY r.score DESC, r.secs ASC LIMIT 10", (tid,))
    text = (f"🏟 <b>{esc(t['title'])}</b>\nДо: {datetime.fromtimestamp(t['end'], tz()).strftime('%d.%m %H:%M')}\n"
            f"Участники: {cnt}/{t['max_players']} · одна попытка, {len(json.loads(t['items']))} вопросов\n\n<b>Таблица:</b>\n"
            + ("\n".join(f"{i + 1}. {esc(x['name'][:20])} — {x['score']} · {x['secs']} c" for i, x in enumerate(top)) or "пока пусто"))
    await show(c, text, kb([("▶️ Участвовать", f"trp:{tid}")], [("⬅️ Назад", "tr:list")]))


@r.callback_query(F.data.startswith("trp:"))
async def cb_trp(c: CallbackQuery):
    await c.answer()
    tid, uid = int(c.data[4:]), c.from_user.id
    t = await q1("SELECT * FROM tournaments WHERE id=?", (tid,))
    if not t or t["status"] != "open" or t["end"] < now():
        return await show(c, "Турнир завершён.", kb([("⬅️ Назад", "tr:list")]))
    mine = await q1("SELECT * FROM tournament_results WHERE tid=? AND user_id=?", (tid, uid))
    if mine:
        s = await get_session(mine["sid"]) if mine["sid"] else None
        if s and not s["finished"]:
            return await show_session(c, s)
        return await show(c, "Ты уже участвовал в этом турнире.", kb([("⬅️ Назад", f"tr:{tid}")]))
    if (await q1("SELECT COUNT(*) c FROM tournament_results WHERE tid=?", (tid,)))["c"] >= t["max_players"]:
        return await show(c, "Все места в турнире заняты.", kb([("⬅️ Назад", "tr:list")]))
    await ex("INSERT INTO tournament_results VALUES(?,?,-1,0,0)", (tid, uid))
    sid = await new_session(uid, "tournament", json.loads(t["items"]), {"tid": tid})
    await ex("UPDATE tournament_results SET sid=? WHERE tid=? AND user_id=?", (sid, tid, uid))
    await show_session(c, await get_session(sid))


# ───────────────────────────── Кланы ─────────────────────────────
class ClanS(StatesGroup):
    name = State()
    code = State()


async def scr_clans(t):
    u = await get_user(t.from_user.id)
    if not u["clan_id"]:
        return await show(t, "🛡 <b>Кланы</b>\nСоздай команду с друзьями или одноклассниками — XP участников складывается.",
                          kb([("➕ Создать клан", "cl:new")], [("🔎 Топ кланов", "cl:top")], [("🔑 Вступить по коду", "cl:code")], BACK))
    c_ = await q1("SELECT * FROM clans WHERE id=?", (u["clan_id"],))
    mem = await q("SELECT name, xp FROM users WHERE clan_id=? ORDER BY xp DESC LIMIT 10", (c_["id"],))
    cnt = (await q1("SELECT COUNT(*) c FROM users WHERE clan_id=?", (c_["id"],)))["c"]
    await show(t, f"🛡 <b>{esc(c_['name'])}</b>\nУчастников: {cnt}/30 · XP клана: {c_['xp']}\nКод для приглашения: "
                  f"<code>{c_['code']}</code>\n\n<b>Лучшие:</b>\n" + "\n".join(f"• {esc(m['name'][:20])} — {m['xp']} XP" for m in mem),
               kb([("🔎 Топ кланов", "cl:top")], [("🚪 Покинуть клан", "cl:leave")], BACK))


@r.callback_query(F.data.startswith("cl:"))
async def cb_clan(c: CallbackQuery, state: FSMContext):
    await c.answer()
    act, uid = c.data[3:], c.from_user.id
    u = await get_user(uid)
    if act == "new":
        if u["clan_id"]:
            return await scr_clans(c)
        await state.set_state(ClanS.name)
        return await show(c, "Введи название клана (3–20 символов):", kb([("❌ Отмена", "m:clans")]))
    if act == "code":
        await state.set_state(ClanS.code)
        return await show(c, "Введи код клана:", kb([("❌ Отмена", "m:clans")]))
    if act == "top":
        rows = await q("SELECT c.id, c.name, c.xp, (SELECT COUNT(*) FROM users WHERE clan_id=c.id) n FROM clans c "
                       "ORDER BY c.xp DESC LIMIT 10")
        btns = [(f"➕ {x['name']} ({x['n']}/30)", f"cl:join{x['id']}") for x in rows] if not u["clan_id"] else []
        return await show(c, "🔎 <b>Топ кланов</b>\n\n" + ("\n".join(
            f"{i + 1}. {esc(x['name'])} — {x['xp']} XP · {x['n']} уч." for i, x in enumerate(rows)) or "Кланов пока нет."),
            kb(*grid(btns, 1), [("⬅️ Назад", "m:clans")]))
    if act.startswith("join"):
        return await clan_join(c, u, int(act[4:]))
    if act == "leave" and u["clan_id"]:
        await ex("UPDATE users SET clan_id=NULL WHERE id=?", (uid,))
        owner = await q1("SELECT id FROM clans WHERE owner=?", (uid,))
        if owner:
            nxt = await q1("SELECT id FROM users WHERE clan_id=? LIMIT 1", (u["clan_id"],))
            if nxt:
                await ex("UPDATE clans SET owner=? WHERE id=?", (nxt["id"], u["clan_id"]))
            else:
                await ex("DELETE FROM clans WHERE id=?", (u["clan_id"],))
    await scr_clans(c)


async def clan_join(t, u, cid):
    cl = await q1("SELECT * FROM clans WHERE id=?", (cid,))
    n = (await q1("SELECT COUNT(*) c FROM users WHERE clan_id=?", (cid,)))["c"] if cl else 0
    if not cl or n >= 30 or u["clan_id"]:
        return await show(t, "Не удалось вступить (клан не найден, заполнен, или ты уже в клане).", kb([("⬅️ Назад", "m:clans")]))
    await ex("UPDATE users SET clan_id=? WHERE id=?", (cid, u["id"]))
    note = await check_ach(u["id"])
    await show(t, f"✅ Ты вступил в клан <b>{esc(cl['name'])}</b>!{note}", kb([("🛡 Мой клан", "m:clans")]))


@r.message(ClanS.name)
async def clan_name(m: Message, state: FSMContext):
    name = (m.text or "").strip()
    if not 3 <= len(name) <= 20:
        return await m.answer("Название должно быть от 3 до 20 символов. Попробуй ещё раз:")
    code = "".join(random.choices(string.ascii_uppercase + string.digits, k=6))
    try:
        cur = await ex("INSERT INTO clans(name,owner,code) VALUES(?,?,?)", (name, m.from_user.id, code))
    except aiosqlite.IntegrityError:
        return await m.answer("Клан с таким названием уже есть. Придумай другое:")
    await state.clear()
    await ex("UPDATE users SET clan_id=? WHERE id=?", (cur.lastrowid, m.from_user.id))
    await m.answer(f"🛡 Клан <b>{esc(name)}</b> создан! Код для приглашения: <code>{code}</code>" + await check_ach(m.from_user.id),
                   reply_markup=kb([("🛡 Мой клан", "m:clans")]))


@r.message(ClanS.code)
async def clan_code(m: Message, state: FSMContext):
    cl = await q1("SELECT id FROM clans WHERE code=?", ((m.text or "").strip().upper(),))
    await state.clear()
    if not cl:
        return await m.answer("Клан с таким кодом не найден.", reply_markup=kb([("⬅️ Назад", "m:clans")]))
    await clan_join(m, await get_user(m.from_user.id), cl["id"])


# ───────────────────────────── Конструктор тестов ─────────────────────────────
class Build(StatesGroup):
    title = State()
    body = State()


async def scr_builder(t):
    uid = t.from_user.id
    rows = await q("SELECT id,title FROM custom_tests WHERE owner=? ORDER BY id DESC LIMIT 20", (uid,))
    await show(t, "🛠 <b>Конструктор тестов</b>\nСоздай свой тест и отправь его друзьям по ссылке.\n"
                  "Free: до 3 тестов по 10 вопросов · Premium ⭐: до 50 тестов по 50 вопросов.",
               kb([("➕ Создать тест", "bd:new")], *grid([(f"📄 {x['title']}", f"ct:{x['id']}") for x in rows], 1), [("⬅️ Назад", "m:learn")]))


@r.callback_query(F.data == "bd:new")
async def cb_bd_new(c: CallbackQuery, state: FSMContext):
    await c.answer()
    u = await get_user(c.from_user.id)
    have = (await q1("SELECT COUNT(*) c FROM custom_tests WHERE owner=?", (u["id"],)))["c"]
    if have >= (50 if is_premium(u) else 3):
        return await show(c, "Достигнут лимит тестов. Удали старый или оформи Premium.", kb([("⬅️ Назад", "m:builder")]))
    await state.set_state(Build.title)
    await show(c, "Введи название теста:", kb([("❌ Отмена", "m:builder")]))


@r.message(Build.title)
async def build_title(m: Message, state: FSMContext):
    title = (m.text or "").strip()[:40]
    if len(title) < 2:
        return await m.answer("Название слишком короткое. Попробуй ещё раз:")
    await state.update_data(title=title)
    await state.set_state(Build.body)
    await m.answer("Теперь пришли вопросы <b>одним сообщением</b>, каждый вопрос с новой строки:\n\n"
                   "<code>Вопрос | Правильный ответ | Неверный 1 | Неверный 2 | Неверный 3</code>\n\n"
                   "Неверных ответов может быть от 1 до 3. Пример:\n"
                   "<code>Столица Франции? | Париж | Рим | Берлин | Мадрид</code>")


def parse_custom(text):
    qs, errs = [], []
    for i, line in enumerate([x for x in text.splitlines() if x.strip()], 1):
        p = [x.strip() for x in line.split("|")]
        if len(p) < 3 or len(p) > 5 or not all(p):
            errs.append(f"строка {i}: нужно от 3 до 5 частей через |")
        else:
            qs.append(p)
    return qs, errs


@r.message(Build.body)
async def build_body(m: Message, state: FSMContext):
    u = await get_user(m.from_user.id)
    qs, errs = parse_custom(m.text or "")
    limit = 50 if is_premium(u) else 10
    if len(qs) > limit:
        errs.append(f"максимум вопросов в тесте: {limit}")
    if not qs or errs:
        return await m.answer("⚠️ Ошибки:\n" + "\n".join(errs or ["вопросы не найдены"]) + "\n\nИсправь и пришли ещё раз.")
    title = (await state.get_data())["title"]
    await state.clear()
    ids = []
    for p in qs:
        cur = await ex("INSERT INTO questions(topic_id,text,options,answer,active) VALUES(0,?,?,0,0)",
                       (p[0], json.dumps(p[1:], ensure_ascii=False)))
        ids.append(cur.lastrowid)
    cur = await ex("INSERT INTO custom_tests(owner,title,items,created) VALUES(?,?,?,?)", (u["id"], title, json.dumps(ids), now()))
    await m.answer(f"✅ Тест «{esc(title)}» создан ({len(ids)} вопросов).", reply_markup=kb([("📄 Открыть", f"ct:{cur.lastrowid}")], BACK))


@r.callback_query(F.data.startswith("ct:"))
async def cb_ct(c: CallbackQuery):
    await c.answer()
    t = await q1("SELECT * FROM custom_tests WHERE id=?", (int(c.data[3:]),))
    if not t:
        return await scr_builder(c)
    own = t["owner"] == c.from_user.id
    rows = [[("▶️ Пройти", f"ctp:{t['id']}")]]
    if own:
        rows += [[("🔗 Ссылка для друзей", f"cts:{t['id']}")], [("🗑 Удалить", f"ctd:{t['id']}")]]
    await show(c, f"📄 <b>{esc(t['title'])}</b>\nВопросов: {len(json.loads(t['items']))}", kb(*rows, [("⬅️ Назад", "m:builder")]))


@r.callback_query(F.data.startswith("cts:"))
async def cb_cts(c: CallbackQuery):
    await c.answer()
    await c.message.answer(f"🔗 Ссылка на тест:\nhttps://t.me/{BOT_USERNAME}?start=t{c.data[4:]}")


@r.callback_query(F.data.startswith("ctp:"))
async def cb_ctp(c: CallbackQuery):
    await c.answer()
    t = await q1("SELECT * FROM custom_tests WHERE id=?", (int(c.data[4:]),))
    if t:
        await start_session(c, c.from_user.id, "custom", json.loads(t["items"]), {"retry": c.data})


@r.callback_query(F.data.startswith("ctd:"))
async def cb_ctd(c: CallbackQuery):
    await c.answer()
    t = await q1("SELECT * FROM custom_tests WHERE id=? AND owner=?", (int(c.data[4:]), c.from_user.id))
    if t:
        ids = json.loads(t["items"])
        await ex(f"DELETE FROM questions WHERE topic_id=0 AND id IN ({','.join('?' * len(ids))})", ids)
        await ex("DELETE FROM custom_tests WHERE id=?", (t["id"],))
    await scr_builder(c)


# ───────────────────────────── Premium и Telegram Stars ─────────────────────────────
async def scr_premium(t):
    u = await get_user(t.from_user.id)
    status = (f"\n\n✅ Premium активен до <b>{datetime.fromtimestamp(u['premium_until'], tz()).strftime('%d.%m.%Y')}</b>"
              if is_premium(u) else "")
    await show(t, "👑 <b>STUDYVERSE Premium</b>\n\n<b>Free (0 ₴)</b> — все основные предметы, обычные тесты, ежедневные "
                  "задания, рейтинги, базовая статистика, карточки.\n\n<b>Premium</b>:\n• Подробная аналитика знаний\n"
                  "• Расширенная статистика по предметам\n• Дополнительные режимы (марафон, работа над ошибками)\n"
                  "• Персональные подборки повторения\n• Расширенный конструктор тестов\n• Оформление профиля\n"
                  f"• Расширенная история результатов\n\n⭐ 1 месяц — <b>{STARS_MONTH} Stars</b>\n⭐ 1 год — <b>{STARS_YEAR} Stars</b>"
                  f"{status}\n\nОплата проходит через Telegram Stars. Вопросы по оплате: /paysupport",
               kb([(f"⭐ 1 месяц — {STARS_MONTH}", "buy:month")], [(f"⭐ 1 год — {STARS_YEAR}", "buy:year")], BACK))


@r.callback_query(F.data.startswith("buy:"))
async def cb_buy(c: CallbackQuery):
    await c.answer()
    plan = c.data[4:]
    if plan not in PLANS:
        return
    days, stars, label = PLANS[plan]
    await BOT.send_invoice(chat_id=c.from_user.id, title=f"STUDYVERSE Premium — {label}",
                           description=f"Расширенный доступ к STUDYVERSE на {label}",
                           payload=f"prem:{plan}", provider_token="", currency="XTR",
                           prices=[LabeledPrice(label=f"Premium {label}", amount=stars)])


@r.pre_checkout_query()
async def pre_checkout(p: PreCheckoutQuery):
    plan = p.invoice_payload.split(":")[-1]
    ok = p.invoice_payload.startswith("prem:") and plan in PLANS and p.total_amount == PLANS[plan][1] and p.currency == "XTR"
    await p.answer(ok=ok, error_message=None if ok else "Неверные параметры платежа. Попробуй ещё раз.")


@r.message(F.successful_payment)
async def on_paid(m: Message):
    sp = m.successful_payment
    plan = sp.invoice_payload.split(":")[-1]
    if plan not in PLANS:
        return
    new = await ex("INSERT OR IGNORE INTO payments VALUES(?,?,?,?,?)",
                   (sp.telegram_payment_charge_id, m.from_user.id, plan, sp.total_amount, now()))
    if not new.rowcount:
        return
    u = await get_user(m.from_user.id)
    until = max(u["premium_until"], now()) + PLANS[plan][0] * 86400
    await ex("UPDATE users SET premium_until=? WHERE id=?", (until, u["id"]))
    await m.answer(f"🎉 Спасибо! Premium активен до <b>{datetime.fromtimestamp(until, tz()).strftime('%d.%m.%Y')}</b>.",
                   reply_markup=kb(BACK))
    mine = await q1("SELECT COUNT(*) n, COALESCE(SUM(stars),0) s FROM payments WHERE user_id=?", (u["id"],))
    allp = await q1("SELECT COUNT(*) n, COALESCE(SUM(stars),0) s FROM payments")
    uname = f"@{m.from_user.username}" if m.from_user.username else "без username"
    note = (f"💰 <b>Новая покупка Premium!</b>\n\n👤 {hx(m.from_user.full_name)} · {hx(uname)}\nID: <code>{u['id']}</code>\n"
            f"📦 Тариф: <b>{PLANS[plan][2]}</b>\n⭐ Сумма: <b>{sp.total_amount} Stars</b>\n"
            f"📅 Premium до: <b>{datetime.fromtimestamp(until, tz()).strftime('%d.%m.%Y')}</b>\n"
            f"🧾 Покупок у пользователя: {mine['n']} (на {mine['s']} ⭐)\n"
            f"💼 Всего по боту: {allp['n']} платежей, {allp['s']} ⭐\n\n<code>{hx(sp.telegram_payment_charge_id)}</code>")
    for a in ADMIN_IDS:
        await send(a, raw(note), kb([("👤 Профиль покупателя", f"ad:u:{u['id']}")]))


@r.message(Command("paysupport"))
async def cmd_paysupport(m: Message):
    await m.answer(f"По вопросам оплаты и возвратов Stars напиши {esc(sn(SUPPORT))} и укажи ID платежа. "
                   "Возврат оформляет администратор.")


# ───────────────────────────── Старт, команды, диплинки ─────────────────────────────
async def handle_payload(uid, payload):
    if payload.startswith("b") and payload[1:].isdigit():
        bid = int(payload[1:])
        b = await q1("SELECT * FROM battles WHERE id=?", (bid,))
        if not b or b["p2"] is not None or b["p1"] == uid or b["status"] not in ("invite", "wait"):
            await send(uid, "Эта битва недоступна.", kb(BACK))
            return True
        if (await ex("UPDATE battles SET p2=?, status='play' WHERE id=? AND p2 IS NULL", (uid, bid))).rowcount:
            await send(uid, "⚔️ Тебя вызвали на битву знаний!", kb([("▶️ Играть", f"b:play:{bid}")]))
        return True
    if payload.startswith("t") and payload[1:].isdigit():
        t = await q1("SELECT * FROM custom_tests WHERE id=?", (int(payload[1:]),))
        if t:
            await send(uid, f"📄 Тест «{esc(t['title'])}» ({len(json.loads(t['items']))} вопросов)", kb([("▶️ Пройти", f"ctp:{t['id']}")], BACK))
            return True
    return False


LANG_PICK = ("🌐 <b>Language · Язык · Мова</b>\n\nChoose your learning language\n"
             "Выбери язык обучения\nОбери мову навчання")


def lang_kb(back=False):
    rows = [[("📘 English", "lg:en"), ("📕 Русский", "lg:ru"), ("📗 Українська", "lg:uk")]]
    if back:
        rows.append(BACK)
    return kb(*rows)


@r.callback_query(F.data.startswith("lg:"))
async def cb_lang(c: CallbackQuery):
    await c.answer()
    arg, uid = c.data[3:], c.from_user.id
    if arg == "menu":
        return await show(c, LANG_PICK, lang_kb(back=True))
    if arg not in LANGS:
        return
    u = await get_user(uid)
    await ex("UPDATE users SET lang=? WHERE id=?", (arg, uid))
    LANG[uid] = arg
    CUR_LANG.set(arg)
    if not u["grade"]:
        return await show(c, "Привет! 👋\n\nДобро пожаловать в <b>STUDYVERSE</b> — вселенную знаний!\n"
                             "Выбери свой класс, чтобы получить подходящие задания.", grade_kb("g"))
    await show(c, "✅ Язык обучения изменён.", kb(BACK))


async def cmd_language(m: Message):
    await m.answer(LANG_PICK, reply_markup=lang_kb(back=True))


@r.message(CommandStart())
async def cmd_start(m: Message, command: CommandObject, state: FSMContext):
    await state.clear()
    await ensure_user(m.from_user)
    u = await get_user(m.from_user.id)
    payload = command.args or ""
    if not u["lang"]:
        await state.update_data(payload=payload)
        return await m.answer(LANG_PICK, reply_markup=lang_kb())
    if not u["grade"]:
        await state.update_data(payload=payload)
        return await m.answer("Привет! 👋\n\nДобро пожаловать в <b>STUDYVERSE</b> — вселенную знаний!\n"
                              "Выбери свой класс, чтобы получить подходящие задания.", reply_markup=grade_kb("g"))
    if payload and await handle_payload(u["id"], payload):
        return
    await scr_home(m)


SCREENS = {"home": scr_home, "learn": scr_learn, "battle": scr_battle, "daily": scr_daily, "rating": scr_rating,
           "cards": scr_cards, "clans": scr_clans, "stats": scr_stats, "profile": scr_profile,
           "premium": scr_premium, "builder": scr_builder, "extra": scr_extra}


@r.callback_query(F.data.startswith("m:"))
async def cb_menu(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await state.clear()
    fn = SCREENS.get(c.data[2:])
    if fn:
        await fn(c)


for _cmd, _fn in {"language": cmd_language, "menu": scr_home, "profile": scr_profile, "stats": scr_stats, "rating": scr_rating,
                  "premium": scr_premium, "daily": scr_daily}.items():
    r.message.register(_fn, Command(_cmd))


@r.message(Command("fact"))
async def cmd_fact(m: Message):
    f = await q1("SELECT text FROM facts WHERE lang=? ORDER BY RANDOM() LIMIT 1", (CUR_LANG.get(),))
    await m.answer("💡 <b>Факт</b>\n\n" + esc(f["text"]) if f else "Фактов пока нет.")


@r.message(Command("cancel"))
async def cmd_cancel(m: Message, state: FSMContext):
    await state.clear()
    await scr_home(m)


# ───────────────────────────── Админ-панель ─────────────────────────────
admin_r = Router()


async def is_admin(m) -> bool:
    return bool(m.from_user and is_adm(m.from_user.id))


admin_r.message.filter(is_admin)
admin_r.callback_query.filter(is_admin)


def parts(cmd: CommandObject, n_min=1):
    p = [x.strip() for x in (cmd.args or "").split("|")]
    return p if len(p) >= n_min and all(p[:n_min]) else None


HELP = """🛠 <b>Админ-панель STUDYVERSE</b>

💡 Почти всё это можно делать кнопками — просто открой /admin.
Ниже быстрые текстовые команды (аргументы через |).

<b>Контент</b>:
/addsubject категория|Название|эмодзи  (exact / humanities / natural)
/addtopic id_предмета|класс|Название|язык (ru/en/uk)
/addq id_темы|Вопрос|Правильный|Неверный1|Неверный2|Неверный3|сложность 1-3|Пояснение
/delq id · /topics [id_предмета]
/addmaterial id_предмета|класс|Заголовок|Текст|язык
/addcard id_темы|Лицо|Оборот · /addfact [en|]Текст
<b>Массовый импорт:</b> просто отправь боту файл .json или .csv

<b>Задания и турниры</b>
/setdaily daily|ГГГГ-ММ-ДД:язык|id,id,id (или weekly|2026-W46:en|...)
/newtournament id_предмета(0=все)|часов|Название|язык
/closetournament id

<b>Пользователи и Premium</b>
/user id · /grant id|дней · /revoke id · /ban id · /unban id
/refund id_пользователя|charge_id · /broadcast Текст
/find @username · /purge @username (удалить все данные)
/addadmin ID · /deladmin ID (только владелец)"""


@admin_r.message(Command("admin"))
async def adm_home(m: Message, state: FSMContext):
    await state.clear()
    await ad_home(m, state)


@admin_r.message(Command("addsubject"))
async def adm_addsubject(m: Message, command: CommandObject):
    p = parts(command, 2)
    if not p or p[0] not in CATS:
        return await m.answer("Формат: /addsubject exact|Название|📐")
    sid = await get_or_create_subject(p[0], p[1], p[2] if len(p) > 2 else "📘")
    await m.answer(f"✅ Предмет id={sid}")


@admin_r.message(Command("addtopic"))
async def adm_addtopic(m: Message, command: CommandObject):
    p = parts(command, 3)
    if not p or not p[0].isdigit() or not p[1].isdigit():
        return await m.answer("Формат: /addtopic id_предмета|класс|Название|язык (ru/en/uk, по умолчанию ru)")
    lang = p[3] if len(p) > 3 and p[3] in LANGS else "ru"
    await m.answer(f"✅ Тема id={await get_or_create_topic(int(p[0]), int(p[1]), p[2], lang)} ({lang})")


@admin_r.message(Command("addq"))
async def adm_addq(m: Message, command: CommandObject):
    p = parts(command, 4)
    if not p or not p[0].isdigit():
        return await m.answer("Формат: /addq id_темы|Вопрос|Правильный|Неверный1|Неверный2|Неверный3|сложность 1-3|Пояснение\n"
                              "(Неверный2/3 можно оставить пустыми, но разделители | нужны)")
    p += [""] * (8 - len(p))
    opts = [p[2]] + [x for x in p[3:6] if x]
    diff = int(p[6]) if p[6] in ("1", "2", "3") else 1
    cur = await ex("INSERT INTO questions(topic_id,text,options,answer,explanation,difficulty) VALUES(?,?,?,0,?,?)",
                   (int(p[0]), p[1], json.dumps(opts, ensure_ascii=False), "|".join(p[7:]), diff))
    await m.answer(f"✅ Вопрос id={cur.lastrowid} ({len(opts)} вариантов, сложность {diff})")


@admin_r.message(Command("delq"))
async def adm_delq(m: Message, command: CommandObject):
    if (command.args or "").strip().isdigit():
        await ex("UPDATE questions SET active=0 WHERE id=?", (int(command.args),))
        await m.answer("🗑 Вопрос скрыт.")


@admin_r.message(Command("topics"))
async def adm_topics(m: Message, command: CommandObject):
    a = (command.args or "").strip()
    if a.isdigit():
        rows = await q("SELECT t.id, t.grade, t.name, t.lang, (SELECT COUNT(*) FROM questions WHERE topic_id=t.id AND active=1) n "
                       "FROM topics t WHERE subject_id=? ORDER BY grade,id", (int(a),))
        return await m.answer("\n".join(f"{x['id']}: {x['grade']} кл. · {esc(x['name'])} [{x['lang']}] ({x['n']} вопр.)" for x in rows) or "Тем нет.")
    rows = await q("SELECT id, category, name FROM subjects ORDER BY id")
    await m.answer("<b>Предметы:</b>\n" + "\n".join(f"{x['id']}: {esc(x['name'])} [{x['category']}]" for x in rows)
                   + "\n\nТемы предмета: /topics id")


@admin_r.message(Command("addmaterial"))
async def adm_addmaterial(m: Message, command: CommandObject):
    p = parts(command, 4)
    if not p or not p[0].isdigit() or not p[1].isdigit():
        return await m.answer("Формат: /addmaterial id_предмета|класс|Заголовок|Текст|язык (необязательно)")
    lang = p.pop() if len(p) > 4 and p[-1] in LANGS else "ru"
    await ex("INSERT INTO materials(subject_id,grade,title,text,lang) VALUES(?,?,?,?,?)", (int(p[0]), int(p[1]), p[2], "|".join(p[3:]), lang))
    await m.answer("✅ Материал добавлен.")


@admin_r.message(Command("addcard"))
async def adm_addcard(m: Message, command: CommandObject):
    p = parts(command, 3)
    if not p or not p[0].isdigit():
        return await m.answer("Формат: /addcard id_темы|Лицо|Оборот")
    await ex("INSERT INTO cards(topic_id,front,back) VALUES(?,?,?)", (int(p[0]), p[1], p[2]))
    await m.answer("✅ Карточка добавлена.")


@admin_r.message(Command("addfact"))
async def adm_addfact(m: Message, command: CommandObject):
    if command.args:
        text, lang = command.args.strip(), "ru"
        if text[:3] in ("en|", "uk|", "ru|"):
            lang, text = text[:2], text[3:].strip()
        await ex("INSERT OR IGNORE INTO facts(text,lang) VALUES(?,?)", (text, lang))
        await m.answer(f"✅ Факт добавлен ({lang}).")


@admin_r.message(Command("setdaily"))
async def adm_setdaily(m: Message, command: CommandObject):
    p = parts(command, 3)
    if not p or p[0] not in ("daily", "weekly"):
        return await m.answer("Формат: /setdaily daily|2026-11-16:ru|1,2,3,4,5 (язык после двоеточия: ru/en/uk)")
    ids = [int(x) for x in p[2].replace(" ", "").split(",") if x.isdigit()]
    if ":" not in p[1]:
        p[1] += ":ru"
    await ex("INSERT OR REPLACE INTO challenge_items VALUES(?,?,?)", (p[0], p[1], json.dumps(ids)))
    await m.answer(f"✅ Задание {p[0]} на {p[1]}: {len(ids)} вопросов.")


@admin_r.message(Command("newtournament"))
async def adm_newtournament(m: Message, command: CommandObject):
    p = parts(command, 3)
    if not p or not p[0].isdigit() or not p[1].isdigit():
        return await m.answer("Формат: /newtournament id_предмета(0=все)|часов|Название|язык")
    lang = p[3] if len(p) > 3 and p[3] in LANGS else "ru"
    ids = await pick(10, subject_id=int(p[0]), lang=lang)
    if len(ids) < 3:
        return await m.answer("Недостаточно вопросов.")
    cur = await ex("INSERT INTO tournaments(title,items,start,end,lang) VALUES(?,?,?,?,?)",
                   (p[2], json.dumps(ids), now(), now() + int(p[1]) * 3600, lang))
    await m.answer(f"🏟 Турнир id={cur.lastrowid} создан (100 мест, 10 вопросов).")


@admin_r.message(Command("closetournament"))
async def adm_closetournament(m: Message, command: CommandObject):
    if (command.args or "").strip().isdigit():
        await ex("UPDATE tournaments SET status='closed' WHERE id=?", (int(command.args),))
        await m.answer("✅ Турнир закрыт.")


@admin_r.message(Command("user"))
async def adm_user(m: Message, command: CommandObject):
    u = await resolve_user(command.args or "")
    if not u:
        return await m.answer("Пользователь не найден. Формат: /user @username или /user ID")
    u, text = await user_card(u["id"])
    await m.answer(text, reply_markup=user_kb(u))


@admin_r.message(Command("grant"))
async def adm_grant(m: Message, command: CommandObject):
    p = parts(command, 2)
    u = await resolve_user(p[0]) if p else None
    if not p or not u or not p[1].isdigit():
        return await m.answer("Формат: /grant @username|ID|дней")
    await ex("UPDATE users SET premium_until=? WHERE id=?", (max(u["premium_until"], now()) + int(p[1]) * 86400, u["id"]))
    await m.answer("✅ Premium выдан.")
    await send(u["id"], f"🎁 Тебе выдан Premium на {p[1]} дн.!")


@admin_r.message(Command("revoke"))
async def adm_revoke(m: Message, command: CommandObject):
    u = await resolve_user(command.args or "")
    if u:
        await ex("UPDATE users SET premium_until=0 WHERE id=?", (u["id"],))
        await m.answer("✅ Premium снят.")


@admin_r.message(Command("ban"))
async def adm_ban(m: Message, command: CommandObject):
    u = await resolve_user(command.args or "")
    if u and not is_owner(u["id"]):
        await ex("UPDATE users SET banned=1 WHERE id=?", (u["id"],))
        await m.answer("🚫 Заблокирован.")


@admin_r.message(Command("unban"))
async def adm_unban(m: Message, command: CommandObject):
    u = await resolve_user(command.args or "")
    if u:
        await ex("UPDATE users SET banned=0 WHERE id=?", (u["id"],))
        await m.answer("✅ Разблокирован.")


@admin_r.message(Command("refund"))
async def adm_refund(m: Message, command: CommandObject):
    p = parts(command, 2)
    if not p or not p[0].isdigit():
        return await m.answer("Формат: /refund id_пользователя|charge_id")
    try:
        await BOT.refund_star_payment(user_id=int(p[0]), telegram_payment_charge_id=p[1])
    except Exception as e:
        return await m.answer(f"Ошибка возврата: {esc(str(e))}")
    await ex("DELETE FROM payments WHERE charge_id=?", (p[1],))
    await ex("UPDATE users SET premium_until=0 WHERE id=?", (int(p[0]),))
    await m.answer("✅ Stars возвращены, Premium снят.")


@admin_r.message(Command("broadcast"))
async def adm_broadcast(m: Message, command: CommandObject):
    if not command.args:
        return await m.answer("Формат: /broadcast Текст")
    users = await q("SELECT id FROM users WHERE banned=0")
    ok = 0
    for u in users:
        ok += await send(u["id"], esc(command.args))
        await asyncio.sleep(0.05)
    await m.answer(f"📣 Доставлено: {ok}/{len(users)}")


# --- Импорт JSON / CSV ---
async def get_or_create_subject(cat, name, emoji="📘"):
    row = await q1("SELECT id FROM subjects WHERE name=?", (name,))
    if row:
        return row["id"]
    return (await ex("INSERT INTO subjects(category,name,emoji) VALUES(?,?,?)",
                     (cat if cat in CATS else "natural", name, emoji))).lastrowid


async def get_or_create_topic(sid, grade, name, lang="ru"):
    row = await q1("SELECT id FROM topics WHERE subject_id=? AND grade=? AND name=? AND lang=?", (sid, grade, name, lang))
    if row:
        return row["id"]
    return (await ex("INSERT INTO topics(subject_id,grade,name,lang) VALUES(?,?,?,?)", (sid, grade, name, lang))).lastrowid


async def import_data(obj, import_id=0):
    st = dict(questions=0, cards=0, materials=0, facts=0, skipped=0)
    top_lang = obj.get("lang", "ru")
    for s in obj.get("subjects", []):
        sid = await get_or_create_subject(s.get("category", "natural"), s["name"], s.get("emoji", "📘"))
        for t in s.get("topics", []):
            grade = int(t.get("grade", 10))
            lang = t.get("lang", s.get("lang", top_lang))
            lang = lang if lang in LANGS else "ru"
            tid = await get_or_create_topic(sid, grade, t["name"], lang)
            for qq in t.get("questions", []):
                opts = qq.get("options") or []
                ans = qq.get("answer", 0)
                if not qq.get("q") or not 2 <= len(opts) <= 6 or not isinstance(ans, int) or not 0 <= ans < len(opts):
                    st["skipped"] += 1
                    continue
                if await q1("SELECT id FROM questions WHERE topic_id=? AND text=?", (tid, qq["q"])) or await q1(
                        "SELECT x.id FROM questions x JOIN topics tt ON tt.id=x.topic_id WHERE tt.subject_id=? AND tt.grade=? "
                        "AND tt.lang=? AND x.text=? AND x.options=?", (sid, grade, lang, qq["q"],
                                                                      json.dumps([str(o) for o in opts], ensure_ascii=False))):
                    st["skipped"] += 1
                    continue
                await ex("INSERT INTO questions(topic_id,text,options,answer,explanation,difficulty,import_id) VALUES(?,?,?,?,?,?,?)",
                         (tid, qq["q"], json.dumps([str(o) for o in opts], ensure_ascii=False), ans,
                          qq.get("explanation", ""), int(qq.get("difficulty", 1)), import_id))
                st["questions"] += 1
            for cd in t.get("cards", []):
                if not await q1("SELECT c.id FROM cards c JOIN topics tt ON tt.id=c.topic_id WHERE tt.subject_id=? AND tt.grade=? "
                                "AND tt.lang=? AND c.front=? AND c.back=?", (sid, grade, lang, cd["front"], cd["back"])):
                    await ex("INSERT INTO cards(topic_id,front,back,import_id) VALUES(?,?,?,?)", (tid, cd["front"], cd["back"], import_id))
                    st["cards"] += 1
            for mt in t.get("materials", []):
                if not await q1("SELECT id FROM materials WHERE subject_id=? AND grade=? AND title=? AND lang=?", (sid, grade, mt["title"], lang)):
                    await ex("INSERT INTO materials(subject_id,grade,title,text,lang) VALUES(?,?,?,?,?)", (sid, grade, mt["title"], mt["text"], lang))
                    st["materials"] += 1
    for f in obj.get("facts", []):
        st["facts"] += (await ex("INSERT OR IGNORE INTO facts(text,lang) VALUES(?,?)", (f, top_lang if top_lang in LANGS else "ru"))).rowcount
    return st


def csv_to_obj(raw: bytes):
    """CSV: category,subject,grade,topic,question,correct,wrong1,wrong2,wrong3,explanation,difficulty[,lang]"""
    text = raw.decode("utf-8-sig")
    delim = ";" if text.splitlines()[0].count(";") > text.splitlines()[0].count(",") else ","
    subjects = {}
    for row in csv.DictReader(io.StringIO(text), delimiter=delim):
        s = subjects.setdefault(row["subject"], {"category": row.get("category") or "natural", "name": row["subject"], "topics": {}})
        tl = (row.get("lang") or "ru").strip()
        t = s["topics"].setdefault((row["grade"], row["topic"], tl), {"grade": int(row["grade"]), "name": row["topic"], "lang": tl, "questions": []})
        opts = [row["correct"]] + [row.get(k, "") for k in ("wrong1", "wrong2", "wrong3") if row.get(k)]
        t["questions"].append({"q": row["question"], "options": opts, "answer": 0,
                               "explanation": row.get("explanation", ""), "difficulty": int(row.get("difficulty") or 1)})
    for s in subjects.values():
        s["topics"] = list(s["topics"].values())
    return {"subjects": list(subjects.values())}


@admin_r.message(F.document)
async def adm_import(m: Message):
    name = (m.document.file_name or "").lower()
    if not name.endswith((".json", ".csv")):
        return await m.answer("Пришли файл .json или .csv")
    buf = io.BytesIO()
    await BOT.download(m.document, destination=buf)
    try:
        obj = json.loads(buf.getvalue().decode("utf-8-sig")) if name.endswith(".json") else csv_to_obj(buf.getvalue())
        imp = await ex("INSERT INTO imports(ts,admin_id,filename) VALUES(?,?,?)", (now(), m.from_user.id, m.document.file_name))
        st = await import_data(obj, imp.lastrowid)
        await ex("UPDATE imports SET questions=?, cards=?, materials=?, facts=?, skipped=? WHERE id=?",
                 (st["questions"], st["cards"], st["materials"], st["facts"], st["skipped"], imp.lastrowid))
    except Exception as e:
        return await m.answer(f"❌ Ошибка импорта: {esc(str(e))}")
    await m.answer(f"✅ Импорт №{imp.lastrowid} завершён: вопросов {st['questions']}, карточек {st['cards']}, "
                   f"конспектов {st['materials']}, фактов {st['facts']}, пропущено (повторы/ошибки) {st['skipped']}.",
                   reply_markup=kb([("📂 Предметы и темы", "ad:subj")], [("🕘 История импортов", "ad:impl")]))


# ───────────────────────────── Фоновые задачи ─────────────────────────────
# ───────────────────────────── Админ-панель на кнопках ─────────────────────────────
class AD(StatesGroup):
    input = State()


DB_ADMINS = set()
PAGE = 8
LNAME = {"en": "English", "ru": "Русский", "uk": "Українська"}
CHALLENGE_TOPIC = "⭐ Задания дня"
TEMPLATE_JSON = json.dumps({
    "lang": "ru",
    "subjects": [{"category": "exact", "name": "Математика", "topics": [{
        "grade": 10, "name": "Функции",
        "questions": [{"q": "Текст вопроса?", "options": ["Правильный", "Неверный 1", "Неверный 2", "Неверный 3"],
                       "answer": 0, "explanation": "Пояснение (необязательно)", "difficulty": 1}],
        "cards": [{"front": "Термин", "back": "Определение"}],
        "materials": [{"title": "Заголовок конспекта", "text": "Текст конспекта"}]}]}],
    "facts": ["Интересный факт дня"]}, ensure_ascii=False, indent=1)
TEMPLATE_CSV = ("category,subject,grade,topic,question,correct,wrong1,wrong2,wrong3,explanation,difficulty,lang\n"
                "exact,Математика,10,Функции,Текст вопроса?,Правильный,Неверный 1,Неверный 2,Неверный 3,Пояснение,1,ru\n")
QUESTION_FORMAT = ("<code>Текст вопроса\n+ Правильный ответ\n- Неверный 1\n- Неверный 2\n- Неверный 3\n"
                   "? Пояснение (необязательно)\n# 2</code>\n"
                   "(<b>#</b> — сложность 1–3, необязательно)\n\n"
                   "Можно сразу несколько вопросов — разделяй их <b>пустой строкой</b>.\n"
                   "Короткий вариант в одну строку: <code>Вопрос | Правильный | Неверный 1 | Неверный 2</code>")


def hx(s):
    """HTML-экранирование без защитных маркеров (для raw-сообщений админам)."""
    return esc(s)[1:-1]


def is_owner(uid):
    return uid in ADMIN_IDS


def is_adm(uid):
    return uid in ADMIN_IDS or uid in DB_ADMINS


async def load_admins():
    DB_ADMINS.clear()
    DB_ADMINS.update(x["id"] for x in await q("SELECT id FROM admins"))


def fmt_ts(ts):
    return datetime.fromtimestamp(ts, tz()).strftime("%d.%m.%Y %H:%M") if ts else "—"


def uref(u):
    return f"@{u['username']}" if u.get("username") else f"id{u['id']}"


def pages(total, page):
    return max(1, (total + PAGE - 1) // PAGE), max(0, min(page, max(0, (total - 1) // PAGE)))


def nav(prefix, page, npages):
    row = []
    if page > 0:
        row.append(("◀️", f"{prefix}:{page - 1}"))
    row.append((f"{page + 1}/{npages}", f"{prefix}:{page}"))
    if page < npages - 1:
        row.append(("▶️", f"{prefix}:{page + 1}"))
    return row


async def ask(t, state, act, prompt, back="ad:home", **data):
    await state.set_state(AD.input)
    await state.set_data({"act": act, **data})
    await show(t, prompt, kb([("❌ Отмена", back)]))


async def resolve_user(token):
    t = (token or "").strip()
    if t.lstrip("-").isdigit():
        return await get_user(int(t))
    t = t.lstrip("@")
    return await q1("SELECT * FROM users WHERE LOWER(username)=LOWER(?)", (t,)) if t else None


async def find_users(query, limit=8):
    t = query.strip().lstrip("@")
    if t.isdigit():
        return await q("SELECT * FROM users WHERE id=?", (int(t),))
    like = f"%{t}%"
    return await q("SELECT * FROM users WHERE username LIKE ? OR name LIKE ? "
                   "ORDER BY (LOWER(username)=LOWER(?)) DESC, xp DESC LIMIT ?", (like, like, t, limit))


# --- парсинг вопросов ---
def parse_questions(text):
    qs, errs = [], []
    blocks = [b for b in re.split(r"\n\s*\n", text.strip()) if b.strip()]
    for i, b in enumerate(blocks, 1):
        lines = [l.strip() for l in b.splitlines() if l.strip()]
        if len(lines) == 1 and "|" in lines[0]:
            p = [x.strip() for x in lines[0].split("|")]
            if len(p) < 3 or not all(p[:3]) or len(p) > 7:
                errs.append(f"вопрос {i}: формат «Вопрос | Правильный | Неверный 1 | …»")
                continue
            qs.append(dict(text=p[0], opts=[x for x in p[1:] if x], expl="", diff=1))
            continue
        qt, correct, wrong, expl, diff, bad = [], None, [], "", 1, False
        for l in lines:
            if l.startswith("+"):
                if correct is not None:
                    bad = True
                correct = l[1:].strip()
            elif l.startswith("-"):
                wrong.append(l[1:].strip())
            elif l.startswith("?"):
                expl = l[1:].strip()
            elif l.startswith("#"):
                diff = int(l[1:].strip()) if l[1:].strip() in ("1", "2", "3") else 1
            else:
                qt.append(l)
        if bad or not qt or not correct or not 1 <= len(wrong) <= 5 or not all(wrong):
            errs.append(f"вопрос {i}: нужен текст, один «+ правильный» и от 1 до 5 «- неверных»")
            continue
        qs.append(dict(text=" ".join(qt), opts=[correct] + wrong, expl=expl, diff=diff))
    return qs, errs


def parse_options(text):
    correct, wrong = None, []
    for l in [x.strip() for x in text.splitlines() if x.strip()]:
        if l.startswith("+") and correct is None:
            correct = l[1:].strip()
        elif l.startswith("-"):
            wrong.append(l[1:].strip())
    if not correct or not 1 <= len(wrong) <= 5 or not all(wrong):
        return None
    return [correct] + wrong


async def insert_questions(tid, qs, only_ch=0, import_id=0):
    ids, dup = [], 0
    for x in qs:
        old = await q1("SELECT id FROM questions WHERE topic_id=? AND text=?", (tid, x["text"]))
        if old:
            dup += 1
            ids.append(old["id"])
            continue
        cur = await ex("INSERT INTO questions(topic_id,text,options,answer,explanation,difficulty,only_ch,import_id) "
                       "VALUES(?,?,?,0,?,?,?,?)", (tid, x["text"], json.dumps(x["opts"], ensure_ascii=False),
                                                   x["expl"], x["diff"], only_ch, import_id))
        ids.append(cur.lastrowid)
    return ids, dup


async def challenge_topic(lang):
    sid = await get_or_create_subject("natural", "Другие школьные дисциплины", "📘")
    return await get_or_create_topic(sid, 0, CHALLENGE_TOPIC, lang)


# --- главное меню ---
def menu_kb(uid):
    rows = [[("📚 Контент: вопросы и темы", "ad:content")],
            [("📅 Задания дня и недели", "ad:daily"), ("🏟 Турниры", "ad:tour")],
            [("👥 Пользователи", "ad:users"), ("💰 Платежи", "ad:pay")],
            [("📊 Статистика", "ad:stats"), ("📣 Рассылка", "ad:bc")],
            [("❓ Текстовые команды", "ad:help")]]
    if is_owner(uid):
        rows.insert(4, [("👮 Администраторы", "ad:admins")])
    return kb(*rows)


async def stats_text():
    d = today()
    wk = (datetime.now(tz()).date() - timedelta(days=7)).isoformat()
    one = lambda sql, a=(): q1(sql, a)
    n_users = (await one("SELECT COUNT(*) n FROM users"))["n"]
    new_today = (await one("SELECT COUNT(*) n FROM users WHERE created>=?", (now() - 86400,)))["n"]
    act_today = (await one("SELECT COUNT(*) n FROM users WHERE last_active=?", (d,)))["n"]
    act_week = (await one("SELECT COUNT(*) n FROM users WHERE last_active>=?", (wk,)))["n"]
    prem = (await one("SELECT COUNT(*) n FROM users WHERE premium_until>?", (now(),)))["n"]
    banned = (await one("SELECT COUNT(*) n FROM users WHERE banned=1"))["n"]
    stars = (await one("SELECT COALESCE(SUM(stars),0) n, COUNT(*) c FROM payments"))
    tests = (await one("SELECT COALESCE(SUM(tests_done),0) n FROM users"))["n"]
    langs = await q("SELECT COALESCE(lang,'—') l, COUNT(*) n FROM users GROUP BY l ORDER BY n DESC")
    qpl = await q("SELECT t.lang l, COUNT(*) n FROM questions qq JOIN topics t ON t.id=qq.topic_id "
                  "WHERE qq.active=1 AND qq.only_ch=0 GROUP BY t.lang")
    return (f"👥 Пользователей: <b>{n_users}</b> (новых за 24 ч: {new_today})\n"
            f"🔥 Активны сегодня: <b>{act_today}</b> · за 7 дней: <b>{act_week}</b>\n"
            f"👑 Premium сейчас: <b>{prem}</b> · 🚫 в бане: {banned}\n"
            f"💰 Платежей: <b>{stars['c']}</b> на <b>{stars['n']}</b> ⭐\n"
            f"📝 Пройдено тестов: <b>{tests}</b>\n"
            "🌐 Языки пользователей: " + (", ".join(f"{x['l']} — {x['n']}" for x in langs) or "—") + "\n"
            "❓ Вопросов в базе: " + (", ".join(f"{x['l']} — {x['n']}" for x in qpl) or "0"))


async def ad_home(t, state, a=None):
    await show(t, "🛠 <b>Админ-панель STUDYVERSE</b>\n\n" + await stats_text() +
               "\n\nВыбери раздел 👇", menu_kb(t.from_user.id))


async def ad_stats(t, state, a):
    await show(t, "📊 <b>Статистика</b>\n\n" + await stats_text(), kb([("🔄 Обновить", "ad:stats")], [("⬅️ Админ-меню", "ad:home")]))


async def ad_help(t, state, a):
    await show(t, HELP, kb([("⬅️ Админ-меню", "ad:home")]))


# --- раздел «Контент» ---
async def ad_content(t, state, a):
    await show(t, "📚 <b>Контент</b>\n\nВопросы хранятся по схеме <b>язык → предмет → класс → тема</b>.\n"
                  "Начни с «➕ Добавить вопросы» — бот проведёт по шагам.", kb(
        [("➕ Добавить вопросы", "ad:pk:aq")],
        [("📂 Предметы и темы (просмотр и управление)", "ad:subj")],
        [("📥 Импорт из файла", "ad:imp"), ("📤 Экспорт в файл", "ad:exp")],
        [("🃏 Добавить карточки", "ad:pk:ac"), ("📄 Добавить конспект", "ad:pk:am")],
        [("💡 Добавить факты дня", "ad:fact"), ("🆕 Новый предмет", "ad:nsub")],
        [("🌐 Автоперевод контента (DeepL)", "ad:tl")],
        [("🧹 Убрать повторы", "ad:dd"), ("🗑 Очистка контента", "ad:cl")],
        [("⬅️ Админ-меню", "ad:home")]))


async def ad_pick(t, state, a):
    p = a[0]
    lang = a[1] if len(a) > 1 else None
    sid = int(a[2]) if len(a) > 2 else None
    grade = int(a[3]) if len(a) > 3 else None
    tid = int(a[4]) if len(a) > 4 else None
    head = {"aq": "➕ <b>Добавление вопросов</b>", "ac": "🃏 <b>Добавление карточек</b>",
            "am": "📄 <b>Добавление конспекта</b>"}[p] + "\n\n"
    base = f"ad:pk:{p}"
    if lang is None:
        return await show(t, head + "Шаг 1 — выбери <b>язык</b> обучения:", kb(
            [(LNAME[l], f"{base}:{l}") for l in LANGS], [("⬅️ Назад", "ad:content")]))
    base += f":{lang}"
    if sid is None:
        subs = await q("SELECT id,name,emoji FROM subjects ORDER BY id")
        return await show(t, head + f"Язык: <b>{LNAME[lang]}</b>\nШаг 2 — выбери <b>предмет</b>:", kb(
            *grid([(f"{s['emoji']} {s['name']}", f"{base}:{s['id']}") for s in subs], 2), [("⬅️ Назад", f"ad:pk:{p}")]))
    subj = await q1("SELECT * FROM subjects WHERE id=?", (sid,))
    base += f":{sid}"
    info = f"Язык: <b>{LNAME[lang]}</b> · предмет: <b>{esc(subj['name'])}</b>"
    if grade is None:
        return await show(t, head + info + "\nШаг 3 — выбери <b>класс</b>:", kb(
            *grid([(f"{g} класс", f"{base}:{g}") for g in range(5, 12)], 4), [("⬅️ Назад", f"ad:pk:{p}:{lang}")]))
    base += f":{grade}"
    info += f" · класс: <b>{grade}</b>"
    if p == "am":
        return await ask(t, state, "am_title", head + info + "\n\nВведи <b>заголовок</b> конспекта:",
                         back="ad:content", lang=lang, sid=sid, grade=grade)
    if tid is None:
        tops = await q("SELECT t.id, t.name, (SELECT COUNT(*) FROM questions WHERE topic_id=t.id AND active=1) n "
                       "FROM topics t WHERE subject_id=? AND grade=? AND lang=? ORDER BY id", (sid, grade, lang))
        return await show(t, head + info + "\nШаг 4 — выбери <b>тему</b> или создай новую:", kb(
            *grid([(f"{x['name']} ({x['n']})", f"{base}:{x['id']}") for x in tops], 1),
            [("➕ Новая тема", f"{base}:0")], [("⬅️ Назад", f"ad:pk:{p}:{lang}:{sid}")]))
    if tid == 0:
        return await ask(t, state, "newtopic", head + info + "\n\nВведи <b>название новой темы</b>:",
                         back=f"ad:pk:{p}:{lang}:{sid}:{grade}", lang=lang, sid=sid, grade=grade, then=p)
    await start_input(t, state, p, tid)


async def start_input(t, state, p, tid):
    top = await q1("SELECT t.*, s.name sname FROM topics t JOIN subjects s ON s.id=t.subject_id WHERE t.id=?", (tid,))
    info = (f"📌 Тема: <b>{esc(top['name'])}</b> · {esc(top['sname'])} · {top['grade']} кл. · {LNAME.get(top['lang'], top['lang'])}\n\n")
    if p == "aq":
        txt = info + "✍️ Отправь вопрос(ы) в таком формате:\n\n" + QUESTION_FORMAT
    else:
        txt = (info + "✍️ Отправь карточки — каждая с новой строки:\n<code>Лицо | Оборот</code>\n"
               "Например: <code>Формула дискриминанта | D = b² − 4ac</code>")
    await state.set_state(AD.input)
    await state.set_data({"act": p, "tid": tid})
    await show(t, txt, kb([("✅ Готово — открыть тему", f"ad:t:{tid}")], [("⬅️ Админ-меню", "ad:home")]))


async def ad_nsub(t, state, a):
    await ask(t, state, "nsub", "🆕 <b>Новый предмет</b>\n\nОтправь одной строкой:\n<code>категория | Название | эмодзи</code>\n\n"
              "Категории: <b>exact</b> (точные), <b>humanities</b> (гуманитарные), <b>natural</b> (естественные).\n"
              "Пример: <code>exact | Астрономия | 🔭</code>", back="ad:content")


async def ad_fact(t, state, a):
    if not a:
        return await show(t, "💡 <b>Факты дня</b>\nВыбери язык:", kb([(LNAME[l], f"ad:fact:{l}") for l in LANGS], [("⬅️ Назад", "ad:content")]))
    await ask(t, state, "fact", f"💡 <b>Факты дня — {LNAME[a[0]]}</b>\n\nОтправь факт(ы), каждый с новой строки. "
              "Бот рассылает по одному факту в день (в 09:00).", back="ad:content", lang=a[0])


# --- предметы, темы, вопросы ---
async def ad_subj(t, state, a):
    rows = await q("SELECT s.id, s.name, s.emoji, (SELECT COUNT(*) FROM topics WHERE subject_id=s.id AND grade>0) nt, "
                   "(SELECT COUNT(*) FROM questions q JOIN topics t ON t.id=q.topic_id WHERE t.subject_id=s.id AND q.active=1 "
                   "AND q.only_ch=0) nq FROM subjects s ORDER BY s.id")
    await show(t, "📂 <b>Предметы</b>\nВыбери предмет, чтобы увидеть его темы:", kb(
        *grid([(f"{s['emoji']} {s['name']} · {s['nt']} т. / {s['nq']} в.", f"ad:s:{s['id']}:0") for s in rows], 1),
        [("🆕 Новый предмет", "ad:nsub"), ("⬅️ Контент", "ad:content")]))


async def ad_s(t, state, a):
    sid, page = int(a[0]), int(a[1]) if len(a) > 1 else 0
    s = await q1("SELECT * FROM subjects WHERE id=?", (sid,))
    tops = await q("SELECT t.id, t.name, t.grade, t.lang, (SELECT COUNT(*) FROM questions WHERE topic_id=t.id AND active=1 AND only_ch=0) n "
                   "FROM topics t WHERE t.subject_id=? AND t.grade>0 ORDER BY t.lang, t.grade, t.id", (sid,))
    npg, page = pages(len(tops), page)
    chunk = tops[page * PAGE:(page + 1) * PAGE]
    text = f"{s['emoji']} <b>{esc(s['name'])}</b>\nТем: {len(tops)}. Выбери тему:" if tops else \
        f"{s['emoji']} <b>{esc(s['name'])}</b>\nТем пока нет — создай первую."
    rows = grid([(f"{x['lang'].upper()} · {x['grade']} кл · {x['name']} ({x['n']})", f"ad:t:{x['id']}") for x in chunk], 1)
    if npg > 1:
        rows.append(nav(f"ad:s:{sid}", page, npg))
    rows += [[("➕ Новая тема", f"ad:nt:{sid}"), ("🗑 Удалить предмет", f"ad:sd:{sid}")], [("⬅️ Предметы", "ad:subj")]]
    await show(t, text, kb(*rows))


async def ad_nt(t, state, a):
    sid = int(a[0])
    if len(a) == 1:
        return await show(t, "➕ <b>Новая тема</b>\nВыбери язык:", kb([(LNAME[l], f"ad:nt:{sid}:{l}") for l in LANGS], [("⬅️ Назад", f"ad:s:{sid}:0")]))
    if len(a) == 2:
        return await show(t, "Выбери класс:", kb(*grid([(f"{g} класс", f"ad:nt:{sid}:{a[1]}:{g}") for g in range(5, 12)], 4), [("⬅️ Назад", f"ad:nt:{sid}")]))
    await ask(t, state, "newtopic", "Введи <b>название темы</b>:", back=f"ad:s:{sid}:0", lang=a[1], sid=sid, grade=int(a[2]), then="view")


async def topic_info(tid):
    top = await q1("SELECT t.*, s.name sname, s.emoji FROM topics t JOIN subjects s ON s.id=t.subject_id WHERE t.id=?", (tid,))
    if not top:
        return None, None
    n = await q1("SELECT SUM(active=1) a, SUM(active=0) h, COUNT(*) t FROM questions WHERE topic_id=?", (tid,))
    cards = (await q1("SELECT COUNT(*) c FROM cards WHERE topic_id=?", (tid,)))["c"]
    grade = f"{top['grade']} класс" if top["grade"] else "служебная тема"
    text = (f"📌 <b>{esc(top['name'])}</b>\n{top['emoji']} {esc(top['sname'])} · {grade} · {LNAME.get(top['lang'], top['lang'])}\n\n"
            f"❓ Вопросов: <b>{n['a'] or 0}</b> активных, {n['h'] or 0} скрытых\n🃏 Карточек: <b>{cards}</b>\nID темы: <code>{tid}</code>")
    return top, text


async def ad_t(t, state, a):
    tid = int(a[0])
    top, text = await topic_info(tid)
    if not top:
        return await show(t, "Тема не найдена.", kb([("⬅️ Предметы", "ad:subj")]))
    await show(t, text, kb(
        [("➕ Добавить вопросы", f"ad:ta:{tid}:q"), ("📋 Список вопросов", f"ad:ql:{tid}:0")],
        [("🃏 Добавить карточки", f"ad:ta:{tid}:c"), ("✏️ Переименовать", f"ad:ta:{tid}:rn")],
        [("📤 Скачать файл темы", f"ad:ex:t:{tid}"), ("🗑 Удалить тему", f"ad:ta:{tid}:del")],
        [("🌐 Перевести тему (DeepL)", f"ad:tlt:{tid}")],
        [("⬅️ К темам предмета", f"ad:s:{top['subject_id']}:0")]))


async def ad_ta(t, state, a):
    tid, act = int(a[0]), a[1]
    top, text = await topic_info(tid)
    if not top:
        return await ad_subj(t, state, [])
    if act == "q":
        return await start_input(t, state, "aq", tid)
    if act == "c":
        return await start_input(t, state, "ac", tid)
    if act == "rn":
        return await ask(t, state, "t_rename", f"{text}\n\nВведи <b>новое название</b> темы:", back=f"ad:t:{tid}", tid=tid)
    if act == "del":
        return await show(t, f"{text}\n\n⚠️ <b>Удалить тему вместе со всеми вопросами и карточками?</b> Это нельзя отменить.",
                          kb([("🗑 Да, удалить навсегда", f"ad:ta:{tid}:delok")], [("↩️ Отмена", f"ad:t:{tid}")]))
    if act == "delok":
        await ex("DELETE FROM questions WHERE topic_id=?", (tid,))
        await ex("DELETE FROM cards WHERE topic_id=?", (tid,))
        await ex("DELETE FROM topics WHERE id=?", (tid,))
        await show(t, "🗑 Тема удалена.", kb([("⬅️ К темам предмета", f"ad:s:{top['subject_id']}:0")]))


async def ad_ql(t, state, a):
    tid, page = int(a[0]), int(a[1]) if len(a) > 1 else 0
    top, _ = await topic_info(tid)
    rows = await q("SELECT id, text, active, only_ch FROM questions WHERE topic_id=? ORDER BY id", (tid,))
    npg, page = pages(len(rows), page)
    chunk = rows[page * PAGE:(page + 1) * PAGE]
    btns = grid([(f"{'✅' if x['active'] else '🙈'} #{x['id']} {x['text'][:32]}", f"ad:q:{x['id']}") for x in chunk], 1)
    if npg > 1:
        btns.append(nav(f"ad:ql:{tid}", page, npg))
    btns += [[("➕ Добавить вопросы", f"ad:ta:{tid}:q")], [("⬅️ К теме", f"ad:t:{tid}")]]
    await show(t, f"📋 <b>Вопросы темы «{esc(top['name'])}»</b> — всего {len(rows)}\n✅ активен · 🙈 скрыт" if rows else
               "В этой теме пока нет вопросов.", kb(*btns))


async def ad_q(t, state, a):
    qid = int(a[0])
    x = await q1("SELECT * FROM questions WHERE id=?", (qid,))
    if not x:
        return await show(t, "Вопрос не найден.", kb([("⬅️ Админ-меню", "ad:home")]))
    opts = json.loads(x["options"])
    lines = "\n".join(f"{'✅' if i == x['answer'] else '▫️'} {esc(o)}" for i, o in enumerate(opts))
    src = f"\nИмпорт №{x['import_id']}" if x["import_id"] else ""
    text = (f"❓ <b>Вопрос #{qid}</b>  {'✅ активен' if x['active'] else '🙈 скрыт'}"
            f"{' · ⭐ только для заданий дня' if x['only_ch'] else ''}\n\n{esc(x['text'])}\n\n{lines}\n\n"
            f"💡 {esc(x['explanation']) or '—'}\n🎚 Сложность: {x['difficulty']}{src}")
    await show(t, text, kb(
        [("🙈 Скрыть" if x["active"] else "👁 Показать", f"ad:qa:{qid}:tg"), ("🎚 Сложность", f"ad:qa:{qid}:df")],
        [("✏️ Текст", f"ad:qa:{qid}:et"), ("✏️ Пояснение", f"ad:qa:{qid}:ee")],
        [("✏️ Варианты ответов", f"ad:qa:{qid}:eo"), ("🗑 Удалить", f"ad:qa:{qid}:del")],
        [("⬅️ К списку", f"ad:ql:{x['topic_id']}:0")]))


async def ad_qa(t, state, a):
    qid, act = int(a[0]), a[1]
    x = await q1("SELECT * FROM questions WHERE id=?", (qid,))
    if not x:
        return await show(t, "Вопрос не найден.", kb([("⬅️ Админ-меню", "ad:home")]))
    if act == "tg":
        await ex("UPDATE questions SET active=1-active WHERE id=?", (qid,))
    elif act == "df":
        await ex("UPDATE questions SET difficulty=? WHERE id=?", (x["difficulty"] % 3 + 1, qid))
    elif act == "et":
        return await ask(t, state, "q_text", f"Текущий текст:\n{esc(x['text'])}\n\nОтправь <b>новый текст</b> вопроса:", back=f"ad:q:{qid}", qid=qid)
    elif act == "ee":
        return await ask(t, state, "q_expl", "Отправь <b>новое пояснение</b> (или «-», чтобы убрать):", back=f"ad:q:{qid}", qid=qid)
    elif act == "eo":
        return await ask(t, state, "q_opts", "Отправь <b>варианты ответов</b>:\n<code>+ Правильный\n- Неверный 1\n- Неверный 2</code>",
                         back=f"ad:q:{qid}", qid=qid)
    elif act == "del":
        return await show(t, f"⚠️ Удалить вопрос #{qid} навсегда?\n\n{esc(x['text'])}",
                          kb([("🗑 Да, удалить", f"ad:qa:{qid}:delok")], [("↩️ Отмена", f"ad:q:{qid}")]))
    elif act == "delok":
        await ex("DELETE FROM questions WHERE id=?", (qid,))
        return await show(t, "🗑 Вопрос удалён.", kb([("⬅️ К списку", f"ad:ql:{x['topic_id']}:0")]))
    await ad_q(t, state, [str(qid)])


# --- импорт / экспорт ---
async def ad_imp(t, state, a):
    await show(t, "📥 <b>Импорт из файла</b>\n\nПросто <b>отправь мне файл</b> .json или .csv в этот чат — вопросы, карточки, "
                  "конспекты и факты добавятся сами. Повторы пропускаются.\n\nПример структуры — в шаблонах ниже. "
                  "Язык указывается полем <code>lang</code> (ru / en / uk).\n"
                  "Каждый импорт запоминается — его можно посмотреть и <b>откатить</b>.",
               kb([("📄 Шаблон JSON", "ad:tpl:json"), ("📄 Шаблон CSV", "ad:tpl:csv")],
                  [("🕘 История импортов", "ad:impl")], [("⬅️ Контент", "ad:content")]))


async def ad_tpl(t, state, a):
    data = TEMPLATE_JSON if a[0] == "json" else TEMPLATE_CSV
    await t.message.answer_document(BufferedInputFile(data.encode("utf-8-sig" if a[0] == "csv" else "utf-8"),
                                                       filename=f"studyverse_template.{a[0]}"),
                                    caption="Заполни шаблон и отправь файл обратно сюда.")


async def ad_impl(t, state, a):
    rows = await q("SELECT * FROM imports ORDER BY id DESC LIMIT 10")
    btns = [[(f"{'↩️' if x['rolled_back'] else '📄'} №{x['id']} {fmt_ts(x['ts'])} · {x['questions']} в.", f"ad:imv:{x['id']}")] for x in rows]
    await show(t, "🕘 <b>История импортов</b>" + ("" if rows else "\n\nПока ничего не импортировали."),
               kb(*btns, [("⬅️ Импорт", "ad:imp")]))


async def ad_imv(t, state, a):
    x = await q1("SELECT * FROM imports WHERE id=?", (int(a[0]),))
    if not x:
        return await ad_impl(t, state, [])
    alive = (await q1("SELECT COUNT(*) c FROM questions WHERE import_id=?", (x["id"],)))["c"]
    text = (f"📄 <b>Импорт №{x['id']}</b>\nФайл: {esc(x['filename'])}\nКогда: {fmt_ts(x['ts'])}\n"
            f"Добавлено: вопросов {x['questions']}, карточек {x['cards']}, конспектов {x['materials']}, фактов {x['facts']}\n"
            f"Пропущено: {x['skipped']}\nСейчас в базе вопросов из этого файла: <b>{alive}</b>"
            + ("\n↩️ Импорт уже откатывали." if x["rolled_back"] else ""))
    rows = [] if x["rolled_back"] else [[("↩️ Откатить (удалить вопросы и карточки из файла)", f"ad:imr:{x['id']}")]]
    await show(t, text, kb(*rows, [("⬅️ История", "ad:impl")]))


async def ad_imr(t, state, a):
    iid = int(a[0])
    if len(a) == 1:
        return await show(t, f"⚠️ Удалить все вопросы и карточки, добавленные импортом №{iid}?",
                          kb([("↩️ Да, откатить", f"ad:imr:{iid}:ok")], [("Отмена", f"ad:imv:{iid}")]))
    r1 = await ex("DELETE FROM questions WHERE import_id=?", (iid,))
    r2 = await ex("DELETE FROM cards WHERE import_id=?", (iid,))
    await ex("UPDATE imports SET rolled_back=1 WHERE id=?", (iid,))
    await show(t, f"↩️ Импорт №{iid} откатан: удалено вопросов {r1.rowcount}, карточек {r2.rowcount}.", kb([("⬅️ История", "ad:impl")]))


def _nrm(x):
    return re.sub(r"\W+", " ", (x or "").lower()).strip()


async def dd_plan():
    """Ищет повторы. Повтор = тот же язык, предмет и класс + тот же текст (и те же варианты ответов у вопросов)."""
    tops = {}
    for t in await q("SELECT id, subject_id, grade, lang, name FROM topics WHERE grade>0 ORDER BY id"):
        tops.setdefault((t["subject_id"], t["grade"], t["lang"], _nrm(t["name"])), []).append(t["id"])
    tgroups = [v for v in tops.values() if len(v) > 1]
    qg = {}
    for r in await q("SELECT x.id, x.text, x.options, x.answer, x.active, t.subject_id sid, t.grade, t.lang FROM questions x "
                     "JOIN topics t ON t.id=x.topic_id WHERE t.grade>0 AND x.only_ch=0 ORDER BY x.active DESC, x.id"):
        try:
            o = json.loads(r["options"])
            right = _nrm(o[r["answer"]]) if 0 <= r["answer"] < len(o) else ""
            k = (r["sid"], r["grade"], r["lang"], _nrm(r["text"]), tuple(sorted(_nrm(i) for i in o)), right)
        except Exception:
            continue
        qg.setdefault(k, []).append(r["id"])
    cg = {}
    for r in await q("SELECT c.id, c.front, c.back, t.subject_id sid, t.grade, t.lang FROM cards c "
                     "JOIN topics t ON t.id=c.topic_id WHERE t.grade>0 ORDER BY c.id"):
        cg.setdefault((r["sid"], r["grade"], r["lang"], _nrm(r["front"]), _nrm(r["back"])), []).append(r["id"])
    mg = {}
    for r in await q("SELECT id, subject_id, grade, lang, title, text FROM materials ORDER BY id"):
        mg.setdefault((r["subject_id"], r["grade"], r["lang"], _nrm(r["title"]), _nrm(r["text"])), []).append(r["id"])
    return dict(topics=tgroups, questions=[v for v in qg.values() if len(v) > 1],
                cards=[v for v in cg.values() if len(v) > 1], materials=[v for v in mg.values() if len(v) > 1])


async def _remap_json_ids(table, col, mp):
    for r in await q(f"SELECT rowid rid, {col} v FROM {table}"):
        try:
            arr = json.loads(r["v"])
        except Exception:
            continue
        if not isinstance(arr, list) or not all(isinstance(i, int) for i in arr):
            continue
        new, seen = [], set()
        for i in arr:
            i = mp.get(i, i)
            if i not in seen:
                seen.add(i); new.append(i)
        if new != arr:
            await DB.execute(f"UPDATE {table} SET {col}=? WHERE rowid=?", (json.dumps(new), r["rid"]))


async def _merge(groups, kind, table, refs, json_refs=()):
    """Оставляет первый id в каждой группе, ссылки переносит на него, остальные удаляет."""
    mp = {}
    for g in groups:
        for d in g[1:]:
            mp[d] = g[0]
    for d, k in mp.items():
        for tb, col in refs:  # ссылки с возможным конфликтом ключей
            await DB.execute(f"UPDATE OR IGNORE {tb} SET {col}=? WHERE {col}=?", (k, d))
            await DB.execute(f"DELETE FROM {tb} WHERE {col}=?", (d,))
        await DB.execute("UPDATE OR IGNORE translated SET src_id=? WHERE kind=? AND src_id=?", (k, kind, d))
        await DB.execute("DELETE FROM translated WHERE kind=? AND src_id=?", (kind, d))
        await DB.execute("UPDATE OR REPLACE translated SET dst_id=? WHERE kind=? AND dst_id=?", (k, kind, d))
        await DB.execute(f"DELETE FROM {table} WHERE id=?", (d,))
    for tb, col in json_refs:
        await _remap_json_ids(tb, col, mp)
    return len(mp)


async def dd_apply():
    plan = await dd_plan()
    await DB.commit()
    backup = f"{DB_PATH}.bak-dedupe-{int(time.time() * 1000)}"
    await DB.execute("VACUUM INTO ?", (backup,))
    res = dict(topics=0, questions=0, cards=0, materials=0, backup=backup)
    for g in plan["topics"]:  # сначала сливаем одинаковые темы
        k = g[0]
        for d in g[1:]:
            await DB.execute("UPDATE questions SET topic_id=? WHERE topic_id=?", (k, d))
            await DB.execute("UPDATE cards SET topic_id=? WHERE topic_id=?", (k, d))
            await DB.execute("UPDATE answers SET topic_id=? WHERE topic_id=?", (k, d))
            await DB.execute("UPDATE OR IGNORE translated SET src_id=? WHERE kind='topic' AND src_id=?", (k, d))
            await DB.execute("DELETE FROM translated WHERE kind='topic' AND src_id=?", (d,))
            await DB.execute("UPDATE OR REPLACE translated SET dst_id=? WHERE kind='topic' AND dst_id=?", (k, d))
            await DB.execute("DELETE FROM topics WHERE id=?", (d,))
            res["topics"] += 1
    plan = await dd_plan()
    res["questions"] = await _merge(plan["questions"], "question", "questions",
                                    [("answers", "question_id"), ("rewarded", "question_id")],
                                    [("custom_tests", "items"), ("challenge_items", "items"), ("tournaments", "items")])
    res["cards"] = await _merge(plan["cards"], "card", "cards", [("user_cards", "card_id")])
    res["materials"] = await _merge(plan["materials"], "material", "materials", [])
    await DB.commit()
    return res


async def ad_dd(t, state, a):
    back = kb([("⬅️ Контент", "ad:content")])
    if a and a[0] == "go":
        try:
            r = await dd_apply()
        except Exception as e:
            log.exception("dedupe")
            return await show(t, f"❌ Ошибка очистки: {e!r}\nБаза не повреждена: резервная копия делается перед очисткой.", back)
        return await show(t, f"✅ <b>Повторы убраны</b>\n\nТем слито: {r['topics']}\nВопросов удалено: {r['questions']}\n"
                             f"Карточек удалено: {r['cards']}\nКонспектов удалено: {r['materials']}\n\n"
                             f"Статистика учеников и переводы перенесены на оставшиеся копии.\n"
                             f"Резервная копия базы: <code>{hx(os.path.basename(r['backup']))}</code> (лежит рядом с базой на сервере).", back)
    p = await dd_plan()
    n = lambda k: sum(len(g) - 1 for g in p[k])
    if not any(n(k) for k in ("topics", "questions", "cards", "materials")):
        return await show(t, "🧹 <b>Повторы</b>\n\nПовторов не найдено ✅", back)
    await show(t, "🧹 <b>Повторы</b>\n\nПовтор — тот же язык, предмет, класс и тот же текст (у вопросов ещё и те же ответы).\n\n"
                  f"Найдено лишних: тем {n('topics')}, вопросов {n('questions')}, карточек {n('cards')}, конспектов {n('materials')}.\n\n"
                  "Останется по одной копии, статистика учеников перенесётся на неё. Перед очисткой бот сам сохранит копию базы.",
               kb([("🧹 Убрать повторы", "ad:dd:go")], [("⬅️ Контент", "ad:content")]))


def cl_scope(lang, sid, grade):
    """SQL-условие и параметры: какие темы входят в очистку (sid/grade = 0 — «все»)."""
    w, a = "lang=? AND grade>0", [lang]
    if sid:
        w += " AND subject_id=?"; a.append(sid)
    if grade:
        w += " AND grade=?"; a.append(grade)
    return w, a


async def cl_counts(lang, sid, grade):
    return await cl_counts_w(*cl_scope(lang, sid, grade))


async def cl_counts_w(w, a):
    tq = f"SELECT id FROM topics WHERE {w}"
    n = lambda sql, args: q1(sql, args)
    return dict(
        topics=(await n(f"SELECT COUNT(*) c FROM topics WHERE {w}", a))["c"],
        questions=(await n(f"SELECT COUNT(*) c FROM questions WHERE topic_id IN ({tq})", a))["c"],
        cards=(await n(f"SELECT COUNT(*) c FROM cards WHERE topic_id IN ({tq})", a))["c"],
        materials=(await n(f"SELECT COUNT(*) c FROM materials WHERE {w}", a))["c"])


async def cl_apply(lang, sid, grade):
    return await cl_apply_w(*cl_scope(lang, sid, grade))


async def cl_apply_w(w, a):
    tq = f"SELECT id FROM topics WHERE {w}"
    qq = f"SELECT id FROM questions WHERE topic_id IN ({tq})"
    cq = f"SELECT id FROM cards WHERE topic_id IN ({tq})"
    mq = f"SELECT id FROM materials WHERE {w}"
    c = await cl_counts_w(w, a)
    await DB.commit()
    backup = f"{DB_PATH}.bak-clean-{int(time.time() * 1000)}"
    await DB.execute("VACUUM INTO ?", (backup,))
    for old in sorted(glob.glob(f"{DB_PATH}.bak-clean-*"))[:-5]:  # храним 5 последних копий
        try:
            os.remove(old)
        except OSError:
            pass
    steps = [
        (f"DELETE FROM answers WHERE question_id IN ({qq})", a),
        (f"DELETE FROM rewarded WHERE question_id IN ({qq})", a),
        (f"DELETE FROM translated WHERE kind='question' AND (src_id IN ({qq}) OR dst_id IN ({qq}))", a + a),
        (f"DELETE FROM questions WHERE topic_id IN ({tq})", a),
        (f"DELETE FROM user_cards WHERE card_id IN ({cq})", a),
        (f"DELETE FROM translated WHERE kind='card' AND (src_id IN ({cq}) OR dst_id IN ({cq}))", a + a),
        (f"DELETE FROM cards WHERE topic_id IN ({tq})", a),
        (f"DELETE FROM translated WHERE kind='material' AND (src_id IN ({mq}) OR dst_id IN ({mq}))", a + a),
        (f"DELETE FROM materials WHERE {w}", a),
        (f"DELETE FROM answers WHERE topic_id IN ({tq})", a),
        (f"DELETE FROM translated WHERE kind='topic' AND (src_id IN ({tq}) OR dst_id IN ({tq}))", a + a),
        (f"DELETE FROM topics WHERE {w}", a),
    ]
    for sql, args in steps:
        await DB.execute(sql, args)
    await DB.commit()
    c["backup"] = backup
    return c


async def ad_sd(t, state, a):
    """Удаление предмета целиком: все его темы, вопросы, карточки и конспекты на всех языках."""
    sid = int(a[0])
    s = await q1("SELECT * FROM subjects WHERE id=?", (sid,))
    if not s:
        return await show(t, "Предмет уже удалён.", kb([("⬅️ Предметы", "ad:subj")]))
    w, args = "subject_id=?", [sid]
    if len(a) == 1:
        c = await cl_counts_w(w, args)
        return await show(t, f"🗑 <b>Удалить предмет «{esc(s['name'])}»?</b>\n\n⚠️ Будет удалено <b>навсегда</b> на всех языках и во всех классах:\n"
                             f"вопросов — {c['questions']}\nкарточек — {c['cards']}\nконспектов — {c['materials']}\nтем — {c['topics']}\n\n"
                             "Сам предмет тоже исчезнет из меню. Перед удалением бот сохранит копию базы.",
                   kb([("🗑 Да, удалить", f"ad:sd:{sid}:go")], [("↩️ Отмена", f"ad:s:{sid}:0")]))
    try:
        c = await cl_apply_w(w, args)
        await ex("DELETE FROM subjects WHERE id=?", (sid,))
    except Exception as e:
        log.exception("subject delete")
        return await show(t, f"❌ Ошибка: {e!r}\nКопия базы сохраняется перед удалением.", kb([("⬅️ Предметы", "ad:subj")]))
    await show(t, f"✅ Предмет «{esc(s['name'])}» удалён: вопросов {c['questions']}, карточек {c['cards']}, конспектов {c['materials']}, тем {c['topics']}.\n"
                  f"Копия базы: <code>{hx(os.path.basename(c['backup']))}</code>", kb([("⬅️ Предметы", "ad:subj")]))


async def ad_cl(t, state, a):
    """Очистка контента: язык → предмет → класс → подтверждение."""
    lang = a[0] if len(a) > 0 else None
    sid = int(a[1]) if len(a) > 1 else None
    grade = int(a[2]) if len(a) > 2 else None
    go = len(a) > 3 and a[3] == "go"
    head = "🗑 <b>Очистка контента</b>\n\n"
    if lang is None:
        rows = []
        for l in LANGS:
            n = (await q1("SELECT COUNT(*) c FROM questions x JOIN topics t ON t.id=x.topic_id WHERE t.lang=? AND t.grade>0", (l,)))["c"]
            rows.append([(f"{LNAME[l]} · вопросов {n}", f"ad:cl:{l}")])
        return await show(t, head + "Шаг 1 — выбери <b>язык</b>:", kb(*rows, [("⬅️ Контент", "ad:content")]))
    if sid is None:
        subs = await q("SELECT s.id, s.name, s.emoji, (SELECT COUNT(*) FROM questions x JOIN topics t ON t.id=x.topic_id "
                       "WHERE t.subject_id=s.id AND t.lang=? AND t.grade>0) n FROM subjects s ORDER BY s.id", (lang,))
        return await show(t, head + f"Язык: <b>{LNAME[lang]}</b>\nШаг 2 — выбери <b>предмет</b>:", kb(
            [("📚 Все предметы", f"ad:cl:{lang}:0")],
            *grid([(f"{s['emoji']} {s['name']} ({s['n']})", f"ad:cl:{lang}:{s['id']}") for s in subs if s["n"]], 2),
            [("⬅️ Назад", "ad:cl")]))
    subj = await q1("SELECT * FROM subjects WHERE id=?", (sid,)) if sid else None
    info = f"Язык: <b>{LNAME[lang]}</b> · предмет: <b>{esc(subj['name']) if subj else 'все'}</b>"
    if grade is None:
        gr = {r["grade"]: r["n"] for r in await q(
            "SELECT t.grade, COUNT(*) n FROM questions x JOIN topics t ON t.id=x.topic_id WHERE t.lang=? AND t.grade>0"
            + (" AND t.subject_id=?" if sid else "") + " GROUP BY t.grade", (lang, sid) if sid else (lang,))}
        return await show(t, head + info + "\nШаг 3 — выбери <b>класс</b>:", kb(
            [("🎓 Все классы", f"ad:cl:{lang}:{sid}:0")],
            *grid([(f"{g} класс ({gr.get(g, 0)})", f"ad:cl:{lang}:{sid}:{g}") for g in range(5, 12)], 3),
            [("⬅️ Назад", f"ad:cl:{lang}")]))
    info += f" · класс: <b>{grade if grade else 'все'}</b>"
    back = f"ad:cl:{lang}:{sid}"
    if not go:
        c = await cl_counts(lang, sid, grade)
        if not any(c.values()):
            return await show(t, head + info + "\n\nТут пусто, удалять нечего.", kb([("⬅️ Назад", back)]))
        return await show(t, head + info + f"\n\n⚠️ Будет удалено <b>навсегда</b>:\nвопросов — {c['questions']}\nкарточек — {c['cards']}\n"
                             f"конспектов — {c['materials']}\nтем — {c['topics']}\n\n"
                             "Ответы учеников на эти вопросы тоже удалятся. Перед удалением бот сохранит копию базы.",
                   kb([("🗑 Да, удалить", f"ad:cl:{lang}:{sid}:{grade}:go")], [("↩️ Отмена", back)]))
    try:
        c = await cl_apply(lang, sid, grade)
    except Exception as e:
        log.exception("cleanup")
        return await show(t, f"❌ Ошибка: {e!r}\nКопия базы сохраняется перед удалением.", kb([("⬅️ Назад", back)]))
    await show(t, head + info + f"\n\n✅ Удалено: вопросов {c['questions']}, карточек {c['cards']}, конспектов {c['materials']}, тем {c['topics']}.\n"
                  f"Копия базы: <code>{hx(os.path.basename(c['backup']))}</code>", kb([("🗑 Ещё", "ad:cl"), ("⬅️ Контент", "ad:content")]))


async def build_export(lang=None, tid=None):
    sql = ("SELECT t.*, s.name sname, s.category, s.emoji FROM topics t JOIN subjects s ON s.id=t.subject_id WHERE t.grade>0")
    args = []
    if tid:
        sql += " AND t.id=?"; args.append(tid)
    if lang:
        sql += " AND t.lang=?"; args.append(lang)
    tops = await q(sql + " ORDER BY s.id, t.grade, t.id", args)
    subjects = {}
    mats_done = set()
    for tp in tops:
        s = subjects.setdefault(tp["subject_id"], {"category": tp["category"], "name": tp["sname"], "emoji": tp["emoji"], "topics": []})
        qs = await q("SELECT * FROM questions WHERE topic_id=? AND active=1 AND only_ch=0 ORDER BY id", (tp["id"],))
        item = {"grade": tp["grade"], "name": tp["name"], "lang": tp["lang"],
                "questions": [{"q": x["text"], "options": json.loads(x["options"]), "answer": x["answer"],
                               "explanation": x["explanation"], "difficulty": x["difficulty"]} for x in qs],
                "cards": [{"front": c["front"], "back": c["back"]} for c in await q("SELECT * FROM cards WHERE topic_id=?", (tp["id"],))]}
        key = (tp["subject_id"], tp["grade"], tp["lang"])
        if not tid and key not in mats_done:
            mats_done.add(key)
            item["materials"] = [{"title": m["title"], "text": m["text"]} for m in await q(
                "SELECT * FROM materials WHERE subject_id=? AND grade=? AND lang=?", key)]
        s["topics"].append(item)
    obj = {"lang": lang or "ru", "subjects": list(subjects.values())}
    if lang and not tid:
        obj["facts"] = [f["text"] for f in await q("SELECT text FROM facts WHERE lang=? ORDER BY id", (lang,))]
    return obj


async def ad_exp(t, state, a):
    await show(t, "📤 <b>Экспорт в файл</b>\n\nПолучишь .json в том же формате, что и для импорта — "
                  "его можно отредактировать и загрузить обратно.\n(Файл одной темы — в карточке темы.)",
               kb(*grid([(f"📤 {LNAME[l]}", f"ad:ex:l:{l}") for l in LANGS], 3), [("📤 Всё (3 файла)", "ad:ex:l:all")], [("⬅️ Контент", "ad:content")]))


async def ad_ex(t, state, a):
    kind, arg = a[0], a[1]
    jobs = []
    if kind == "t":
        jobs.append((f"topic_{arg}.json", await build_export(tid=int(arg))))
    else:
        for l in (LANGS if arg == "all" else (arg,)):
            jobs.append((f"studyverse_{l}.json", await build_export(lang=l)))
    for fn, obj in jobs:
        n = sum(len(tp["questions"]) for s in obj["subjects"] for tp in s["topics"])
        await t.message.answer_document(BufferedInputFile(json.dumps(obj, ensure_ascii=False, indent=1).encode("utf-8"), filename=fn),
                                        caption=f"Вопросов в файле: {n}")


# --- задания дня и недели ---
def period_title(kind):
    return "Задание дня" if kind == "d" else "Недельный челлендж"


async def ad_daily(t, state, a):
    await show(t, "📅 <b>Задания дня и недели</b>\n\nЗдесь ты решаешь, какие вопросы увидят ученики в «Испытании дня» (5 вопросов) "
                  "и «Недельном челлендже» (15 вопросов) — отдельно для каждого языка.\nЕсли ничего не задавать, "
                  "бот выберет случайные вопросы сам.", kb(
        [("📅 Задание дня", "ad:dl:d"), ("🏆 Недельный челлендж", "ad:dl:w")], [("⬅️ Админ-меню", "ad:home")]))


async def ad_dl(t, state, a):
    kind = a[0]
    if len(a) == 1:
        return await show(t, f"<b>{period_title(kind)}</b>\nВыбери язык:", kb([(LNAME[l], f"ad:dl:{kind}:{l}") for l in LANGS], [("⬅️ Назад", "ad:daily")]))
    lang = a[1]
    tod = datetime.now(tz())
    if kind == "d":
        opts = [("Сегодня", today()), ("Завтра", (tod + timedelta(days=1)).strftime("%Y-%m-%d")),
                ("Послезавтра", (tod + timedelta(days=2)).strftime("%Y-%m-%d"))]
    else:
        nx = (tod + timedelta(days=7)).isocalendar()
        opts = [("Эта неделя", week_key()), ("Следующая неделя", f"{nx[0]}-W{nx[1]:02d}")]
    await show(t, f"<b>{period_title(kind)}</b> · {LNAME[lang]}\nВыбери период:", kb(
        *grid([(f"{n} ({p})", f"ad:dp:{kind}:{lang}:{p}") for n, p in opts], 1),
        [("📆 Другая дата" if kind == "d" else "📆 Другая неделя", f"ad:dc:{kind}:{lang}")], [("⬅️ Назад", f"ad:dl:{kind}")]))


async def ad_dc(t, state, a):
    kind, lang = a[0], a[1]
    hint = "ГГГГ-ММ-ДД, например 2026-12-01" if kind == "d" else "ГГГГ-Www, например 2026-W50"
    await ask(t, state, "dperiod", f"Введи {'дату' if kind == 'd' else 'неделю'} в формате <code>{hint}</code>:", back=f"ad:dl:{kind}:{lang}", kind=kind, lang=lang)


def valid_period(kind, p):
    try:
        if kind == "d":
            datetime.strptime(p, "%Y-%m-%d")
        else:
            return bool(re.fullmatch(r"\d{4}-W(0[1-9]|[1-4]\d|5[0-3])", p))
        return True
    except ValueError:
        return False


async def period_view(t, kind, lang, period, note=""):
    kname = "daily" if kind == "d" else "weekly"
    key = f"{period}:{lang}"
    row = await q1("SELECT items FROM challenge_items WHERE kind=? AND period=?", (kname, key))
    done = (await q1("SELECT COUNT(*) c FROM challenges WHERE kind=? AND period=?", (kname, key)))["c"]
    ids = json.loads(row["items"]) if row else []
    qs = await get_questions(ids)
    lst = "\n".join(f"{i}. #{x['id']} {esc(x['text'][:60])}" for i, x in enumerate(qs, 1)) or "—"
    src = f"✍️ задано ({len(ids)} вопр.)" if row else "🎲 не задано — бот выберет случайные при первом открытии"
    text = (f"📅 <b>{period_title(kind)}</b> · {LNAME[lang]} · <b>{period}</b>\n{note}\nСтатус: {src}\n"
            f"Уже проходили: <b>{done}</b>\n\n<b>Вопросы:</b>\n{lst}")
    if done and row:
        text += "\n\n⚠️ Часть учеников уже начала — изменения увидят только те, кто ещё не открывал задание."
    base = f"ad:da:{kind}:{lang}:{period}"
    await show(t, text, kb([("🎲 Сформировать случайно", f"{base}:auto")], [("✍️ Написать новые вопросы", f"{base}:write")],
                           [("🔢 Выбрать по номерам (ID)", f"{base}:ids")], [("🗑 Сбросить", f"{base}:reset")],
                           [("⬅️ Назад", f"ad:dl:{kind}:{lang}")]))


async def ad_dp(t, state, a):
    await period_view(t, a[0], a[1], a[2])


async def ad_da(t, state, a):
    kind, lang, period, act = a
    kname = "daily" if kind == "d" else "weekly"
    key = f"{period}:{lang}"
    n = 5 if kind == "d" else 15
    back = f"ad:dp:{kind}:{lang}:{period}"
    if act == "auto":
        ids = await pick(n, lang=lang)
        if not ids:
            return await period_view(t, kind, lang, period, "⚠️ На этом языке нет вопросов.\n")
        await ex("INSERT OR REPLACE INTO challenge_items VALUES(?,?,?)", (kname, key, json.dumps(ids)))
        return await period_view(t, kind, lang, period, "✅ Набор сформирован.\n")
    if act == "reset":
        await ex("DELETE FROM challenge_items WHERE kind=? AND period=?", (kname, key))
        return await period_view(t, kind, lang, period, "🗑 Сброшено.\n")
    if act == "write":
        return await ask(t, state, "dwrite", f"✍️ <b>Новые вопросы для задания</b> ({LNAME[lang]}, {period})\n\n"
                         f"Они попадут <b>только</b> в это задание и не появятся в обычных тестах.\n\nФормат:\n{QUESTION_FORMAT}",
                         back=back, kind=kind, lang=lang, period=period)
    if act == "ids":
        return await ask(t, state, "dids", f"🔢 Отправь ID вопросов через запятую (до {n}).\nID виден в карточке вопроса "
                         f"(📂 Предметы → тема → вопрос) и в списке выше.", back=back, kind=kind, lang=lang, period=period)


# --- пользователи ---
async def ad_users(t, state, a):
    await show(t, "👥 <b>Пользователи</b>\n\nНайди человека по <b>@username</b>, ID или имени — откроется карточка: "
                  "Premium, статистика, платежи, управление.", kb(
        [("🔎 Найти пользователя", "ad:uf")],
        [("👑 С Premium", "ad:ul:prem:0"), ("🆕 Новые", "ad:ul:new:0")],
        [("🏆 Топ по XP", "ad:ul:top:0"), ("🚫 Забаненные", "ad:ul:ban:0")], [("⬅️ Админ-меню", "ad:home")]))


async def ad_uf(t, state, a):
    await ask(t, state, "find", "🔎 Отправь <b>@username</b>, ID или часть имени:", back="ad:users")


def ulabel(u):
    return f"{uref(u)} · {u['name'][:18]} · {u['xp']} XP" + (" 👑" if u["premium_until"] > now() else "")


async def ad_ul(t, state, a):
    kind, page = a[0], int(a[1])
    kinds = {"prem": ("premium_until>?", (now(),), "premium_until DESC", "👑 С Premium"),
             "new": ("1=1", (), "created DESC", "🆕 Новые"), "top": ("1=1", (), "xp DESC", "🏆 Топ по XP"),
             "ban": ("banned=1", (), "created DESC", "🚫 Забаненные")}
    where, wargs, order, title = kinds[kind]
    total = (await q1(f"SELECT COUNT(*) c FROM users WHERE {where}", wargs))["c"]
    npg, page = pages(total, page)
    rows = await q(f"SELECT * FROM users WHERE {where} ORDER BY {order} LIMIT ? OFFSET ?", wargs + (PAGE, page * PAGE))
    btns = grid([(ulabel(u), f"ad:u:{u['id']}") for u in rows], 1)
    if npg > 1:
        btns.append(nav(f"ad:ul:{kind}", page, npg))
    await show(t, f"{title} — {total}" + ("" if rows else "\n\nПусто."), kb(*btns, [("⬅️ Пользователи", "ad:users")]))


async def user_card(uid):
    u = await get_user(uid)
    if not u:
        return None, None
    lv = level_of(u["xp"])
    acc = round(100 * u["correct_total"] / u["answered_total"]) if u["answered_total"] else 0
    pays = await q1("SELECT COUNT(*) n, COALESCE(SUM(stars),0) s FROM payments WHERE user_id=?", (uid,))
    clan = await q1("SELECT name FROM clans WHERE id=?", (u["clan_id"],)) if u["clan_id"] else None
    prem = (f"✅ до <b>{fmt_ts(u['premium_until'])}</b>" if u["premium_until"] > now() else "нет")
    text = (f"👤 <b>{esc(u['name'])}</b>  {esc('@' + u['username']) if u['username'] else '(без username)'}\n"
            f"ID: <code>{uid}</code>\nЯзык: {u['lang'] or 'не выбран'} · класс: {u['grade'] or '—'}\n"
            f"Регистрация: {fmt_ts(u['created'])} · активность: {u['last_active'] or '—'}\n\n"
            f"Уровень {lv} · XP {u['xp']} (за неделю {u['weekly_xp']})\n"
            f"Тестов {u['tests_done']} · ответов {u['answered_total']} · точность {acc}%\n"
            f"Серия {u['streak']} дн. · побед {u['wins']}" + (f" · клан «{esc(clan['name'])}»" if clan else "") + "\n\n"
            f"👑 Premium: {prem}\n🧾 Платежей: {pays['n']} на {pays['s']} ⭐\n"
            f"Статус: {'🚫 заблокирован' if u['banned'] else '✅ активен'}" + ("\n👮 Администратор" if is_adm(uid) else ""))
    return u, text


def user_kb(u):
    uid = u["id"]
    return kb([("🎁 Выдать Premium", f"ad:ua:{uid}:pg"), ("❌ Снять Premium", f"ad:ua:{uid}:pr")],
              [("✅ Разбанить" if u["banned"] else "🚫 Забанить", f"ad:ua:{uid}:bn"), ("✉️ Написать", f"ad:ua:{uid}:msg")],
              [("🧾 Платежи", f"ad:ua:{uid}:pay"), ("🗑 Удалить все данные", f"ad:ua:{uid}:pu")],
              [("🔄 Обновить", f"ad:u:{uid}"), ("⬅️ Пользователи", "ad:users")])


async def ad_u(t, state, a):
    u, text = await user_card(int(a[0]))
    if not u:
        return await show(t, "Пользователь не найден.", kb([("⬅️ Пользователи", "ad:users")]))
    await show(t, text, user_kb(u))


async def purge_user(uid, with_payments=False):
    st = {}
    for tcs in await q("SELECT items FROM custom_tests WHERE owner=?", (uid,)):
        ids = json.loads(tcs["items"])
        if ids:
            await ex(f"DELETE FROM questions WHERE topic_id=0 AND id IN ({','.join('?' * len(ids))})", ids)
    tables = [("answers", "user_id"), ("rewarded", "user_id"), ("achievements", "user_id"), ("challenges", "user_id"),
              ("user_cards", "user_id"), ("tournament_results", "user_id"), ("sessions", "user_id"), ("custom_tests", "owner")]
    if with_payments:
        tables.append(("payments", "user_id"))
    for tb, col in tables:
        st[tb] = (await ex(f"DELETE FROM {tb} WHERE {col}=?", (uid,))).rowcount
    st["battles"] = (await ex("DELETE FROM battles WHERE p1=? OR p2=?", (uid, uid))).rowcount
    for cl in await q("SELECT id FROM clans WHERE owner=?", (uid,)):
        nxt = await q1("SELECT id FROM users WHERE clan_id=? AND id!=? LIMIT 1", (cl["id"], uid))
        if nxt:
            await ex("UPDATE clans SET owner=? WHERE id=?", (nxt["id"], cl["id"]))
        else:
            await ex("DELETE FROM clans WHERE id=?", (cl["id"],))
    await ex("DELETE FROM admins WHERE id=?", (uid,))
    DB_ADMINS.discard(uid)
    st["user"] = (await ex("DELETE FROM users WHERE id=?", (uid,))).rowcount
    LANG.pop(uid, None)
    return st


def purge_confirm_text(u):
    return (f"⚠️ <b>Удалить ВСЕ данные пользователя?</b>\n\n{esc(u['name'])} {esc(uref(u))} · ID <code>{u['id']}</code>\n\n"
            "Будут стёрты: профиль, XP, статистика, ответы, достижения, сессии, карточки, результаты заданий и турниров, "
            "битвы, собственные тесты, Premium. Если он владелец клана — клан перейдёт другому участнику.\n"
            "Платежи по умолчанию <b>сохраняются</b> (для учёта и возвратов). Человек сможет зарегистрироваться заново.\n\n"
            "Это действие нельзя отменить.")


async def ad_ua(t, state, a):
    uid, act = int(a[0]), a[1]
    u = await get_user(uid)
    if not u:
        return await show(t, "Пользователь не найден.", kb([("⬅️ Пользователи", "ad:users")]))
    if act == "pg":
        return await show(t, f"🎁 <b>Выдать Premium</b>\n{esc(u['name'])} {esc(uref(u))}\nНа сколько дней?", kb(
            [(f"{d} дн.", f"ad:ua:{uid}:g:{d}") for d in (7, 30)], [(f"{d} дн.", f"ad:ua:{uid}:g:{d}") for d in (90, 365)],
            [("⬅️ Назад", f"ad:u:{uid}")]))
    if act == "g":
        days = int(a[2])
        until = max(u["premium_until"], now()) + days * 86400
        await ex("UPDATE users SET premium_until=? WHERE id=?", (until, uid))
        await send(uid, f"🎁 Тебе выдан Premium на {days} дн.!")
        return await ad_u(t, state, [str(uid)])
    if act == "pr":
        await ex("UPDATE users SET premium_until=0 WHERE id=?", (uid,))
        await send(uid, "ℹ️ Premium снят администратором.")
    elif act == "bn":
        if is_owner(uid):
            return await show(t, "Нельзя заблокировать владельца.", kb([("⬅️ Назад", f"ad:u:{uid}")]))
        await ex("UPDATE users SET banned=1-banned WHERE id=?", (uid,))
    elif act == "msg":
        return await ask(t, state, "msg_user", f"✉️ Напиши сообщение для {esc(u['name'])} {esc(uref(u))}:", back=f"ad:u:{uid}", uid=uid)
    elif act == "pay":
        rows = await q("SELECT * FROM payments WHERE user_id=? ORDER BY ts DESC LIMIT 15", (uid,))
        txt = "🧾 <b>Платежи</b> " + esc(uref(u)) + "\n\n" + ("\n".join(
            f"{fmt_ts(p['ts'])} · {p['plan']} · {p['stars']} ⭐\n<code>{esc(p['charge_id'])}</code>" for p in rows) or "Платежей нет.")
        return await show(t, txt, kb([("⬅️ Назад", f"ad:u:{uid}")]))
    elif act == "pu":
        if is_owner(uid):
            return await show(t, "⛔ Данные владельца удалить нельзя.", kb([("⬅️ Назад", f"ad:u:{uid}")]))
        return await show(t, purge_confirm_text(u), kb([("🗑 Удалить всё (платежи оставить)", f"ad:ua:{uid}:puy")],
                                                        [("🗑 Удалить всё и платежи тоже", f"ad:ua:{uid}:puyp")], [("↩️ Отмена", f"ad:u:{uid}")]))
    elif act in ("puy", "puyp"):
        if is_owner(uid):
            return
        st = await purge_user(uid, with_payments=act == "puyp")
        return await show(t, f"🗑 Данные пользователя <code>{uid}</code> удалены.\nОтветов: {st['answers']}, сессий: {st['sessions']}, "
                             f"битв: {st['battles']}, платежей удалено: {st.get('payments', 0)}.", kb([("⬅️ Пользователи", "ad:users")]))
    await ad_u(t, state, [str(uid)])


# --- администраторы (только владелец) ---
async def ad_admins(t, state, a):
    if not is_owner(t.from_user.id):
        return await show(t, "⛔ Управлять администраторами может только владелец бота.", kb([("⬅️ Админ-меню", "ad:home")]))
    if a and a[0] == "rm":
        await ex("DELETE FROM admins WHERE id=?", (int(a[1]),))
        await load_admins()
    if a and a[0] == "add":
        return await ask(t, state, "add_admin", "➕ Отправь <b>ID</b> нового администратора (число) или его <b>@username</b>, "
                         "если он уже запускал бота.\nID можно узнать у @userinfobot.", back="ad:admins")
    rows = await q("SELECT * FROM admins ORDER BY ts")
    lines = []
    for oid in sorted(ADMIN_IDS):
        u = await get_user(oid)
        lines.append(f"👑 <code>{oid}</code> {esc(uref(u)) if u else ''} — владелец")
    btns = []
    for r_ in rows:
        u = await get_user(r_["id"])
        lines.append(f"👮 <code>{r_['id']}</code> {esc(uref(u)) if u else ''}")
        btns.append([(f"❌ Убрать {uref(u) if u else r_['id']}", f"ad:admins:rm:{r_['id']}")])
    await show(t, "👮 <b>Администраторы</b>\n\n" + "\n".join(lines) + "\n\nАдминистратор получает доступ ко всей панели, "
               "кроме управления администраторами (это может только владелец).", kb([("➕ Добавить администратора", "ad:admins:add")], *btns, [("⬅️ Админ-меню", "ad:home")]))


async def add_admin(uid, by):
    await ex("INSERT OR IGNORE INTO admins VALUES(?,?,?)", (uid, by, now()))
    await load_admins()
    await send(uid, raw("👮 Тебе выданы права администратора STUDYVERSE.\nОткрой панель командой /admin"))


# --- платежи ---
async def ad_pay(t, state, a):
    rows = await q("SELECT p.*, u.username, u.name FROM payments p LEFT JOIN users u ON u.id=p.user_id ORDER BY p.ts DESC LIMIT 15")
    tot = await q1("SELECT COUNT(*) n, COALESCE(SUM(stars),0) s FROM payments")
    text = (f"💰 <b>Платежи</b>\nВсего: <b>{tot['n']}</b> на <b>{tot['s']}</b> ⭐\n\n<b>Последние:</b>\n" + (
        "\n".join(f"{fmt_ts(p['ts'])} · {esc('@' + p['username']) if p['username'] else p['user_id']} · {p['plan']} · {p['stars']} ⭐" for p in rows) or "—"))
    await show(t, text, kb(*grid([(f"👤 {('@' + p['username']) if p['username'] else p['user_id']}", f"ad:u:{p['user_id']}") for p in rows[:6]], 2),
                           [("⬅️ Админ-меню", "ad:home")]))


# --- рассылка ---
AUD = {"all": ("Все", "1=1", ()), "en": ("English", "lang='en'", ()), "ru": ("Русский", "COALESCE(lang,'ru')='ru'", ()),
       "uk": ("Українська", "lang='uk'", ()), "prem": ("С Premium", "premium_until>?", None), "free": ("Без Premium", "premium_until<=?", None)}


async def aud_ids(code):
    _, where, args = AUD[code]
    args = (now(),) if args is None else args
    return [x["id"] for x in await q(f"SELECT id FROM users WHERE banned=0 AND {where}", args)]


async def ad_bc(t, state, a):
    if not a:
        cnt = {k: len(await aud_ids(k)) for k in AUD}
        return await show(t, "📣 <b>Рассылка</b>\nКому отправить?", kb(
            *grid([(f"{AUD[k][0]} ({cnt[k]})", f"ad:bc:{k}") for k in AUD], 2), [("⬅️ Админ-меню", "ad:home")]))
    code = a[0]
    await ask(t, state, "bc_text", f"📣 Аудитория: <b>{AUD[code][0]}</b> ({len(await aud_ids(code))} чел.)\n\nОтправь текст рассылки одним сообщением:",
              back="ad:bc", aud=code)


async def ad_bcgo(t, state, a):
    code, text = a[0], BC_DRAFTS.pop(t.from_user.id, None)
    if not text:
        return await show(t, "Черновик не найден.", kb([("⬅️ Админ-меню", "ad:home")]))
    ids = await aud_ids(code)
    await show(t, f"📤 Отправляю {len(ids)} получателям…")
    ok = 0
    for uid in ids:
        ok += await send(uid, esc(text))
        await asyncio.sleep(0.05)
    await show(t, f"✅ Рассылка завершена: доставлено <b>{ok}</b> из {len(ids)}.", kb([("⬅️ Админ-меню", "ad:home")]))


BC_DRAFTS = {}


# --- турниры ---
async def ad_tour(t, state, a):
    rows = await q("SELECT t.*, (SELECT COUNT(*) FROM tournament_results WHERE tid=t.id) n FROM tournaments t ORDER BY id DESC LIMIT 8")
    lines = [f"{'🟢' if x['status'] == 'open' and x['end'] > now() else '⚪'} <b>#{x['id']}</b> {esc(x['title'])} · {x['lang']} · "
             f"до {fmt_ts(x['end'])} · {x['n']}/{x['max_players']}" for x in rows]
    btns = [[(f"🔒 Закрыть #{x['id']}", f"ad:trc:{x['id']}")] for x in rows if x["status"] == "open" and x["end"] > now()]
    await show(t, "🏟 <b>Турниры</b>\n\n" + ("\n".join(lines) or "Пока нет турниров."), kb([("➕ Создать турнир", "ad:tn")], *btns, [("⬅️ Админ-меню", "ad:home")]))


async def ad_trc(t, state, a):
    await ex("UPDATE tournaments SET status='closed' WHERE id=?", (int(a[0]),))
    await ad_tour(t, state, [])


async def ad_tn(t, state, a):
    if not a:
        return await show(t, "🏟 <b>Новый турнир</b>\nШаг 1 — язык:", kb([(LNAME[l], f"ad:tn:{l}") for l in LANGS], [("⬅️ Назад", "ad:tour")]))
    if len(a) == 1:
        subs = await q("SELECT id,name,emoji FROM subjects ORDER BY id")
        return await show(t, "Шаг 2 — предмет:", kb([("🎲 Все предметы", f"ad:tn:{a[0]}:0")], *grid([(f"{s['emoji']} {s['name']}", f"ad:tn:{a[0]}:{s['id']}") for s in subs], 2)))
    if len(a) == 2:
        return await show(t, "Шаг 3 — сколько времени идёт турнир?", kb(
            [(f"{h} ч", f"ad:tn:{a[0]}:{a[1]}:{h}") for h in (6, 24, 48)], [(f"{h} ч", f"ad:tn:{a[0]}:{a[1]}:{h}") for h in (72, 168)]))
    await ask(t, state, "tr_title", "Шаг 4 — введи <b>название</b> турнира:", back="ad:tour", lang=a[0], sid=int(a[1]), hours=int(a[2]))


# --- ввод текста (мастера) ---
@admin_r.message(AD.input, F.text, ~F.text.startswith("/"))
async def ad_text(m: Message, state: FSMContext):
    d = await state.get_data()
    act, txt, uid = d.get("act"), m.text.strip(), m.from_user.id
    home = [("⬅️ Админ-меню", "ad:home")]
    if act in ("aq", "dwrite"):
        qs, errs = parse_questions(txt)
        if not qs:
            return await m.answer("⚠️ Не получилось разобрать:\n" + "\n".join(errs or ["вопросы не найдены"]) + "\n\nИсправь и отправь ещё раз.")
        if act == "aq":
            ids, dup = await insert_questions(d["tid"], qs)
            total = (await q1("SELECT COUNT(*) c FROM questions WHERE topic_id=? AND active=1", (d["tid"],)))["c"]
            msg = f"✅ Добавлено вопросов: <b>{len(ids) - dup}</b>" + (f" (повторов пропущено: {dup})" if dup else "") + f"\nВсего в теме: {total}.\n"
            if errs:
                msg += "\n⚠️ Не разобраны:\n" + "\n".join(errs) + "\n"
            return await m.answer(msg + "\nОтправь следующие вопросы или нажми «Готово».", reply_markup=kb(
                [("📋 Список вопросов", f"ad:ql:{d['tid']}:0")], [("✅ Готово — открыть тему", f"ad:t:{d['tid']}")]))
        tid = await challenge_topic(d["lang"])
        ids, dup = await insert_questions(tid, qs, only_ch=1)
        kname, key = ("daily" if d["kind"] == "d" else "weekly"), f"{d['period']}:{d['lang']}"
        row = await q1("SELECT items FROM challenge_items WHERE kind=? AND period=?", (kname, key))
        cur = json.loads(row["items"]) if row else []
        cur += [i for i in ids if i not in cur]
        await ex("INSERT OR REPLACE INTO challenge_items VALUES(?,?,?)", (kname, key, json.dumps(cur)))
        await state.clear()
        return await period_view(m, d["kind"], d["lang"], d["period"], f"✅ Добавлено вопросов: {len(ids)}.\n")
    if act == "ac":
        n = 0
        for line in txt.splitlines():
            p = [x.strip() for x in line.split("|", 1)]
            if len(p) == 2 and all(p):
                await ex("INSERT INTO cards(topic_id,front,back) VALUES(?,?,?)", (d["tid"], p[0], p[1]))
                n += 1
        return await m.answer(f"🃏 Добавлено карточек: <b>{n}</b>. Отправь ещё или нажми «Готово».", reply_markup=kb(
            [("✅ Готово — открыть тему", f"ad:t:{d['tid']}")]))
    if act == "newtopic":
        if len(txt) > 60:
            return await m.answer("Слишком длинное название (до 60 символов). Ещё раз:")
        tid = await get_or_create_topic(d["sid"], d["grade"], txt, d["lang"])
        if d.get("then") in ("aq", "ac"):
            return await start_input(m, state, d["then"], tid)
        await state.clear()
        return await ad_t(m, state, [str(tid)])
    if act == "am_title":
        await state.update_data(act="am_body", title=txt[:80])
        return await m.answer("Теперь отправь <b>текст конспекта</b> одним сообщением:")
    if act == "am_body":
        await ex("INSERT INTO materials(subject_id,grade,title,text,lang) VALUES(?,?,?,?,?)", (d["sid"], d["grade"], d["title"], txt, d["lang"]))
        await state.clear()
        return await m.answer("📄 Конспект добавлен.", reply_markup=kb([("➕ Ещё", "ad:pk:am")], [("⬅️ Контент", "ad:content")]))
    if act == "fact":
        n = 0
        for line in [x.strip() for x in txt.splitlines() if x.strip()]:
            n += (await ex("INSERT OR IGNORE INTO facts(text,lang) VALUES(?,?)", (line, d["lang"]))).rowcount
        await state.clear()
        return await m.answer(f"💡 Добавлено фактов: <b>{n}</b>.", reply_markup=kb([("⬅️ Контент", "ad:content")]))
    if act == "nsub":
        p = [x.strip() for x in txt.split("|")]
        if len(p) < 2 or p[0] not in CATS:
            return await m.answer("Формат: <code>категория | Название | эмодзи</code>, категория: exact / humanities / natural. Ещё раз:")
        sid = await get_or_create_subject(p[0], p[1], p[2] if len(p) > 2 and p[2] else "📘")
        await state.clear()
        return await m.answer(f"🆕 Предмет создан (ID {sid}).", reply_markup=kb([("📂 Предметы", "ad:subj")]))
    if act == "t_rename":
        await ex("UPDATE topics SET name=? WHERE id=?", (txt[:60], d["tid"]))
        await state.clear()
        return await ad_t(m, state, [str(d["tid"])])
    if act in ("q_text", "q_expl", "q_opts"):
        qid = d["qid"]
        if act == "q_text":
            await ex("UPDATE questions SET text=? WHERE id=?", (txt, qid))
        elif act == "q_expl":
            await ex("UPDATE questions SET explanation=? WHERE id=?", ("" if txt == "-" else txt, qid))
        else:
            opts = parse_options(txt)
            if not opts:
                return await m.answer("Нужен один «+ правильный» и от 1 до 5 «- неверных». Ещё раз:")
            await ex("UPDATE questions SET options=?, answer=0 WHERE id=?", (json.dumps(opts, ensure_ascii=False), qid))
        await state.clear()
        return await ad_q(m, state, [str(qid)])
    if act == "find":
        rows = await find_users(txt)
        await state.clear()
        if not rows:
            return await m.answer("Никого не нашёл 🤷 Проверь @username (человек должен был запускать бота).", reply_markup=kb([("🔎 Искать ещё", "ad:uf")], home))
        if len(rows) == 1:
            u, text = await user_card(rows[0]["id"])
            return await m.answer(text, reply_markup=user_kb(u))
        return await m.answer(f"Найдено: {len(rows)}. Выбери:", reply_markup=kb(*grid([(ulabel(u), f"ad:u:{u['id']}") for u in rows], 1), home))
    if act == "msg_user":
        ok = await send(d["uid"], "📩 Сообщение от администратора:\n\n" + esc(txt))
        await state.clear()
        return await m.answer("✅ Отправлено." if ok else "⚠️ Не доставлено (пользователь заблокировал бота).", reply_markup=kb([("⬅️ К карточке", f"ad:u:{d['uid']}")]))
    if act == "add_admin":
        u = await resolve_user(txt)
        if not u and not txt.lstrip("-").isdigit():
            return await m.answer("Такого @username нет в базе — пусть человек сначала напишет боту /start, или отправь его числовой ID.")
        new_id = u["id"] if u else int(txt)
        await state.clear()
        await add_admin(new_id, uid)
        return await m.answer(f"👮 <code>{new_id}</code> теперь администратор.", reply_markup=kb([("👮 Администраторы", "ad:admins")]))
    if act == "bc_text":
        BC_DRAFTS[uid] = txt
        await state.clear()
        n = len(await aud_ids(d["aud"]))
        return await m.answer(f"📣 <b>Предпросмотр</b> — получат {n} чел. ({AUD[d['aud']][0]}):\n\n{esc(txt)}", reply_markup=kb(
            [(f"✅ Отправить {n} получателям", f"ad:bcgo:{d['aud']}")], [("❌ Отмена", "ad:bc")]))
    if act == "dperiod":
        if not valid_period(d["kind"], txt):
            return await m.answer("Неверный формат. Ещё раз:")
        await state.clear()
        return await period_view(m, d["kind"], d["lang"], txt)
    if act == "dids":
        ids = [int(x) for x in re.findall(r"\d+", txt)]
        found = [x for x in await get_questions(ids)]
        if not found:
            return await m.answer("Не нашёл вопросов с такими ID. Ещё раз:")
        n = 5 if d["kind"] == "d" else 15
        kname, key = ("daily" if d["kind"] == "d" else "weekly"), f"{d['period']}:{d['lang']}"
        await ex("INSERT OR REPLACE INTO challenge_items VALUES(?,?,?)", (kname, key, json.dumps([x["id"] for x in found][:n])))
        await state.clear()
        return await period_view(m, d["kind"], d["lang"], d["period"], f"✅ Задано вопросов: {len(found)}.\n")
    if act == "tr_title":
        ids = await pick(10, subject_id=d["sid"], lang=d["lang"])
        if len(ids) < 3:
            await state.clear()
            return await m.answer("⚠️ На этом языке/предмете меньше 3 вопросов — добавь вопросы и повтори.", reply_markup=kb([("⬅️ Турниры", "ad:tour")]))
        cur = await ex("INSERT INTO tournaments(title,items,start,end,lang) VALUES(?,?,?,?,?)",
                       (txt[:50], json.dumps(ids), now(), now() + d["hours"] * 3600, d["lang"]))
        await state.clear()
        return await m.answer(f"🏟 Турнир #{cur.lastrowid} создан (10 вопросов, 100 мест).", reply_markup=kb([("🏟 Турниры", "ad:tour")]))
    await state.clear()



# ───────────────────────────── Автоперевод контента (DeepL) ─────────────────────────────
DEEPL_KEY = os.getenv("DEEPL_API_KEY", "").strip()
DL_CODES = {"ru": ("RU", "RU"), "en": ("EN", "EN-US"), "uk": ("UK", "UK")}  # (как язык источника, как язык цели)
TL = {"task": None, "stop": False}


class DeepLError(Exception):
    pass


class DeepLQuota(DeepLError):
    pass


def deepl_url(path):
    base = os.getenv("DEEPL_API_URL") or ("https://api-free.deepl.com" if DEEPL_KEY.endswith(":fx") else "https://api.deepl.com")
    return base + path


def deepl_headers():
    return {"Authorization": f"DeepL-Auth-Key {DEEPL_KEY}"}


async def deepl_usage():
    async with aiohttp.ClientSession(headers=deepl_headers()) as s:
        async with s.get(deepl_url("/v2/usage"), timeout=aiohttp.ClientTimeout(total=30)) as r:
            if r.status in (401, 403):
                raise DeepLError("DeepL отклонил ключ (проверь DEEPL_API_KEY)")
            if r.status != 200:
                raise DeepLError(f"DeepL: ошибка {r.status}")
            d = await r.json()
            return d["character_count"], d["character_limit"]


async def deepl_translate(texts, src, dst):
    """Переводит список непустых строк, сохраняя порядок."""
    out, i = [], 0
    async with aiohttp.ClientSession(headers=deepl_headers()) as s:
        while i < len(texts):
            chunk, size = [], 0
            while i < len(texts) and len(chunk) < 40 and size + len(texts[i]) < 60000:
                chunk.append(texts[i]); size += len(texts[i]); i += 1
            if not chunk:  # одна огромная строка
                chunk = [texts[i][:60000]]; i += 1
            body = {"text": chunk, "source_lang": DL_CODES[src][0], "target_lang": DL_CODES[dst][1], "preserve_formatting": True}
            for attempt in range(5):
                async with s.post(deepl_url("/v2/translate"), json=body, timeout=aiohttp.ClientTimeout(total=90)) as r:
                    if r.status == 429 or r.status >= 500:
                        await asyncio.sleep(min(2 ** attempt, 20))
                        continue
                    if r.status == 456:
                        raise DeepLQuota("лимит символов DeepL исчерпан")
                    if r.status in (401, 403):
                        raise DeepLError("DeepL отклонил ключ (проверь DEEPL_API_KEY)")
                    if r.status != 200:
                        raise DeepLError(f"DeepL: ошибка {r.status}")
                    out += [x["text"] for x in (await r.json())["translations"]]
                    break
            else:
                raise DeepLError("DeepL не отвечает (слишком много повторов)")
    return out


async def translate_list(texts, src, dst):
    idx = [i for i, t in enumerate(texts) if t and t.strip()]
    res = await deepl_translate([texts[i] for i in idx], src, dst) if idx else []
    out = list(texts)
    for i, r_ in zip(idx, res):
        out[i] = r_
    return out


async def tl_cleanup():
    for kind, table in (("topic", "topics"), ("question", "questions"), ("card", "cards"), ("material", "materials"), ("fact", "facts")):
        await ex(f"DELETE FROM translated WHERE kind=? AND dst_id NOT IN (SELECT id FROM {table})", (kind,))


async def tl_collect(src, dst, scope):
    """Что ещё не переведено + сколько это символов."""
    await tl_cleanup()
    where, args = "t.grade>0 AND t.lang=?", [src]
    if scope[0] == "s" and scope[1:].isdigit():
        where += " AND t.subject_id=?"; args.append(int(scope[1:]))
    if scope[0] == "t" and scope[1:].isdigit():
        where += " AND t.id=?"; args.append(int(scope[1:]))
    plan, chars = [], 0
    for t in await q(f"SELECT t.* FROM topics t WHERE {where} ORDER BY t.subject_id, t.grade, t.id", args):
        mapped = await q1("SELECT dst_id FROM translated WHERE kind='topic' AND src_id=? AND lang=?", (t["id"], dst))
        qs = await q("SELECT * FROM questions WHERE topic_id=? AND active=1 AND only_ch=0 AND id NOT IN "
                     "(SELECT src_id FROM translated WHERE kind='question' AND lang=?) ORDER BY id", (t["id"], dst))
        cs = await q("SELECT * FROM cards WHERE topic_id=? AND id NOT IN "
                     "(SELECT src_id FROM translated WHERE kind='card' AND lang=?) ORDER BY id", (t["id"], dst))
        if mapped and not qs and not cs:
            continue
        chars += (0 if mapped else len(t["name"])) + sum(len(x["text"]) + len(x["explanation"] or "") + sum(len(o) for o in json.loads(x["options"])) for x in qs) \
            + sum(len(c["front"]) + len(c["back"]) for c in cs)
        plan.append({"topic": t, "dst": mapped["dst_id"] if mapped else None, "qs": qs, "cs": cs})
    mats, facts = [], []
    if scope == "all" or scope[0] == "s":
        mw, margs = "lang=?", [src]
        if scope[0] == "s":
            mw += " AND subject_id=?"; margs.append(int(scope[1:]))
        mats = await q(f"SELECT * FROM materials WHERE {mw} AND id NOT IN (SELECT src_id FROM translated WHERE kind='material' AND lang=?)", margs + [dst])
        chars += sum(len(m["title"]) + len(m["text"]) for m in mats)
    if scope == "all":
        facts = await q("SELECT * FROM facts WHERE lang=? AND id NOT IN (SELECT src_id FROM translated WHERE kind='fact' AND lang=?)", (src, dst))
        chars += sum(len(f["text"]) for f in facts)
    return plan, mats, facts, chars


async def tl_run(chat_id, msg_id, src, dst, scope):
    TL["stop"] = False
    stats = dict(topics=0, questions=0, cards=0, materials=0, facts=0)
    used = 0
    last = [0.0]
    stop_kb = kb([("⏹ Остановить", "ad:tlx")])

    async def progress(text, force=False):
        if not force and time.time() - last[0] < 3:
            return
        last[0] = time.time()
        try:
            await BOT.edit_message_text(raw(text), chat_id=chat_id, message_id=msg_id, reply_markup=stop_kb)
        except Exception:
            pass

    imp = await ex("INSERT INTO imports(ts,admin_id,filename) VALUES(?,?,?)", (now(), chat_id, f"deepl {src}→{dst}"))
    iid = imp.lastrowid
    err = None
    try:
        plan, mats, facts, total = await tl_collect(src, dst, scope)
        for n, p in enumerate(plan, 1):
            if TL["stop"]:
                break
            t = p["topic"]
            texts = [] if p["dst"] else [t["name"]]
            for x in p["qs"]:
                texts += [x["text"], x["explanation"] or ""] + json.loads(x["options"])
            for c in p["cs"]:
                texts += [c["front"], c["back"]]
            res = await translate_list(texts, src, dst)
            used += sum(len(x) for x in texts if x)
            it = iter(res)
            dst_tid = p["dst"]
            if not dst_tid:
                dst_tid = await get_or_create_topic(t["subject_id"], t["grade"], next(it), dst)
                await ex("INSERT OR REPLACE INTO translated VALUES('topic',?,?,?)", (t["id"], dst, dst_tid))
                stats["topics"] += 1
            for x in p["qs"]:
                text, expl = next(it), next(it)
                opts = [next(it) for _ in json.loads(x["options"])]
                old = await q1("SELECT id FROM questions WHERE topic_id=? AND text=?", (dst_tid, text))
                new_id = old["id"] if old else (await ex(
                    "INSERT INTO questions(topic_id,text,options,answer,explanation,difficulty,import_id) VALUES(?,?,?,?,?,?,?)",
                    (dst_tid, text, json.dumps(opts, ensure_ascii=False), x["answer"], expl, x["difficulty"], iid))).lastrowid
                await ex("INSERT OR REPLACE INTO translated VALUES('question',?,?,?)", (x["id"], dst, new_id))
                stats["questions"] += 0 if old else 1
            for c in p["cs"]:
                front, back = next(it), next(it)
                cid = (await ex("INSERT INTO cards(topic_id,front,back,import_id) VALUES(?,?,?,?)", (dst_tid, front, back, iid))).lastrowid
                await ex("INSERT OR REPLACE INTO translated VALUES('card',?,?,?)", (c["id"], dst, cid))
                stats["cards"] += 1
            await progress(f"🌐 <b>Перевод {LNAME[src]} → {LNAME[dst]}</b>\n\nТема {n}/{len(plan)}: {hx(t['name'][:50])}\n"
                           f"Готово: вопросов {stats['questions']}, карточек {stats['cards']}\nСимволов потрачено: {used}")
        for m in ([] if TL["stop"] else mats):
            title, body = await translate_list([m["title"], m["text"]], src, dst)
            used += len(m["title"]) + len(m["text"])
            mid = (await ex("INSERT INTO materials(subject_id,grade,title,text,lang) VALUES(?,?,?,?,?)", (m["subject_id"], m["grade"], title, body, dst))).lastrowid
            await ex("INSERT OR REPLACE INTO translated VALUES('material',?,?,?)", (m["id"], dst, mid))
            stats["materials"] += 1
            await progress(f"🌐 <b>Перевод {LNAME[src]} → {LNAME[dst]}</b>\n\nКонспекты: {stats['materials']}/{len(mats)}")
        if facts and not TL["stop"]:
            res = await translate_list([f["text"] for f in facts], src, dst)
            used += sum(len(f["text"]) for f in facts)
            for f, text in zip(facts, res):
                await ex("INSERT OR IGNORE INTO facts(text,lang) VALUES(?,?)", (text, dst))
                row = await q1("SELECT id FROM facts WHERE text=? AND lang=?", (text, dst))
                await ex("INSERT OR REPLACE INTO translated VALUES('fact',?,?,?)", (f["id"], dst, row["id"]))
                stats["facts"] += 1
    except DeepLQuota as e:
        err = f"⚠️ {e}. Всё, что успели, сохранено — запусти перевод снова, когда лимит обновится."
    except DeepLError as e:
        err = f"⚠️ {e}"
    except Exception as e:
        log.exception("deepl run")
        err = f"⚠️ Ошибка перевода: {e!r}"
    await ex("UPDATE imports SET questions=?, cards=?, materials=?, facts=? WHERE id=?",
             (stats["questions"], stats["cards"], stats["materials"], stats["facts"], iid))
    TL["task"] = None
    head = "⏹ <b>Перевод остановлен</b>" if TL["stop"] else ("❌ <b>Перевод прерван</b>" if err else "✅ <b>Перевод завершён</b>")
    text = (f"{head} ({LNAME[src]} → {LNAME[dst]})\n\nНовых тем: {stats['topics']}, вопросов: {stats['questions']}, карточек: {stats['cards']}, "
            f"конспектов: {stats['materials']}, фактов: {stats['facts']}\nСимволов потрачено: {used}" + (f"\n\n{err}" if err else "")
            + f"\n\nМашинный перевод лучше выборочно проверить: 📂 Предметы и темы → язык {dst.upper()}.\nОткатить весь прогон можно в «🕘 История импортов» (№{iid}).")
    try:
        await BOT.edit_message_text(raw(text), chat_id=chat_id, message_id=msg_id, reply_markup=kb([("🌐 Автоперевод", "ad:tl")], [("⬅️ Админ-меню", "ad:home")]))
    except Exception:
        await send(chat_id, raw(text))


async def ad_tl(t, state, a):
    if not DEEPL_KEY:
        return await show(t, "🌐 <b>Автоперевод через DeepL</b>\n\nКлюч не подключён.\n1. Зарегистрируйся на deepl.com → API (тариф <b>Free</b>, "
                             "по условиям DeepL до 500 000 символов в месяц, карта может понадобиться для регистрации).\n"
                             "2. Скопируй «Authentication Key».\n3. На сервере добавь в файл <code>.env</code> строку\n"
                             "<code>DEEPL_API_KEY=твой_ключ</code>\n4. <code>sudo systemctl restart studyverse</code>\n\nПосле этого здесь появятся кнопки перевода.",
                          kb([("⬅️ Контент", "ad:content")]))
    try:
        used, limit = await deepl_usage()
        usage = f"Лимит DeepL: использовано <b>{used}</b> из <b>{limit}</b> символов"
    except Exception as e:
        usage = f"⚠️ {e}"
    busy = "\n\n⏳ <b>Сейчас идёт перевод</b> — дождись окончания или останови." if TL["task"] else ""
    if not a:
        combos = [("ru", "en"), ("ru", "uk"), ("en", "ru"), ("en", "uk"), ("uk", "ru"), ("uk", "en")]
        return await show(t, f"🌐 <b>Автоперевод контента (DeepL)</b>\n\nПереводит темы, вопросы (с вариантами и пояснениями), карточки, "
                             f"конспекты и факты в другой язык. Повторный запуск переводит <b>только новое</b>.\n\n{usage}{busy}\n\nВыбери направление:",
                          kb(*grid([(f"{LNAME[s]} → {LNAME[d]}", f"ad:tle:{s}:{d}:all") for s, d in combos], 2),
                             [("⏹ Остановить перевод", "ad:tlx")] if TL["task"] else [], [("⬅️ Контент", "ad:content")]))


async def ad_tle(t, state, a):
    src, dst, scope = a
    plan, mats, facts, chars = await tl_collect(src, dst, scope)
    nq, nc = sum(len(p["qs"]) for p in plan), sum(len(p["cs"]) for p in plan)
    where = {"a": "весь контент", "s": "один предмет", "t": "одна тема"}[scope[0]]
    warn = ""
    try:
        used, limit = await deepl_usage()
        warn = f"\nОстаток лимита DeepL: <b>{max(limit - used, 0)}</b> символов." + ("\n⚠️ <b>Не хватит на всё</b> — перевод остановится, когда лимит кончится." if chars > limit - used else "")
    except Exception:
        pass
    text = (f"🌐 <b>{LNAME[src]} → {LNAME[dst]}</b> · {where}\n\nК переводу: тем {len(plan)}, вопросов {nq}, карточек {nc}, "
            f"конспектов {len(mats)}, фактов {len(facts)}\nПримерно символов: <b>{chars}</b>{warn}")
    if not chars:
        text = f"🌐 <b>{LNAME[src]} → {LNAME[dst]}</b> · {where}\n\n✅ Всё уже переведено."
    rows = [[("▶️ Запустить перевод", f"ad:tlgo:{src}:{dst}:{scope}")]] if chars else []
    if scope == "all":
        rows.append([("📚 Только один предмет", f"ad:tls:{src}:{dst}")])
    await show(t, text, kb(*rows, [("⬅️ Назад", "ad:tl")]))


async def ad_tls(t, state, a):
    src, dst = a
    subs = await q("SELECT id,name,emoji FROM subjects ORDER BY id")
    await show(t, f"📚 Выбери предмет для перевода ({LNAME[src]} → {LNAME[dst]}):",
               kb(*grid([(f"{s['emoji']} {s['name']}", f"ad:tle:{src}:{dst}:s{s['id']}") for s in subs], 2), [("⬅️ Назад", f"ad:tle:{src}:{dst}:all")]))


async def ad_tlt(t, state, a):
    top = await q1("SELECT * FROM topics WHERE id=?", (int(a[0]),))
    if not top:
        return await show(t, "Тема не найдена.", kb([("⬅️ Админ-меню", "ad:home")]))
    await show(t, f"🌐 Перевести тему «{esc(top['name'])}» ({LNAME[top['lang']]}) на:", kb(
        [(f"→ {LNAME[l]}", f"ad:tle:{top['lang']}:{l}:t{top['id']}") for l in LANGS if l != top["lang"]], [("⬅️ К теме", f"ad:t:{top['id']}")]))


async def ad_tlgo(t, state, a):
    src, dst, scope = a
    if not DEEPL_KEY:
        return await ad_tl(t, state, [])
    if TL["task"]:
        return await show(t, "⏳ Перевод уже идёт.", kb([("⏹ Остановить", "ad:tlx")]))
    await show(t, f"🌐 <b>Перевод {LNAME[src]} → {LNAME[dst]}</b>\n\nЗапускаю…", kb([("⏹ Остановить", "ad:tlx")]))
    msg = t.message
    TL["task"] = asyncio.create_task(tl_run(msg.chat.id, msg.message_id, src, dst, scope))


async def ad_tlx(t, state, a):
    TL["stop"] = True
    await show(t, "⏹ Останавливаю после текущей темы…", kb([("🌐 Автоперевод", "ad:tl")]))



AD_ROUTES = {"home": ad_home, "stats": ad_stats, "help": ad_help, "content": ad_content, "pk": ad_pick, "nsub": ad_nsub, "fact": ad_fact,
             "subj": ad_subj, "s": ad_s, "nt": ad_nt, "t": ad_t, "ta": ad_ta, "ql": ad_ql, "q": ad_q, "qa": ad_qa,
             "imp": ad_imp, "tpl": ad_tpl, "impl": ad_impl, "imv": ad_imv, "imr": ad_imr, "exp": ad_exp, "ex": ad_ex,
             "daily": ad_daily, "dl": ad_dl, "dc": ad_dc, "dp": ad_dp, "da": ad_da,
             "users": ad_users, "uf": ad_uf, "ul": ad_ul, "u": ad_u, "ua": ad_ua, "admins": ad_admins, "pay": ad_pay,
             "dd": ad_dd, "cl": ad_cl, "sd": ad_sd, "tl": ad_tl, "tle": ad_tle, "tls": ad_tls, "tlt": ad_tlt, "tlgo": ad_tlgo, "tlx": ad_tlx, "bc": ad_bc, "bcgo": ad_bcgo, "tour": ad_tour, "trc": ad_trc, "tn": ad_tn}


@admin_r.callback_query(F.data.startswith("ad:"))
async def ad_cb(c: CallbackQuery, state: FSMContext):
    await c.answer()
    await state.clear()
    a = c.data.split(":")[1:]
    fn = AD_ROUTES.get(a[0])
    if fn:
        try:
            await fn(c, state, a[1:])
        except Exception as e:
            log.exception("admin panel error")
            await c.message.answer(f"⚠️ Ошибка в админ-панели: {e!r}", reply_markup=kb([("⬅️ Админ-меню", "ad:home")]))


@admin_r.message(Command("addadmin"))
async def cmd_addadmin(m: Message, command: CommandObject):
    if not is_owner(m.from_user.id):
        return await m.answer("⛔ Только владелец может выдавать права администратора.")
    u = await resolve_user(command.args or "")
    target = u["id"] if u else (int(command.args.strip()) if (command.args or "").strip().isdigit() else None)
    if not target:
        return await m.answer("Формат: /addadmin ID или /addadmin @username")
    await add_admin(target, m.from_user.id)
    await m.answer(f"👮 <code>{target}</code> теперь администратор.")


@admin_r.message(Command("deladmin"))
async def cmd_deladmin(m: Message, command: CommandObject):
    if not is_owner(m.from_user.id):
        return await m.answer("⛔ Только владелец.")
    u = await resolve_user(command.args or "")
    target = u["id"] if u else (int(command.args.strip()) if (command.args or "").strip().isdigit() else None)
    if not target or target in ADMIN_IDS:
        return await m.answer("Формат: /deladmin ID или @username (владельца убрать нельзя).")
    await ex("DELETE FROM admins WHERE id=?", (target,))
    await load_admins()
    await m.answer("✅ Права администратора сняты.")


@admin_r.message(Command("purge"))
async def cmd_purge(m: Message, command: CommandObject):
    u = await resolve_user(command.args or "")
    if not u:
        return await m.answer("Формат: /purge @username или /purge ID — полностью удалить данные пользователя.")
    if is_owner(u["id"]):
        return await m.answer("⛔ Данные владельца удалить нельзя.")
    await m.answer(purge_confirm_text(u), reply_markup=kb([("🗑 Удалить всё (платежи оставить)", f"ad:ua:{u['id']}:puy")],
                                                          [("🗑 Удалить всё и платежи тоже", f"ad:ua:{u['id']}:puyp")], [("↩️ Отмена", f"ad:u:{u['id']}")]))


@admin_r.message(Command("find"))
async def cmd_find(m: Message, command: CommandObject):
    rows = await find_users(command.args or "")
    if not rows:
        return await m.answer("Никого не нашёл. Формат: /find @username")
    if len(rows) == 1:
        u, text = await user_card(rows[0]["id"])
        return await m.answer(text, reply_markup=user_kb(u))
    await m.answer(f"Найдено: {len(rows)}", reply_markup=kb(*grid([(ulabel(u), f"ad:u:{u['id']}") for u in rows], 1)))




async def job_fact():
    for lang in LANGS:
        facts = await q("SELECT text FROM facts WHERE lang=? ORDER BY id", (lang,))
        if not facts:
            continue
        text = "💡 <b>Факт дня</b>\n\n" + esc(facts[datetime.now(tz()).timetuple().tm_yday % len(facts)]["text"])
        for u in await q("SELECT id FROM users WHERE fact_on=1 AND banned=0 AND grade IS NOT NULL "
                         "AND COALESCE(lang,'ru')=?", (lang,)):
            try:
                await BOT.send_message(u["id"], text)
            except TelegramForbiddenError:
                await ex("UPDATE users SET fact_on=0 WHERE id=?", (u["id"],))
            except TelegramRetryAfter as e:
                await asyncio.sleep(e.retry_after)
            except TelegramBadRequest:
                pass
            await asyncio.sleep(0.05)


async def job_weekly_reset():
    await ex("UPDATE users SET weekly_xp=0")
    log.info("Недельный рейтинг обновлён")


class Guard(BaseMiddleware):
    async def __call__(self, handler, event, data):
        tu = data.get("event_from_user")
        if tu:
            row = await q1("SELECT banned FROM users WHERE id=?", (tu.id,))
            if not row:
                await ensure_user(tu)
            elif row["banned"]:
                return
            CUR_UID.set(tu.id)
            CUR_LANG.set(await lang_of(tu.id))
        return await handler(event, data)


class AdminRu(BaseMiddleware):
    """Админские сообщения всегда по-русски."""
    async def __call__(self, handler, event, data):
        FORCE_RU.set(True)
        return await handler(event, data)


admin_r.message.middleware(AdminRu())
admin_r.callback_query.middleware(AdminRu())


class TrMw(BaseRequestMiddleware):
    """Переводит все исходящие тексты и кнопки на язык получателя."""
    async def __call__(self, make_request, bot, method):
        chat_id = getattr(method, "chat_id", None)
        lang = await lang_of(chat_id) if isinstance(chat_id, int) else CUR_LANG.get()
        if FORCE_RU.get() and (chat_id is None or chat_id == CUR_UID.get()):
            lang = "ru"
        upd = {}
        for f in ("text", "caption", "title", "description"):
            v = getattr(method, f, None)
            if isinstance(v, str):
                upd[f] = translate(v, lang)[:4096]
        rm = getattr(method, "reply_markup", None)
        if isinstance(rm, InlineKeyboardMarkup):
            upd["reply_markup"] = InlineKeyboardMarkup(inline_keyboard=[
                [b.model_copy(update={"text": translate(b.text, lang)}) for b in row] for row in rm.inline_keyboard])
        prices = getattr(method, "prices", None)
        if prices:
            upd["prices"] = [p.model_copy(update={"label": translate(p.label, lang)}) for p in prices]
        if upd:
            method = method.model_copy(update=upd)
        return await make_request(bot, method)


@r.message()
async def fallback(m: Message):
    await m.answer("Не понял 🤔 Открой меню:", reply_markup=kb(BACK))


async def seed():
    if not (await q1("SELECT COUNT(*) c FROM subjects"))["c"]:
        for cat, name, emoji in DEFAULT_SUBJECTS:
            await get_or_create_subject(cat, name, emoji)
    import glob
    files = [f for f in ("questions.json", "questions_en.json", "questions_uk.json") if os.path.exists(f)]
    files += sorted(glob.glob(os.path.join("content", "*", "*.json")))
    for fn in files:
        if not os.path.exists(fn):
            continue
        with open(fn, "rb") as f:
            raw = f.read()
        tag = f"seed:{fn}:{hashlib.md5(raw).hexdigest()[:10]}"
        if await q1("SELECT id FROM imports WHERE filename=?", (tag,)):
            continue  # эта версия файла уже загружена
        imp = await ex("INSERT INTO imports(ts,admin_id,filename) VALUES(?,?,?)", (now(), 0, tag))
        st = await import_data(json.loads(raw.decode("utf-8-sig")), imp.lastrowid)
        await ex("UPDATE imports SET questions=?, cards=?, materials=?, facts=?, skipped=? WHERE id=?",
                 (st["questions"], st["cards"], st["materials"], st["facts"], st["skipped"], imp.lastrowid))
        log.info("Загружен %s: %s", fn, st)


def say(msg):
    print(f"[studyverse] {msg}", flush=True)


def die(msg):
    say("ОШИБКА: " + msg)
    os._exit(1)


async def step(name, coro, timeout=40):
    say(name + "...")
    try:
        res = await asyncio.wait_for(coro, timeout)
    except asyncio.TimeoutError:
        die(f"шаг «{name}» завис больше {timeout} с")
    except Exception as e:
        die(f"шаг «{name}»: {type(e).__name__}: {e}")
    say(name + " — ок")
    return res


async def main():
    global BOT, BOT_USERNAME
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", force=True)
    print(f"[1/5] Старт. Python {sys.version.split()[0]}, база: {os.path.abspath(DB_PATH)}, токен задан: {bool(TOKEN)}, админов: {len(ADMIN_IDS)}", flush=True)
    await init_db()
    await load_admins()
    print("[2/5] База данных открыта", flush=True)
    await seed()
    print("[3/5] Начальные данные проверены", flush=True)
    if len(sys.argv) > 2 and sys.argv[1] == "import":
        path = sys.argv[2]
        with open(path, "rb") as f:
            raw = f.read()
        obj = json.loads(raw.decode("utf-8-sig")) if path.endswith(".json") else csv_to_obj(raw)
        print(await import_data(obj))
        return
    if not TOKEN:
        die("не задан BOT_TOKEN (вкладка Environment)")
    BOT = Bot(TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML, link_preview_is_disabled=True))
    BOT.session.middleware(TrMw())
    print("[4/5] Проверяю токен у Telegram…", flush=True)
    try:
        BOT_USERNAME = (await asyncio.wait_for(BOT.get_me(), 40)).username
    except asyncio.TimeoutError:
        sys.exit("ОШИБКА: за 40 секунд нет ответа от api.telegram.org — с сервера нет доступа к Telegram")
    except Exception as e:
        sys.exit(f"ОШИБКА проверки токена: {e!r}")
    print(f"[5/5] Токен принят, бот @{BOT_USERNAME}. Запускаю приём сообщений…", flush=True)
    dp = Dispatcher(storage=MemoryStorage())
    dp.update.outer_middleware(Guard())
    dp.include_router(admin_r)
    dp.include_router(r)
    sch = AsyncIOScheduler(timezone=tz())
    sch.add_job(job_fact, "cron", hour=9, minute=0)
    sch.add_job(job_weekly_reset, "cron", day_of_week="mon", hour=0, minute=0)
    sch.start()
    async def set_cmds():
        for i, code in ((0, "ru"), (2, "uk"), (1, "en")):
            await BOT.set_my_commands([BotCommand(command=c, description=v[i]) for c, v in COMMANDS.items()],
                                      language_code=code)
        await BOT.set_my_commands([BotCommand(command=c, description=v[1]) for c, v in COMMANDS.items()])
    await step("установка команд меню", set_cmds(), 60)
    say(f"✅ Бот @{BOT_USERNAME} запущен и ждёт сообщения")
    await dp.start_polling(BOT)


if __name__ == "__main__":
    asyncio.run(main())
