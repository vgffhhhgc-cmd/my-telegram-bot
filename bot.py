import os
from flask import Flask, send_from_directory, jsonify
import telebot
from telebot import types
from pymongo import MongoClient
import random

TOKEN = os.environ.get("BOT_TOKEN")
MONGO_URI = os.environ.get("MONGO_URI")

# ⚠️ ВСТАВЬ СЮДА СВОЮ ССЫЛКУ ИЗ RENDER (без слэша на конце!)
WEBAPP_URL = "https://my-telegram-bot-xso1.onrender.com" 

if not TOKEN or not MONGO_URI:
    print("Ошибка: не заданы переменные окружения")
    raise SystemExit(1)

bot = telebot.TeleBot(TOKEN)
app = Flask(__name__, static_folder='.')

# ================= БАЗА ДАННЫХ =================
client = MongoClient(MONGO_URI)
db = client["dating_bot"]
users_col = db["users"]

def get_user_status(uid):
    user = users_col.find_one({"_id": uid})
    return user.get("status") if user else None

def set_user_status(uid, status):
    users_col.update_one({"_id": uid}, {"$set": {"status": status}}, upsert=True)

def save_profile(uid, profile_data):
    users_col.update_one({"_id": uid}, {"$set": {"profile": profile_data}}, upsert=True)

def get_profile(uid):
    user = users_col.find_one({"_id": uid})
    return user.get("profile") if user else None

def delete_user(uid):
    users_col.delete_one({"_id": uid})

# ================= ВЕБ-СЕРВЕР ДЛЯ MINI APP =================
@app.route('/')
def index():
    return "Сервер работает!"

@app.route('/profile')
def serve_profile():
    return send_from_directory('.', 'index.html')

@app.route('/api/profile/<int:uid>')
def api_get_profile(uid):
    data = get_profile(uid)
    if not data:
        return jsonify({"error": "Анкета не найдена"}), 404
    
    # Превращаем ID фото в прямую ссылку
    photo_url = None
    if data.get("photo"):
        try:
            file_info = bot.get_file(data["photo"])
            photo_url = f"https://api.telegram.org/file/bot{TOKEN}/{file_info.file_path}"
        except Exception as e:
            print(f"Ошибка загрузки фото: {e}")

    return jsonify({
        "name": data.get("name"),
        "age": data.get("age"),
        "gender": data.get("gender"),
        "search": data.get("search"),
        "city": data.get("city"),
        "bio": data.get("bio"),
        "photo": photo_url  # Отдаем уже готовую ссылку
    })

# =========================================================

pending_anketa = {}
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
        bot.reply_to(message, "О, опять ты. Ну здравствуй, местная головная боль 😏\nЖми /help, не заставляй меня повторять.")
        return
    text = "Так, стопэ. Новый пассажир на борту? 👀\nСначала возраст, потом уже будешь тут свои таланты демонстрировать."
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
    text = "Ну и что мы тут застыли? Давай, не позорь меня.\n\n/anketa 💣 — расскажи, чем берёшь\n/search 🃏 — поохоться на кандидатов\n/matches 👀 — те, кто тоже не против\n/profile 🖤 — убедись, что выглядишь достойно"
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
    
    web_app_info = types.WebAppInfo(url=f"{WEBAPP_URL}/profile?uid={uid}")
    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("🪪 Открыть визитку", web_app=web_app_info))
    kb.add(types.InlineKeyboardButton("🗑 Удалить анкету", callback_data="prof_del"))
    
    bot.send_message(message.chat.id, "Твоя визитка готова. Жми кнопку ниже, чтобы посмотреть:", reply_markup=kb)

@bot.callback_query_handler(func=lambda c: c.data in ("prof_del", "prof_del_yes", "prof_del_no"))
def profile_callbacks(call):
    uid = call.from_user.id
    cd = call.data
    if cd == "prof_del":
        kb = types.InlineKeyboardMarkup()
        kb.add(types.InlineKeyboardButton("✅ Да, сжечь", callback_data="prof_del_yes"), types.InlineKeyboardButton("❌ Нет, оставить", callback_data="prof_del_no"))
        bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=kb)
    elif cd == "prof_del_yes":
        delete_user(uid)
        bot.send_message(call.message.chat.id, "🗑 Твое личное дело уничтожено.")
    elif cd == "prof_del_no":
        bot.answer_callback_query(call.id, "Фух, я уж испугался.")

# ================= /anketa =================
def ank_start(chat_id, uid):
    pending_anketa[uid] = {"step": "name", "data": {}}
    bot.send_message(chat_id, "Для начала представься. Как тебя величать, чудо? 😏")

def ank_gender_kb():
    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("Парень", callback_data="anketa_gender_male"), types.InlineKeyboardButton("Девушка", callback_data="anketa_gender_female"))
    return kb

def ank_search_kb():
    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("Парней", callback_data="anketa_search_male"), types.InlineKeyboardButton("Девушек", callback_data="anketa_search_female"), types.InlineKeyboardButton("Всех", callback_data="anketa_search_all"))
    return kb

def ank_confirm_kb():
    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("Да, выставляй 🔥", callback_data="anketa_confirm"), types.InlineKeyboardButton("Нет, исправить ✏️", callback_data="anketa_edit"))
    return kb

def ank_format(data):
    gender_ru = "Парень" if data.get("gender") == "male" else "Девушка"
    search_ru = {"male": "Парней", "female": "Девушек", "all": "Всех"}.get(data.get("search"), "—")
    return f"👤 Имя: {data.get('name', '—')}\n🎂 Возраст: {data.get('age', '—')}\n🚻 Пол: {gender_ru}\n🔎 Ищет: {search_ru}\n🏙 Город: {data.get('city', '—')}\n📝 О себе: {data.get('bio', '—')}"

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
    if not state: return
    step = state["step"]
    data = state["data"]

    if step in ("gender", "search"):
        bot.reply_to(message, "Жми кнопку на сообщении выше, не ленись 😏")
        return
    if step == "confirm":
        bot.reply_to(message, "Ты уже всё заполнил. Жми «Да» или «Нет» на анкете.")
        return

    if step == "name":
        if not message.text: return
        data["name"] = message.text.strip()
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
        data["age"] = age
        state["step"] = "gender"
        bot.reply_to(message, "Так, а ты у нас кто по паспорту? Не заставляй гадать.", reply_markup=ank_gender_kb())

    elif step == "city":
        if not message.text: return
        data["city"] = message.text.strip()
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
        if not message.text: return
        data["bio"] = message.text.strip()
        state["step"] = "confirm"
        caption = ank_format(data) + "\n\nНу что, проверяй своё произведение искусства. Всё правильно или опять что-то натворил? 👀"
        bot.send_photo(message.chat.id, data["photo"], caption=caption, reply_markup=ank_confirm_kb())

@bot.callback_query_handler(func=lambda c: c.data.startswith("anketa_"))
def anketa_callback(call):
    uid = call.from_user.id
    state = pending_anketa.get(uid)
    if not state: return
    step = state["step"]
    data = state["data"]
    cd = call.data

    try: bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
    except: pass

    if cd in ("anketa_gender_male", "anketa_gender_female"):
        data["gender"] = "male" if cd == "anketa_gender_male" else "female"
        state["step"] = "search"
        bot.send_message(call.message.chat.id, "А теперь самое интересное. Кто тебе нужен для полного счастья и новых проблем?", reply_markup=ank_search_kb())

    elif cd in ("anketa_search_male", "anketa_search_female", "anketa_search_all"):
        data["search"] = cd.split("_")[-1]
        state["step"] = "city"
        bot.send_message(call.message.chat.id, "Где обитаешь? Географию за тебя я сдавать не собираюсь.")

    elif cd == "anketa_confirm":
        save_profile(uid, data.copy())
        pending_anketa.pop(uid, None)
        bot.send_message(call.message.chat.id, "Всё, анкета в деле. Теперь тебя точно найдут 💋")

    elif cd == "anketa_edit":
        pending_anketa[uid] = {"step": "name", "data": {}}
        bot.send_message(call.message.chat.id, "Ок, начинаем заново. Для начала представься. Как тебя величать, чудо? 😏")

@bot.message_handler(content_types=['text', 'photo'], func=lambda m: True)
def other(message):
    if get_user_status(message.from_user.id) != "adult":
        bot.reply_to(message, TEXT_NEED_AGE)
    else:
        bot.reply_to(message, "Не понял тебя. Жми /help 🙄")

# ================= ЗАПУСК FLASK =================
if __name__ == "__main__":
    import threading
    threading.Thread(target=bot.infinity_polling, daemon=True).start()
    port = int(os.environ.get("PORT", "10000"))
    print("Сервер и бот запущены...")
    app.run(host="0.0.0.0", port=port)
