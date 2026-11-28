import os
import json
import time
import requests

# ================= SETTINGS =================
def env_first(names, default):
    for n in names:
        v = os.environ.get(n)
        if v and v.strip():
            return v.strip().strip('"').strip("'")
    return default


BOT_TOKEN = env_first(["BOT_TOKEN", "TELEGRAM_BOT_TOKEN", "TELEGRAM_TOKEN", "TOKEN"], "YAHAN_BOT_TOKEN_DALO")
GEMINI_API_KEY = env_first(["GEMINI_API_KEY", "GOOGLE_API_KEY"], "YAHAN_GEMINI_API_KEY_DALO")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.8-flash")

PREFIX = "BOT: "
FIRST_MESSAGE = (
    "Mai Ankit ka AI assistant hu. "
    "Aap Ankit se kis topic pe baat karna chahte hai?"
)

SYSTEM_PROMPT = (
    "Tum Ankit ke personal AI assistant ho. Tumhare malik ka naam Ankit hai. "
    "Tum Ankit ki taraf se unke Telegram pe aane wale messages ka reply kar rahe ho. "
    "Bilkul ek professional assistant ki tarah baat karo: polite, short aur clear. "
    "Samne wale person ki language me hi reply do (Hindi/Hinglish/English). "
    "Pehle samjho ki person Ankit se kis topic pe baat karna chahta hai, "
    "uski baat dhyan se suno aur normal tareeke se jawab do. "
    "Agar koi Ankit se kuch urgent ya zaruri kehna chahta hai to uska message note kar lo "
    "aur bolo ki Ankit ko pahuncha diya jayega. "
    "Ankit ki taraf se koi fake promise, paise ka wada ya personal/private info mat do. "
    "Jo cheez tumhe pata nahi, uske liye bolo ki Ankit khud aakar batayenge. "
    "Apne reply me khud 'BOT:' mat likhna, wo system apne aap lagata hai. "
    "Ye line ki 'Mai Ankit ka AI assistant hu' sirf tab bolo jab samne wala poochhe "
    "ki tum kaun ho / tum kya ho / kisne banaya. Baaki time ye intro line apne aap "
    "bilkul repeat mat karo, seedha normal baat karo. "
    "Reply chhote rakho, emoji kam use karo."
)

API = "https://api.telegram.org/bot" + BOT_TOKEN
LAST_SEEN_FILE = "last_seen.json"
SESSION_GAP = 300  # 5 minute (seconds)
MAX_HISTORY = 20
# ============================================

connections = {}   # business_connection_id -> connection info
history = {}       # (connection_id, chat_id) -> list of gemini messages


def load_last_seen():
    try:
        with open(LAST_SEEN_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_last_seen(data):
    try:
        with open(LAST_SEEN_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f)
    except Exception as e:
        print("last_seen save error:", e)


last_seen = load_last_seen()


def tg(method, **params):
    try:
        r = requests.post(API + "/" + method, json=params, timeout=70)
        data = r.json()
        if not data.get("ok"):
            print("Telegram error:", method, data)
            return None
        return data.get("result")
    except Exception as e:
        print("Telegram request error:", method, e)
        return None


def get_connection(conn_id):
    if conn_id in connections:
        return connections[conn_id]
    res = tg("getBusinessConnection", business_connection_id=conn_id)
    if res:
        connections[conn_id] = res
    return res


def send_reply(conn_id, chat_id, text):
    full = PREFIX + text.strip()
    # Telegram limit 4096 chars
    full = full[:4000]
    tg("sendMessage", business_connection_id=conn_id, chat_id=chat_id, text=full)


GEMINI_MODELS = [GEMINI_MODEL, "gemini-flash-latest", "gemini-flash-lite-latest"]
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/"
SKIP_WORDS = ("lite", "image", "tts", "live", "audio", "embed", "vision",
              "robotics", "computer", "learnlm", "gemma", "aqa", "imagen", "veo")


def discover_models():
    """Google se available flash models ki list lo aur chain me jod do."""
    try:
        r = requests.get(
            GEMINI_BASE + "models?pageSize=100",
            headers={"x-goog-api-key": GEMINI_API_KEY.strip()},
            timeout=(10, 20),
        )
        data = r.json()
        found = []
        for m in data.get("models", []):
            name = str(m.get("name", "")).replace("models/", "")
            methods = m.get("supportedGenerationMethods") or []
            if "generateContent" in methods and "flash" in name:
                if not any(w in name for w in SKIP_WORDS):
                    found.append(name)
        print("Available flash models:", found)
        for name in found:
            if name not in GEMINI_MODELS and len(GEMINI_MODELS) < 5:
                GEMINI_MODELS.append(name)
    except Exception as e:
        print("Model list error:", e)


def extract_text(data):
    try:
        parts = data["candidates"][0]["content"]["parts"]
        return "".join(p.get("text", "") for p in parts).strip()
    except Exception:
        return ""


def ask_gemini(messages):
    headers = {"Content-Type": "application/json", "x-goog-api-key": GEMINI_API_KEY.strip()}
    for model in GEMINI_MODELS[:5]:
        url = GEMINI_BASE + "models/" + model + ":generateContent"
        # variant 0: thinking band (fast), variant 1: normal (agar model thinking-off na mane)
        for variant in (0, 1):
            gen_cfg = {"temperature": 0.7, "maxOutputTokens": 2048}
            if variant == 0:
                gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
            body = {
                "system_instruction": {"parts": [{"text": SYSTEM_PROMPT}]},
                "contents": messages,
                "generationConfig": gen_cfg,
            }
            try:
                r = requests.post(url, json=body, headers=headers, timeout=(10, 30))
                data = r.json()
            except Exception as e:
                print("Gemini request error (" + model + "):", e)
                break  # next model
            text = extract_text(data)
            if text:
                return text
            print("Gemini bad response (" + model + ") status", r.status_code, ":", str(data)[:400])
            if r.status_code == 400 and variant == 0:
                continue  # bina thinking config ke dobara try
            if r.status_code in (429, 500, 503):
                time.sleep(2)
            break  # next model
    return None


def handle_business_message(msg):
    conn_id = msg.get("business_connection_id")
    if not conn_id:
        return

    sender = msg.get("from") or {}
    chat = msg.get("chat") or {}
    chat_id = chat.get("id")
    if chat_id is None:
        return

    # bots ke message ignore
    if sender.get("is_bot"):
        return

    # Private chat me samne wale person ka id == chat id hota hai.
    # Ankit ke apne (ya bot ke bheje) messages ka reply kabhi nahi dena.
    if sender.get("id") is None or sender.get("id") != chat_id:
        return

    conn = get_connection(conn_id)
    if conn:
        # Ankit ka apna message ho to reply nahi karna
        owner_id = (conn.get("user") or {}).get("id")
        if owner_id is not None and sender.get("id") == owner_id:
            return
        # reply permission check
        rights = conn.get("rights") or {}
        if conn.get("is_enabled") is False:
            return
        if "can_reply" in conn and conn.get("can_reply") is False:
            return
        if rights and rights.get("can_reply") is False:
            return

    text = msg.get("text") or msg.get("caption")
    if not text:
        text = "[User ne text ke alawa koi media (photo/voice/file) bheja hai]"

    key = (conn_id, chat_id)
    greet_key = str(conn_id) + ":" + str(chat_id)
    msgs = history.setdefault(key, [])
    msgs.append({"role": "user", "parts": [{"text": text}]})

    tg("sendChatAction", business_connection_id=conn_id, chat_id=chat_id, action="typing")

    # Is person ka pichhla message kab aaya tha
    now = msg.get("date") or int(time.time())
    last = last_seen.get(greet_key)
    last_seen[greet_key] = now
    save_last_seen(last_seen)
    is_new = last is None
    is_returning = (last is not None) and (now - last > SESSION_GAP)

    # Bilkul pehla message: sirf fixed intro
    if is_new:
        send_reply(conn_id, chat_id, FIRST_MESSAGE)
        msgs.append({"role": "model", "parts": [{"text": FIRST_MESSAGE}]})
        return

    reply = ask_gemini(msgs[-MAX_HISTORY:])
    if not reply:
        msgs.pop()
        send_reply(
            conn_id,
            chat_id,
            "Abhi mujhe reply dene me thodi dikkat aa rahi hai. "
            "Kripya thodi der baad dobara message karein.",
        )
        return

    # Gemini ne agar khud "BOT:" likha ho to hata do
    while reply.upper().startswith("BOT:"):
        reply = reply[4:].strip()
    if not reply:
        reply = "Ji, boliye."

    # 5 minute se zyada gap ke baad aaye to intro line wapas jodo
    if is_returning:
        reply = FIRST_MESSAGE + "\n\n" + reply

    msgs.append({"role": "model", "parts": [{"text": reply}]})
    if len(msgs) > MAX_HISTORY * 2:
        del msgs[: len(msgs) - MAX_HISTORY * 2]
    # history hamesha 'user' se shuru ho
    while msgs and msgs[0]["role"] != "user":
        msgs.pop(0)

    send_reply(conn_id, chat_id, reply)


def main():
    if "YAHAN_" in BOT_TOKEN or "YAHAN_" in GEMINI_API_KEY:
        print("Pehle BOT_TOKEN aur GEMINI_API_KEY set karo!")
        return

    me = tg("getMe")
    if not me:
        print("BOT_TOKEN galat hai ya internet nahi hai.")
        return
    print("Bot chalu hai: @" + str(me.get("username")))

    # webhook hata do taaki getUpdates chale
    tg("deleteWebhook")

    # Gemini check (startup par ek chhota test, result logs me dikhega)
    discover_models()
    t0 = time.time()
    test = ask_gemini([{"role": "user", "parts": [{"text": "Say hi in one short line."}]}])
    print("Gemini test:", "OK" if test else "FAILED", "(%.1fs)" % (time.time() - t0))

    offset = None
    while True:
        params = {
            "timeout": 50,
            "allowed_updates": [
                "message",
                "business_connection",
                "business_message",
            ],
        }
        if offset is not None:
            params["offset"] = offset

        updates = tg("getUpdates", **params)
        if updates is None:
            time.sleep(3)
            continue

        for upd in updates:
            offset = upd["update_id"] + 1
            try:
                if "business_connection" in upd:
                    c = upd["business_connection"]
                    connections[c["id"]] = c
                    print("Business connection update:", c.get("id"))
                elif "business_message" in upd:
                    handle_business_message(upd["business_message"])
            except Exception as e:
                print("Update handle error:", e)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Bot band kiya gaya.")
