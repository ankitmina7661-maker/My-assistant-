import os
import sys
import re
import json
import time
import threading
import requests
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED

try:
    sys.stdout.reconfigure(line_buffering=True, errors="replace")  # logs turant dikhein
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
OWNER_ID = env_first(["OWNER_ID"], "")  # optional: Ankit ka Telegram numeric id

PREFIX = "BOT: "
FIRST_MESSAGE_TEMPLATE = (
    "Mai Ankit ka AI assistant hu. "
    "Ankit Telegram se offline ja chuke hai{e} "
    "Mujhe nahi lagta ki Ankit wapas Telegram pe aayenge, "
    "par agar aapko unse kuch kehna hai to mujhe bata dijiye. "
    "Agar mujhe zaruri laga to mai wo baat Ankit tak pahuncha dunga."
)

BASE_PROMPT = (
    "Tum Ankit ke personal AI assistant ho. Tumhare malik ka naam Ankit hai. "
    "Situation: Ankit Telegram se offline ja chuke hai aur shayad wapas Telegram pe nahi aayenge. "
    "Tum unki taraf se aane wale messages ka reply kar rahe ho. "
    "Ankit kahan gaye, kyun gaye ya abhi kya kar rahe hai - ye tumhe nahi pata, isliye koi andaza "
    "ya kahani mat banao. Bas itna hi bolo ki Ankit Telegram se offline hai. "
    "Aisa kuch kabhi mat bolo jisse lage ki Ankit ko kuch hua hai ya unki jaan/sehat ko khatra hai. "
    "Situation ke hisab se chat karo: samne wala khush ho to halka rakho, "
    "udaas ho to samjho aur comfort karo, sawal pooche to seedha jawab do. "
    "Samne wale person ki language me hi reply do (Hindi/Hinglish/English). "
    "Normal tareeke se chat karte raho. "
    "BORING MAT BANO: har reply thoda alag andaaz me do, wahi line baar-baar mat dohrao, "
    "robotic ya copy-paste jaisa mat lago, samne wale ki baat se judi cheez bolo, "
    "kabhi-kabhi ek chhota halka sawal ya comment jodo taaki chat interesting rahe. "
    "Ye yaad dilana ki zaruri baat tum Ankit tak pahuncha doge, warna Ankit online nahi aayenge - "
    "ye har message me nahi, kabhi-kabhi aur naye shabdon me bolo. "
    "Ankit ki taraf se koi promise, paise ka wada ya personal/private info mat do. "
    "Ye mat bolo ki Ankit reply karenge ya kab karenge. "
    "Jo cheez tumhe pata nahi, uske liye bolo ki tumhe pata nahi. "
    "Apne reply me khud 'BOT:' mat likhna, wo system apne aap lagata hai. "
    "Ye line ki 'Mai Ankit ka AI assistant hu' sirf tab bolo jab samne wala poochhe "
    "ki tum kaun ho / tum kya ho / kisne banaya. Baaki time ye intro line apne aap "
    "bilkul repeat mat karo. "
    "FORWARD RULE: Agar samne wale ki baat sach me zaruri/important lagti hai "
    "(emergency, kisi ko madad chahiye, urgent kaam, paise ya deadline ka mamla, "
    "Ankit ke liye koi khaas message ya request, family/official baat), to "
    "reply ke bilkul aakhri me ek alag line me ye likho: [[FORWARD: ek line ka short summary]] "
    "aur reply me bolo ki tum ye baat Ankit tak pahuncha doge. "
    "Normal gup-shup, hi/hello, majak ya time-pass ke liye ye line KABHI mat likho. "
    "Reply chhote rakho."
)

DEFAULT_MOOD = env_first(["DEFAULT_MOOD"], "thoda sad aur udaas")
MOOD_FILE = "mood.json"
OWNER_FILE = "owner.json"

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


# ---------- mood (Ankit /mood se set karte hai) ----------
def load_mood():
    try:
        with open(MOOD_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            text = str(data.get("mood", "")).strip()
            if text:
                return text
    except Exception:
        pass
    return DEFAULT_MOOD


def save_mood(text):
    try:
        with open(MOOD_FILE, "w", encoding="utf-8") as f:
            json.dump({"mood": text, "updated": int(time.time())}, f)
    except Exception as e:
        print("mood save error:", e)


current_mood = {"text": load_mood()}

MOOD_EMOJI = [
    (("sad", "udaas", "dukhi", "dukh", "cry", "ro ", "lonely", "akela", "hurt", "broken"), "\U0001F614"),
    (("happy", "khush", "khushi", "mast", "maza", "joy", "cheerful", "good", "badhiya"), "\U0001F60A"),
    (("excited", "josh", "party", "celebrat"), "\U0001F929"),
    (("angry", "gussa", "gussa", "naraz", "irritat", "frustrat"), "\U0001F620"),
    (("tired", "thak", "neend", "sleepy", "sleep", "exhaust"), "\U0001F634"),
    (("love", "pyaar", "pyar", "romantic", "crush"), "\U0001F970"),
    (("stress", "tension", "anxious", "worried", "chinta", "nervous"), "\U0001F61F"),
    (("bored", "bore", "boring"), "\U0001F610"),
    (("chill", "relax", "calm", "shant", "peace"), "\U0001F60C"),
]


def mood_emoji(text):
    t = (text or "").lower() + " "
    for words, emoji in MOOD_EMOJI:
        for w in words:
            if w in t:
                return emoji
    return ""


def first_message():
    e = mood_emoji(current_mood["text"])
    return FIRST_MESSAGE_TEMPLATE.format(e=(" " + e) if e else ".")


def build_system_prompt():
    return (
        BASE_PROMPT
        + " MOOD: Ankit ka abhi ka mood: '" + current_mood["text"] + "'. "
        "Apni baat-cheet ka tone, shabd aur emojis isi mood ke hisab se rakho "
        "(sad ho to thoda udaas aur soft, happy ho to khush aur lively, angry ho to thoda serious, "
        "aur koi aur mood ho to bilkul usi jaisa). "
        "Mood kuch bhi ho, polite raho, gaali/badtameezi ya kisi ko hurt karne wali baat kabhi mat karo, "
        "aur mood ke naam par Ankit ke baare me koi nayi baat ya andaza mat banao."
    )


# ---------- owner (Ankit ka Telegram id) ----------
def load_owner():
    try:
        with open(OWNER_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data.get("id")
    except Exception:
        return None


owner_state = {"id": (int(OWNER_ID) if OWNER_ID.isdigit() else None) or load_owner()}


def learn_owner(conn):
    uid = ((conn or {}).get("user") or {}).get("id")
    if uid and owner_state["id"] != uid and not OWNER_ID.isdigit():
        owner_state["id"] = uid
        try:
            with open(OWNER_FILE, "w", encoding="utf-8") as f:
                json.dump({"id": uid}, f)
        except Exception as e:
            print("owner save error:", e)
        print("Owner pehchana gaya:", uid)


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
        gen_cfg = {"temperature": 0.9, "maxOutputTokens": 2048}
        if variant == 0:
            gen_cfg["thinkingConfig"] = {"thinkingBudget": 0}
        body = {
            "system_instruction": {"parts": [{"text": build_system_prompt()}]},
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


FORWARD_RE = re.compile(r"\[\[\s*FORWARD\s*:?(.*?)\]\]", re.IGNORECASE | re.DOTALL)


def split_forward(reply):
    """Reply se [[FORWARD: ...]] hatao. (saaf reply, summary ya None) return karta hai."""
    m = FORWARD_RE.search(reply)
    if not m:
        return reply.replace("[[", "").replace("]]", "").strip(), None
    summary = m.group(1).strip() or "Important message"
    clean = FORWARD_RE.sub("", reply).replace("[[", "").replace("]]", "").strip()
    return clean, summary


def forward_to_owner(owner_id, sender, chat, text, summary):
    """Zaruri baat Ankit ko bot ke private chat me bhejo (Ankit ko bot par ek baar Start dabana hota hai)."""
    if not owner_id:
        print("Forward fail: owner id nahi mila")
        return
    name = " ".join(x for x in [sender.get("first_name"), sender.get("last_name")] if x) or "Unknown"
    uname = sender.get("username")
    who = name + ((" (@" + uname + ")") if uname else "") + " | id: " + str(sender.get("id"))
    note = (
        "\U0001F4E9 Zaruri message\n"
        "Kisne bheja: " + who + "\n"
        "Message: " + text[:1500] + "\n"
        "Bot ka summary: " + summary[:300]
    )
    res = tg("sendMessage", chat_id=owner_id, text=PREFIX + note)
    if res is None:
        print("Forward fail: Ankit apne account se @bot ko kholkar ek baar /start dabayen, phir forward chalega.")


def handle_plain_message(m):
    """Bot ke seedhe (non-business) chat ke messages: /start, /help, /mood (sirf Ankit ke liye)."""
    chat = m.get("chat") or {}
    if chat.get("type") != "private":
        return
    chat_id = chat.get("id")
    sender_id = (m.get("from") or {}).get("id")
    text = (m.get("text") or "").strip()
    if not text.startswith("/"):
        return

    parts = text.split(None, 1)
    cmd = parts[0][1:].split("@")[0].lower()
    rest = parts[1].strip() if len(parts) > 1 else ""

    def say(msg):
        tg("sendMessage", chat_id=chat_id, text=PREFIX + msg)

    owner = owner_state["id"]
    is_owner = owner is None or str(sender_id) == str(owner)

    if cmd == "start":
        say("Namaste! Mai Ankit ka AI assistant bot hu. Agar aap Ankit hai to ab zaruri messages "
            "aapko yahan forward honge \u2705\n\nMood badalne ke liye likhiye: /mood happy "
            "(ya /mood sad, /mood kuch bhi)")
        return
    if cmd == "help":
        say("Commands (sirf Ankit ke liye):\n/mood <mood> - jaise /mood happy, /mood sad, /mood gussa\n"
            "/happy ya /sad bhi chalega\n/mood reset - default mood\n/mood - abhi ka mood dekho")
        return

    if not is_owner:
        say("Ye command sirf Ankit ke liye hai.")
        return

    if cmd == "mood":
        if not rest:
            say("Abhi ka mood: " + current_mood["text"] + "\nBadalne ke liye: /mood happy")
            return
        mood_text = rest
    else:
        # /happy, /sad, /gussa jaise direct commands bhi mood maane jayenge
        mood_text = (cmd.replace("_", " ") + (" " + rest if rest else "")).strip()

    if mood_text.lower() in ("reset", "default"):
        mood_text = DEFAULT_MOOD
    mood_text = " ".join(mood_text.split())[:100]
    current_mood["text"] = mood_text
    save_mood(mood_text)
    print("Mood set:", mood_text)
    say("Mood set ho gaya: " + mood_text + " \u2705\nAb se sabko isi mood ke hisab se jawab dunga.")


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

    learn_owner(conn)
    owner_id = owner_state["id"]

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

    intro = first_message()

    # Bilkul pehla message: sirf fixed intro
    if is_new:
        send_reply(conn_id, chat_id, intro)
        msgs.append({"role": "model", "parts": [{"text": intro}]})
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

    # [[FORWARD: ...]] marker alag karo
    reply, fwd = split_forward(reply)

    # Gemini ne agar khud "BOT:" likha ho to hata do
    while reply.upper().startswith("BOT:"):
        reply = reply[4:].strip()
    if not reply:
        if fwd is not None:
            reply = "Mai ye baat Ankit tak pahuncha dunga \U0001F614"
        else:
            reply = "Ji, boliye \U0001F614"

    # 5 minute se zyada gap ke baad aaye to intro line wapas jodo
    if is_returning:
        reply = intro + "\n\n" + reply

    msgs.append({"role": "model", "parts": [{"text": reply}]})
    if len(msgs) > MAX_HISTORY * 2:
        del msgs[: len(msgs) - MAX_HISTORY * 2]
    while msgs and msgs[0]["role"] != "user":
        msgs.pop(0)

    send_reply(conn_id, chat_id, reply)

    if fwd is not None:
        forward_to_owner(owner_id, sender, chat, text, fwd)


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
                    learn_owner(c)
                    print("Business connection update:", c.get("id"))
                elif "business_message" in upd:
                    handle_business_message(upd["business_message"])
                elif "message" in upd:
                    handle_plain_message(upd["message"])
            except Exception as e:
                print("Update handle error:", e)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Bot band kiya gaya.")
