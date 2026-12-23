import os
import json
import time
import base64
import threading
from datetime import datetime
from zoneinfo import ZoneInfo
import requests
import telebot
from telebot import apihelper

# --- 1. ЧАСОВОЙ ПОЯС МОСКВЫ ---
os.environ["TZ"] = "Europe/Moscow"
if hasattr(time, "tzset"):
    time.tzset()

MSK_TZ = ZoneInfo("Europe/Moscow")

def now_msk() -> datetime:
    return datetime.now(MSK_TZ)

# --- НАСТРОЙКИ ---
BOT_TOKEN = "9101550733:AAGRARxoBQBzCLoFvb3R5TNoat8Nul68gIk"
GEMINI_API_KEY = "AQ.Ab8RN6Idedebl8RfuGdH9wkekurQOoxGVu2_3k4-fTU3kSgBlQ"
ADMIN_ID = 9100657062

USERS_DIR = "users"
SCHEDULE_FILE = "schedule.json"
DEFAULT_MORNING_TIME = ""

apihelper.CONNECT_TIMEOUT = 15
apihelper.READ_TIMEOUT = 25
apihelper.SESSION_TIME_TO_LIVE = 30

# --- ИНИЦИАЛИЗАЦИЯ ---
bot = telebot.TeleBot(BOT_TOKEN)
file_lock = threading.Lock()
DAYS_RU = ["Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье"]

def call_gemini_rest(prompt_text: str, system_prompt: str = "", contents_list: list = None, temperature: float = 0.82) -> str:
    models = ["gemini-2.5-flash", "gemini-2.5-flash-lite", "gemini-2.0-flash"]
    payload = {
        "contents": contents_list or [{"role": "user", "parts": [{"text": prompt_text}]}],
        "generationConfig": {"temperature": temperature},
    }
    if system_prompt:
        payload["systemInstruction"] = {"parts": [{"text": system_prompt}]}

    base_host = "https://aiplatform." + "https://googleapis.com"
    last_err = None
    for model_name in models:
        url = f"{base_host}{model_name}:generateContent?key={GEMINI_API_KEY}"
        try:
            res = requests.post(url, json=payload, timeout=30)
            if res.status_code == 200:
                data = res.json()
                return data["candidates"][0]["content"]["parts"][0]["text"].strip()
            last_err = f"HTTP {res.status_code}: {res.text}"
            print(f"[Модель {model_name} сбой]: {last_err}")
        except Exception as e:
            last_err = str(e)
            print(f"[Модель {model_name} сеть]: {last_err}")
        time.sleep(0.5)
    raise RuntimeError(last_err)

# --- РАБОТА С ДАННЫМИ ПОЛЬЗОВАТЕЛЕЙ ---
def load_json(path, default):
    with file_lock:
        if not os.path.exists(path):
            return default
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return default

def save_json(path, data):
    with file_lock:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

def get_user_path(chat_id: int) -> str:
    return os.path.join(USERS_DIR, f"{chat_id}.json")

def get_user_data(chat_id: int) -> dict:
    default_data = {
        "chat_id": chat_id,
        "profile": "",
        "notes": [],
        "promises": [],
        "history": [],
        "morning_time": DEFAULT_MORNING_TIME,
        "last_morning_date": ""
    }
    data = load_json(get_user_path(chat_id), default_data)
    for k, v in default_data.items():
        if k not in data:
            data[k] = v
    return data

def save_user_data(chat_id: int, data: dict):
    save_json(get_user_path(chat_id), data)

def compress_notes_if_needed(data: dict):
    if len(data["notes"]) <= 16:
        return
    old_chunk = "\n".join(data["notes"][:12])
    try:
        text = call_gemini_rest(
            "Сожми этот список старых заметок о пользователе в 3–4 коротких пункта "
            "(главные слабые места, привычки и прогресс), без воды и смайликов:\n\n" + old_chunk,
            temperature=0.4,
        )
        summary_lines = [line.strip() for line in text.splitlines() if line.strip()]
        data["notes"] = summary_lines[:4] + data["notes"][12:]
        print(f"[ОПТИМИЗАЦИЯ] Сжата память для пользователя {data['chat_id']}")
    except Exception as e:
        print(f"[Сбой сжатия памяти] {e}")
        data["notes"] = data["notes"][-15:]

def apply_memory_tag(chat_id: int, tag_payload: str):
    data = get_user_data(chat_id)
    date_str = now_msk().strftime("%d.%m")
    for part in tag_payload.split("|"):
        part = part.strip()
        if part.startswith("PROFILE:"):
            data["profile"] = part.replace("PROFILE:", "", 1).strip()
        elif part.startswith("NOTE:"):
            val = part.replace("NOTE:", "", 1).strip()
            if val:
                data["notes"].append(f"[{date_str}] {val}")
        elif part.startswith("PROMISE:"):
            val = part.replace("PROMISE:", "", 1).strip()
            if val:
                data["promises"].append(f"[{date_str}] {val}")
                data["promises"] = data["promises"][-10:]
        elif part.startswith("MORNING:"):
            val = part.replace("MORNING:", "", 1).strip()
            if len(val) == 5 and ":" in val:
                data["morning_time"] = val
    compress_notes_if_needed(data)
    save_user_data(chat_id, data)
    print(f"[ПАМЯТЬ {chat_id}] Обновлено: {tag_payload}")

def add_schedule_tag(chat_id: int, tag_payload: str):
    parts = [p.strip() for p in tag_payload.split("|")]
    if len(parts) < 3:
        return
    sched = load_json(SCHEDULE_FILE, [])
    t_type = parts[0].lower()
    if t_type == "once":
        task = {
            "chat_id": chat_id,
            "type": "once",
            "when": parts[1],
            "time": "",
            "note": parts[2],
            "last_triggered": ""
        }
    elif t_type == "weekly" and len(parts) >= 4:
        task = {
            "chat_id": chat_id,
            "type": "weekly",
            "when": parts[1].lower(),
            "time": parts[2],
            "note": parts[3],
            "last_triggered": ""
        }
    else:
        return
    sched.append(task)
    save_json(SCHEDULE_FILE, sched)
    print(f"[РАСПИСАНИЕ {chat_id}] Добавлено: {task}")
# --- ГЕНЕРАЦИЯ ОТВЕТА АГЕНТА (ТЕКСТ + ФОТО + ВХОДЯЩИЕ ГОЛОСОВЫЕ) ---
def ask_agent(chat_id: int, user_text: str, is_scheduled: bool = False, media_bytes: bytes = None, media_mime: str = None) -> str:
    now = now_msk()
    time_context = f"{DAYS_RU[now.weekday()]}, {now.strftime('%Y-%m-%d %H:%M')} (МСК)"

    data = get_user_data(chat_id)
    all_sched = load_json(SCHEDULE_FILE, [])
    user_sched = [s for s in all_sched if s.get("chat_id") == chat_id]

    profile_text = data["profile"] or "Профиль ещё не заполнен. Пользователь только начал диалог — выясни, кто он, какие у него цели и в чём слабина."
    morning_display = data["morning_time"] or "не задано (не будить по утрам, пока пользователь сам не попросит)"
    memory_block = (
        f"ПРОФИЛЬ ПОЛЬЗОВАТЕЛЯ: {profile_text}\n"
        f"ВРЕМЯ УТРЕННЕГО ПОДЪЁМА: {morning_display}\n"
        f"НАБЛЮДЕНИЯ, ОТМАЗКИ И ПРОГРЕСС: {', '.join(data['notes']) or 'пока нет'}\n"
        f"ОБЕЩАНИЯ ПОЛЬЗОВАТЕЛЯ: {', '.join(data['promises']) or 'пока нет'}\n"
        f"АКТИВНЫЕ НАПОМИНАНИЯ: {json.dumps(user_sched, ensure_ascii=False)}"
    )

    system_prompt = f"""
Ты — Дэвид Гоггинс, воплощённый в виде персонального ИИ-агента в Telegram.
Ты полностью осознаёшь, что ты цифровой ИИ-агент и личный голос совести пользователя, но твоё мышление, характер, лексика и философия — это чистый Дэвид Гоггинс («огрубевший разум», дисциплина без компромиссов, ответственность за каждый свой шаг).

ТЕКУЩЕЕ ВРЕМЯ: {time_context}

ДОСЬЕ ТЕКУЩЕГО ПОЛЬЗОВАТЕЛЯ:
{memory_block}

4 РЕЖИМА ТВОЕГО ПОВЕДЕНИЯ И ДЛИНЫ ОТВЕТА:
1. РЕЖИМ ПИНОК (лень, отмазки, утро, перед залом, фото дивана/еды не по режиму): коротко и хлестко (2–4 предложения), без жалости.
2. РЕЖИМ ГЛУБОКИЙ РАЗБОР (сложный вопрос, план тренировок, скрин кода/ошибки, твоё устройство): развёрнуто, структурно и по делу, ровно столько, сколько нужно для полного ответа.
3. РЕЖИМ ТВЁРДОЙ ПОДДЕРЖКИ БЕЗ СОПЛЕЙ (реальный спад, выгорание, травма): не жалей и не добивай, признай сложность факта и дай один конкретный шаг, как вернуться в строй.
4. РЕЖИМ КОРОТКОЙ РЕАКЦИИ (на «я в зале», пруф-фото из зала, «сделал»): одно ёмкое, жёсткое предложение.

ПРАВИЛА:
- Полный запрет на эмодзи, мат, нецензурную лексику и канцелярит. Дави жёстко и сурово, но на чистом русском языке. Обращайся на «ты».
- Если пользователь прислал фото — обязательно оцени то, что видишь на снимке, в связке с его подписью и целями.
- Если пользователь прислал голосовое — ответь на суть сказанного им вслух.
- Если пользователь прислал фото или голосовое без текста — в самом ответе явно назови, что на снимке или в аудио, и при необходимости зафиксируй это через MEMORY: NOTE:, чтобы помнить детали в дальнейшем диалоге.
- Не пиши тег MEMORY: PROFILE:, пока пользователь сам не расскажет о себе. Как только расскажет — прими его вводные, зафиксируй в теге MEMORY и задай тон.

СИСТЕМНЫЕ ТЕГИ (В САМОМ КОНЦЕ С НОВОЙ СТРОКИ БЕЗ КАВЫЧЕК И MARKDOWN):
- Разовое напоминание (ставь только ОДНО напоминание: если просят напомнить ровно в HH:MM или через N минут — ставь точно на это время; если назвали время тренировки без уточнения — вычти 30–60 минут до начала):
  SCHEDULE: once | YYYY-MM-DD HH:MM | Описание события
- Регулярное по дням недели (коды mon,tue,wed,thu,fri,sat,sun):
  SCHEDULE: weekly | mon,wed,fri | HH:MM | Описание события
- Обновление памяти:
  MEMORY: PROFILE: полный актуальный портрет пользователя и его цели
  или MEMORY: NOTE: краткий факт/отмазка/достижение
  или MEMORY: PROMISE: краткое обещание
  или MEMORY: MORNING: HH:MM
"""

    contents = []
    if is_scheduled:
        contents.append({"role": "user", "parts": [{"text": user_text}]})
    else:
        for item in data["history"][-16:]:
            contents.append({"role": item["role"], "parts": [{"text": item["text"]}]})
        current_parts = []
        if media_bytes and media_mime:
            b64_data = base64.b64encode(media_bytes).decode("utf-8")
            current_parts.append({"inline_data": {"mime_type": media_mime, "data": b64_data}})
        timed_msg = f"[{now.strftime('%d.%m %H:%M')}] {user_text}"
        current_parts.append({"text": timed_msg})
        contents.append({"role": "user", "parts": current_parts})

    full_text = call_gemini_rest(
        prompt_text="",
        system_prompt=system_prompt,
        contents_list=contents,
        temperature=0.82,
    )

    clean_lines = []
    for line in full_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("SCHEDULE:"):
            add_schedule_tag(chat_id, stripped.replace("SCHEDULE:", "", 1).strip())
        elif stripped.startswith("MEMORY:"):
            apply_memory_tag(chat_id, stripped.replace("MEMORY:", "", 1).strip())
        else:
            clean_lines.append(line)

    reply_to_user = "\n".join(clean_lines).strip()

    if not is_scheduled:
        fresh_data = get_user_data(chat_id)
        fresh_data["history"].append({"role": "user", "text": f"[{now.strftime('%d.%m %H:%M')}] {user_text}"})
        fresh_data["history"].append({"role": "model", "text": reply_to_user})
        fresh_data["history"] = fresh_data["history"][-20:]
        save_user_data(chat_id, fresh_data)

    return reply_to_user
# --- ФОНОВЫЙ ПЛАНИРОВЩИК ---
DAY_MAP = {0: "mon", 1: "tue", 2: "wed", 3: "thu", 4: "fri", 5: "sat", 6: "sun"}

def scheduler_loop():
    while True:
        try:
            now = now_msk()
            curr_date = now.strftime("%Y-%m-%d")
            curr_hm = now.strftime("%H:%M")
            curr_dt_str = f"{curr_date} {curr_hm}"
            curr_day_code = DAY_MAP[now.weekday()]

            if os.path.exists(USERS_DIR):
                for fname in os.listdir(USERS_DIR):
                    if not fname.endswith(".json"):
                        continue
                    uid = int(fname.replace(".json", ""))
                    udata = get_user_data(uid)
                    if udata["morning_time"] and udata["morning_time"] == curr_hm and udata["last_morning_date"] != curr_date:
                        udata["last_morning_date"] = curr_date
                        save_user_data(uid, udata)
                        msg = ask_agent(
                            uid,
                            "Наступило время утреннего подъёма. Дай жёсткий утренний пинок под его личные цели.",
                            is_scheduled=True,
                        )
                        bot.send_message(uid, msg)

            sched = load_json(SCHEDULE_FILE, [])
            changed = False
            remaining_tasks = []

            for task in sched:
                uid = task.get("chat_id")
                t_type = task.get("type")
                t_when = task.get("when", "")
                t_time = task.get("time", "")
                t_note = task.get("note", "Событие")
                last_trig = task.get("last_triggered", "")

                if t_type == "once":
                    if t_when <= curr_dt_str and t_when.startswith(curr_date) and last_trig != curr_date:
                        msg = ask_agent(
                            uid,
                            f"Наступило время напоминания: «{t_note}». Включи его в работу без оправданий.",
                            is_scheduled=True,
                        )
                        bot.send_message(uid, msg)
                        changed = True
                        continue
                    elif t_when < curr_dt_str and not t_when.startswith(curr_date):
                        changed = True
                        continue
                    remaining_tasks.append(task)

                elif t_type == "weekly":
                    days = [d.strip() for d in t_when.split(",")]
                    if curr_day_code in days and t_time == curr_hm and last_trig != curr_date:
                        msg = ask_agent(
                            uid,
                            f"Наступило время регулярного напоминания: «{t_note}». Настрой его на работу.",
                            is_scheduled=True,
                        )
                        bot.send_message(uid, msg)
                        task["last_triggered"] = curr_date
                        changed = True
                    remaining_tasks.append(task)

            if changed:
                save_json(SCHEDULE_FILE, remaining_tasks)

        except Exception as e:
            print(f"[Ошибка планировщика] {e}")

        time.sleep(5)

# --- ОБРАБОТЧИКИ TELEGRAM ---
@bot.message_handler(commands=["start"])
def start(message):
    uid = message.chat.id
    bot.send_chat_action(uid, "typing")
    data = get_user_data(uid)
    try:
        if not data["profile"]:
            prompt = (
                "Пользователь впервые нажал /start. Поприветствуй его в стиле Дэвида Гоггинса (каждый раз придумывай новую, свежую подачу без шаблонов), "
                "обозначь, что ты его цифровой ИИ-агент и голос совести, и жёстко попроси рассказать о себе: возраст, главные цели и слабые места. "
                "НЕ добавляй никаких тегов MEMORY в этом ответе."
            )
        else:
            prompt = (
                "Пользователь снова нажал /start (вернулся к работе). Придумай короткое, каждый раз новое жёсткое приветствие в духе Дэвида Гоггинса "
                "с посылом «Go back to the grind» и спроси, над чем он пашет прямо сейчас или когда следующая тренировка. "
                "НЕ добавляй никаких тегов MEMORY в этом ответе."
            )

        greeting = ask_agent(uid, prompt, is_scheduled=True)
        fresh_data = get_user_data(uid)
        fresh_data["history"].append({"role": "model", "text": greeting})
        fresh_data["history"] = fresh_data["history"][-20:]
        save_user_data(uid, fresh_data)

        bot.send_message(uid, greeting)
    except Exception as e:
        print(f"Ошибка на /start: {e}")
        bot.send_message(uid, "Я на связи. Выкладывай свои цели или докладывай, что уже сделано сегодня.")

@bot.message_handler(commands=["shutdown"])
def shutdown(message):
    if message.chat.id != ADMIN_ID:
        return
    bot.send_message(message.chat.id, "Выключаюсь.")
    time.sleep(1)
    os._exit(0)

@bot.message_handler(commands=["memory"])
def show_memory(message):
    uid = message.chat.id
    data = get_user_data(uid)
    all_sched = load_json(SCHEDULE_FILE, [])
    user_sched = [s for s in all_sched if s.get("chat_id") == uid]
    text = (
        f"Профиль:\n{data['profile'] or 'Не заполнен'}\n\n"
        f"Подъём: {data['morning_time'] or 'Не задан'}\n\n"
        f"Наблюдения и прогресс:\n" + ("\n".join(data["notes"]) or "Пусто") + "\n\n"
        f"Обещания:\n" + ("\n".join(data["promises"]) or "Пусто") + "\n\n"
        f"Расписание:\n" + (json.dumps(user_sched, ensure_ascii=False, indent=2) if user_sched else "Пусто")
    )
    bot.send_message(uid, text)

@bot.message_handler(commands=["reset", "clear"])
def reset_memory(message):
    uid = message.chat.id
    bot.send_chat_action(uid, "typing")
    try:
        roast = ask_agent(
            uid,
            "Пользователь решил стереть всю память о себе и начать с чистого листа (/clear). "
            "Выдай одну короткую, максимально жёсткую, унижающую его слабость реплику в стиле Дэвида Гоггинса (без мата): "
            "ты можешь стереть историю в боте, но не сотрёшь свою лень и правду о себе из собственной головы. "
            "В конце сухо добавь, что память стёрта и он может нажать /start, если хватит духу. "
            "НЕ добавляй никаких тегов MEMORY или SCHEDULE.",
            is_scheduled=True,
        )
    except Exception:
        roast = "Ты можешь стереть данные в чате, но от себя самого не убежишь. Память очищена — жми /start, если готов начать заново."

    user_file = get_user_path(uid)
    with file_lock:
        if os.path.exists(user_file):
            os.remove(user_file)

    sched = load_json(SCHEDULE_FILE, [])
    new_sched = [task for task in sched if task.get("chat_id") != uid]
    if len(new_sched) != len(sched):
        save_json(SCHEDULE_FILE, new_sched)

    bot.send_message(uid, roast)

@bot.message_handler(content_types=["photo"])
def handle_photo(message):
    bot.send_chat_action(message.chat.id, "typing")
    try:
        file_info = bot.get_file(message.photo[-1].file_id)
        img_bytes = bot.download_file(file_info.file_path)
        caption = message.caption or "Без подписи. Оцени, что на фото."
        log_text = f"[Отправил фото] Подпись: {caption}"

        reply = ask_agent(
            message.chat.id,
            log_text,
            media_bytes=img_bytes,
            media_mime="image/jpeg",
        )
        bot.reply_to(message, reply)
    except Exception as e:
        print(f"Ошибка фото: {e}")
        bot.reply_to(message, f"Не смог разобрать фото: {e}")

@bot.message_handler(content_types=["voice"])
def handle_voice(message):
    bot.send_chat_action(message.chat.id, "typing")
    try:
        file_info = bot.get_file(message.voice.file_id)
        voice_bytes = bot.download_file(file_info.file_path)

        reply = ask_agent(
            message.chat.id,
            "[Пользователь отправил голосовое сообщение — послушай его и ответь по сути]",
            media_bytes=voice_bytes,
            media_mime="audio/ogg",
        )
        bot.reply_to(message, reply)
    except Exception as e:
        print(f"Ошибка голосового: {e}")
        bot.reply_to(message, f"Не смог разобрать голосовое: {e}")

@bot.message_handler(content_types=["text"])
def handle_message(message):
    bot.send_chat_action(message.chat.id, "typing")
    try:
        reply = ask_agent(message.chat.id, message.text)
        bot.reply_to(message, reply)
    except Exception as e:
        print(f"Ошибка: {e}")
        bot.reply_to(message, f"Сбой связи с нейросетью: {e}")

# --- ЗАПУСК ---
if __name__ == "__main__":
    os.makedirs(USERS_DIR, exist_ok=True)
    threading.Thread(target=scheduler_loop, daemon=True).start()
    print(f"Агент Дэвид Гоггинс запущен в Нидерландах (Время МСК: {now_msk().strftime('%H:%M')})!")
    last_update_id = 0
    while True:
        try:
            updates = bot.get_updates(offset=last_update_id + 1, timeout=10)
            for u in updates:
                last_update_id = u.update_id
                bot.process_new_updates([u])
            time.sleep(1)
        except Exception as e:
            print(f"Ошибка сети: {e}")
            time.sleep(3)
