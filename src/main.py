import os
import json
import sqlite3
import asyncio
import logging
from datetime import date
from typing import Optional

from dotenv import load_dotenv
from aiogram import Bot, Dispatcher, Router, F
from aiogram.filters import Command, CommandStart
from aiogram.types import Message, CallbackQuery
from aiogram.utils.keyboard import InlineKeyboardBuilder
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from openai import AsyncOpenAI

# ============================================================
# КОНФИГУРАЦИЯ
# ============================================================

load_dotenv()

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "")
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini")
DB_PATH = "bot_database.db"

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s"
)

# ============================================================
# БАЗА ДАННЫХ
# ============================================================

def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_conn()
    cur = conn.cursor()
    cur.executescript("""
    CREATE TABLE IF NOT EXISTS users (
        user_id INTEGER PRIMARY KEY,
        username TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS user_profile (
        user_id INTEGER PRIMARY KEY,
        gender TEXT,
        age INTEGER,
        weight REAL,
        height REAL,
        goal TEXT,
        level TEXT,
        limitations TEXT,
        preferences TEXT
    );

    CREATE TABLE IF NOT EXISTS workouts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        plan_name TEXT,
        workout_date DATE,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    );

    CREATE TABLE IF NOT EXISTS exercise_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        workout_id INTEGER,
        exercise_name TEXT,
        sets_count INTEGER,
        reps INTEGER,
        weight REAL,
        notes TEXT
    );

    CREATE TABLE IF NOT EXISTS body_stats (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id INTEGER,
        date DATE,
        weight REAL,
        waist REAL,
        chest REAL,
        notes TEXT
    );
    """)
    conn.commit()
    conn.close()

def register_user(user_id: int, username: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("INSERT OR IGNORE INTO users (user_id, username) VALUES (?, ?)",
                (user_id, username))
    conn.commit()
    conn.close()

def save_profile(user_id: int, data: dict):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""
        INSERT INTO user_profile (user_id, gender, age, weight, height, goal, level, limitations, preferences)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET
            gender=excluded.gender, age=excluded.age, weight=excluded.weight,
            height=excluded.height, goal=excluded.goal, level=excluded.level,
            limitations=excluded.limitations, preferences=excluded.preferences
    """, (user_id, data.get("gender"), data.get("age"), data.get("weight"),
          data.get("height"), data.get("goal"), data.get("level"),
          data.get("limitations"), data.get("preferences")))
    conn.commit()
    conn.close()

def get_profile(user_id: int):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM user_profile WHERE user_id=?", (user_id,))
    row = cur.fetchone()
    conn.close()
    return dict(row) if row else None

def create_workout(user_id: int, plan_name: str, workout_date: str):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("INSERT INTO workouts (user_id, plan_name, workout_date) VALUES (?, ?, ?)",
                (user_id, plan_name, workout_date))
    workout_id = cur.lastrowid
    conn.commit()
    conn.close()
    return workout_id

def log_exercise(workout_id: int, exercise_name: str, sets_count: int, reps: int, weight: float, notes: str = ""):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""INSERT INTO exercise_logs (workout_id, exercise_name, sets_count, reps, weight, notes)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (workout_id, exercise_name, sets_count, reps, weight, notes))
    conn.commit()
    conn.close()

def get_user_workouts(user_id: int, limit: int = 10):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM workouts WHERE user_id=? ORDER BY workout_date DESC LIMIT ?",
                (user_id, limit))
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows

def get_workout_details(workout_id: int):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM workouts WHERE id=?", (workout_id,))
    w = cur.fetchone()
    cur.execute("SELECT * FROM exercise_logs WHERE workout_id=?", (workout_id,))
    logs = [dict(r) for r in cur.fetchall()]
    conn.close()
    return dict(w) if w else None, logs

def add_body_stat(user_id: int, date_str: str, weight: float, waist: float = None, chest: float = None, notes: str = ""):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("""INSERT INTO body_stats (user_id, date, weight, waist, chest, notes)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (user_id, date_str, weight, waist, chest, notes))
    conn.commit()
    conn.close()

def get_body_stats(user_id: int, limit: int = 10):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM body_stats WHERE user_id=? ORDER BY date DESC LIMIT ?",
                (user_id, limit))
    rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows

def get_progress_summary(user_id: int):
    conn = get_conn()
    cur = conn.cursor()
    cur.execute("SELECT * FROM body_stats WHERE user_id=? ORDER BY date DESC LIMIT 5", (user_id,))
    stats = [dict(r) for r in cur.fetchall()]
    cur.execute("SELECT * FROM workouts WHERE user_id=? ORDER BY workout_date DESC LIMIT 5", (user_id,))
    workouts = [dict(r) for r in cur.fetchall()]
    exercises = []
    for w in workouts:
        cur.execute("SELECT * FROM exercise_logs WHERE workout_id=?", (w["id"],))
        exercises.append({"workout": w["plan_name"], "date": w["workout_date"],
                          "exercises": [dict(r) for r in cur.fetchall()]})
    conn.close()
    return {"stats": stats, "workouts": exercises}

# ============================================================
# AI СЕРВИС
# ============================================================

client = AsyncOpenAI(api_key=OPENAI_API_KEY) if OPENAI_API_KEY else None

SYSTEM_PROMPT = """Ты — профессиональный фитнес-тренер с 20-летним опытом.
Ты помогаешь людям составлять безопасные и эффективные программы тренировок.
ОТВЕЧАЙ ТОЛЬКО НА РУССКОМ ЯЗЫКЕ.

ВАЖНО:
- Учитывай ограничения по здоровью (травмы, болезни) — не предлагай упражнения, которые могут навредить.
- Учитывай уровень подготовки (новичок/средний/продвинутый).
- Учитывай цель (набор массы, похудение, сила, выносливость).
- Давай конкретные упражнения, подходы, повторения, отдых.
- Объясняй технику кратко и понятно.
- Если есть сомнения в безопасности — предупреди и порекомендуй консультацию врача.

Формат ответа: структурированный, с заголовками и списками."""

async def ask_ai(user_message: str, context: str = "") -> str:
    if not client:
        return "⚠️ OpenAI API ключ не настроен. Добавьте OPENAI_API_KEY в .env"
    try:
        messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        if context:
            messages.append({"role": "system", "content": f"Данные пользователя:\n{context}"})
        messages.append({"role": "user", "content": user_message})

        response = await client.chat.completions.create(
            model=OPENAI_MODEL,
            messages=messages,
            temperature=0.7,
            max_tokens=1500,
        )
        return response.choices[0].message.content
    except Exception as e:
        return f"⚠️ Ошибка при обращении к ИИ: {e}"

async def generate_personal_plan(profile: dict, progress: dict) -> str:
    context = f"""
Профиль:
- Пол: {profile.get('gender')}
- Возраст: {profile.get('age')}
- Вес: {profile.get('weight')} кг
- Рост: {profile.get('height')} см
- Цель: {profile.get('goal')}
- Уровень: {profile.get('level')}
- Ограничения по здоровью: {profile.get('limitations') or 'нет'}
- Предпочтения: {profile.get('preferences') or 'нет'}

Последний прогресс:
{json.dumps(progress, ensure_ascii=False, default=str)}
"""
    prompt = """Составь подробную программу тренировок на неделю (3-5 дней).
Для каждого дня укажи:
- Название тренировки
- Список упражнений (название, подходы, повторения, вес в % от 1ПМ или ориентировочный, отдых)
- Краткое описание техники ключевых упражнений
- Кардио (если уместно)

Учти ограничения по здоровью и цель пользователя."""
    return await ask_ai(prompt, context)

async def adjust_program(current_plan: str, user_request: str, profile: dict) -> str:
    context = f"""
Текущая программа:
{current_plan}

Профиль:
- Ограничения: {profile.get('limitations') or 'нет'}
- Предпочтения: {profile.get('preferences') or 'нет'}
"""
    prompt = f"""Пользователь хочет изменить программу:
{user_request}

Внеси необходимые изменения и верни обновлённую программу целиком."""
    return await ask_ai(prompt, context)

async def chat_coach(user_message: str, profile: dict) -> str:
    context = ""
    if profile:
        context = f"""
Профиль пользователя:
- Пол: {profile.get('gender')}
- Возраст: {profile.get('age')}
- Вес: {profile.get('weight')} кг
- Рост: {profile.get('height')} см
- Цель: {profile.get('goal')}
- Уровень: {profile.get('level')}
- Ограничения: {profile.get('limitations') or 'нет'}
"""
    return await ask_ai(user_message, context)

# ============================================================
# ДАННЫЕ УПРАЖНЕНИЙ
# ============================================================

def load_exercises():
    with open("data/exercises.json", "r", encoding="utf-8") as f:
        return json.load(f)

READY_PROGRAMS = {
    "fullbody_beginner": {
        "name": "💪 Full Body для новичка (3 дня/нед)",
        "description": "Базовая программа на всё тело. Подходит тем, кто только начал тренироваться.",
        "days": [
            {
                "day": "День 1 (Пн)",
                "exercises": [
                    ("Приседания со штангой", "3×10, отдых 90с"),
                    ("Жим штанги лёжа", "3×10, отдых 90с"),
                    ("Тяга штанги в наклоне", "3×10, отдых 90с"),
                    ("Жим гантелей сидя", "3×12"),
                    ("Планка", "3×30-45с"),
                ]
            },
            {
                "day": "День 2 (Ср)",
                "exercises": [
                    ("Румынская тяга", "3×10"),
                    ("Жим гантелей на наклонной", "3×10"),
                    ("Подтягивания / тяга верхнего блока", "3×8-10"),
                    ("Махи гантелями в стороны", "3×12"),
                    ("Скручивания", "3×15"),
                ]
            },
            {
                "day": "День 3 (Пт)",
                "exercises": [
                    ("Выпады с гантелями", "3×10 на ногу"),
                    ("Жим штанги лёжа", "3×8"),
                    ("Тяга штанги в наклоне", "3×8"),
                    ("Подъём штанги на бицепс", "3×12"),
                    ("Французский жим", "3×12"),
                ]
            }
        ]
    },
    "push_pull_legs": {
        "name": "🔥 Push / Pull / Legs (средний уровень)",
        "description": "Классическая сплит-программа. 3 или 6 дней в неделю.",
        "days": [
            {
                "day": "День 1 — Push (грудь/плечи/трицепс)",
                "exercises": [
                    ("Жим штанги лёжа", "4×6-8"),
                    ("Жим гантелей на наклонной", "3×8-10"),
                    ("Жим гантелей сидя", "3×10"),
                    ("Махи гантелями в стороны", "4×12-15"),
                    ("Французский жим", "3×10-12"),
                ]
            },
            {
                "day": "День 2 — Pull (спина/бицепс)",
                "exercises": [
                    ("Становая тяга", "4×5"),
                    ("Подтягивания широким хватом", "4×8-10"),
                    ("Тяга штанги в наклоне", "3×8-10"),
                    ("Подъём штанги на бицепс", "3×10"),
                    ("Скручивания", "3×15"),
                ]
            },
            {
                "day": "День 3 — Legs (ноги)",
                "exercises": [
                    ("Приседания со штангой", "4×6-8"),
                    ("Румынская тяга", "3×8-10"),
                    ("Выпады с гантелями", "3×10 на ногу"),
                    ("Планка", "3×45-60с"),
                ]
            }
        ]
    },
    "strength": {
        "name": "🏋️ Силовая программа (5×5)",
        "description": "Классическая программа на силу. 3 тренировки в неделю.",
        "days": [
            {
                "day": "Тренировка А (Пн/Пт)",
                "exercises": [
                    ("Приседания со штангой", "5×5"),
                    ("Жим штанги лёжа", "5×5"),
                    ("Тяга штанги в наклоне", "5×5"),
                ]
            },
            {
                "day": "Тренировка Б (Ср)",
                "exercises": [
                    ("Приседания со штангой", "5×5"),
                    ("Жим стоя", "5×5"),
                    ("Становая тяга", "1×5"),
                ]
            }
        ]
    },
    "fat_loss": {
        "name": "🔥 Программа для похудения (4 дня)",
        "description": "Круговые тренировки + кардио. Высокий расход калорий.",
        "days": [
            {
                "day": "День 1 — Круговая (верх)",
                "exercises": [
                    ("Жим гантелей лёжа", "4×12"),
                    ("Тяга верхнего блока", "4×12"),
                    ("Жим гантелей сидя", "3×15"),
                    ("Подъём на бицепс", "3×15"),
                    ("Кардио: бег", "20 мин"),
                ]
            },
            {
                "day": "День 2 — Круговая (низ)",
                "exercises": [
                    ("Приседания с гантелями", "4×15"),
                    ("Выпады", "3×12 на ногу"),
                    ("Румынская тяга", "4×12"),
                    ("Планка", "3×45с"),
                    ("Кардио: велосипед", "20 мин"),
                ]
            },
            {
                "day": "День 3 — Full body HIIT",
                "exercises": [
                    ("Берпи", "4×10"),
                    ("Приседания с прыжком", "4×15"),
                    ("Отжимания", "4×15"),
                    ("Скалолаз", "4×30с"),
                    ("Кардио: дорожка интервалы", "15 мин"),
                ]
            },
            {
                "day": "День 4 — Кардио + пресс",
                "exercises": [
                    ("Бег/эллипс", "40 мин"),
                    ("Скручивания", "4×20"),
                    ("Подъём ног лёжа", "4×15"),
                    ("Планка", "3×60с"),
                ]
            }
        ]
    }
}

# ============================================================
# FSM СОСТОЯНИЯ
# ============================================================

class ProfileStates(StatesGroup):
    gender = State()
    age = State()
    weight = State()
    height = State()
    goal = State()
    level = State()
    limitations = State()
    preferences = State()

class AIStates(StatesGroup):
    waiting_for_request = State()
    waiting_for_adjustment = State()

class ProgressStates(StatesGroup):
    adding_workout_name = State()
    adding_exercise_name = State()
    adding_sets = State()
    adding_reps = State()
    adding_weight = State()
    adding_stat_weight = State()
    adding_stat_waist = State()
    adding_stat_chest = State()

# ============================================================
# ХЕНДЛЕРЫ
# ============================================================

router = Router()

# --- START ---
@router.message(CommandStart())
async def cmd_start(message: Message):
    register_user(message.from_user.id, message.from_user.username or "")
    builder = InlineKeyboardBuilder()
    builder.button(text="📋 Готовые программы", callback_data="menu_programs")
    builder.button(text="🤖 ИИ-тренер", callback_data="menu_ai")
    builder.button(text="📊 Мой прогресс", callback_data="menu_progress")
    builder.button(text="👤 Мой профиль", callback_data="menu_profile")
    builder.button(text="ℹ️ Помощь", callback_data="menu_help")
    builder.adjust(2)

    await message.answer(
        f"👋 Привет, <b>{message.from_user.first_name}</b>!\n\n"
        "Я — твой персональный фитнес-помощник 💪\n\n"
        "Что я умею:\n"
        "• Давать готовые программы тренировок\n"
        "• Составлять персональные планы с помощью ИИ\n"
        "• Показывать технику упражнений с видео\n"
        "• Отслеживать твой прогресс\n\n"
        "Выбери раздел:",
        reply_markup=builder.as_markup(),
        parse_mode="HTML"
    )

@router.message(Command("help"))
@router.callback_query(F.data == "menu_help")
async def cmd_help(obj):
    text = (
        "<b>📖 Команды бота:</b>\n\n"
        "/start — главное меню\n"
        "/programs — готовые программы\n"
        "/ai — ИИ-тренер\n"
        "/profile — заполнить профиль\n"
        "/progress — мой прогресс\n"
        "/exercises — список упражнений\n"
        "/help — эта справка\n\n"
        "<b>💡 Совет:</b> Сначала заполните профиль — ИИ будет учитывать ваши особенности."
    )
    if hasattr(obj, "message"):
        await obj.message.answer(text, parse_mode="HTML")
        await obj.answer()
    else:
        await obj.answer(text, parse_mode="HTML")

# --- PROFILE ---
@router.callback_query(F.data == "menu_profile")
@router.message(Command("profile"))
async def start_profile(obj, state: FSMContext):
    msg = obj.message if hasattr(obj, "message") else obj
    if hasattr(obj, "answer"):
        await obj.answer()
    builder = InlineKeyboardBuilder()
    for g in ["Мужской", "Женский"]:
        builder.button(text=g, callback_data=f"profile_gender_{g}")
    await msg.answer("👤 <b>Заполнение профиля</b>\n\nУкажи свой пол:",
                     reply_markup=builder.as_markup(), parse_mode="HTML")
    await state.set_state(ProfileStates.gender)

@router.callback_query(F.data.startswith("profile_gender_"), ProfileStates.gender)
async def process_gender(callback, state: FSMContext):
    gender = callback.data.split("_")[-1]
    await state.update_data(gender=gender)
    await callback.message.edit_text("Сколько тебе лет? (число)")
    await state.set_state(ProfileStates.age)

@router.message(ProfileStates.age)
async def process_age(message: Message, state: FSMContext):
    try:
        age = int(message.text)
        if not 10 < age < 100:
            raise ValueError
    except ValueError:
        await message.answer("Введи число от 10 до 100")
        return
    await state.update_data(age=age)
    await message.answer("Твой вес в кг? (число)")
    await state.set_state(ProfileStates.weight)

@router.message(ProfileStates.weight)
async def process_weight(message: Message, state: FSMContext):
    try:
        weight = float(message.text.replace(",", "."))
    except ValueError:
        await message.answer("Введи число, например 75.5")
        return
    await state.update_data(weight=weight)
    await message.answer("Твой рост в см? (число)")
    await state.set_state(ProfileStates.height)

@router.message(ProfileStates.height)
async def process_height(message: Message, state: FSMContext):
    try:
        height = float(message.text.replace(",", "."))
    except ValueError:
        await message.answer("Введи число, например 180")
        return
    await state.update_data(height=height)
    builder = InlineKeyboardBuilder()
    for g in ["Набор массы", "Похудение", "Сила", "Выносливость", "Общая форма"]:
        builder.button(text=g, callback_data=f"profile_goal_{g}")
    await message.answer("Какая у тебя цель?", reply_markup=builder.as_markup())
    await state.set_state(ProfileStates.goal)

@router.callback_query(F.data.startswith("profile_goal_"), ProfileStates.goal)
async def process_goal(callback, state: FSMContext):
    goal = callback.data.replace("profile_goal_", "")
    await state.update_data(goal=goal)
    builder = InlineKeyboardBuilder()
    for l in ["Новичок", "Средний", "Продвинутый"]:
        builder.button(text=l, callback_data=f"profile_level_{l}")
    await callback.message.edit_text("Твой уровень подготовки?", reply_markup=builder.as_markup())
    await state.set_state(ProfileStates.level)

@router.callback_query(F.data.startswith("profile_level_"), ProfileStates.level)
async def process_level(callback, state: FSMContext):
    level = callback.data.replace("profile_level_", "")
    await state.update_data(level=level)
    await callback.message.edit_text(
        "Есть ли ограничения по здоровью? (травмы, болезни)\n"
        "Напиши «нет» или перечисли, например: «боль в колене, грыжа поясницы»"
    )
    await state.set_state(ProfileStates.limitations)

@router.message(ProfileStates.limitations)
async def process_limitations(message: Message, state: FSMContext):
    await state.update_data(limitations=message.text)
    await message.answer(
        "Есть ли предпочтения? (например: «без становой тяги», «больше на ноги», «дома без железа»)\n"
        "Напиши «нет» или перечисли."
    )
    await state.set_state(ProfileStates.preferences)

@router.message(ProfileStates.preferences)
async def process_preferences(message: Message, state: FSMContext):
    data = await state.get_data()
    data["preferences"] = message.text
    save_profile(message.from_user.id, data)
    await state.clear()
    await message.answer(
        "✅ <b>Профиль сохранён!</b>\n\n"
        f"Пол: {data['gender']}\n"
        f"Возраст: {data['age']}\n"
        f"Вес: {data['weight']} кг\n"
        f"Рост: {data['height']} см\n"
        f"Цель: {data['goal']}\n"
        f"Уровень: {data['level']}\n"
        f"Ограничения: {data['limitations']}\n"
        f"Предпочтения: {data['preferences']}\n\n"
        "Теперь можешь перейти к ИИ-тренеру — он учтёт всё это 💪",
        parse_mode="HTML"
    )

# --- PROGRAMS ---
@router.message(Command("programs"))
@router.callback_query(F.data == "menu_programs")
async def show_programs(obj):
    msg = obj.message if hasattr(obj, "message") else obj
    if hasattr(obj, "answer"):
        await obj.answer()
    builder = InlineKeyboardBuilder()
    for key, prog in READY_PROGRAMS.items():
        builder.button(text=prog["name"], callback_data=f"prog_{key}")
    builder.button(text="🔙 Назад", callback_data="back_main")
    builder.adjust(1)
    await msg.answer("📋 <b>Готовые программы тренировок</b>\n\nВыбери программу:",
                     reply_markup=builder.as_markup(), parse_mode="HTML")

@router.callback_query(F.data.startswith("prog_"))
async def show_program(callback: CallbackQuery):
    key = callback.data.replace("prog_", "")
    prog = READY_PROGRAMS.get(key)
    if not prog:
        await callback.answer("Программа не найдена", show_alert=True)
        return
    text = f"<b>{prog['name']}</b>\n\n{prog['description']}\n\n"
    for day in prog["days"]:
        text += f"\n<b>{day['day']}</b>\n"
        for ex, params in day["exercises"]:
            text += f"  • {ex} — <i>{params}</i>\n"
    text += "\n💡 Напиши название упражнения, чтобы получить описание и видео."
    builder = InlineKeyboardBuilder()
    builder.button(text="🔙 К программам", callback_data="menu_programs")
    await callback.message.edit_text(text, reply_markup=builder.as_markup(), parse_mode="HTML")
    await callback.answer()

@router.message(Command("exercises"))
async def show_exercises(message: Message):
    exercises = load_exercises()
    builder = InlineKeyboardBuilder()
    category_names = {
        "chest": "🫁 Грудь",
        "back": "🔙 Спина",
        "legs": "🦵 Ноги",
        "shoulders": "💪 Плечи",
        "arms": "🤲 Руки",
        "core": "🎯 Пресс/Кор",
        "cardio": "🏃 Кардио",
    }
    for cat in exercises.keys():
        builder.button(text=category_names.get(cat, cat), callback_data=f"cat_{cat}")
    builder.button(text="🔙 Назад", callback_data="back_main")
    builder.adjust(2)
    await message.answer("📚 <b>База упражнений</b>\n\nВыбери группу мышц:",
                         reply_markup=builder.as_markup(), parse_mode="HTML")

@router.callback_query(F.data.startswith("cat_"))
async def show_category(callback: CallbackQuery):
    cat = callback.data.replace("cat_", "")
    exercises = load_exercises()
    if cat not in exercises:
        await callback.answer("Категория не найдена", show_alert=True)
        return
    builder = InlineKeyboardBuilder()
    for ex in exercises[cat]:
        builder.button(text=ex["name"], callback_data=f"ex_{cat}_{ex['name']}")
    builder.button(text="🔙 К категориям", callback_data="menu_exercises")
    builder.adjust(1)
    await callback.message.edit_text(
        f"📚 <b>{cat.upper()}</b>\n\nВыбери упражнение:",
        reply_markup=builder.as_markup()
    )
    await callback.answer()

@router.callback_query(F.data.startswith("ex_"))
async def show_exercise(callback: CallbackQuery):
    parts = callback.data.split("_", 2)
    cat = parts[1]
    name = parts[2]
    exercises = load_exercises()
    ex = next((e for e in exercises.get(cat, []) if e["name"] == name), None)
    if not ex:
        await callback.answer("Упражнение не найдено", show_alert=True)
        return
    text = (
        f"<b>{ex['name']}</b>\n\n"
        f"🎯 <b>Мышцы:</b> {', '.join(ex['muscles'])}\n\n"
        f"📝 <b>Техника:</b>\n{ex['description']}\n\n"
        f"🎬 <b>Видео:</b> {ex['video']}"
    )
    builder = InlineKeyboardBuilder()
    builder.button(text="🔙 К упражнениям", callback_data=f"cat_{cat}")
    await callback.message.edit_text(text, reply_markup=builder.as_markup(), parse_mode="HTML",
                                      disable_web_page_preview=False)
    await callback.answer()

@router.callback_query(F.data == "menu_exercises")
async def back_to_exercises(callback: CallbackQuery):
    exercises = load_exercises()
    builder = InlineKeyboardBuilder()
    category_names = {
        "chest": "🫁 Грудь", "back": "🔙 Спина", "legs": "🦵 Ноги",
        "shoulders": "💪 Плечи", "arms": "🤲 Руки",
        "core": "🎯 Пресс/Кор", "cardio": "🏃 Кардио",
    }
    for cat in exercises.keys():
        builder.button(text=category_names.get(cat, cat), callback_data=f"cat_{cat}")
    builder.button(text="🔙 Назад", callback_data="back_main")
    builder.adjust(2)
    await callback.message.edit_text("📚 <b>База упражнений</b>\n\nВыбери группу мышц:",
                                     reply_markup=builder.as_markup(), parse_mode="HTML")
    await callback.answer()

@router.callback_query(F.data == "back_main")
async def back_to_main(callback: CallbackQuery):
    builder = InlineKeyboardBuilder()
    builder.button(text="📋 Готовые программы", callback_data="menu_programs")
    builder.button(text="🤖 ИИ-тренер", callback_data="menu_ai")
    builder.button(text="📊 Мой прогресс", callback_data="menu_progress")
    builder.button(text="👤 Мой профиль", callback_data="menu_profile")
    builder.button(text="ℹ️ Помощь", callback_data="menu_help")
    builder.adjust(2)
    await callback.message.edit_text(
        "🏠 <b>Главное меню</b>\n\nВыбери раздел:",
        reply_markup=builder.as_markup(), parse_mode="HTML"
    )
    await callback.answer()

# --- AI COACH ---
@router.message(Command("ai"))
@router.callback_query(F.data == "menu_ai")
async def ai_menu(obj):
    msg = obj.message if hasattr(obj, "message") else obj
    if hasattr(obj, "answer"):
        await obj.answer()
    builder = InlineKeyboardBuilder()
    builder.button(text="🧠 Составить план по профилю", callback_data="ai_generate")
    builder.button(text="✏️ Изменить программу", callback_data="ai_adjust")
    builder.button(text="💬 Спросить тренера", callback_data="ai_chat")
    builder.button(text="🔙 Назад", callback_data="back_main")
    builder.adjust(1)
    await msg.answer(
        "🤖 <b>ИИ-тренер</b>\n\n"
        "Я анализирую твой профиль, прогресс и пожелания, "
        "чтобы давать персональные рекомендации.\n\n"
        "Что хочешь сделать?",
        reply_markup=builder.as_markup(), parse_mode="HTML"
    )

@router.callback_query(F.data == "ai_generate")
async def ai_generate(callback: CallbackQuery, state: FSMContext):
    profile = get_profile(callback.from_user.id)
    if not profile:
        await callback.message.edit_text(
            "⚠️ Сначала заполни профиль (/profile), чтобы ИИ мог составить программу."
        )
        await callback.answer()
        return
    await callback.message.edit_text("🧠 Генерирую персональную программу... Это займёт 10-20 секунд.")
    progress = get_progress_summary(callback.from_user.id)
    plan = await generate_personal_plan(profile, progress)
    await state.update_data(current_plan=plan)
    builder = InlineKeyboardBuilder()
    builder.button(text="✏️ Изменить программу", callback_data="ai_adjust")
    builder.button(text="💬 Задать вопрос", callback_data="ai_chat")
    builder.button(text="🔙 Меню ИИ", callback_data="menu_ai")
    await callback.message.edit_text(
        f"✅ <b>Твоя персональная программа:</b>\n\n{plan}",
        reply_markup=builder.as_markup(), parse_mode="HTML"
    )
    await callback.answer()

@router.callback_query(F.data == "ai_adjust")
async def ai_adjust(callback: CallbackQuery, state: FSMContext):
    data = await state.get_data()
    if not data.get("current_plan"):
        await callback.message.edit_text(
            "⚠️ Сначала составь программу (пункт «Составить план по профилю»)."
        )
        await callback.answer()
        return
    await callback.message.edit_text(
        "✏️ Напиши, что хочешь изменить в программе.\n"
        "Например: «убери становую тягу, болит спина» или «добавь больше упражнений на руки»."
    )
    await state.set_state(AIStates.waiting_for_adjustment)
    await callback.answer()

@router.message(AIStates.waiting_for_adjustment)
async def process_adjustment(message: Message, state: FSMContext):
    data = await state.get_data()
    profile = get_profile(message.from_user.id) or {}
    await message.answer("🔄 Корректирую программу...")
    new_plan = await adjust_program(data.get("current_plan", ""), message.text, profile)
    await state.update_data(current_plan=new_plan)
    builder = InlineKeyboardBuilder()
    builder.button(text="✏️ Ещё изменить", callback_data="ai_adjust")
    builder.button(text="💬 Задать вопрос", callback_data="ai_chat")
    builder.button(text="🔙 Меню ИИ", callback_data="menu_ai")
    await message.answer(
        f"✅ <b>Обновлённая программа:</b>\n\n{new_plan}",
        reply_markup=builder.as_markup(), parse_mode="HTML"
    )
    await state.set_state(AIStates.waiting_for_request)

@router.callback_query(F.data == "ai_chat")
async def ai_chat_start(callback: CallbackQuery, state: FSMContext):
    await callback.message.edit_text(
        "💬 Напиши свой вопрос ИИ-тренеру.\n"
        "Например: «Как питаться для набора массы?» или «Что делать, если болят колени при приседе?»\n\n"
        "Чтобы выйти — /start"
    )
    await state.set_state(AIStates.waiting_for_request)
    await callback.answer()

@router.message(AIStates.waiting_for_request)
async def process_chat(message: Message, state: FSMContext):
    if message.text.startswith("/"):
        await state.clear()
        return
    profile = get_profile(message.from_user.id) or {}
    await message.answer("🤔 Думаю...")
    answer = await chat_coach(message.text, profile)
    builder = InlineKeyboardBuilder()
    builder.button(text="💬 Задать ещё вопрос", callback_data="ai_chat")
    builder.button(text="🔙 Меню ИИ", callback_data="menu_ai")
    await message.answer(answer, reply_markup=builder.as_markup(), parse_mode="HTML")

# --- PROGRESS ---
@router.message(Command("progress"))
@router.callback_query(F.data == "menu_progress")
async def progress_menu(obj):
    msg = obj.message if hasattr(obj, "message") else obj
    if hasattr(obj, "answer"):
        await obj.answer()
    builder = InlineKeyboardBuilder()
    builder.button(text="➕ Добавить тренировку", callback_data="prog_add_workout")
    builder.button(text="📜 История тренировок", callback_data="prog_history")
    builder.button(text="📏 Замеры тела", callback_data="prog_stats")
    builder.button(text="🤖 Анализ прогресса ИИ", callback_data="prog_ai_analysis")
    builder.button(text="🔙 Назад", callback_data="back_main")
    builder.adjust(1)
    await msg.answer(
        "📊 <b>Мой прогресс</b>\n\n"
        "Отслеживай тренировки и замеры тела.",
        reply_markup=builder.as_markup(), parse_mode="HTML"
    )

@router.callback_query(F.data == "prog_add_workout")
async def add_workout_start(callback: CallbackQuery, state: FSMContext):
    await callback.message.edit_text("📝 Как называется тренировка? (например: «Push день», «Грудь+трицепс»)")
    await state.set_state(ProgressStates.adding_workout_name)
    await callback.answer()

@router.message(ProgressStates.adding_workout_name)
async def add_workout_name(message: Message, state: FSMContext):
    workout_id = create_workout(message.from_user.id, message.text, str(date.today()))
    await state.update_data(workout_id=workout_id)
    await message.answer("✅ Тренировка создана. Теперь добавь упражнения.\n\n"
                         "Напиши название упражнения (например: «Жим лёжа»)")
    await state.set_state(ProgressStates.adding_exercise_name)

@router.message(ProgressStates.adding_exercise_name)
async def add_exercise_name(message: Message, state: FSMContext):
    if message.text.lower() in ("готово", "закончить", "стоп", "/done"):
        await finish_workout(message, state)
        return
    await state.update_data(exercise_name=message.text)
    await message.answer("Сколько подходов?")
    await state.set_state(ProgressStates.adding_sets)

@router.message(ProgressStates.adding_sets)
async def add_sets(message: Message, state: FSMContext):
    try:
        sets = int(message.text)
    except ValueError:
        await message.answer("Введи число")
        return
    await state.update_data(sets=sets)
    await message.answer("Сколько повторений?")
    await state.set_state(ProgressStates.adding_reps)

@router.message(ProgressStates.adding_reps)
async def add_reps(message: Message, state: FSMContext):
    try:
        reps = int(message.text)
    except ValueError:
        await message.answer("Введи число")
        return
    await state.update_data(reps=reps)
    await message.answer("Какой вес (кг)? Напиши 0 если без веса.")
    await state.set_state(ProgressStates.adding_weight)

@router.message(ProgressStates.adding_weight)
async def add_weight(message: Message, state: FSMContext):
    try:
        weight = float(message.text.replace(",", "."))
    except ValueError:
        await message.answer("Введи число")
        return
    data = await state.get_data()
    log_exercise(data["workout_id"], data["exercise_name"], data["sets"], data["reps"], weight)
    await message.answer(
        f"✅ Добавлено: {data['exercise_name']} — {data['sets']}×{data['reps']} @ {weight}кг\n\n"
        "Напиши следующее упражнение или «готово» чтобы завершить."
    )
    await state.set_state(ProgressStates.adding_exercise_name)

async def finish_workout(message: Message, state: FSMContext):
    data = await state.get_data()
    _, logs = get_workout_details(data["workout_id"])
    text = f"🏁 <b>Тренировка завершена!</b>\n\nВыполнено упражнений: {len(logs)}\n"
    for l in logs:
        text += f"  • {l['exercise_name']} — {l['sets_count']}×{l['reps']} @ {l['weight']}кг\n"
    builder = InlineKeyboardBuilder()
    builder.button(text="📊 Мой прогресс", callback_data="menu_progress")
    await message.answer(text, reply_markup=builder.as_markup(), parse_mode="HTML")
    await state.clear()

@router.callback_query(F.data == "prog_history")
async def show_history(callback: CallbackQuery):
    workouts = get_user_workouts(callback.from_user.id, limit=10)
    if not workouts:
        await callback.message.edit_text("📭 Пока нет тренировок. Добавь первую!")
        await callback.answer()
        return
    builder = InlineKeyboardBuilder()
    for w in workouts:
        builder.button(text=f"{w['workout_date']} — {w['plan_name']}",
                       callback_data=f"workout_{w['id']}")
    builder.button(text="🔙 Назад", callback_data="menu_progress")
    builder.adjust(1)
    await callback.message.edit_text("📜 <b>Последние тренировки:</b>",
                                     reply_markup=builder.as_markup(), parse_mode="HTML")
    await callback.answer()

@router.callback_query(F.data.startswith("workout_"))
async def show_workout_detail(callback: CallbackQuery):
    wid = int(callback.data.replace("workout_", ""))
    w, logs = get_workout_details(wid)
    if not w:
        await callback.answer("Не найдено", show_alert=True)
        return
    text = f"<b>{w['plan_name']}</b> — {w['workout_date']}\n\n"
    for l in logs:
        text += f"• {l['exercise_name']} — {l['sets_count']}×{l['reps']} @ {l['weight']}кг\n"
        if l.get("notes"):
            text += f"  <i>{l['notes']}</i>\n"
    if not logs:
        text += "<i>Упражнения не записаны</i>"
    builder = InlineKeyboardBuilder()
    builder.button(text="🔙 К истории", callback_data="prog_history")
    await callback.message.edit_text(text, reply_markup=builder.as_markup(), parse_mode="HTML")
    await callback.answer()

@router.callback_query(F.data == "prog_stats")
async def stats_menu(callback: CallbackQuery, state: FSMContext):
    stats = get_body_stats(callback.from_user.id, limit=5)
    text = "📏 <b>Замеры тела</b>\n\n"
    if stats:
        for s in stats:
            text += f"📅 {s['date']}: вес {s['weight']}кг"
            if s.get("waist"): text += f", талия {s['waist']}см"
            if s.get("chest"): text += f", грудь {s['chest']}см"
            text += "\n"
    else:
        text += "Пока нет замеров.\n"
    text += "\nДобавить новый замер?"
    builder = InlineKeyboardBuilder()
    builder.button(text="➕ Добавить замер", callback_data="stats_add")
    builder.button(text="🔙 Назад", callback_data="menu_progress")
    await callback.message.edit_text(text, reply_markup=builder.as_markup(), parse_mode="HTML")
    await callback.answer()

@router.callback_query(F.data == "stats_add")
async def stats_add(callback: CallbackQuery, state: FSMContext):
    await callback.message.edit_text("Твой текущий вес в кг?")
    await state.set_state(ProgressStates.adding_stat_weight)
    await callback.answer()

@router.message(ProgressStates.adding_stat_weight)
async def stats_weight(message: Message, state: FSMContext):
    try:
        w = float(message.text.replace(",", "."))
    except ValueError:
        await message.answer("Введи число")
        return
    await state.update_data(stat_weight=w)
    await message.answer("Талия в см? (или «пропустить»)")
    await state.set_state(ProgressStates.adding_stat_waist)

@router.message(ProgressStates.adding_stat_waist)
async def stats_waist(message: Message, state: FSMContext):
    waist = None
    if message.text.lower() not in ("пропустить", "нет", "skip"):
        try:
            waist = float(message.text.replace(",", "."))
        except ValueError:
            await message.answer("Введи число или «пропустить»")
            return
    await state.update_data(stat_waist=waist)
    await message.answer("Грудь в см? (или «пропустить»)")
    await state.set_state(ProgressStates.adding_stat_chest)

@router.message(ProgressStates.adding_stat_chest)
async def stats_chest(message: Message, state: FSMContext):
    chest = None
    if message.text.lower() not in ("пропустить", "нет", "skip"):
        try:
            chest = float(message.text.replace(",", "."))
        except ValueError:
            await message.answer("Введи число или «пропустить»")
            return
    data = await state.get_data()
    add_body_stat(message.from_user.id, str(date.today()),
                  data["stat_weight"], data.get("stat_waist"), chest)
    await message.answer("✅ Замер сохранён!")
    await state.clear()

@router.callback_query(F.data == "prog_ai_analysis")
async def ai_analysis(callback: CallbackQuery):
    profile_summary = get_progress_summary(callback.from_user.id)
    if not profile_summary["workouts"] and not profile_summary["stats"]:
        await callback.message.edit_text(
            "⚠️ Недостаточно данных. Добавь хотя бы одну тренировку или замер."
        )
        await callback.answer()
        return
    await callback.message.edit_text("🤖 Анализирую твой прогресс...")
    prompt = (
        "Проанализируй прогресс пользователя в тренажёрном зале. "
        "Дай краткие выводы и рекомендации по улучшению программы. "
        "Отвечай на русском, структурировано."
    )
    answer = await ask_ai(prompt, str(profile_summary))
    builder = InlineKeyboardBuilder()
    builder.button(text="🔙 Назад", callback_data="menu_progress")
    await callback.message.edit_text(
        f"📊 <b>Анализ прогресса:</b>\n\n{answer}",
        reply_markup=builder.as_markup(), parse_mode="HTML"
    )
    await callback.answer()

# ============================================================
# ЗАПУСК БОТА
# ============================================================

async def main():
    logging.info("Инициализация БД...")
    init_db()

    logging.info("Запуск бота...")
    bot = Bot(token=TELEGRAM_BOT_TOKEN)
    storage = MemoryStorage()
    dp = Dispatcher(storage=storage)

    dp.include_router(router)

    try:
        await dp.start_polling(bot)
    finally:
        await bot.session.close()

if __name__ == "__main__":
    asyncio.run(main())