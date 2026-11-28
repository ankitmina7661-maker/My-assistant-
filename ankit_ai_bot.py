import os
import sys
import json
import time
import threading
import requests
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED

try:
    sys.stdout.reconfigure(line_buffering=True)  # logs turant dikhein
except Exception:
    pass


# ================= SETTINGS =================
def env_first(names, default):
    for n in names:
        v = os.environ.get(n)
        if v and v.strip():
            return v.strip().strip('"').strip("'")
    return default


BOT_TOKEN = env_first(["BOT_TOKEN", "TELEGRAM_BOT_TOKEN", "TELEGRAM_TOKEN", "TOKEN"], "YAHAN_BOT_TOKEN_DALO")
GEMINI_API_KEY = env_first(["GEMINI_API_KEY", "GOOGLE_API_KEY"], "YAHAN_GEMINI_API_KEY_DALO")
GEMINI_MODEL = env_first(["GEMINI_MODEL"], "gemini-3.8-flash")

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
SESSION_GAP = 300      # 5 minute (seconds)
MAX_HISTORY = 20
HEDGE_DELAY = 8        # itne second me jawab na aaye to agla model bhi saath me chalu
TOTAL_TIMEOUT = 70     # ek jawab ke liye max wait (seconds)
# ============================================

connections = {}   # business_connection_id -> connection info
history = {}       # (connection_id, chat_id) -> list of gemini messages


# ---------- last seen (5 minute wali logic ke liye) ----------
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


# ---------- Telegram ----------
def tg(method, **params):
    try:
        r = requests.post(API + "/" + method, json=params, timeout=70)
        data = r.json()
        if not data.get("ok"):
            print("Telegram error:", method, str(data)[:300])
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
    full = (PREFIX + text.strip())[:4000]  # Telegram limit 4096
    res = tg("sendMessage", business_connection_id=conn_id, chat_id=chat_id, text=full)
    if res is None:
        print("Message bhejna fail hua (chat_id=%s)" % chat_id)


# ---------- Gemini ----------
PRIORITY = []
for _m in [GEMINI_MODEL, "gemini-flash-latest", "gemini-3.7-flash", "gemini-3.6-flash",
           "gemini-3.5-flash", "gemini-3-flash-preview", "gemini-2.5-flash"]:
    if _m not in PRIORITY:
        PRIORITY.append(_m)
LAST_RESORT = "gemini-flash-lite-latest"
GEMINI_MODELS = PRIORITY + [LAST_RESORT]
GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta/"


def discover_models():
    """Google se available models ki list lo, sirf wahi use karo jo key par available hai."""
    global GEMINI_MODELS
    try:
        r = requests.get(
            GEMINI_BASE + "models?pageSize=200",
            headers={"x-goog-api-key": GEMINI_API_KEY},
            timeout=(10, 20),
        )
        data = r.json()
        found = []
        for m in data.get("models", []):
            name = str(m.get("name", "")).replace("models/", "")
            methods = m.get("supportedGenerationMethods") or []
            if "generateContent" in methods:
                found.append(name)
        print("Available flash models:", [f for f in found if "flash" in f])
        avail = [m for m in PRIORITY if m in found]
        if avail:
            GEMINI_MODELS = avail + [LAST_RESORT]
    except Exception as e:
        print("Model list error:", e)
    print("Models in use:", GEMINI_MODELS)


def extract_text(data):
    try:
        parts = data["candidates"][0]["content"]["parts"]
        return "".join(p.get("text", "") for p in parts).strip()
    except Exception:
        return ""


def call_model(model, messages):
    """Ek model se jawab lo. Text ya '' return karta hai."""
    headers = {"Content-Type": "application/json", "x-goog-api-key": GEMINI_API_KEY}
    url = GEMINI_BASE + "models/" + model + ":generateContent"
    # variant 0: thinking kam (fast); variant 1: normal (agar model thinking-off na mane)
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
            r = requests.post(url, json=body, headers=headers, timeout=(10, 40))
            data = r.json()
        except Exception as e:
            print("Gemini request error (" + model + "):", e)
            return ""
        text = extract_text(data)
        if text:
            return text
        print("Gemini bad response (" + model + ") status", r.status_code, ":", str(data)[:300])
        if r.status_code == 400 and variant == 0:
            continue
        return ""
    return ""


def ask_gemini(messages):
    """Models ko ek-ek karke shuru karta hai. Agar koi HEDGE_DELAY me jawab na de to
    agla model bhi saath me chalu ho jata hai. Jo pehle sahi jawab de wahi use hota hai."""
    models = list(GEMINI_MODELS)
    ex = ThreadPoolExecutor(max_workers=max(1, len(models)))
    names = {}
    pending = set()
    nxt = 0
    result = None
    deadline = time.time() + TOTAL_TIMEOUT
    try:
        while True:
            if nxt < len(models):
                f = ex.submit(call_model, models[nxt], messages)
                names[f] = models[nxt]
                pending.add(f)
                nxt += 1
            if not pending:
                break
            remaining = deadline - time.time()
            if remaining <= 0:
                print("Gemini total timeout")
                break
            done, pending = wait(pending, timeout=min(HEDGE_DELAY, remaining), return_when=FIRST_COMPLETED)
            for f in done:
                try:
                    text = f.result()
                except Exception as e:
                    print("Gemini thread error:", e)
                    text = ""
                if text and result is None:
                    print("Gemini answered via", names[f])
                    result = text
            if result is not None:
                break
    finally:
        try:
            ex.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass
    return result


def startup_gemini_test():
    t0 = time.time()
    test = ask_gemini([{"role": "user", "parts": [{"text": "Say hi in one short line."}]}])
    print("Gemini test:", "OK" if test else "FAILED", "(%.1fs)" % (time.time() - t0))


# ---------- main message logic ----------
def history_for_gemini(msgs):
    part = msgs[-MAX_HISTORY:]
    while part and part[0]["role"] != "user":
        part = part[1:]
    return part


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
        if conn.get("is_enabled") is False:
            print("Skip: business connection disabled")
            return
        rights = conn.get("rights") or {}
        if ("can_reply" in conn and conn.get("can_reply") is False) or (
            rights and rights.get("can_reply") is False
        ):
            print("Skip: bot ko reply ki permission nahi hai (Chat Automation me permission do)")
            return

    text = msg.get("text") or msg.get("caption")
    if not text:
        text = "[User ne text ke alawa koi media (photo/voice/file) bheja hai]"
    print("Incoming from %s: %s" % (chat_id, text[:60].replace("\n", " ")))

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

    reply = ask_gemini(history_for_gemini(msgs))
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

    # Gemini ki jaanch background me (bot ko rokti nahi)
    def _startup():
        try:
            discover_models()
            startup_gemini_test()
        except Exception as e:
            print("Startup check error:", e)

    threading.Thread(target=_startup, daemon=True).start()

    offset = None
    while True:
        params = {
            "timeout": 50,
            "allowed_updates": ["message", "business_connection", "business_message"],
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
