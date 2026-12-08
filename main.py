# -*- coding: utf-8 -*-
# =====================================================================
# ОтзывОК (OtzivOK) v2.0
# Telegram-бот, который за 30 секунд готовит готовые ответы бизнеса
# на отзывы клиентов (Яндекс.Карты, 2ГИС, ПроДокторов и другие).
#
# АРХИТЕКТУРА v2:
#   [Отзыв] -> [Классификатор тональности] -> [ИИ-движок или Шаблоны] -> [3 ответа]
#
# Два движка генерации:
#   1) ИИ-режим: если заполнен API_KEY, ответы пишет языковая модель
#      (любой OpenAI-совместимый API) с учётом голоса бренда.
#   2) Шаблонный режим: встроенные русские шаблоны; всегда работает
#      как запасной путь, если ИИ недоступен.
#
# Ноль зависимостей: только стандартная библиотека Python 3.
# Совместимо с Bothost (Free и Basic), данные хранятся в /app/data.
#
# Быстрый старт:
#   1) Токен от @BotFather -> TOKEN ниже (или переменная TELEGRAM_BOT_TOKEN)
#   2) (Опционально) API-ключ ИИ -> API_KEY (или переменная AI_API_KEY)
#   3) Запуск: python otzivok_bot.py
# =====================================================================

import json
import os
import re
import time
import urllib.request
import urllib.error
import datetime

# ============================ КОНФИГУРАЦИЯ ===========================
TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "9071182045:AAGFf57E74J2HAPY3OiUcGLG26vhW0yDNkA")
API_KEY = os.environ.get("AI_API_KEY", "")           # опционально: ИИ-режим
API_URL = os.environ.get("AI_API_URL", "https://api.openai.com/v1/chat/completions")
AI_MODEL = os.environ.get("AI_MODEL", "gpt-4o-mini")
AI_TIMEOUT = 45                                      # секунд на один запрос к ИИ
FREE_PER_DAY = 3                                     # бесплатных генераций в сутки
STARS_PRICE = 150                                    # Premium в Telegram Stars за месяц

if os.path.isdir("/app/data"):                       # Bothost: персистентная папка
    DATA_FILE = "/app/data/otzivok_data.json"
else:
    DATA_FILE = "otzivok_data.json"

TG = "https://api.telegram.org/bot"

NICHE_NAMES = {1: "салон красоты", 2: "клиника / стоматология", 3: "автосервис",
               4: "кафе / ресторан", 5: "другая сфера"}
DEFAULT_OFFER = "Скидка 10% на следующий визит"

# ============================ TELEGRAM API ===========================
def tg(method, params=None, timeout=35):
    url = TG + TOKEN + "/" + method
    data = json.dumps(params or {}).encode("utf-8")
    req = urllib.request.Request(url, data=data,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read().decode("utf-8", "replace"))
        except Exception:
            return {"ok": False, "description": "HTTP %s" % e.code}
    except Exception as e:
        return {"ok": False, "network": True, "description": str(e)}

def send(cid, text, keyboard=None):
    p = {"chat_id": cid, "text": text}
    if keyboard:
        p["reply_markup"] = keyboard
    return tg("sendMessage", p)

def kb_more():
    return {"inline_keyboard": [[
        {"text": "🎲 Ещё варианты", "callback_data": "more"},
        {"text": "⭐ Premium", "callback_data": "buy"}]]}

# ============================== ХРАНИЛИЩЕ ============================
DATA = {}

def today():
    return datetime.date.today().isoformat()

def load_data():
    global DATA
    try:
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            DATA = json.load(f)
    except Exception:
        DATA = {}

def save_data():
    try:
        with open(DATA_FILE, "w", encoding="utf-8") as f:
            json.dump(DATA, f, ensure_ascii=False)
    except Exception as e:
        print("ОШИБКА сохранения данных:", e)

def user(uid):
    uid = str(uid)
    if uid not in DATA:
        DATA[uid] = {"premium_until": "", "count": 0, "day": today(),
                     "setup": None, "brand": {}, "last_review": ""}
    u = DATA[uid]
    if u.get("day") != today():
        u["day"] = today()
        u["count"] = 0
    return u

def premium_active(u):
    d = u.get("premium_until", "")
    if not d:
        return False
    try:
        return datetime.date.fromisoformat(d) >= datetime.date.today()
    except Exception:
        return False

def quota_left(u):
    return 999 if premium_active(u) else max(0, FREE_PER_DAY - u.get("count", 0))

# ==================== ДВИЖОК 1: ШАБЛОНЫ (fallback) ===================
NEG_WORDS = ["ужас", "отстой", "хамств", "хамка", "груб", "обман", "развод",
             "верните", "не вернул", "мошенн", "жалоб", "отвратител",
             "не рекомендую", "не советую", "испорчен", "испортили",
             "не сделал", "не сделали", "час ждал", "ждать пришлось",
             "сломал", "безобрази", "кошмар", "беспредел", "нагл", "наорал",
             "не так", "плохо", "гадко", "переплатил"]

POS_WORDS = ["спасибо", "благодар", "супер", "отлично", "великолепно",
             "лучший", "лучшее", "рекомендую", "советую", "профессионал",
             "золотые руки", "вернусь", "вернёмся", "в восторге",
             "понравилось", "класс", "молодцы", "восторг"]

Q_MARKERS = ["?", "сколько сто", "как записаться", "можно ли", "где вы",
             "во сколько", "работаете ли", "есть ли у вас"]

def classify(text):
    t = text.lower()
    neg = sum(1 for w in NEG_WORDS if w in t)
    pos = sum(1 for w in POS_WORDS if w in t)
    if any(m in t for m in Q_MARKERS) and neg == 0 and pos < 2:
        return "question"
    if neg > pos:
        return "negative"
    if pos > neg:
        return "positive"
    return "neutral"

def templates(kind, review, brand):
    niche = NICHE_NAMES.get(brand.get("niche", 5), "нашем бизнесе")
    place = "в «%s»" % brand.get("name") if brand.get("name") else "у нас"
    offer = brand.get("offer") or DEFAULT_OFFER
    if kind == "negative":
        return [
            "Здравствуйте! Очень жаль, что визит вас расстроил — примите наши искренние "
            "извинения. Мы лично разберёмся в ситуации и сделаем так, чтобы следующее "
            "впечатление было совсем другим. Напишите нам, пожалуйста, в личные сообщения. "
            "В качестве извинения — %s." % offer,
            "Здравствуйте! Благодарим за обратную связь и сожалеем, что не оправдали ваших "
            "ожиданий. Мы уже разбираем эту ситуацию, чтобы подобное не повторялось. "
            "Для компенсации неприятных минут предлагаем: %s. Будем рады второй возможности." % offer,
            "Здравствуйте! Такого быть не должно — извиняемся! Передадим ваш отзыв тому, "
            "кто отвечает за этот процесс, и обязательно всё исправим. А чтобы загладить "
            "вину: %s. Возвращайтесь — докажем делом!" % offer,
        ]
    if kind == "positive":
        return [
            "Здравствуйте! Огромное спасибо за такие тёплые слова — вы сделали наш день! "
            "Обязательно передадим вашу благодарность мастеру. Ждём вас снова %s!" % place,
            "Здравствуйте! Благодарим за высокую оценку! Довольные гости — наша лучшая "
            "награда. Всегда рады видеть вас снова %s." % place,
            "Здравствуйте! Спасибо! Стремимся, чтобы каждый визит был именно таким — "
            "рады, что у вас получилось. До встречи %s!" % place,
        ]
    if kind == "question":
        return [
            "Здравствуйте! Спасибо за вопрос — ответим сразу: подробности уточнит наш "
            "администратор по телефону или в личных сообщениях. Записаться можно уже "
            "сегодня. Будем рады видеть вас %s!" % place,
            "Здравствуйте! Хороший вопрос. Точные детали подскажет администратор — "
            "напишите нам в личные сообщения или позвоните, ответим в течение пары минут. "
            "Будем рады видеть вас %s!" % place,
            "Здравствуйте! С удовольствием подскажем! Уточните, пожалуйста, детали в "
            "личных сообщениях — и сразу забронируем удобное время. Ждём вас %s!" % place,
        ]
    return [
        "Здравствуйте! Спасибо, что нашли время поделиться впечатлениями — это помогает "
        "нам становиться лучше. Будем рады видеть вас снова %s!" % place,
        "Здравствуйте! Благодарим за отзыв! Каждое мнение важно для нас — работаем, чтобы "
        "визиты %s были только в радость. До встречи!" % niche,
        "Здравствуйте! Спасибо за обратную связь! Заглядывайте снова %s — всегда вам рады." % place,
    ]

# ====================== ДВИЖОК 2: ИИ (опционально) ===================
def system_prompt(brand):
    niche = NICHE_NAMES.get(brand.get("niche", 5), "бизнес")
    name = brand.get("name") or "бизнес без названия"
    offer = brand.get("offer") or DEFAULT_OFFER
    return (
        "Ты — опытный SMM-редактор сервиса ОтзывОК. Твоя задача — готовить ответы бизнеса "
        "на отзывы клиентов на Яндекс.Картах, 2ГИС и других площадках.\n\n"
        "О бизнесе: название «%s», сфера: %s. Если клиент недоволен, в ответе предлагают: %s.\n\n"
        "Правила:\n"
        "- Пиши по-русски, живо и по-человечески, без канцелярита и штампов.\n"
        "- Ровно 3 варианта ответа: тёплый, деловой, дружелюбный.\n"
        "- Каждый вариант — 2-4 предложения, максимум один эмодзи на вариант.\n"
        "- Не спорь с клиентом, не оправдывайся агрессивно, не обещай невозможного.\n"
        "- В негативных ответах: признай проблему, предложи решение и оффер, позови в личку.\n"
        "- В позитивных: поблагодарись и позови вернуться. В вопросах: дай направление к записи.\n"
        "- Отвечай СТРОГО одним JSON-объектом без пояснений:\n"
        '{"type":"negative|positive|question|neutral","replies":["вариант1","вариант2","вариант3"]}'
    ) % (name, niche, offer)

def ai_generate(review, brand):
    if not API_KEY:
        return None
    body = json.dumps({
        "model": AI_MODEL,
        "messages": [
            {"role": "system", "content": system_prompt(brand)},
            {"role": "user", "content": "Отзыв клиента:\n" + review},
        ],
        "temperature": 0.8,
        "max_tokens": 800,
    }).encode("utf-8")
    req = urllib.request.Request(API_URL, data=body, headers={
        "Content-Type": "application/json",
        "Authorization": "Bearer " + API_KEY,
    })
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=AI_TIMEOUT) as r:
                resp = json.loads(r.read().decode("utf-8"))
            content = resp["choices"][0]["message"]["content"]
            m = content.find("{")
            n = content.rfind("}")
            if m == -1 or n == -1:
                return None
            obj = json.loads(content[m:n + 1])
            reps = [s.strip() for s in obj.get("replies", [])
                    if isinstance(s, str) and s.strip()]
            if not reps:
                return None
            return {"type": obj.get("type", "neutral"), "replies": reps[:3]}
        except urllib.error.HTTPError as e:
            if e.code == 429:
                time.sleep(8)
                continue
            print("ИИ API: HTTP", e.code)
            return None
        except Exception as e:
            print("ИИ API недоступен, работаем по шаблонам:", e)
            return None
    return None

# ====================== СБОРКА И ФОРМАТИРОВАНИЕ ======================
TYPE_LABEL = {"negative": "😠 Негативный отзыв",
              "positive": "😊 Позитивный отзыв",
              "question": "❓ Вопрос клиента",
              "neutral": "🙂 Нейтральный отзыв"}
TONE_LABELS = ["💛 Тёплый вариант", "💼 Деловой вариант", "🙂 Дружелюбный вариант"]

def generate(review, brand):
    res = ai_generate(review, brand)
    if res:
        res["engine"] = "ИИ"
        return res
    kind = classify(review)
    return {"type": kind, "replies": templates(kind, review, brand), "engine": "Шаблоны"}

def format_result(res):
    lines = ["%s — готовые ответы:" % TYPE_LABEL.get(res["type"], "Отзыв"), ""]
    for i, r in enumerate(res["replies"][:3]):
        tone = TONE_LABELS[i] if i < len(TONE_LABELS) else "Вариант %d" % (i + 1)
        lines.append(tone)
        lines.append(r)
        lines.append("")
    lines.append("Движок: %s • Скопируйте любой вариант или нажмите «Ещё»" % res["engine"])
    return "\n".join(lines)

# ============================ ОБРАБОТЧИКИ ============================
WELCOME = (
    "🌟 ОтзывОК — бот, который отвечает за вас на отзывы клиентов\n\n"
    "Что он делает: вы присылаете отзыв (или пересылаете из Яндекс.Карт / 2ГИС), "
    "а бот за 30 секунд готовит 3 готовых ответа: тёплый, деловой и дружелюбный.\n\n"
    "✨ Бесплатно — 3 генерации в день.\n"
    "⭐ Premium — безлимит за 150 Stars в месяц (кнопка /buy).\n\n"
    "Настроим голос вашего бренда за 3 шага — начнём!"
)

SETUP_STEPS = [
    ("name", "Шаг 1/3. Как называется ваш бизнес?"),
    ("niche", "Шаг 2/3. Какая у вас сфера? Ответьте цифрой:\n"
              "1 — салон красоты\n2 — клиника / стоматология\n"
              "3 — автосервис\n4 — кафе / ресторан\n5 — другое"),
    ("offer", "Шаг 3/3. Что предлагаем недовольному клиенту? Например: "
              "«Скидка 10% на следующий визит». Чтобы оставить стандартный "
              "вариант — отправьте минус (-)"),
]

def start_setup(u, cid):
    u["setup"] = "name"
    u["brand"] = {}
    save_data()
    send(cid, WELCOME + "\n\n" + SETUP_STEPS[0][1])

def handle_setup(u, cid, text):
    step = u.get("setup")
    if not step:
        return
    if step == "name":
        u["brand"]["name"] = text[:64]
        u["setup"] = "niche"
        send(cid, SETUP_STEPS[1][1])
    elif step == "niche":
        if text.strip() not in ("1", "2", "3", "4", "5"):
            send(cid, "Ответьте цифрой от 1 до 5 🙂")
            return
        u["brand"]["niche"] = int(text.strip())
        u["setup"] = "offer"
        send(cid, SETUP_STEPS[2][1])
    elif step == "offer":
        u["brand"]["offer"] = "" if text.strip() == "-" else text[:120]
        u["setup"] = None
        save_data()
        n = u["brand"].get("name", "ваш бизнес")
        off = u["brand"].get("offer") or DEFAULT_OFFER
        send(cid, "Готово! Голос бренда сохранён:\n"
                  "• Бизнес: %s\n• Оффер недовольным: %s\n\n"
                  "Теперь пришлите любой отзыв — например, гневный — и получите 3 готовых ответа." % (n, off))

def handle_review(u, cid, review, uid):
    if quota_left(u) <= 0:
        send(cid, "🚧 Бесплатный лимит на сегодня исчерпан (%d генерации).\n\n"
                  "⭐ Premium — безлимит и приоритетная генерация: нажмите /buy, "
                  "всего %d Stars в месяц." % (FREE_PER_DAY, STARS_PRICE))
        return
    if not API_KEY:
        send(cid, "⏳ Готовлю ответы...")
    res = generate(review, u.get("brand", {}))
    u["count"] = u.get("count", 0) + 1
    u["last_review"] = review[:2000]
    save_data()
    send(cid, format_result(res), kb_more())

def handle_limit(u, cid):
    left = quota_left(u)
    if premium_active(u):
        send(cid, "⭐ Premium активен до %s — безлимит!" % u.get("premium_until"))
    else:
        send(cid, "Осталось бесплатных генераций на сегодня: %d из %d.\nБезлимит: /buy" % (left, FREE_PER_DAY))

def handle_buy(cid):
    r = tg("sendInvoice", {
        "chat_id": cid,
        "title": "OtzivOK Premium — 1 месяц",
        "description": "Безлимитные генерации ответов на отзывы и приоритетная обработка",
        "payload": "premium_1m",
        "currency": "XTR",
        "prices": [{"label": "Premium на месяц", "amount": STARS_PRICE}],
    })
    if not r.get("ok"):
        send(cid, "Не удалось выставить счёт: %s\nНапишите /help — поможем." % r.get("description", "?"))

def handle_help(cid):
    send(cid, "Команды:\n/start — запуск и настройка\n/setup — настроить бренд заново\n"
              "/limit — остаток бесплатных генераций\n/buy — Premium (Stars)\n\n"
              "Просто пришлите отзыв текстом — бот ответит 3 готовыми вариантами.")

def handle_more(u, cid):
    if not u.get("last_review"):
        send(cid, "Сначала пришлите отзыв — потом нажимайте «Ещё» 🙂")
        return
    handle_review(u, cid, u["last_review"], cid)

def process_update(upd):
    if "message" in upd:
        m = upd["message"]
        if not m.get("from") or "chat" not in m:
            return
        cid = m["chat"]["id"]
        uid = m["from"]["id"]
        u = user(uid)
        text = (m.get("text") or "").strip()
        if not text:
            send(cid, "Пришлите, пожалуйста, отзыв текстом 🙂")
            return
        if text == "/start":
            start_setup(u, cid)
        elif text == "/setup":
            start_setup(u, cid)
        elif text == "/limit":
            handle_limit(u, cid)
        elif text == "/buy":
            handle_buy(cid)
        elif text == "/help":
            handle_help(cid)
        elif u.get("setup"):
            handle_setup(u, cid, text)
        elif text.lower() in ("ещё", "еще", "more"):
            handle_more(u, cid)
        else:
            handle_review(u, cid, text, uid)
    elif "callback_query" in upd:
        q = upd["callback_query"]
        data = q.get("data", "")
        cid = q["message"]["chat"]["id"]
        u = user(q["from"]["id"])
        tg("answerCallbackQuery", {"callback_query_id": q["id"]})
        if data == "more":
            handle_more(u, cid)
        elif data == "buy":
            handle_buy(cid)
    elif "pre_checkout_query" in upd:
        q = upd["pre_checkout_query"]
        tg("answerPreCheckoutQuery", {"pre_checkout_query_id": q["id"], "ok": True})
    elif "successful_payment" in upd.get("message", {}):
        m = upd["message"]
        u = user(m["from"]["id"])
        u["premium_until"] = (datetime.date.today() + datetime.timedelta(days=30)).isoformat()
        save_data()
        send(m["chat"]["id"], "⭐ Premium активирован до %s! Безлимит включён — спасибо!" % u["premium_until"])

# ============================ ГЛАВНЫЙ ЦИКЛ ============================
def main():
    if TOKEN == "PASTE_BOT_TOKEN_HERE" or ":" not in TOKEN:
        print("НЕТ ТОКЕНА: вставьте токен от @BotFather в переменную TOKEN")
        print("в начале файла (или задайте переменную окружения TELEGRAM_BOT_TOKEN).")
        return
    me = tg("getMe", timeout=15)
    if not me.get("ok"):
        if me.get("network"):
            print("ОШИБКА СЕТИ (getMe): нет доступа к api.telegram.org ->", me.get("description"))
            print("НЕ УДАЛОСЬ ПОДКЛЮЧИТЬСЯ К TELEGRAM.")
            print("1) Проверьте токен: он должен быть целиком вида 123456789:AA... без пробелов.")
            print("2) Проверьте, что https://api.telegram.org открывается в браузере;")
            print("   если нет — ваша сеть блокирует Telegram API, попробуйте другой Wi-Fi/VPN.")
            return
        print("TELEGRAM ОТВЕТИЛ ОШИБКОЙ:", me.get("description"))
        return
    print("Токен принят. Бот: @%s" % me["result"]["username"])
    print("ИИ-режим:", "включён (%s)" % AI_MODEL if API_KEY else "выключен (шаблонный движок)")
    load_data()
    offset = 0
    print("Бот запущен. Ctrl+C для остановки.")
    while True:
        r = tg("getUpdates", {"offset": offset, "timeout": 25}, timeout=35)
        if not r.get("ok"):
            d = str(r.get("description", ""))
            if "Conflict" in d:
                print("КОНФЛИКТ: этот бот уже запущен где-то ещё (второй терминал или хостинг).")
                print("Остановите все копии и оставьте только одну.")
                time.sleep(5)
            elif r.get("network"):
                print("Сеть недоступна, повтор через 5 секунд...")
                time.sleep(5)
            else:
                print("getUpdates ошибка:", d or r)
                time.sleep(3)
            continue
        for upd in r.get("result", []):
            offset = upd["update_id"] + 1
            try:
                process_update(upd)
            except Exception as e:
                print("Ошибка обработки:", e)
            save_data()

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("Остановлено пользователем.")
