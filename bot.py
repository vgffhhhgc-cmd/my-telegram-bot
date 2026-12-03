import json
import os
from io import BytesIO
from datetime import datetime, timezone
from flask import Flask, send_from_directory, jsonify, request
import requests
import telebot
from telebot import types
from pymongo import MongoClient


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
                except Exception:
                    pass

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


@app.get('/api/vibe/incognito')
def api_get_incognito_vibe():
    uid = request.args.get('uid', type=int)
    sender_id = request.args.get('sender_id', type=int)
    if not uid or not sender_id:
        return jsonify({"error": "uid and sender_id required"}), 400

    touch_activity(uid)
    sender_user = get_user(sender_id)
    sender_data = (sender_user or {}).get("profile")
    if not sender_data:
        return jsonify({"error": "Этот пользователь уже удалил анкету"}), 404

    photo_url = None
    if sender_data.get("photo"):
        try:
            if str(sender_data["photo"]).startswith("http"):
                photo_url = sender_data["photo"]
            else:
                file_info = bot.get_file(sender_data["photo"])
                photo_url = f"https://api.telegram.org/file/bot{TOKEN}/{file_info.file_path}"
        except Exception:
            pass

    viewer_user = get_user(uid) or {}
    unlocked = sender_id in viewer_user.get("unlocked_vibes", [])

    if unlocked:
        return jsonify({
            "unlocked": True,
            "sender_id": sender_id,
            "name": sender_data.get("name"),
            "age": sender_data.get("age"),
            "city": sender_data.get("city"),
            "bio": sender_data.get("bio"),
            "photo": photo_url,
            "vibes_list": [{"key": k, "emoji": v[0], "title": v[1]} for k, v in VIBES.items()],
        })

    return jsonify({
        "unlocked": False,
        "sender_id": sender_id,
        "price": INCOGNITO_UNLOCK_STARS_PRICE,
        "photo": photo_url,
        "vibes_list": [{"key": k, "emoji": v[0], "title": v[1]} for k, v in VIBES.items()],
    })


@app.post('/api/vibe/unlock/invoice')
def api_create_vibe_unlock_invoice():
    data = request.get_json(silent=True) or {}
    try:
        uid = int(data.get("uid"))
        sender_id = int(data.get("sender_id"))
    except (TypeError, ValueError):
        return jsonify({"error": "uid and sender_id must be integers"}), 400

    sender_data = get_profile(sender_id)
    if not sender_data:
        return jsonify({"error": "Анкета отправителя удалена"}), 404

    payload = f"unlock_vibe:{uid}:{sender_id}"
    prices = [types.LabeledPrice(label="Открыть инкогнито-анкету", amount=INCOGNITO_UNLOCK_STARS_PRICE)]

    try:
        invoice_link = bot.create_invoice_link(
            title="Открыть инкогнито",
            description="Показать фото без блюра и данные отправителя",
            payload=payload,
            provider_token="",
            currency="XTR",
            prices=prices,
        )
        return jsonify({"ok": True, "invoice_link": invoice_link, "price": INCOGNITO_UNLOCK_STARS_PRICE})
    except Exception as e:
        return jsonify({"error": f"Не удалось создать счёт: {e}"}), 500


def _fetch_photo_bytes(photo_val):
    if not photo_val:
        return None
    photo_str = str(photo_val)
    if photo_str.startswith("http"):
        resp = requests.get(photo_str, timeout=10)
        resp.raise_for_status()
        return resp.content
    file_info = bot.get_file(photo_str)
    url = f"https://api.telegram.org/file/bot{TOKEN}/{file_info.file_path}"
    resp = requests.get(url, timeout=10)
    resp.raise_for_status()
    return resp.content


def _prepare_raw_photo(photo_val):
    raw_bytes = _fetch_photo_bytes(photo_val)
    if not raw_bytes:
        return None
    bio = BytesIO(raw_bytes)
    bio.name = "photo.jpg"
    return bio


def _send_paid_incognito_photo(chat_id, uid, sender_id, sender_data, caption, reply_markup=None):
    raw_bytes = _fetch_photo_bytes(sender_data.get("photo"))
    if not raw_bytes:
        bot.send_message(chat_id, caption, reply_markup=reply_markup, parse_mode="HTML")
        return

    media_item = {
        "type": "photo",
        "media": "attach://incognito_photo",
    }
    files = {
        "incognito_photo": ("incognito_photo.jpg", raw_bytes, "image/jpeg"),
    }
    params = {
        "chat_id": chat_id,
        "star_count": INCOGNITO_UNLOCK_STARS_PRICE,
        "media": json.dumps([media_item]),
        "caption": caption,
        "parse_mode": "HTML",
        "payload": f"unlock_vibe:{uid}:{sender_id}",
    }
    if reply_markup is not None:
        params["reply_markup"] = reply_markup.to_json()

    resp = requests.post(
        f"https://api.telegram.org/bot{TOKEN}/sendPaidMedia",
        data=params,
        files=files,
        timeout=15,
    )
    resp.raise_for_status()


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
        if not message.text.isdigit():
            return bot.reply_to(message, "Цифрой!")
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
        if not message.photo:
            return bot.reply_to(message, "Это не фото. Отправь именно фотографию.")
        data["photo"] = message.photo[-1].file_id
        state["step"] = "bio"
        bot.reply_to(message, "📝 Расскажи пару слов о себе. Только не пиши автобиографию.")
    elif step == "bio":
        data["bio"] = message.text
        state["step"] = "mood"
        kb = types.InlineKeyboardMarkup(row_width=2)
        for k, v in MOODS.items():
            kb.add(types.InlineKeyboardButton(v, callback_data=f"mood_{k}"))
        bot.reply_to(message, "💭 Какое у тебя сейчас настроение (статус)?", reply_markup=kb)
    elif step in ["gender", "search", "purpose", "interests", "character", "mood"]:
        bot.reply_to(message, "Жми кнопки на сообщении выше, не ленись 😏")


@bot.callback_query_handler(func=lambda c: c.data.startswith("anketa_") or c.data.startswith("purpose_") or c.data.startswith("interests_") or c.data.startswith("character_") or c.data.startswith("mood_"))
def anketa_callbacks(call):
    uid = call.from_user.id
    touch_activity(uid)
    if uid not in pending_anketa:
        return
    state, data = pending_anketa[uid], pending_anketa[uid]["data"]
    cd = call.data

    if cd.startswith("mood_"):
        val = cd.split("_")[1]
        data["mood"] = val
        state["step"] = "purpose"
        kb = types.InlineKeyboardMarkup(row_width=1)
        for k, v in PURPOSES.items():
            kb.add(types.InlineKeyboardButton(v, callback_data=f"purpose_{k}"))
        bot.edit_message_text("🎯 Цель знакомства?", call.message.chat.id, call.message.message_id, reply_markup=kb)

    elif cd in ("anketa_gender_male", "anketa_gender_female"):
        data["gender"] = cd.split("_")[-1]
        state["step"] = "search"
        kb = types.InlineKeyboardMarkup().add(
            types.InlineKeyboardButton("Парней", callback_data="anketa_search_male"),
            types.InlineKeyboardButton("Девушек", callback_data="anketa_search_female"),
            types.InlineKeyboardButton("Всех", callback_data="anketa_search_all")
        )
        bot.edit_message_text("🔎 Кого ищешь?", call.message.chat.id, call.message.message_id, reply_markup=kb)

    elif cd.startswith("anketa_search_"):
        data["search"] = cd.split("_")[-1]
        state["step"] = "city"
        bot.edit_message_text("📍 Где обитаешь? (Напиши город в чат)", call.message.chat.id, call.message.message_id)

    elif cd.startswith("purpose_"):
        data["purpose"] = cd.split("_")[1]
        state["step"] = "interests"
        data["interests"] = []
        kb = get_multi_kb(data["interests"], INTERESTS, "interests")
        bot.edit_message_text("🧩 Интересы (можно несколько):", call.message.chat.id, call.message.message_id, reply_markup=kb)

    elif cd.startswith("interests_"):
        val = cd.split("_")[1]
        if val == "done":
            state["step"] = "character"
            data["character"] = data.get("character", [])
            kb = get_multi_kb(data["character"], CHARACTERS, "character")
            bot.edit_message_text("🎭 Твой характер (можно несколько):", call.message.chat.id, call.message.message_id, reply_markup=kb)
        elif val == "back":
            state["step"] = "purpose"
            kb = types.InlineKeyboardMarkup(row_width=1)
            for k, v in PURPOSES.items():
                kb.add(types.InlineKeyboardButton(v, callback_data=f"purpose_{k}"))
            bot.edit_message_text("🎯 Цель знакомства?", call.message.chat.id, call.message.message_id, reply_markup=kb)
        else:
            if val in data["interests"]:
                data["interests"].remove(val)
            else:
                data["interests"].append(val)
            bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id,
                                          reply_markup=get_multi_kb(data["interests"], INTERESTS, "interests"))
        bot.answer_callback_query(call.id)

    elif cd.startswith("character_"):
        val = cd.split("_")[1]
        if val == "done":
            save_profile(uid, data)
            del pending_anketa[uid]
            bot.edit_message_text("✨ Анкета сохранена! Жми /search", call.message.chat.id, call.message.message_id)
        elif val == "back":
            state["step"] = "interests"
            kb = get_multi_kb(data.get("interests", []), INTERESTS, "interests")
            bot.edit_message_text("🧩 Интересы (можно несколько):", call.message.chat.id, call.message.message_id, reply_markup=kb)
        else:
            if val in data["character"]:
                data["character"].remove(val)
            else:
                data["character"].append(val)
            bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id,
                                          reply_markup=get_multi_kb(data["character"], CHARACTERS, "character"))
        bot.answer_callback_query(call.id)


# ================= /search (НАСТРОЙКИ) =================
def get_search_menu(uid):
    user = get_user(uid)
    settings = user.get("search_settings", {})

    purpose_str = "Любая"
    if settings.get('purpose'):
        purpose_str = PURPOSES.get(settings['purpose'], settings['purpose'])

    gender_map = {"male": "Парней", "female": "Девушек", "all": "Всех"}
    search_gender_str = gender_map.get(settings.get('search_gender'), "Всех")

    txt = (
        "〔 <b>SYSTEM: SEARCH MODE</b> 〕\n\n"
        "⟡ Симпатия — дело тонкое.\n"
        "⟡ Взаимное безумие — интереснее.\n\n"
        "⚙️ <b>SEARCH SETTINGS</b>\n"
        "<blockquote>"
        f"📍 <b>01 / ГЕОЛОКАЦИЯ:</b> {settings.get('city', 'Любая')}\n"
        f"🎂 <b>02 / ВОЗРАСТ:</b> {settings.get('age_min', 18)} - {settings.get('age_max', 99)}\n"
        f"🔎 <b>03 / КОГО ИЩЕМ:</b> {search_gender_str}\n"
        f"🎯 <b>04 / ЦЕЛЬ:</b> {purpose_str}\n"
        f"🧩 <b>05 / ИНТЕРЕСЫ:</b> {len(settings.get('interests', []))} выбрано\n"
        f"🎭 <b>06 / ХАРАКТЕР:</b> {len(settings.get('character', []))} выбрано\n"
        "</blockquote>\n"
        "⚡ <i>Настройки сохраняются автоматически.</i>\n\n"
        "<code>> ОЖИДАНИЕ ЦЕЛИ...</code>\n"
        "<code>> ВВЕДИТЕ ПАРАМЕТРЫ:</code>"
    )

    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        types.InlineKeyboardButton("📍 Гео", callback_data="s_city"),
        types.InlineKeyboardButton("🎂 Возраст", callback_data="s_age"),
        types.InlineKeyboardButton("🔎 Кого", callback_data="s_gender"),
        types.InlineKeyboardButton("🎯 Цель", callback_data="s_purpose"),
        types.InlineKeyboardButton("🧩 Интересы", callback_data="s_interests"),
        types.InlineKeyboardButton("🎭 Характер", callback_data="s_character")
    )
    kb.add(types.InlineKeyboardButton("⚡ НАЙТИ СОВПАДЕНИЯ", callback_data="s_start"))
    return txt, kb


def get_search_multi_kb(current_list, options_dict, prefix):
    kb = types.InlineKeyboardMarkup(row_width=2)
    buttons = []
    for k, v in options_dict.items():
        check = "✅ " if k in current_list else ""
        buttons.append(types.InlineKeyboardButton(f"{check}{v}", callback_data=f"{prefix}_{k}"))
    kb.add(*buttons)
    kb.row(
        types.InlineKeyboardButton("⬅️ Назад", callback_data=f"{prefix}_back"),
        types.InlineKeyboardButton("💾 Готово", callback_data=f"{prefix}_done")
    )
    return kb


@bot.message_handler(commands=["search"])
def search_command(message):
    uid = message.from_user.id
    touch_activity(uid)
    if not get_profile(uid):
        return bot.reply_to(message, "Сначала /anketa")

    txt, kb = get_search_menu(uid)
    msg = bot.send_message(message.chat.id, txt, reply_markup=kb, parse_mode="HTML")
    pending_search[uid] = {"menu_msg_id": msg.message_id}


@bot.callback_query_handler(func=lambda c: c.data.startswith("s_"))
def search_settings_callbacks(call):
    uid = call.from_user.id
    touch_activity(uid)
    cd = call.data
    user = get_user(uid)
    settings = user.setdefault("search_settings", {})

    if cd == "s_start":
        bot.delete_message(call.message.chat.id, call.message.message_id)
        start_actual_search(uid, call.message.chat.id)
        return

    if cd == "s_city":
        bot.answer_callback_query(call.id, "Напиши город в чат (или 'Любой')", show_alert=True)
        pending_search[uid]["action"] = "set_city"
    elif cd == "s_age":
        bot.answer_callback_query(call.id, "Напиши возраст '18-25' в чат", show_alert=True)
        pending_search[uid]["action"] = "set_age"

    elif cd == "s_gender":
        kb = types.InlineKeyboardMarkup(row_width=3)
        kb.add(
            types.InlineKeyboardButton("Парней", callback_data="s_set_gender_male"),
            types.InlineKeyboardButton("Девушек", callback_data="s_set_gender_female"),
            types.InlineKeyboardButton("Всех", callback_data="s_set_gender_all")
        )
        kb.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="s_back_menu"))
        bot.edit_message_text("🔎 Кого ищем?", call.message.chat.id, call.message.message_id, reply_markup=kb)

    elif cd.startswith("s_set_gender_"):
        val = cd.split("_")[-1]
        settings["search_gender"] = val
        users_col.update_one({"_id": uid}, {"$set": {"search_settings": settings}})
        txt, kb = get_search_menu(uid)
        bot.edit_message_text(txt, call.message.chat.id, call.message.message_id, reply_markup=kb, parse_mode="HTML")

    elif cd == "s_purpose":
        kb = types.InlineKeyboardMarkup(row_width=2)
        for k, v in PURPOSES.items():
            kb.add(types.InlineKeyboardButton(v, callback_data=f"s_set_purpose_{k}"))
        kb.add(types.InlineKeyboardButton("Любая", callback_data="s_set_purpose_any"))
        kb.add(types.InlineKeyboardButton("⬅️ Назад", callback_data="s_back_menu"))
        bot.edit_message_text("🎯 Какая цель?", call.message.chat.id, call.message.message_id, reply_markup=kb)

    elif cd.startswith("s_set_purpose_"):
        val = cd.split("_")[-1]
        settings["purpose"] = None if val == "any" else val
        users_col.update_one({"_id": uid}, {"$set": {"search_settings": settings}})
        txt, kb = get_search_menu(uid)
        bot.edit_message_text(txt, call.message.chat.id, call.message.message_id, reply_markup=kb, parse_mode="HTML")

    elif cd == "s_interests":
        if "interests" not in settings:
            settings["interests"] = []
        kb = get_search_multi_kb(settings["interests"], INTERESTS, "s_int")
        bot.edit_message_text("🧩 Выбери интересы (можно несколько):", call.message.chat.id, call.message.message_id, reply_markup=kb)

    elif cd.startswith("s_int_"):
        val = cd.split("_")[2]
        if "interests" not in settings:
            settings["interests"] = []

        if val == "done" or val == "back":
            users_col.update_one({"_id": uid}, {"$set": {"search_settings": settings}})
            txt, kb = get_search_menu(uid)
            bot.edit_message_text(txt, call.message.chat.id, call.message.message_id, reply_markup=kb, parse_mode="HTML")
        else:
            if val in settings["interests"]:
                settings["interests"].remove(val)
            else:
                settings["interests"].append(val)
            users_col.update_one({"_id": uid}, {"$set": {"search_settings": settings}})
            bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id,
                                          reply_markup=get_search_multi_kb(settings["interests"], INTERESTS, "s_int"))
        bot.answer_callback_query(call.id)

    elif cd == "s_character":
        if "character" not in settings:
            settings["character"] = []
        kb = get_search_multi_kb(settings["character"], CHARACTERS, "s_char")
        bot.edit_message_text("🎭 Выбери характер (можно несколько):", call.message.chat.id, call.message.message_id, reply_markup=kb)

    elif cd.startswith("s_char_"):
        val = cd.split("_")[2]
        if "character" not in settings:
            settings["character"] = []

        if val == "done" or val == "back":
            users_col.update_one({"_id": uid}, {"$set": {"search_settings": settings}})
            txt, kb = get_search_menu(uid)
            bot.edit_message_text(txt, call.message.chat.id, call.message.message_id, reply_markup=kb, parse_mode="HTML")
        else:
            if val in settings["character"]:
                settings["character"].remove(val)
            else:
                settings["character"].append(val)
            users_col.update_one({"_id": uid}, {"$set": {"search_settings": settings}})
            bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id,
                                          reply_markup=get_search_multi_kb(settings["character"], CHARACTERS, "s_char"))
        bot.answer_callback_query(call.id)

    elif cd == "s_back_menu":
        txt, kb = get_search_menu(uid)
        bot.edit_message_text(txt, call.message.chat.id, call.message.message_id, reply_markup=kb, parse_mode="HTML")


@bot.message_handler(func=lambda m: m.from_user.id in pending_search and pending_search[m.from_user.id].get("action"))
def search_text_input(message):
    uid = message.from_user.id
    touch_activity(uid)
    action = pending_search[uid].pop("action")
    user = get_user(uid)
    settings = user.setdefault("search_settings", {})

    if action == "set_city":
        settings["city"] = None if message.text.lower() == "любой" else message.text
    elif action == "set_age":
        try:
            min_a, max_a = map(int, message.text.split("-"))
            settings["age_min"], settings["age_max"] = min_a, max_a
        except Exception:
            bot.reply_to(message, "Формат: 18-25")

    users_col.update_one({"_id": uid}, {"$set": {"search_settings": settings}})

    txt, kb = get_search_menu(uid)
    bot.edit_message_text(txt, message.chat.id, pending_search[uid]["menu_msg_id"], reply_markup=kb, parse_mode="HTML")
    bot.delete_message(message.chat.id, message.message_id)


# ================= ВСПОМОГАТЕЛЬНАЯ ФУНКЦИЯ КАРТОЧКИ =================
def get_candidate_view(target, uid):
    data = target["profile"]
    target_id = target["_id"]
    unique_views = get_unique_viewers_count(target)
    activity_status = format_activity_status(target.get("last_seen"))

    txt = (
        "〔 <b>SYSTEM: CANDIDATE FOUND</b> 〕\n\n"
        "<blockquote>"
        f"👤 <b>Имя:</b> {data.get('name')}\n"
        f"🎂 <b>Возраст:</b> {data.get('age')}\n"
        f"📍 <b>Город:</b> {data.get('city')}\n"
        f"🕒 <b>Активность:</b> {activity_status}\n"
        f"👁 <b>Уникальных глаз:</b> {unique_views}\n"
    )
    if data.get("purpose"):
        txt += f"🎯 <b>Цель:</b> {PURPOSES.get(data['purpose'], data['purpose'])}\n"
    if data.get("interests"):
        ints = [INTERESTS.get(i, i) for i in data['interests']]
        txt += f"🧩 <b>Интересы:</b> {', '.join(ints)}\n"
    if data.get("character"):
        chars = [CHARACTERS.get(c, c) for c in data['character']]
        txt += f"🎭 <b>Характер:</b> {', '.join(chars)}\n"

    txt += f"\n📝 <b>О себе:</b>\n<i>{data.get('bio')}</i>\n"

    flags_count = target.get("flags_count", {})
    top_flags = [
        (k, v) for k, v in sorted(flags_count.items(), key=lambda x: x[1], reverse=True)
        if v > 0 and k in FLAGS
    ]
    if top_flags:
        txt += "\n⚫️ <b>Метки:</b>\n"
        for k, cnt in top_flags[:2]:
            emoji, title, caption = FLAGS[k]
            txt += f"• {emoji} <b>{title}</b> ×{cnt} — <i>{caption}</i>\n"

    txt += "</blockquote>"

    kb = types.InlineKeyboardMarkup()

    web_app_info = types.WebAppInfo(url=f"{WEBAPP_URL}/profile?uid={target_id}")
    kb.add(types.InlineKeyboardButton("🪪 Открыть визитку", web_app=web_app_info))

    kb.add(
        types.InlineKeyboardButton("❤️ В симпатии", callback_data=f"like_{target_id}"),
        types.InlineKeyboardButton("👎 Пропустить", callback_data=f"pass_{target_id}")
    )

    already_flagged = flag_events_col.find_one({"from_user_id": uid, "target_user_id": target_id})

    row3 = [types.InlineKeyboardButton("🎁 Отправить вайб", callback_data=f"vibe_menu_{target_id}")]
    if not already_flagged:
        row3.append(types.InlineKeyboardButton("⚫ Кинуть метку", callback_data=f"flag_menu_{target_id}"))

    kb.add(*row3)
    return txt, kb


# ================= ЛОГИКА ПОИСКА =================
def start_actual_search(uid, chat_id):
    user = get_user(uid)
    prof = user["profile"]
    settings = user.get("search_settings", {})
    seen = user.get("seen", [])
    seen.append(uid)

    query = {"_id": {"$nin": seen}, "status": "adult", "profile.name": {"$exists": True}}

    if settings.get("city"):
        query["profile.city"] = settings["city"]

    sg = settings.get("search_gender")
    if sg in ("male", "female"):
        query["profile.gender"] = sg

    candidates = list(users_col.find(query))

    scored = []
    for cand in candidates:
        score = 0
        c_prof = cand.get("profile", {})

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
    valid_candidates = [c for s, c in scored]

    if not valid_candidates:
        txt = (
            "〔 <b>SYSTEM: NO MATCHES</b> 〕\n\n"
            "<blockquote>"
            "Кажется, ты слишком хорошо знаешь,\n"
            "кого ищешь.\n\n"
            "Подходящих анкет пока не найдено.\n"
            "Можем немного ослабить фильтры?\n"
            "</blockquote>"
        )
        kb = types.InlineKeyboardMarkup(row_width=1)
        kb.add(
            types.InlineKeyboardButton("⚡ РАСШИРИТЬ ПОИСК", callback_data="s_clear_filters"),
            types.InlineKeyboardButton("⚙ ИЗМЕНИТЬ НАСТРОЙКИ", callback_data="s_open_menu")
        )
        bot.send_message(chat_id, txt, reply_markup=kb, parse_mode="HTML")
        return

    send_candidate(chat_id, uid, valid_candidates)


def send_candidate(chat_id, uid, candidates_list):
    if not candidates_list:
        bot.send_message(chat_id, "Анкеты закончились. Заходи позже! 🕊")
        return

    target = candidates_list.pop(0)
    pending_search[uid] = {"queue": candidates_list, "current_target_id": target["_id"]}

    txt, kb = get_candidate_view(target, uid)
    bot.send_photo(chat_id, target["profile"]["photo"], caption=txt, reply_markup=kb, parse_mode="HTML")


@bot.callback_query_handler(func=lambda c: c.data in ("s_clear_filters", "s_open_menu"))
def no_matches_actions(call):
    uid = call.from_user.id
    touch_activity(uid)
    if call.data == "s_clear_filters":
        users_col.update_one({"_id": uid}, {"$unset": {"search_settings": ""}})
        bot.edit_message_text("Фильтры сброшены. Пробую заново... ⚡", call.message.chat.id, call.message.message_id)
        start_actual_search(uid, call.message.chat.id)
    else:
        txt, kb = get_search_menu(uid)
        bot.edit_message_text(txt, call.message.chat.id, call.message.message_id, reply_markup=kb, parse_mode="HTML")


@bot.callback_query_handler(func=lambda c: c.data.startswith("like_") or c.data.startswith("pass_"))
def like_pass(call):
    uid = call.from_user.id
    touch_activity(uid)
    action, target_id = call.data.split("_")
    target_id = int(target_id)

    bot.delete_message(call.message.chat.id, call.message.message_id)

    if action == "pass":
        users_col.update_one(
            {"_id": uid},
            {"$addToSet": {"seen": target_id}, "$set": {"last_skipped_id": target_id}}
        )

    elif action == "like":
        users_col.update_one({"_id": uid}, {"$addToSet": {"seen": target_id, "liked": target_id}})
        target = get_user(target_id)

        if target and uid in target.get("liked", []):
            bot.send_message(call.message.chat.id, f"🔥 БУМ! У вас взаимная симпатия с {target['profile']['name']}!\nПроверь /matches")
            try:
                bot.send_message(target_id, f"🔥 У тебя взаимная симпатия с {get_profile(uid)['name']}!\nПроверь /matches")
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

    if uid in pending_search and "queue" in pending_search[uid]:
        send_candidate(call.message.chat.id, uid, pending_search[uid]["queue"])


# ================= МЕХАНИКА МЕТОК =================
def build_flags_kb(target_id: int) -> types.InlineKeyboardMarkup:
    kb = types.InlineKeyboardMarkup(row_width=2)
    buttons = [
        types.InlineKeyboardButton(f"{emoji} {title}", callback_data=f"flag_set_{target_id}_{key}")
        for key, (emoji, title, _) in FLAGS.items()
    ]
    kb.add(*buttons)
    kb.add(types.InlineKeyboardButton("⬅️ Назад к анкете", callback_data=f"flag_back_{target_id}"))
    return kb


@bot.callback_query_handler(func=lambda c: c.data.startswith("flag_menu_"))
def flag_menu(call):
    target_id = int(call.data.split("_")[2])
    uid = call.from_user.id
    touch_activity(uid)

    already = flag_events_col.find_one({"from_user_id": uid, "target_user_id": target_id})
    if already:
        return bot.answer_callback_query(call.id, "Ты уже вынес свой вердикт этому экземпляру. Одной метки достаточно.", show_alert=True)

    target = get_user(target_id)
    if not target:
        return bot.answer_callback_query(call.id, "Эта анкета уже удалена.", show_alert=True)

    txt = (
        "⟡ <b>VERDICT MODE</b> ⟡\n\n"
        "Ты уже посмотрел на это чудо.\n"
        "Осталось решить, чего оно заслуживает.\n\n"
        "<b>КАКОЙ ЯРЛЫК ПРИЦЕПИМ?</b>\n\n"
        "<i>Помни: одна метка навсегда. Выбирай с умом.</i>"
    )
    bot.edit_message_caption(
        txt,
        call.message.chat.id,
        call.message.message_id,
        reply_markup=build_flags_kb(target_id),
        parse_mode="HTML",
    )
    bot.answer_callback_query(call.id)


@bot.callback_query_handler(func=lambda c: c.data.startswith("flag_back_"))
def flag_back(call):
    touch_activity(call.from_user.id)
    target_id = int(call.data.split("_")[2])
    target = get_user(target_id)
    if not target:
        return bot.answer_callback_query(call.id, "Эта анкета уже удалена.", show_alert=True)

    txt, kb = get_candidate_view(target, call.from_user.id)
    bot.edit_message_caption(txt, call.message.chat.id, call.message.message_id, reply_markup=kb, parse_mode="HTML")
    bot.answer_callback_query(call.id)


@bot.callback_query_handler(func=lambda c: c.data.startswith("flag_set_"))
def flag_set(call):
    parts = call.data.split("_", 3)
    sender_id = call.from_user.id
    touch_activity(sender_id)
    target_id = int(parts[2])
    flag_key = parts[3]

    if flag_key not in FLAGS:
        return bot.answer_callback_query(call.id, "Неизвестная метка.", show_alert=True)

    if sender_id == target_id:
        return bot.answer_callback_query(call.id, "Себе метку повесить нельзя.", show_alert=True)

    already_any_flag = flag_events_col.find_one({
        "from_user_id": sender_id,
        "target_user_id": target_id
    })

    if already_any_flag:
        return bot.answer_callback_query(call.id, "Ты уже вынес свой вердикт этому экземпляру. Одной метки достаточно.", show_alert=True)

    emoji, title, caption = FLAGS[flag_key]

    updated_target = users_col.find_one_and_update(
        {"_id": target_id},
        {"$inc": {f"flags_count.{flag_key}": 1}},
        return_document=True,
    )
    if not updated_target:
        return bot.answer_callback_query(call.id, "Анкета удалена.", show_alert=True)

    flag_events_col.insert_one({
        "from_user_id": sender_id,
        "target_user_id": target_id,
        "flag_key": flag_key,
        "title": f"{emoji} {title}",
        "caption": caption,
        "created_at": datetime.now(timezone.utc),
    })

    bot.answer_callback_query(call.id, f"Метка {emoji} {title} прилетела.", show_alert=False)

    txt, kb = get_candidate_view(updated_target, sender_id)
    bot.edit_message_caption(txt, call.message.chat.id, call.message.message_id, reply_markup=kb, parse_mode="HTML")


# ================= МЕХАНИКА ВАЙБОВ =================
def _edit_vibe_message(call, text, reply_markup):
    if getattr(call.message, "content_type", None) == "photo":
        bot.edit_message_caption(
            text,
            call.message.chat.id,
            call.message.message_id,
            reply_markup=reply_markup,
            parse_mode="HTML",
        )
    else:
        bot.edit_message_text(
            text,
            call.message.chat.id,
            call.message.message_id,
            reply_markup=reply_markup,
            parse_mode="HTML",
        )


@bot.callback_query_handler(func=lambda c: c.data.startswith("vibe_menu_"))
def vibe_menu(call):
    uid = call.from_user.id
    touch_activity(uid)
    target_id = int(call.data.split("_")[2])

    user = get_user(uid)
    if target_id in user.get("sent_vibes", []):
        return bot.answer_callback_query(call.id, "Ты уже отправлял ему знак, не будь навязчивым 🤫", show_alert=True)

    kb = types.InlineKeyboardMarkup(row_width=3)
    buttons = []
    for key, val in VIBES.items():
        buttons.append(types.InlineKeyboardButton(val[0], callback_data=f"vibe_send_{target_id}_{key}"))
    kb.add(*buttons)
    kb.add(types.InlineKeyboardButton("⬅️ Назад к анкете", callback_data=f"vibe_back_{target_id}"))

    txt = (
        "⟡ <b>VIBE DELIVERY</b> ⟡\n\n"
        "Кое-кто решил оставить тебе знак.\n"
        "Без длинных признаний и неловких диалогов.\n\n"
        "<b>ЧТО ОТПРАВИМ?</b>\n\n"
        "<i>Иногда один символ говорит больше сообщения.</i>"
    )
    _edit_vibe_message(call, txt, kb)
    bot.answer_callback_query(call.id)


@bot.callback_query_handler(func=lambda c: c.data.startswith("vibe_back_"))
def vibe_back(call):
    touch_activity(call.from_user.id)
    target_id = int(call.data.split("_")[2])
    target = get_user(target_id)

    if not target:
        return bot.answer_callback_query(call.id, "Эта анкета уже удалена.", show_alert=True)

    txt, kb = get_candidate_view(target, call.from_user.id)
    _edit_vibe_message(call, txt, kb)
    bot.answer_callback_query(call.id)


@bot.callback_query_handler(func=lambda c: c.data.startswith("vibe_send_"))
def vibe_send(call):
    parts = call.data.split("_")
    sender_id = call.from_user.id
    touch_activity(sender_id)
    target_id = int(parts[2])
    vibe_key = "_".join(parts[3:])

    if vibe_key not in VIBES:
        return bot.answer_callback_query(call.id, "Неизвестный вайб.", show_alert=True)

    if sender_id == target_id:
        return bot.answer_callback_query(call.id, "Себе отправить нельзя.", show_alert=True)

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

    try:
        bot.delete_message(call.message.chat.id, call.message.message_id)
    except Exception:
        pass
    bot.send_message(call.message.chat.id, "Знак отправлен. Жди реакции 🤫")
    bot.answer_callback_query(call.id)

    if sender_id in pending_search and "queue" in pending_search[sender_id]:
        send_candidate(call.message.chat.id, sender_id, pending_search[sender_id]["queue"])


@bot.callback_query_handler(func=lambda c: c.data.startswith("vibe_view_"))
def vibe_view(call):
    uid = call.from_user.id
    touch_activity(uid)
    sender_id = int(call.data.split("_")[2])
    sender_data = get_profile(sender_id)

    if not sender_data:
        return bot.answer_callback_query(call.id, "Этот пользователь уже удалил анкету 🥀", show_alert=True)

    viewer_user = get_user(uid) or {}
    if sender_id in viewer_user.get("unlocked_vibes", []):
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
        _send_unlocked_incognito_profile(call.message.chat.id, sender_id, sender_data)
        bot.answer_callback_query(call.id)
        return

    txt = (
        "〔 <b>SYSTEM: INCOGNITO</b> 〕\n\n"
        "<blockquote>"
        "👤 <b>Имя:</b> Инкогнито\n"
        "🎂 <b>Возраст:</b> Скрыто\n"
        "📍 <b>Город:</b> Скрыто\n"
        "\n📝 <b>О себе:</b>\n<i>Информация скрыта.</i>"
        "</blockquote>"
    )

    kb = types.InlineKeyboardMarkup(row_width=2)
    kb.add(
        types.InlineKeyboardButton("🎁 Отправить в ответ", callback_data=f"vibe_reply_{sender_id}"),
        types.InlineKeyboardButton("❌ Закрыть", callback_data="close_message")
    )

    try:
        _send_paid_incognito_photo(
            call.message.chat.id,
            uid,
            sender_id,
            sender_data,
            caption=txt,
            reply_markup=kb,
        )
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass
    except Exception:
        bot.send_message(call.message.chat.id, txt, reply_markup=kb, parse_mode="HTML")
        try:
            bot.delete_message(call.message.chat.id, call.message.message_id)
        except Exception:
            pass

    bot.answer_callback_query(call.id)


@bot.callback_query_handler(func=lambda c: c.data.startswith("vibe_reply_"))
def vibe_reply(call):
    target_id = int(call.data.split("_")[2])
    uid = call.from_user.id
    touch_activity(uid)

    if uid == target_id:
        return bot.answer_callback_query(call.id, "Себе отправить нельзя.", show_alert=True)

    kb = types.InlineKeyboardMarkup(row_width=3)
    buttons = []
    for key, val in VIBES.items():
        buttons.append(types.InlineKeyboardButton(val[0], callback_data=f"vibe_send_{target_id}_{key}"))
    kb.add(*buttons)
    kb.add(types.InlineKeyboardButton("❌ Отмена", callback_data="close_message"))

    txt = (
        "⟡ <b>VIBE DELIVERY</b> ⟡\n\n"
        "Ответный жест — это тоже язык.\n"
        "Что отправим обратно?\n\n"
        "<b>ЧТО ОТПРАВИМ?</b>"
    )
    bot.send_message(call.message.chat.id, txt, reply_markup=kb, parse_mode="HTML")
    bot.answer_callback_query(call.id)


@bot.callback_query_handler(func=lambda c: c.data == "close_message")
def close_message(call):
    touch_activity(call.from_user.id)
    try:
        bot.delete_message(call.message.chat.id, call.message.message_id)
    except Exception:
        pass


# ================= ЗАПУСК =================
if __name__ == "__main__":
    import threading
    bot.set_my_commands([
        types.BotCommand("start", "Запуск / проверка входа"),
        types.BotCommand("anketa", "Заполнить анкету"),
        types.BotCommand("search", "Поиск кандидатов"),
        types.BotCommand("matches", "Взаимные симпатии"),
        types.BotCommand("profile", "Визитка и управление анкетой"),
        types.BotCommand("help", "Список команд"),
    ])
    threading.Thread(target=bot.infinity_polling, daemon=True).start()
    port = int(os.environ.get("PORT", "10000"))
    app.run(host="0.0.0.0", port=port)
