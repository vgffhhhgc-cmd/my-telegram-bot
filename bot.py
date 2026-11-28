import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
import telebot
from telebot import types
from pymongo import MongoClient
import random

TOKEN = os.environ.get("BOT_TOKEN")
MONGO_URI = os.environ.get("MONGO_URI")

if not TOKEN:
    print("Ошибка: BOT_TOKEN не найден")
    raise SystemExit(1)
if not MONGO_URI:
    print("Ошибка: MONGO_URI не найден (нужен для сохранения анкет)")
    raise SystemExit(1)

bot = telebot.TeleBot(TOKEN)

# ================= БАЗА ДАННЫХ =================
client = MongoClient(MONGO_URI)
db = client["dating_bot"]
users_col = db["users"]

def get_user_status(uid):
    user = users_col.find_one({"_id": uid})
    if user:
        return user.get("status")
    return None

def set_user_status(uid, status):
    users_col.update_one({"_id": uid}, {"$set": {"status": status}}, upsert=True)

def save_profile(uid, profile_data):
    users_col.update_one({"_id": uid}, {"$set": {"profile": profile_data}}, upsert=True)

def get_profile(uid):
    user = users_col.find_one({"_id": uid})
    if user:
        return user.get("profile")
    return None

def delete_user(uid):
    users_col.delete_one({"_id": uid})
# ===============================================

pending_anketa = {}  # временное заполнение

ADMIN_ID = int(os.environ.get("ADMIN_ID", "0"))

TEXT_NEED_AGE = "Ты сначала возраст подтверди, деятель. /start тебе в помощь."
TEXT_MINOR = "Ну всё, малыш, не сегодня. Иди пока мультики смотри 🙃\nВход строго 18+."

def age_keyboard():
    kb = types.InlineKeyboardMarkup()
    kb.add(
        types.InlineKeyboardButton("Мне уже 18, отстань 😈", callback_data="age_yes"),
        types.InlineKeyboardButton("Мне нет 18", callback_data="age_no"),
    )
    return kb

@bot.message_handler(commands=["start"])
def start(message):
    uid = message.from_user.id
    status = get_user_status(uid)
    
    if status == "minor":
        bot.reply_to(message, TEXT_MINOR)
        return
    if status == "adult":
        bot.reply_to(
            message,
            "О, опять ты. Ну здравствуй, местная головная боль 😏\n"
            "Жми /help, не заставляй меня повторять.",
        )
        return
    text = (
        "Так, стопэ. Новый пассажир на борту? 👀\n"
        "Сначала возраст, потом уже будешь тут свои таланты демонстрировать."
    )
    bot.send_message(message.chat.id, text, reply_markup=age_keyboard())

@bot.callback_query_handler(func=lambda c: c.data in ("age_yes", "age_no"))
def age_answer(call):
    uid = call.from_user.id
    status = get_user_status(uid)
    
    if status == "minor":
        bot.answer_callback_query(call.id)
        bot.send_message(call.message.chat.id, TEXT_MINOR)
        return
    
    if call.data == "age_yes":
        set_user_status(uid, "adult")
        text = "Вот и славно. А теперь заходи, не ломайся 💋\nЖми /help и изучай местный дурдом."
    else:
        set_user_status(uid, "minor")
        text = TEXT_MINOR
    bot.send_message(call.message.chat.id, text)
    bot.answer_callback_query(call.id)

@bot.message_handler(commands=["help"])
def help_command(message):
    if get_user_status(message.from_user.id) != "adult":
        bot.reply_to(message, TEXT_NEED_AGE)
        return
    text = (
        "Ну и что мы тут застыли? Давай, не позорь меня.\n\n"
        "/anketa 💣 — расскажи, чем берёшь\n"
        "/search 🃏 — поохоться на кандидатов\n"
        "/matches 👀 — те, кто тоже не против\n"
        "/profile 🖤 — убедись, что выглядишь достойно"
    )
    bot.reply_to(message, text)

@bot.message_handler(commands=["reset"])
def reset_command(message):
    if message.from_user.id != ADMIN_ID:
        status = get_user_status(message.from_user.id)
        bot.reply_to(message, TEXT_NEED_AGE if status != "adult" else "Не понял тебя. Жми /help 🙄")
        return
    delete_user(message.from_user.id)
    bot.reply_to(message, "Сброшено. Жми /start и начинай заново.")


# ================= /profile =================
def format_profile(uid, data):
    # Считаем заполненность (Имя, Возраст, Город, Фото, О себе)
    fields = ["name", "age", "city", "photo", "bio"]
    filled = sum(1 for f in fields if data.get(f))
    bar = "🟩" * filled + "⬜️" * (5 - filled)
    
    gender_ru = "Девушка" if data.get('gender') == 'female' else "Парень" if data.get('gender') == 'male' else "—"
    search_ru = {"male": "Парни", "female": "Девушки", "all": "Все"}.get(data.get("search"), "—")

    text = (
        f"🖤 <b>ЛИЧНОЕ ДЕЛО</b>\n\n"
        f"🆔 ID: <code>#{uid}</code>\n"
        f"👤 Имя: {data.get('name', '—')}\n"
        f"🎂 Возраст: {data.get('age', '—')}\n"
        f"⚧ Пол: {gender_ru}\n"
        f"🔎 Поиск: {search_ru}\n"
        f"📍 Город: {data.get('city', '—')}\n\n"
        f"📝 О себе\n"
        f"{data.get('bio', '—')}\n\n"
        f"⚡ Уровень заполнения\n"
        f"{bar} ({filled}/5)"
    )
    return text

def profile_keyboard():
    kb = types.InlineKeyboardMarkup()
    kb.add(
        types.InlineKeyboardButton("📝 Редактировать", callback_data="prof_edit"),
        types.InlineKeyboardButton("🗑 Удалить анкету", callback_data="prof_del")
    )
    kb.add(types.InlineKeyboardButton("🎲 Секретик", callback_data="prof_secret"))
    return kb

@bot.message_handler(commands=["profile"])
def profile_command(message):
    uid = message.from_user.id
    if get_user_status(uid) != "adult":
        bot.reply_to(message, TEXT_NEED_AGE)
        return
    
    data = get_profile(uid)
    if not data:
        bot.reply_to(message, "А чего показывать-то? Сначала заполни анкету: /anketa")
        return
        
    text = format_profile(uid, data)
    kb = profile_keyboard()
    
    # Если есть фото — отправляем с фото, если нет — просто текстом
    if data.get("photo"):
        bot.send_photo(message.chat.id, data["photo"], caption=text, reply_markup=kb, parse_mode="HTML")
    else:
        bot.send_message(message.chat.id, text, reply_markup=kb, parse_mode="HTML")

@bot.callback_query_handler(func=lambda c: c.data in ("prof_edit", "prof_del", "prof_del_yes", "prof_del_no", "prof_secret"))
def profile_callbacks(call):
    uid = call.from_user.id
    cd = call.data
    
    # Убираем старые кнопки при нажатии (кроме случаев, когда мы меняем их на другие)
    if cd not in ("prof_del", "prof_del_no"):
        try:
            bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
        except:
            pass
            
    if cd == "prof_edit":
        ank_start(call.message.chat.id, uid)
        
    elif cd == "prof_del":
        kb = types.InlineKeyboardMarkup()
        kb.add(
            types.InlineKeyboardButton("✅ Да, сжечь", callback_data="prof_del_yes"),
            types.InlineKeyboardButton("❌ Нет, оставить", callback_data="prof_del_no")
        )
        bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=kb)
        
    elif cd == "prof_del_yes":
        delete_user(uid)
        bot.send_message(call.message.chat.id, "🗑 Твое личное дело уничтожено. Если захочешь вернуться — жми /anketa.")
        
    elif cd == "prof_del_no":
        bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=profile_keyboard())
        
    elif cd == "prof_secret":
        secrets = [
            "Твоя анкета выглядит опасно хорошо. 🔥",
            "Секретик: 80% успеха — это просто вовремя ответить. 😉",
            "Кто-то сегодня уже заходил на твою страницу... но это не точно. 👀",
            "Иногда лучшие знакомства начинаются со случайного клика. 🎲",
            "Твой уровень заполнения просто зашкаливает. Или это баг? 😏"
        ]
        bot.answer_callback_query(call.id, random.choice(secrets), show_alert=True)
# ================= /profile end =================


# ================= /anketa =================
def ank_start(chat_id, uid):
    pending_anketa[uid] = {"step": "name", "data": {}}
    bot.send_message(chat_id, "Для начала представься. Как тебя величать, чудо? 😏")

def ank_gender_kb():
    kb = types.InlineKeyboardMarkup()
    kb.add(
        types.InlineKeyboardButton("Парень", callback_data="anketa_gender_male"),
        types.InlineKeyboardButton("Девушка", callback_data="anketa_gender_female"),
    )
    return kb

def ank_search_kb():
    kb = types.InlineKeyboardMarkup()
    kb.add(
        types.InlineKeyboardButton("Парней", callback_data="anketa_search_male"),
        types.InlineKeyboardButton("Девушек", callback_data="anketa_search_female"),
    )
    kb.add(types.InlineKeyboardButton("Всех", callback_data="anketa_search_all"))
    return kb

def ank_confirm_kb():
    kb = types.InlineKeyboardMarkup()
    kb.add(
        types.InlineKeyboardButton("Да, выставляй 🔥", callback_data="anketa_confirm"),
        types.InlineKeyboardButton("Нет, исправить ✏️", callback_data="anketa_edit"),
    )
    return kb

def ank_format(data):
    gender_ru = "Парень" if data.get("gender") == "male" else "Девушка"
    search_ru = {"male": "Парней", "female": "Девушек", "all": "Всех"}.get(data.get("search"), "—")
    return (
        f"👤 Имя: {data.get('name', '—')}\n"
        f"🎂 Возраст: {data.get('age', '—')}\n"
        f"🚻 Пол: {gender_ru}\n"
        f"🔎 Ищет: {search_ru}\n"
        f"🏙 Город: {data.get('city', '—')}\n"
        f"📝 О себе: {data.get('bio', '—')}"
    )

@bot.message_handler(commands=["anketa"])
def anketa_command(message):
    uid = message.from_user.id
    if get_user_status(uid) != "adult":
        bot.reply_to(message, TEXT_NEED_AGE)
        return
    ank_start(message.chat.id, uid)

@bot.message_handler(content_types=['text', 'photo'], func=lambda m: m.from_user.id in pending_anketa and not (m.text or "").startswith("/"))
def anketa_step(message):
    uid = message.from_user.id
    state = pending_anketa.get(uid)
    if not state:
        return
    step = state["step"]
    data = state["data"]

    if step in ("gender", "search"):
        bot.reply_to(message, "Жми кнопку на сообщении выше, не ленись 😏")
        return
    if step == "confirm":
        bot.reply_to(message, "Ты уже всё заполнил. Жми «Да» или «Нет» на анкете.")
        return

    if step == "name":
        if not message.text:
            bot.reply_to(message, "Текстом, пожалуйста.")
            return
        name = message.text.strip()
        if not (1 <= len(name) <= 50):
            bot.reply_to(message, "Имя от 1 до 50 символов, давай нормально.")
            return
        data["name"] = name
        state["step"] = "age"
        bot.reply_to(message, "Сколько годиков, романтик? Только без сказок, цифру давай.")

    elif step == "age":
        if not message.text or not message.text.strip().isdigit():
            bot.reply_to(message, "Цифру, говорю. Числом.")
            return
        age = int(message.text.strip())
        if age < 18:
            pending_anketa.pop(uid, None)
            bot.reply_to(message, TEXT_MINOR)
            return
        if age > 120:
            bot.reply_to(message, "Ты что, бессмертный? Давай реальную цифру.")
            return
        data["age"] = age
        state["step"] = "gender"
        bot.reply_to(
            message,
            "Так, а ты у нас кто по паспорту? Не заставляй гадать.",
            reply_markup=ank_gender_kb(),
        )

    elif step == "city":
        if not message.text:
            bot.reply_to(message, "Город текстом, пожалуйста.")
            return
        city = message.text.strip()
        if not (1 <= len(city) <= 50):
            bot.reply_to(message, "Город от 1 до 50 символов.")
            return
        data["city"] = city
        state["step"] = "photo"
        bot.reply_to(message, "Ну-ка, покажи лицо. Не будем же мы знакомиться с твоей аурой. Отправь одно фото.")

    elif step == "photo":
        if not message.photo:
            bot.reply_to(message, "Это не фото. Отправь именно фотографию.")
            return
        data["photo"] = message.photo[-1].file_id
        state["step"] = "bio"
        bot.reply_to(message, "Расскажи пару слов о себе. Только не пиши автобиографию с рождения.")

    elif step == "bio":
        if not message.text:
            bot.reply_to(message, "Текстом, пару строк.")
            return
        bio = message.text.strip()
        if not bio:
            bot.reply_to(message, "Пусто? Хотя бы пару слов.")
            return
        if len(bio) > 500:
            bot.reply_to(message, "500 символов максимум. Сожми мысль.")
            return
        data["bio"] = bio
        state["step"] = "confirm"
        caption = ank_format(data) + "\n\nНу что, проверяй своё произведение искусства. Всё правильно или опять что-то натворил? 👀"
        bot.send_photo(
            message.chat.id,
            data["photo"],
            caption=caption,
            reply_markup=ank_confirm_kb(),
        )

@bot.callback_query_handler(func=lambda c: c.data in (
    "anketa_gender_male", "anketa_gender_female",
    "anketa_search_male", "anketa_search_female", "anketa_search_all",
    "anketa_confirm", "anketa_edit",
))
def anketa_callback(call):
    uid = call.from_user.id
    state = pending_anketa.get(uid)
    if not state:
        bot.answer_callback_query(call.id, "Анкета не заполняется. Жми /anketa.")
        return
    step = state["step"]
    data = state["data"]
    cd = call.data

    try:
        bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
    except Exception:
        pass

    if cd in ("anketa_gender_male", "anketa_gender_female"):
        if step != "gender":
            bot.answer_callback_query(call.id)
            return
        data["gender"] = "male" if cd == "anketa_gender_male" else "female"
        state["step"] = "search"
        bot.send_message(
            call.message.chat.id,
            "А теперь самое интересное. Кто тебе нужен для полного счастья и новых проблем?",
            reply_markup=ank_search_kb(),
        )
        bot.answer_callback_query(call.id)

    elif cd in ("anketa_search_male", "anketa_search_female", "anketa_search_all"):
        if step != "search":
            bot.answer_callback_query(call.id)
            return
        if cd == "anketa_search_male":
            data["search"] = "male"
        elif cd == "anketa_search_female":
            data["search"] = "female"
        else:
            data["search"] = "all"
        state["step"] = "city"
        bot.send_message(
            call.message.chat.id,
            "Где обитаешь? Географию за тебя я сдавать не собираюсь.",
        )
        bot.answer_callback_query(call.id)

    elif cd == "anketa_confirm":
        if step != "confirm":
            bot.answer_callback_query(call.id)
            return
        save_profile(uid, data.copy())
        pending_anketa.pop(uid, None)
        bot.send_message(call.message.chat.id, "Всё, анкета в деле. Теперь тебя точно найдут 💋")
        bot.answer_callback_query(call.id)

    elif cd == "anketa_edit":
        if step != "confirm":
            bot.answer_callback_query(call.id)
            return
        pending_anketa[uid] = {"step": "name", "data": {}}
        bot.send_message(call.message.chat.id, "Ок, начинаем заново. Для начала представься. Как тебя величать, чудо? 😏")
        bot.answer_callback_query(call.id)
# ================= /anketa end =================


@bot.message_handler(content_types=['text', 'photo'], func=lambda m: True)
def other(message):
    if get_user_status(message.from_user.id) != "adult":
        bot.reply_to(message, TEXT_NEED_AGE)
    else:
        bot.reply_to(message, "Не понял тебя. Жми /help 🙄")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, format, *args):
        return

def run_site():
    port = int(os.environ.get("PORT", "10000"))
    HTTPServer(("0.0.0.0", port), Handler).serve_forever()

threading.Thread(target=run_site, daemon=True).start()
print("Бот запущен...")
bot.infinity_polling()
