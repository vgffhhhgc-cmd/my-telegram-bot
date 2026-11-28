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

adults = set()  # кто подтвердил 18+ (после перезапуска сбросится)


def age_keyboard():
    kb = types.InlineKeyboardMarkup()
    kb.add(
        types.InlineKeyboardButton("Мне 18+ 😏", callback_data="age_yes"),
        types.InlineKeyboardButton("Мне нет 18", callback_data="age_no"),
    )
    return kb


@bot.message_handler(commands=["start"])
def start(message):
    if message.from_user.id in adults:
        bot.reply_to(message, "О, вернулся. Скучал, да? 😏\nЖми /help, не тупи.")
        return
    text = (
        "Оп, новенький 👀\n"
        "Я бот, у меня вайб, а у тебя пока вопросы. "
        "Тут флиртуют, подкалывают и иногда агрятся, но любя.\n"
        "Кринж не заходит, так что без глупостей.\n"
        "Сначала проверка: тебе 18 есть?"
    )
    bot.send_message(message.chat.id, text, reply_markup=age_keyboard())


@bot.callback_query_handler(func=lambda c: c.data in ("age_yes", "age_no"))
def age_answer(call):
    if call.data == "age_yes":
        adults.add(call.from_user.id)
        text = "Ну заходи, могнём тут всех 😏\nЖми /help, покажу, что у меня есть."
    else:
        text = "Прости, малышня, пока рано 🙃\nВозвращайся, когда подрастёшь."
    bot.send_message(call.message.chat.id, text)
    bot.answer_callback_query(call.id)


@bot.message_handler(commands=["help"])
def help_command(message):
    if message.from_user.id not in adults:
        bot.reply_to(message, "Сначала /start, красавчик.")
        return
    bot.reply_to(message, "Команды:\n/start\n/help")


@bot.message_handler(func=lambda m: True)
def other(message):
    if message.from_user.id not in adults:
        bot.reply_to(message, "Сначала /start, без этого никак 😌")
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
