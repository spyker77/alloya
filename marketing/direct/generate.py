import csv
from pathlib import Path

BASE = "https://alloya.ru"
UTM = "utm_source=yandex&utm_medium=cpc&utm_campaign={cmp}&utm_content={grp}&utm_term={{keyword}}"

SITELINK_TITLES = ["Цены", "Платформа", "Партнёрам", "Контакты"]
SITELINK_URLS = [f"{BASE}/pricing", f"{BASE}/platform", f"{BASE}/partners", f"{BASE}/contacts"]
CALLOUTS = ["60 минут бесплатно", "Без карты", "152-ФЗ, серверы в РФ", "Перевод на человека", "Свой номер остаётся"]

LANDING_MISSED = f"{BASE}/solutions/missed-calls"
LANDING_REMINDER = f"{BASE}/assistants/reminder"
LANDING_CONFIRM = f"{BASE}/assistants/confirmation"


def ad(h1: str, h2: str, text: str) -> dict:
    return {"h1": h1, "h2": h2, "text": text}


CAMPAIGNS = [
    {
        "name": "Поиск — ИИ для звонков",
        "groups": [
            {
                "name": "ИИ для звонков",
                "landing": LANDING_MISSED,
                "display": "ИИ-для-звонков",
                "phrases": [
                    "ии для звонков",
                    "ии агент для звонков",
                    "ии для приема звонков",
                    "ии для ответа на звонки",
                    "ии администратор для звонков",
                    "ии ассистент для звонков",
                    "ии оператор для звонков",
                    "нейросеть для звонков -видео",
                ],
                "minus": "-видео -скачать -бесплатно",
                "ads": [
                    ad(
                        "ИИ-администратор для звонков",
                        "Отвечает 24/7 по вашей базе",
                        "Берёт трубку, когда вы не можете. Расшифровка в Telegram. 60 минут бесплатно.",
                    ),
                    ad(
                        "ИИ отвечает на звонки 24/7",
                        "Ни один клиент не потерян",
                        "Ответы по вашим ценам и правилам. Заявка сразу в Telegram. Без карты.",
                    ),
                ],
            },
            {
                "name": "ИИ-автоответчик",
                "landing": LANDING_MISSED,
                "display": "ИИ-автоответчик",
                "phrases": ["ии автоответчик", "умный автоответчик для бизнеса", "автоответчик для бизнеса"],
                "minus": "-андроид -айфон -телефон -как -отключить",
                "ads": [
                    ad(
                        "Умный автоответчик с ИИ",
                        "Не просто запись — диалог",
                        "Отвечает на вопросы, собирает заявку, шлёт расшифровку. 60 минут бесплатно.",
                    ),
                    ad(
                        "ИИ-автоответчик для бизнеса",
                        "Каждый звонок отвечен",
                        "Пропущенный звонок — потерянный клиент. ИИ берёт трубку за вас. Без карты.",
                    ),
                ],
            },
        ],
    },
    {
        "name": "Поиск — Обзвон своим клиентам",
        "groups": [
            {
                "name": "Автообзвон",
                "landing": LANDING_CONFIRM,
                "display": "автообзвон",
                "phrases": [
                    "автообзвон клиентов",
                    "автообзвон роботом",
                    "сервис автообзвона",
                    "автообзвон клиентов по готовой базе",
                    "система автообзвона",
                ],
                "minus": "-должников -бесплатно -скачать",
                "ads": [
                    ad(
                        "Автообзвон клиентов с ИИ",
                        "Живой диалог, не запись",
                        "Подтверждения и напоминания вашим клиентам. Отчёт по каждому звонку.",
                    ),
                    ad(
                        "Обзвон клиентов голосовым ИИ",
                        "Запуск за 5 минут",
                        "Загрузите базу — ИИ обзвонит и поговорит. Расшифровка каждого звонка. Бесплатно.",
                    ),
                ],
            },
            {
                "name": "Напоминания о записи",
                "landing": LANDING_REMINDER,
                "display": "напоминания",
                "phrases": [
                    "напоминание о записи клиентам",
                    "обзвон с напоминанием о записи",
                    "подтверждение записи обзвон",
                ],
                "minus": "",
                "ads": [
                    ad(
                        "ИИ напоминает о записи голосом",
                        "Меньше неявок — больше выручки",
                        "Звонит вашим клиентам, подтверждает или переносит запись. 60 минут бесплатно.",
                    ),
                    ad(
                        "Подтверждение записи звонком",
                        "ИИ обзвонит ваших клиентов",
                        "Напомнит о визите и передаст ответ вам в Telegram. Настройка за 5 минут.",
                    ),
                ],
            },
        ],
    },
    {
        "name": "Поиск — Конквест",
        "groups": [
            {
                "name": "Звонобот",
                "landing": LANDING_MISSED,
                "display": "ИИ-для-звонков",
                "phrases": ["звонобот"],
                "minus": "-личный -кабинет -вход -кз -промокод -отзывы",
                "ads": [
                    ad(
                        "Ищете звонобот? Есть умнее",
                        "ИИ-диалог, не робот по скрипту",
                        "Живой разговор вместо сценария: отвечает и шлёт расшифровку. 60 мин бесплатно.",
                    ),
                ],
            },
            {
                "name": "Tomoru",
                "landing": LANDING_MISSED,
                "display": "ИИ-для-звонков",
                "phrases": ["tomoru робот", "tomoru отзывы", "томору робот"],
                "minus": "-sakura -hi -аниме -манга",
                "ads": [
                    ad(
                        "Альтернатива Tomoru для SMB",
                        "Запуск за 5 минут, сам",
                        "Без менеджеров и внедрения: создали ассистента — он отвечает. 60 мин бесплатно.",
                    ),
                ],
            },
        ],
    },
    {
        "name": "Поиск — Голосовой робот (точные)",
        "groups": [
            {
                "name": "Голосовой робот B2B",
                "landing": LANDING_MISSED,
                "display": "ИИ-для-звонков",
                "phrases": [
                    "голосовой робот для бизнеса",
                    "голосовой робот для обзвона",
                    "голосовой робот для обзвона клиентов",
                    "голосовой бот для бизнеса",
                    "голосовой робот цена",
                    "услуга голосовой робот",
                    "заказать голосового робота",
                    "платформа голосовых роботов",
                    "голосовой робот входящие звонки",
                ],
                "minus": "-пылесос -xiaomi -игрушка -прошивка -скачать -управление -пакет -собака",
                "ads": [
                    ad(
                        "Голосовой робот нового типа",
                        "ИИ-диалог по вашей базе",
                        "Не скрипт, а разговор: отвечает на входящие 24/7 и шлёт расшифровку. Бесплатно.",
                    ),
                    ad(
                        "Голосовой бот для бизнеса",
                        "Входящие и обзвон своим",
                        "Отвечает клиентам по вашим ценам и правилам. Запуск за 5 минут. Без карты.",
                    ),
                ],
            },
        ],
    },
]

CAMPAIGN_MINUS = (
    "скачать, бесплатно навсегда, вакансия, работа, оператор, резюме, приложение, андроид, айфон, "
    "как отключить, мтс, мегафон, билайн, реферат, что это, своими руками, пылесос, игрушка"
)

LIMITS = {"h1": 56, "h2": 30, "text": 81, "display": 20, "callout": 25, "sitelink": 30}


def validate() -> None:
    for value in CALLOUTS:
        assert len(value) <= LIMITS["callout"], f"уточнение >25: {value!r} ({len(value)})"
    for value in SITELINK_TITLES:
        assert len(value) <= LIMITS["sitelink"], f"быстрая ссылка >30: {value!r}"
    for cmp_ in CAMPAIGNS:
        for grp in cmp_["groups"]:
            assert len(grp["display"]) <= LIMITS["display"], f"отобр. ссылка >20: {grp['display']!r}"
            for a in grp["ads"]:
                for field in ("h1", "h2", "text"):
                    assert len(a[field]) <= LIMITS[field], (
                        f"{cmp_['name']} / {grp['name']}: {field} = {len(a[field])} > {LIMITS[field]}: {a[field]!r}"
                    )


def main() -> None:
    validate()
    out = Path(__file__).parent / "campaigns.csv"
    with out.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(
            [
                "Кампания",
                "Группа",
                "Фраза (с минус-словами)",
                "Заголовок 1",
                "Заголовок 2",
                "Текст",
                "Ссылка",
                "Отображаемая ссылка",
                "Быстрые ссылки",
                "Адреса быстрых ссылок",
                "Уточнения",
            ]
        )
        for cmp_ in CAMPAIGNS:
            for grp in cmp_["groups"]:
                url = f"{grp['landing']}?{UTM.format(cmp=cmp_['name'].replace(' ', '_'), grp=grp['name'].replace(' ', '_'))}"
                rows = max(len(grp["phrases"]), len(grp["ads"]))
                for i in range(rows):
                    phrase = grp["phrases"][i] if i < len(grp["phrases"]) else ""
                    if phrase and grp["minus"]:
                        phrase = f"{phrase} {grp['minus']}"
                    a = grp["ads"][i] if i < len(grp["ads"]) else {"h1": "", "h2": "", "text": ""}
                    w.writerow(
                        [
                            cmp_["name"],
                            grp["name"],
                            phrase,
                            a["h1"],
                            a["h2"],
                            a["text"],
                            url if (phrase or a["h1"]) else "",
                            grp["display"],
                            "||".join(SITELINK_TITLES),
                            "||".join(SITELINK_URLS),
                            "||".join(CALLOUTS),
                        ]
                    )
    phrase_count = sum(len(g["phrases"]) for c in CAMPAIGNS for g in c["groups"])
    ad_count = sum(len(g["ads"]) for c in CAMPAIGNS for g in c["groups"])
    print(f"OK: {out.name} — {len(CAMPAIGNS)} кампании, {phrase_count} фраз, {ad_count} объявлений, лимиты соблюдены")
    print(f"Минус-слова на все кампании (вставить в настройки каждой):\n{CAMPAIGN_MINUS}")


if __name__ == "__main__":
    main()
