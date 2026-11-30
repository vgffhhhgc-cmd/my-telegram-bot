import time
from flask import Blueprint, request, jsonify

chat_bp = Blueprint("chat_api", __name__)

CHAT_MESSAGES = {}
CHAT_THREADS = {}


def _pair_key(uid1, uid2):
    a, b = sorted([str(uid1), str(uid2)])
    return f"{a}:{b}"


@chat_bp.get("/api/chat/messages")
def get_messages():
    uid = str(request.args.get("uid", "")).strip()
    peer_id = str(request.args.get("peer_id", "")).strip()
    if not uid or not peer_id:
        return jsonify({"error": "uid and peer_id required"}), 400

    msgs = CHAT_MESSAGES.get(_pair_key(uid, peer_id), [])
    formatted = [
        {
            "from": "me" if str(m["sender_id"]) == uid else "them",
            "text": m["text"],
            "ts": m["ts"],
        }
        for m in msgs
    ]
    return jsonify({"messages": formatted})


@chat_bp.post("/api/chat/send")
def send_message():
    data = request.get_json(silent=True) or {}
    sender_id = str(data.get("sender_id", "")).strip()
    peer_id = str(data.get("peer_id", "")).strip()
    text = str(data.get("text", "")).strip()
    sender_name = str(data.get("sender_name", "")).strip()
    peer_name = str(data.get("peer_name", "")).strip()
    peer_photo = str(data.get("peer_photo", "")).strip()

    if not sender_id or not peer_id or not text:
        return jsonify({"error": "sender_id, peer_id and text required"}), 400

    key = _pair_key(sender_id, peer_id)
    CHAT_MESSAGES.setdefault(key, []).append({
        "sender_id": sender_id,
        "peer_id": peer_id,
        "text": text,
        "ts": int(time.time() * 1000),
    })

    CHAT_THREADS.setdefault(sender_id, {})
    CHAT_THREADS[sender_id][peer_id] = {
        "peerId": peer_id,
        "name": peer_name or f"Собеседник #{peer_id}",
        "photo": peer_photo,
        "lastMessage": text,
    }

    CHAT_THREADS.setdefault(peer_id, {})
    prev_peer = CHAT_THREADS[peer_id].get(sender_id, {})
    CHAT_THREADS[peer_id][sender_id] = {
        "peerId": sender_id,
        "name": sender_name or prev_peer.get("name") or f"Собеседник #{sender_id}",
        "photo": prev_peer.get("photo", ""),
        "lastMessage": text,
    }

    return jsonify({"ok": True})


@chat_bp.get("/api/chat/threads/<uid>")
def get_threads(uid):
    threads = list(CHAT_THREADS.get(str(uid), {}).values())
    return jsonify({"threads": threads})
