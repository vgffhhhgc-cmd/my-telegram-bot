import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
import telebot
from telebot import types

TOKEN = os.environ.get("BOT_TOKEN")
if not TOKEN:
    print("Ошибка: BOT_TOKEN не найден")
    raise SystemExit(1)

bot = telebot.TeleBot(TOKEN)

adults = set()  # подтвердили 18+ (после перезапуска сбросится)
minors = set()  # нажали «Мне нет 18», доступ закрыт (после перезапуска сбросится)

ADMIN_ID = int(os.environ.get("ADMIN_ID", "0"))  # твой Telegram ID, задаётся на Render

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
    if uid in minors:
        bot.reply_to(message, TEXT_MINOR)
        return
    if uid in adults:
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
    if uid in minors:
        bot.answer_callback_query(call.id)
        bot.send_message(call.message.chat.id, TEXT_MINOR)
        return
    if call.data == "age_yes":
        adults.add(uid)
        text = "Вот и славно. А теперь заходи, не ломайся 💋\nЖми /help и изучай местный дурдом."
    else:
        minors.add(uid)
        adults.discard(uid)
        text = TEXT_MINOR
    bot.send_message(call.message.chat.id, text)
    bot.answer_callback_query(call.id)


@bot.message_handler(commands=["help"])
def help_command(message):
    if message.from_user.id not in adults:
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
        bot.reply_to(message, TEXT_NEED_AGE if message.from_user.id not in adults else "Не понял тебя. Жми /help 🙄")
        return
    adults.discard(message.from_user.id)
    minors.discard(message.from_user.id)
    bot.reply_to(message, "Сброшено. Жми /start и начинай заново.")


@bot.message_handler(func=lambda m: True)
def other(message):
    if message.from_user.id not in adults:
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
