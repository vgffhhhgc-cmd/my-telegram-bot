import os
from io import BytesIO
from datetime import datetime, timezone
from flask import Flask, send_from_directory, jsonify, request
from PIL import Image, ImageDraw, ImageFilter, ImageFont
import requests
import telebot
from telebot import types
from pymongo import MongoClient
import random


TOKEN = os.environ.get("BOT_TOKEN")
MONGO_URI = os.environ.get("MONGO_URI")

WEBAPP_URL = "https://my-telegram-bot-xso1.onrender.com"
REWIND_STARS_PRICE = 10
INCOGNITO_UNLOCK_STARS_PRICE = 150

if not TOKEN or not MONGO_URI:
    raise SystemExit(1)

bot = telebot.TeleBot(TOKEN)
app = Flask(__name__, static_folder='.')


# ================= БАЗА ДАННЫХ =================
client = MongoClient(MONGO_URI)
db = client["dating_bot"]
users_col = db["users"]
flag_events_col = db["flag_events"]
chat_messages_col = db["chat_messages"]


def _chat_pair_key(uid1, uid2):
    a, b = sorted([str(uid1), str(uid2)])
    return f"{a}:{b}"


def build_candidate_payload(cand, viewer_uid=None):
    c_prof = cand.get("profile", {})
    photo_url = None
    if c_prof.get("photo"):
        try:
            if str(c_prof["photo"]).startswith("http"):
                photo_url = c_prof["photo"]
            else:
                file_info = bot.get_file(c_prof["photo"])
                photo_url = f"https://api.telegram.org/file/bot{TOKEN}/{file_info.file_path}"
        except Exception:
            pass

    already_flagged = False
    if viewer_uid is not None:
        try:
            already_flagged = bool(flag_events_col.find_one({
                "from_user_id": int(viewer_uid),
                "target_user_id": int(cand["_id"])
            }))
        except Exception:
            already_flagged = False

    return {
        "id": cand["_id"],
        "name": c_prof.get("name"),
        "age": c_prof.get("age"),
        "gender": c_prof.get("gender"),
        "city": c_prof.get("city"),
        "bio": c_prof.get("bio"),
        "photo": photo_url,
        "mood": c_prof.get("mood"),
        "purpose": PURPOSES.get(c_prof.get("purpose"), c_prof.get("purpose")) if c_prof.get("purpose") else None,
        "interests": [INTERESTS.get(i, i) for i in c_prof.get("interests", [])],
        "character": [CHARACTERS.get(c, c) for c in c_prof.get("character", [])],
        "activity_status": format_activity_status(cand.get("last_seen")),
        "unique_viewers": get_unique_viewers_count(cand),
        "already_flagged": already_flagged,
    }


@app.get("/api/chat/messages")
def api_get_chat_messages():
    uid = str(request.args.get("uid", "")).strip()
    peer_id = str(request.args.get("peer_id", "")).strip()
    if not uid or not peer_id:
        return jsonify({"error": "uid and peer_id required"}), 400

    pair_key = _chat_pair_key(uid, peer_id)
    chat_messages_col.update_many(
        {"pair_key": pair_key, "peer_id": uid, "read": {"$ne": True}},
        {"$set": {"read": True}}
    )
    docs = list(chat_messages_col.find({"pair_key": pair_key}).sort("ts", 1))
    formatted = [
        {
            "from": "me" if str(d.get("sender_id")) == uid else "them",
            "text": d.get("text", ""),
            "ts": d.get("ts", 0),
        }
        for d in docs
    ]
    return jsonify({"messages": formatted})


@app.post("/api/chat/send")
def api_send_chat_message():
    data = request.get_json(silent=True) or {}
    sender_id = str(data.get("sender_id", "")).strip()
    peer_id = str(data.get("peer_id", "")).strip()
    text = str(data.get("text", "")).strip()
    sender_name = str(data.get("sender_name", "")).strip()
    peer_name = str(data.get("peer_name", "")).strip()
    peer_photo = str(data.get("peer_photo", "")).strip()

    if not sender_id or not peer_id or not text:
        return jsonify({"error": "sender_id, peer_id and text required"}), 400

    ts_now = int(datetime.now(timezone.utc).timestamp() * 1000)
    chat_messages_col.insert_one({
        "pair_key": _chat_pair_key(sender_id, peer_id),
        "sender_id": sender_id,
        "peer_id": peer_id,
        "text": text,
        "sender_name": sender_name,
        "peer_name": peer_name,
        "peer_photo": peer_photo,
        "ts": ts_now,
        "read": False,
    })
    return jsonify({"ok": True})


@app.get("/api/chat/threads/<uid>")
def api_get_chat_threads(uid):
    uid_str = str(uid).strip()
    docs = list(
        chat_messages_col.find({"$or": [{"sender_id": uid_str}, {"peer_id": uid_str}]}).sort("ts", 1)
    )
    threads_map = {}
    total_unread = 0

    for d in docs:
        s_id = str(d.get("sender_id", ""))
        p_id = str(d.get("peer_id", ""))
        other_id = p_id if s_id == uid_str else s_id
        if not other_id:
            continue

        existing = threads_map.get(other_id, {
            "peerId": other_id,
            "name": f"Собеседник #{other_id}",
            "photo": "",
            "lastMessage": "",
            "unreadCount": 0,
        })

        if s_id == uid_str:
            if d.get("peer_name"):
                existing["name"] = d["peer_name"]
            if d.get("peer_photo"):
                existing["photo"] = d["peer_photo"]
        else:
            if d.get("sender_name"):
                existing["name"] = d["sender_name"]
            if not d.get("read"):
                existing["unreadCount"] += 1
                total_unread += 1

        existing["lastMessage"] = d.get("text", "")
        threads_map[other_id] = existing

    return jsonify({
        "threads": list(threads_map.values()),
        "totalUnread": total_unread,
    })


def touch_activity(uid):
    if uid:
        try:
            users_col.update_one(
                {"_id": uid},
                {"$set": {"last_seen": datetime.now(timezone.utc)}},
                upsert=True
            )
        except Exception:
            pass


def format_activity_status(last_seen):
    if not last_seen:
        return "Недавно"
    if isinstance(last_seen, str):
        try:
            last_seen = datetime.fromisoformat(last_seen)
        except Exception:
            return "Недавно"
    if last_seen.tzinfo is None:
        last_seen = last_seen.replace(tzinfo=timezone.utc)
    diff_seconds = (datetime.now(timezone.utc) - last_seen).total_seconds()
    if diff_seconds < 0:
        diff_seconds = 0
    if diff_seconds < 300:
        return "В сети"
    elif diff_seconds < 3600:
        return "Был(а) недавно"
    elif diff_seconds < 86400:
        return "Был(а) сегодня"
    elif diff_seconds < 86400 * 7:
        return "Был(а) на этой неделе"
    else:
        return "Давно не заходил(а)"


def get_unique_viewers_count(user):
    if not user:
        return 0
    return len(user.get("viewers", []))


def get_user(uid):
    return users_col.find_one({"_id": uid})


def get_user_status(uid):
    user = get_user(uid)
    return user.get("status") if user else None


def set_user_status(uid, status):
    users_col.update_one({"_id": uid}, {"$set": {"status": status, "last_seen": datetime.now(timezone.utc)}}, upsert=True)


def save_profile(uid, profile_data):
    users_col.update_one({"_id": uid}, {"$set": {"profile": profile_data, "last_seen": datetime.now(timezone.utc)}}, upsert=True)


def get_profile(uid):
    user = get_user(uid)
    return user.get("profile") if user else None


def delete_user(uid):
    users_col.delete_one({"_id": uid})


# ================= СЛОВАРИ И КОНСТАНТЫ =================
PURPOSES = {
    "romance": "Романтическое знакомство", "serious": "Серьёзные отношения",
    "friendship": "Дружба", "chat": "Общение", "company": "Поиск компании", "undecided": "Пока не определился(ась)"
}
INTERESTS = {
    "music": "Музыка", "movies": "Кино и сериалы", "games": "Игры", "art": "Искусство",
    "sport": "Спорт", "travel": "Путешествия", "books": "Литература", "psych": "Психология",
    "memes": "Мемы", "other": "Другое"
}
CHARACTERS = {
    "calm": "Спокойный", "social": "Общительный", "humor": "С чувством юмора", "sarcasm": "Саркастичный",
    "romantic": "Романтичный", "advent": "Авантюрный", "intel": "Интеллектуальный", "spont": "Спонтанный",
    "serious": "Серьёзный", "easy": "Лёгкий на подъём"
}
MOODS = {
    "free": "Свободен(на)",
    "not_searching": "Не ищу",
    "chat": "Хочу общаться",
    "friendship": "Только дружба"
}


VIBES = {
    "ziovok": ["🥱", "ЗЕВОК", "Не перепутай с признанием в любви — человек просто охуел от увиденного."],
    "chmok": ["💋", "ЧМОК", "Не подавись от счастья, это пока только губами."],
    "za_tebya": ["🍷", "ЗА ТЕБЯ", "Поднял бокал в твою честь. Осталось выяснить, не зря ли."],
    "aplodismenty": ["🤡", "АПЛОДИСМЕНТЫ", "Неизвестно, за что именно, но выступление явно заметили."],
    "fin_pomosch": ["💸", "ФИНАНСОВАЯ ПОМОЩЬ", "Неизвестно, кому она нужнее — тебе или отправителю."],
    "ogon": ["🔥", "ОГОНЬ", "Кто-то явно засмотрелся. Моргать вообще-то полезно."],
    "guba": ["👄", "ГУБА НЕ ДУРА", "Видимо, твоя анкета вызвала желание перейти от переписки к делу."],
    "psiho": ["🥴", "ПСИХОЛОГИЧЕСКИЙ УЩЕРБ", "Надеемся, ты хотя бы оплатишь человеку моральную компенсацию."],
    "huili": ["🤷‍♂", "НУ И ХУЛИ", "Хотел познакомиться, но энтузиазм закончился раньше, чем загрузилась фотография."]
}


FLAGS = {
    "freak": ["🤡", "ФРИК", "Редкий экземпляр, но лучше бы оставался в пробирке. 💋"],
    "prostophilya": ["🤓", "ПРОСТОФИЛЯ", "Когда хотел выделиться, но даже анкета устала за тебя стараться. 🥴"],
    "fufel": ["💦", "ФУФЕЛ", "Скип без раздумий."],
    "ochkoshnik": ["😰", "ОЧКОШНИК", "Ссыкло на минималках."],
    "drocher": ["👹", "ДРОЧЕР", "Спермотоксикозная падаль на ручном приводе."],
    "inet_hero": ["🌐", "ИНЕТ ГЕРОЙ", "Клавиатурный чмошник."],
}


# ================= ВЕБ-СЕРВЕР ДЛЯ MINI APP =================
@app.route('/')
def index():
    return "Сервер работает!"


@app.route('/profile')
def serve_profile():
    return send_from_directory('.', 'index.html')


@app.route('/matches')
def serve_matches():
    return send_from_directory('.', 'matches.html')


@app.route('/api/profile/<int:uid>')
def api_get_profile(uid):
    viewer_id = request.args.get('viewer_id', default=0, type=int)
    if viewer_id:
        touch_activity(viewer_id)
    user = get_user(uid)
    data = user.get("profile") if user else None
    if not data:
        return jsonify({"error": "Анкета не найдена"}), 404


    if viewer_id and viewer_id != uid:
        result = users_col.update_one({"_id": uid}, {"$addToSet": {"viewers": viewer_id}})
        if result.modified_count > 0:
            user = get_user(uid)
            views_count = get_unique_viewers_count(user)
            notif_text = f"👀 <b>Кто-то заглянул в твоё личное дело!</b>\n\nВсего просмотров твоей визитки: <b>{views_count}</b>"
            try:
                bot.send_message(uid, notif_text, parse_mode="HTML")
            except Exception:
                try:
                    bot.send_message(viewer_id, f"<i>(Тестовое уведомление для фейка):</i>\n{notif_text}", parse_mode="HTML")
                except Exception:
                    pass


    photo_url = None
    if data.get("photo"):
        try:
            if str(data["photo"]).startswith("http"):
                photo_url = data["photo"]
            else:
                file_info = bot.get_file(data["photo"])
                photo_url = f"https://api.telegram.org/file/bot{TOKEN}/{file_info.file_path}"
        except Exception:
            pass


    flags_count = user.get("flags_count", {})
    top_flags = [
        {"key": k, "emoji": FLAGS[k][0], "title": FLAGS[k][1], "caption": FLAGS[k][2], "count": v}
        for k, v in sorted(flags_count.items(), key=lambda x: x[1], reverse=True)
        if v > 0 and k in FLAGS
    ]


    vibes_count = user.get("received_vibes", {})
    top_vibes = [
        {"key": k, "emoji": VIBES[k][0], "title": VIBES[k][1], "count": v}
        for k, v in sorted(vibes_count.items(), key=lambda x: x[1], reverse=True)
        if v > 0 and k in VIBES
    ]


    return jsonify({
        "name": data.get("name"), "age": data.get("age"), "gender": data.get("gender"),
        "search": data.get("search"), "city": data.get("city"), "bio": data.get("bio"),
        "photo": photo_url, "flags": top_flags, "vibes": top_vibes,
        "mood": data.get("mood"),
        "unique_viewers": get_unique_viewers_count(user),
        "activity_status": format_activity_status(user.get("last_seen"))
    })


@app.route('/api/matches/<int:uid>')
def api_get_matches(uid):
    user = get_user(uid)
    if not user:
        return jsonify({"error": "Пользователь не найден"}), 404
        
    liked = user.get("liked", [])
    if not liked:
        return jsonify({"matches": []})
        
    matches = []
    for target_id in liked:
        target_user = get_user(target_id)
        if target_user and uid in target_user.get("liked", []):
            target_data = target_user.get("profile", {})
            photo_url = None
            if target_data.get("photo"):
                try:
                    if str(target_data["photo"]).startswith("http"):
                        photo_url = target_data["photo"]
                    else:
                        file_info = bot.get_file(target_data["photo"])
                        photo_url = f"https://api.telegram.org/file/bot{TOKEN}/{file_info.file_path}"
                except: pass
                
            matches.append({
                "id": target_user["_id"],
                "name": target_data.get("name"),
                "age": target_data.get("age"),
                "city": target_data.get("city"),
                "photo": photo_url,
                "is_fake": target_user["_id"] < 1000000000
            })
            
    return jsonify({"matches": matches})


@app.route('/api/feed/<int:uid>')
def api_get_feed(uid):
    touch_activity(uid)
    user = get_user(uid)
    if not user or not user.get("profile"):
        return jsonify({"error": "Сначала заполни анкету через /anketa"}), 404

    prof = user["profile"]
    settings = user.get("search_settings", {})
    seen = set(user.get("seen", []))
    liked = set(user.get("liked", []))
    excluded_ids = list(seen.union(liked).union({uid}))

    query = {
        "_id": {"$nin": excluded_ids},
        "status": "adult",
        "profile.name": {"$exists": True}
    }

    if settings.get("city"):
        query["profile.city"] = settings["city"]

    sg = settings.get("search_gender")
    if sg in ("male", "female"):
        query["profile.gender"] = sg

    candidates = list(users_col.find(query))

    scored = []
    for cand in candidates:
        c_prof = cand.get("profile", {})
        age = c_prof.get("age")
        if isinstance(age, int):
            min_a = settings.get("age_min", 18)
            max_a = settings.get("age_max", 99)
            if age < min_a or age > max_a:
                continue

        score = 0
        if settings.get("purpose") and c_prof.get("purpose") == settings["purpose"]:
            score += 5
        if prof.get("purpose") and c_prof.get("purpose") == prof["purpose"]:
            score += 2

        c_int = set(c_prof.get("interests", []))
        s_int = set(settings.get("interests", []))
        p_int = set(prof.get("interests", []))
        score += len(c_int.intersection(s_int)) * 3
        score += len(c_int.intersection(p_int)) * 2

        c_char = set(c_prof.get("character", []))
        s_char = set(settings.get("character", []))
        p_char = set(prof.get("character", []))
        score += len(c_char.intersection(s_char)) * 3
        score += len(c_char.intersection(p_char)) * 2

        scored.append((score, cand))

    scored.sort(key=lambda x: x[0], reverse=True)
    feed_items = [build_candidate_payload(cand, viewer_uid=uid) for _, cand in scored]

    last_skipped_id = user.get("last_skipped_id")
    can_rewind = False
    if last_skipped_id:
        last_cand = get_user(last_skipped_id)
        if last_cand and last_cand.get("profile"):
            can_rewind = True

    return jsonify({
        "candidates": feed_items,
        "can_rewind": can_rewind,
        "rewind_price": REWIND_STARS_PRICE
    })


@app.post('/api/feed/action')
def api_feed_action():
    data = request.get_json(silent=True) or {}
    uid = data.get("uid")
    target_id = data.get("target_id")
    action = str(data.get("action", "")).strip()

    try:
        uid = int(uid)
        target_id = int(target_id)
    except (TypeError, ValueError):
        return jsonify({"error": "uid and target_id must be integers"}), 400

    if action not in ("like", "pass"):
        return jsonify({"error": "action must be 'like' or 'pass'"}), 400

    touch_activity(uid)
    user = get_user(uid)
    if not user or not user.get("profile"):
        return jsonify({"error": "Профиль не найден"}), 404

    if action == "pass":
        users_col.update_one(
            {"_id": uid},
            {"$addToSet": {"seen": target_id}, "$set": {"last_skipped_id": target_id}}
        )
        return jsonify({"ok": True, "matched": False, "can_rewind": True})

    users_col.update_one({"_id": uid}, {"$addToSet": {"seen": target_id, "liked": target_id}})
    target = get_user(target_id)
    matched = False
    target_name = (target.get("profile") or {}).get("name") if target else None

    if target and uid in target.get("liked", []):
        matched = True
        my_name = (user.get("profile") or {}).get("name", "Кто-то")
        try:
            bot.send_message(uid, f"🔥 БУМ! У вас взаимная симпатия с {target_name or 'кандидатом'}!\nПроверь /matches")
        except Exception:
            pass
        try:
            bot.send_message(target_id, f"🔥 У тебя взаимная симпатия с {my_name}!\nПроверь /matches")
        except Exception:
            pass
    else:
        try:
            bot.send_message(
                target_id,
                "👀 <b>Кто-то лайкнул твою анкету!</b>\n\n"
                "Но мы не скажем кто это, пока ты не лайкнешь в ответ 😏\n"
                "Жми /search и ищи.",
                parse_mode="HTML"
            )
        except Exception:
            pass

    return jsonify({"ok": True, "matched": matched, "target_name": target_name})


@app.post('/api/feed/vibe')
def api_send_vibe():
    data = request.get_json(silent=True) or {}
    try:
        sender_id = int(data.get("uid"))
        target_id = int(data.get("target_id"))
    except (TypeError, ValueError):
        return jsonify({"error": "uid and target_id must be integers"}), 400

    vibe_key = str(data.get("vibe_key", "")).strip()
    if vibe_key not in VIBES:
        return jsonify({"error": "Неизвестный вайб"}), 400

    if sender_id == target_id:
        return jsonify({"error": "Себе отправить нельзя"}), 400

    touch_activity(sender_id)
    user = get_user(sender_id)
    if not user or not user.get("profile"):
        return jsonify({"error": "Профиль не найден"}), 404

    if target_id in user.get("sent_vibes", []):
        return jsonify({"error": "Ты уже отправлял ему знак, не будь навязчивым 🤫"}), 400

    target = get_user(target_id)
    if not target or not target.get("profile"):
        return jsonify({"error": "Эта анкета уже удалена"}), 404

    users_col.update_one({"_id": sender_id}, {"$addToSet": {"sent_vibes": target_id}})
    users_col.update_one({"_id": target_id}, {"$inc": {f"received_vibes.{vibe_key}": 1}})

    emoji, name, phrase = VIBES[vibe_key]
    try:
        kb = types.InlineKeyboardMarkup()
        kb.add(
            types.InlineKeyboardButton("👀 ПОСМОТРЕТЬ", callback_data=f"vibe_view_{sender_id}"),
            types.InlineKeyboardButton("🎁 ОТПРАВИТЬ В ОТВЕТ", callback_data=f"vibe_reply_{sender_id}")
        )
        txt = (
            f"🎁 <b>Тебе прилетел знак внимания!</b>\n\n"
            f"<blockquote>Кто-то отправил тебе {emoji} <b>{name}</b>\n\n"
            f"{phrase}</blockquote>\n\n"
            f"Кажется, твоя анкета кого-то зацепила."
        )
        bot.send_message(target_id, txt, reply_markup=kb, parse_mode="HTML")
    except Exception:
        pass

    return jsonify({"ok": True, "message": "Знак отправлен. Жди реакции 🤫"})


@app.post('/api/feed/flag')
def api_send_flag():
    data = request.get_json(silent=True) or {}
    try:
        sender_id = int(data.get("uid"))
        target_id = int(data.get("target_id"))
    except (TypeError, ValueError):
        return jsonify({"error": "uid and target_id must be integers"}), 400

    flag_key = str(data.get("flag_key", "")).strip()
    if flag_key not in FLAGS:
        return jsonify({"error": "Неизвестная метка"}), 400

    if sender_id == target_id:
        return jsonify({"error": "Себе метку повесить нельзя"}), 400

    touch_activity(sender_id)
    already_any_flag = flag_events_col.find_one({
        "from_user_id": sender_id,
        "target_user_id": target_id
    })
    if already_any_flag:
        return jsonify({"error": "Ты уже вынес свой вердикт этому экземпляру. Одной метки достаточно."}), 400

    emoji, title, caption = FLAGS[flag_key]
    updated_target = users_col.find_one_and_update(
        {"_id": target_id},
        {"$inc": {f"flags_count.{flag_key}": 1}},
        return_document=True,
    )
    if not updated_target:
        return jsonify({"error": "Анкета удалена"}), 404

    flag_events_col.insert_one({
        "from_user_id": sender_id,
        "target_user_id": target_id,
        "flag_key": flag_key,
        "title": f"{emoji} {title}",
        "caption": caption,
        "created_at": datetime.now(timezone.utc),
    })

    return jsonify({"ok": True, "message": f"Метка {emoji} {title} прилетела."})


@app.post('/api/feed/rewind/invoice')
def api_create_rewind_invoice():
    data = request.get_json(silent=True) or {}
    uid = data.get("uid")
    try:
        uid = int(uid)
    except (TypeError, ValueError):
        return jsonify({"error": "uid must be integer"}), 400

    user = get_user(uid)
    if not user or not user.get("profile"):
        return jsonify({"error": "Профиль не найден"}), 404

    last_skipped_id = user.get("last_skipped_id")
    if not last_skipped_id:
        return jsonify({"error": "Нет анкеты для возврата"}), 400

    target = get_user(last_skipped_id)
    if not target or not target.get("profile"):
        return jsonify({"error": "Прошлая анкета больше недоступна"}), 404

    target_name = (target.get("profile") or {}).get("name", "кандидата")
    payload = f"rewind:{uid}:{last_skipped_id}"
    prices = [types.LabeledPrice(label=f"Возврат анкеты ({target_name})", amount=REWIND_STARS_PRICE)]

    try:
        invoice_link = bot.create_invoice_link(
            title="Возврат прошлой анкеты",
            description=f"Вернуть анкету {target_name} в ленту и отменить пропуск",
            payload=payload,
            provider_token="",
            currency="XTR",
            prices=prices,
        )
        return jsonify({"ok": True, "invoice_link": invoice_link, "price": REWIND_STARS_PRICE})
    except Exception as e:
        return jsonify({"error": f"Не удалось создать счёт: {e}"}), 500


@app.get('/api/feed/rewind/candidate/<int:uid>')
def api_get_rewound_candidate(uid):
    user = get_user(uid)
    if not user:
        return jsonify({"error": "Пользователь не найден"}), 404

    rewound_id = user.get("last_rewound_id")
    if not rewound_id:
        return jsonify({"candidate": None, "can_rewind": bool(user.get("last_skipped_id"))})

    target = get_user(rewound_id)
    if not target or not target.get("profile"):
        return jsonify({"candidate": None, "can_rewind": False})

    return jsonify({
        "candidate": build_candidate_payload(target, viewer_uid=uid),
        "can_rewind": bool(user.get("last_skipped_id"))
    })


def _send_unlocked_incognito_profile(chat_id, sender_id, sender_data):
    txt = (
        "🔓 <b>ИНКОГНИТО РАСКРЫТ</b>\n\n"
        "<blockquote>"
        f"👤 <b>Имя:</b> {sender_data.get('name') or 'Не указано'}\n"
        f"🎂 <b>Возраст:</b> {sender_data.get('age') or 'Не указан'}\n"
        f"📍 <b>Город:</b> {sender_data.get('city') or 'Не указан'}\n"
        f"\n📝 <b>О себе:</b>\n<i>{sender_data.get('bio') or 'Пусто'}</i>"
        "</blockquote>"
    )
    kb = types.InlineKeyboardMarkup()
    kb.add(
        types.InlineKeyboardButton("🎁 Отправить в ответ", callback_data=f"vibe_reply_{sender_id}"),
        types.InlineKeyboardButton("❌ Закрыть", callback_data="close_message")
    )
    photo_payload = _prepare_raw_photo(sender_data.get("photo"))
    if photo_payload:
        bot.send_photo(chat_id, photo_payload, caption=txt, reply_markup=kb, parse_mode="HTML")
    else:
        bot.send_message(chat_id, txt, reply_markup=kb, parse_mode="HTML")


@bot.pre_checkout_query_handler(func=lambda query: True)
def handle_pre_checkout_query(pre_checkout_query):
    payload = pre_checkout_query.invoice_payload or ""
    if payload.startswith("rewind:") or payload.startswith("unlock_vibe:"):
        bot.answer_pre_checkout_query(pre_checkout_query.id, ok=True)
    else:
        bot.answer_pre_checkout_query(pre_checkout_query.id, ok=False, error_message="Неизвестный платёж")


@bot.message_handler(content_types=['successful_payment'])
def handle_successful_payment(message):
    sp = message.successful_payment
    if not sp:
        return
    payload = sp.invoice_payload or ""

    if payload.startswith("unlock_vibe:"):
        parts = payload.split(":")
        if len(parts) != 3:
            return
        try:
            uid = int(parts[1])
            sender_id = int(parts[2])
        except ValueError:
            return

        users_col.update_one({"_id": uid}, {"$addToSet": {"unlocked_vibes": sender_id}})
        sender_data = get_profile(sender_id)
        if not sender_data:
            bot.send_message(
                message.chat.id,
                f"⭐️ Оплата прошла ({sp.total_amount} звёзд), но отправитель уже удалил анкету 🥀"
            )
            return

        bot.send_message(
            message.chat.id,
            f"⭐️ Оплата прошла ({sp.total_amount} звёзд)! Личность отправителя открыта:",
            parse_mode="HTML"
        )
        _send_unlocked_incognito_profile(message.chat.id, sender_id, sender_data)
        return

    if not payload.startswith("rewind:"):
        return

    parts = payload.split(":")
    if len(parts) != 3:
        return

    try:
        uid = int(parts[1])
        target_id = int(parts[2])
    except ValueError:
        return

    users_col.update_one(
        {"_id": uid},
        {
            "$pull": {"seen": target_id, "liked": target_id},
            "$set": {"last_rewound_id": target_id},
            "$unset": {"last_skipped_id": ""}
        }
    )
    target = get_user(target_id)
    target_name = (target.get("profile") or {}).get("name", "анкету") if target else "анкету"
    try:
        bot.send_message(
            message.chat.id,
            f"⭐️ Оплата прошла ({sp.total_amount} звёзд)! Анкета <b>{target_name}</b> возвращена в ленту.",
            parse_mode="HTML"
        )
    except Exception:
        pass


# ================= КОМАНДЫ СТАРТА =================
pending_anketa = {}
pending_search = {}
ADMIN_ID = int(os.environ.get("ADMIN_ID", "0"))


@bot.message_handler(commands=["start"])
def start(message):
    uid = message.from_user.id
    touch_activity(uid)
    status = get_user_status(uid)
    if status == "minor":
        bot.reply_to(message, "Вход строго 18+.")
        return
    if status == "adult":
        bot.reply_to(message, "О, опять ты. Ну здравствуй, местная головная боль 😏\nЖми /help.")
        return
    kb = types.InlineKeyboardMarkup().add(
        types.InlineKeyboardButton("Мне уже 18, отстань 😈", callback_data="age_yes"),
        types.InlineKeyboardButton("Мне нет 18", callback_data="age_no")
    )
    bot.send_message(message.chat.id, "Так, стопэ. Новый пассажир на борту? 👀\nСначала возраст:", reply_markup=kb)


@bot.callback_query_handler(func=lambda c: c.data in ("age_yes", "age_no"))
def age_answer(call):
    touch_activity(call.from_user.id)
    if call.data == "age_yes":
        set_user_status(call.from_user.id, "adult")
        bot.send_message(call.message.chat.id, "Вот и славно. А теперь заходи, не ломайся 💋\nЖми /help.")
    else:
        set_user_status(call.from_user.id, "minor")
        bot.send_message(call.message.chat.id, "Ну всё, малыш, не сегодня. Вход 18+.")
    bot.answer_callback_query(call.id)


@bot.message_handler(commands=["help"])
def help_command(message):
    touch_activity(message.from_user.id)
    txt = (
        "Ну и что мы тут застыли? Давай, не позорь меня.\n\n"
        "/anketa 💣 — расскажи, чем берёшь\n"
        "/search 🃏 — поохоться на кандидатов\n"
        "/matches 👀 — те, кто тоже не против\n"
        "/profile 🖤 — убедись, что выглядишь достойно"
    )
    bot.reply_to(message, txt)


# ================= СЕКРЕТНАЯ КОМАНДА ДЛЯ ТЕСТА =================
@bot.message_handler(commands=["add_fake"])
def add_fake(message):
    touch_activity(message.from_user.id)
    if message.from_user.id != ADMIN_ID and ADMIN_ID != 0:
        return bot.reply_to(message, "Ты не админ, тебе нельзя 🤫")


    fakes = [
        {
            "_id": 111111111, "status": "adult",
            "profile": {"name": "Алекс", "age": 23, "gender": "male", "search": "female", "city": "Самара", "bio": "Ищу приключения в пустоши. Люблю рок и мотоциклы.", "photo": "https://picsum.photos/400/500?random=1", "purpose": "romance", "interests": ["music", "games"], "character": ["sarcasm", "advent"], "mood": "free"}
        },
        {
            "_id": 222222222, "status": "adult",
            "profile": {"name": "Ева", "age": 21, "gender": "female", "search": "male", "city": "Самара", "bio": "Собираю мемы и выживаю. Показываю лучшие мемы в ответ на комплименты.", "photo": "https://picsum.photos/400/500?random=2", "purpose": "serious", "interests": ["memes", "art"], "character": ["humor", "social"], "mood": "chat"}
        },
        {
            "_id": 333333333, "status": "adult",
            "profile": {"name": "Макс", "age": 25, "gender": "male", "search": "all", "city": "Москва", "bio": "Люблю гаш. Ищу кого-то, с кем можно просто поболтать.", "photo": "https://picsum.photos/400/500?random=3", "purpose": "chat", "interests": ["movies", "sport"], "character": ["calm", "easy"], "mood": "friendship"}
        },
        {
            "_id": 444444444, "status": "adult",
            "profile": {"name": "Диана", "age": 19, "gender": "female", "search": "all", "city": "Казань", "bio": "Ищу компанию для путешествий и ночных прогулок.", "photo": "https://picsum.photos/400/500?random=4", "purpose": "company", "interests": ["travel", "psych"], "character": ["romantic"], "mood": "not_searching"}
        }
    ]
    for f in fakes:
        users_col.replace_one({"_id": f["_id"]}, f, upsert=True)
    
    users_col.update_one(
        {"_id": message.from_user.id},
        {
            "$unset": {"seen": "", "flags_count": "", "received_vibes": "", "viewers": "", "last_skipped_id": "", "last_rewound_id": ""},
            "$set": {"sent_vibes": [], "liked": []}
        }
    )
    flag_events_col.delete_many({"from_user_id": message.from_user.id})
    
    for f in fakes:
        if f["profile"]["gender"] == "female" or f["profile"]["search"] == "all":
            users_col.update_one({"_id": f["_id"]}, {"$addToSet": {"liked": message.from_user.id}})
    
    bot.reply_to(message, "🤖 Добавлено 4 фейковые анкеты! История очищена. Пиши /search и проверяй.")


# ================= /profile =================
@bot.message_handler(commands=["profile"])
def profile_command(message):
    uid = message.from_user.id
    touch_activity(uid)
    user = get_user(uid)
    data = user.get("profile") if user else None
    if not data:
        bot.reply_to(message, "А чего показывать-то? Сначала заполни анкету: /anketa")
        return


    flags_count = user.get("flags_count", {})
    active_flags = sorted(
        ((k, v) for k, v in flags_count.items() if v > 0 and k in FLAGS),
        key=lambda item: item[1],
        reverse=True,
    )
    
    vibes_count = user.get("received_vibes", {})
    active_vibes = sorted(
        ((k, v) for k, v in vibes_count.items() if v > 0 and k in VIBES),
        key=lambda item: item[1],
        reverse=True,
    )


    unique_views = get_unique_viewers_count(user)
    activity_status = format_activity_status(user.get("last_seen"))
    lines = [
        "Твоя визитка готова. Жми кнопку ниже, чтобы посмотреть:",
        f"\n👁 <b>Уникальных глаз:</b> {unique_views} • <i>{activity_status}</i>"
    ]
    
    if active_flags:
        lines.append("\n⚫️ <b>Повешенные метки:</b>")
        for key, cnt in active_flags[:3]:
            emoji, title, caption = FLAGS[key]
            lines.append(f"• {emoji} <b>{title}</b> ×{cnt} — <i>{caption}</i>")


    if active_vibes:
        lines.append("\n🎁 <b>Полученные вайбы:</b>")
        for key, cnt in active_vibes[:3]:
            emoji, title, _ = VIBES[key]
            lines.append(f"• {emoji} <b>{title}</b> ×{cnt}")


    web_app_info = types.WebAppInfo(url=f"{WEBAPP_URL}/profile?uid={uid}")
    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("🪪 Открыть визитку", web_app=web_app_info))
    kb.add(types.InlineKeyboardButton("🗑 Удалить анкету", callback_data="prof_del"))
    bot.send_message(message.chat.id, "\n".join(lines), reply_markup=kb, parse_mode="HTML")


@bot.callback_query_handler(func=lambda c: c.data == "prof_del")
def prof_del(call):
    touch_activity(call.from_user.id)
    delete_user(call.from_user.id)
    bot.edit_message_text("🗑 Твое личное дело уничтожено.", call.message.chat.id, call.message.message_id)


# ================= /matches =================
@bot.message_handler(commands=["matches"])
def matches_command(message):
    uid = message.from_user.id
    touch_activity(uid)
    user = get_user(uid)
    
    if not user or not user.get("profile"):
        bot.reply_to(message, "Сначала анкету заполни: /anketa")
        return
        
    liked = user.get("liked", [])
    if not liked:
        bot.send_message(message.chat.id, "〔 <b>SYSTEM: NO MATCHES</b> 〕\n\n<blockquote>Ты пока никого не лайкнул.\nЖми /search и ищи приключения.</blockquote>", parse_mode="HTML")
        return


    matches = []
    for target_id in liked:
        target_user = get_user(target_id)
        if target_user and uid in target_user.get("liked", []):
            matches.append(target_user)


    if not matches:
        bot.send_message(message.chat.id, "〔 <b>SYSTEM: NO MATCHES</b> 〕\n\n<blockquote>Взаимных симпатий пока нет.\nПродолжай искать, твой человек где-то рядом.</blockquote>", parse_mode="HTML")
        return


    txt = f"🔥 <b>У тебя {len(matches)} взаимных симпатий!</b>\n\nОткрой приложение, чтобы посмотреть их всех сразу и написать."
    web_app_info = types.WebAppInfo(url=f"{WEBAPP_URL}/matches?uid={uid}")
    kb = types.InlineKeyboardMarkup()
    kb.add(types.InlineKeyboardButton("👀 Посмотреть мэтчи", web_app=web_app_info))
    bot.send_message(message.chat.id, txt, reply_markup=kb, parse_mode="HTML")


# ================= /anketa =================
def ank_start(chat_id, uid):
    pending_anketa[uid] = {"step": "name", "data": {}}
    bot.send_message(chat_id, "👤 Для начала представься. Как тебя величать, чудо?")


def get_multi_kb(current_list, options_dict, prefix):
    kb = types.InlineKeyboardMarkup(row_width=2)
    buttons = []
    for k, v in options_dict.items():
        check = "✅ " if k in current_list else ""
        buttons.append(types.InlineKeyboardButton(f"{check}{v}", callback_data=f"{prefix}_{k}"))
    kb.add(*buttons)
    kb.row(
        types.InlineKeyboardButton("⬅️ Назад", callback_data=f"{prefix}_back"),
        types.InlineKeyboardButton("➡️ Далее", callback_data=f"{prefix}_done")
    )
    return kb


@bot.message_handler(commands=["anketa"])
def anketa_command(message):
    touch_activity(message.from_user.id)
    ank_start(message.chat.id, message.from_user.id)


@bot.message_handler(content_types=['text', 'photo'], func=lambda m: m.from_user.id in pending_anketa)
def anketa_step(message):
    uid = message.from_user.id
    touch_activity(uid)
    state = pending_anketa[uid]
    step, data = state["step"], state["data"]


    if step == "name":
        data["name"] = message.text
        state["step"] = "age"
        bot.reply_to(message, "🎂 Сколько годиков, романтик? Только без сказок, цифру давай.")
    elif step == "age":
        if not message.text.isdigit(): return bot.reply_to(message, "Цифрой!")
        data["age"] = int(message.text)
        state["step"] = "gender"
        kb = types.InlineKeyboardMarkup().add(
            types.InlineKeyboardButton("Парень", callback_data="anketa_gender_male"),
            types.InlineKeyboardButton("Девушка", callback_data="anketa_gender_female")
        )
        bot.reply_to(message, "Так, а ты у нас кто по паспорту? Не заставляй гадать.", reply_markup=kb)
    elif step == "city":
        data["city"] = message.text
        state["step"] = "photo"
        bot.reply_to(message, "📸 Ну-ка, покажи лицо. Отправь одно фото.")
    elif step == "photo":
        if not message.photo: return bot.reply_to(message, "Это не фото. Отправь именно фотографию.")
        data["photo"] = message.photo[-1].file_id
        state["step"] = "bio"
        bot.reply_to(message, "
