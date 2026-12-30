import pytest
from helpers import raw

from vestnik.pipeline import ads, dedup, forbidden, junk, locality, topics
from vestnik.pipeline.clean import clean
from vestnik.pipeline.engine import Context, SourceRules, process
from vestnik.pipeline.text import normalize, sentences, text_hash


def run(text, **kw):
    ctx = Context(source=SourceRules(platform="vk", ext_id="-5"), **kw)
    return process(raw(text), ctx)


NEVER = [
    "Расскажите про Катю Иванову",
    "расскажите про девочку из 9б",
    "Анон. Расскажите пожалуйста про парня из 10 класса, зовут Дима",
    "Кто такой Дима на белой приоре?",
    "кто такая эта рыженькая из шестой школы",
    "Занята ли Аня с почты?",
    "есть ли у Маши парень",
    "Что можете сказать про эту девушку?",
    "Скиньте вк этой девушки",
    "Кто знает этого пацана?",
    "как зовут? как ее найти",
    "Самая красивая девочка в школе?",
    "с кем встречается Лена",
    "Понравилась девушка в магазине, отзовись",
    "Ученица 8 класса Мария Петрова живёт на Садовой",
    "Мой сын Пётр Сидоров, 9 лет",
    "Приглашаю на интим",
    "Найду и убью",
    "эта тварь из третьего дома опять орёт",
    "Девочки, эскорт, высокая оплата",
]


@pytest.mark.parametrize("text", NEVER)
def test_private_people_and_children_never_pass(text):
    d = run(text)
    assert d.status == "forbidden"
    assert d.text == "" and d.norm_text == ""  # остаётся только хеш
    assert d.text_hash


@pytest.mark.parametrize(
    "text",
    [
        "Расскажите про новую мойку",
        "Занят ли каток сегодня?",
        "Посоветуйте мастера по стиральным машинам",
        "Кто знает, когда включат воду?",
        "Расскажите о проекте «Комфортная среда» в Маслянино",
        "Потерялась корова, рыжая, ищем третий день",
        "Дети приглашаются на новогоднюю ёлку в Дом культуры",
    ],
)
def test_ordinary_questions_are_not_gossip(text):
    assert not forbidden.check(text).never


@pytest.mark.parametrize(
    "text,reason",
    [
        ("На трассе произошло ДТП, водитель погиб", "погибшие"),
        ("Пропал мужчина, 45 лет, был одет в синюю куртку", "пропавшие"),
        ("Осторожно, мошенник обманул пенсионерку в Маслянино", "обвинения"),
        ("В Маслянино вспышка гриппа, закрыты классы", "болезни"),
        ("Депутат встретится с избирателями в Елбани", "политика"),
        ("Собираем деньги на лечение, перевод на карту 2200 0000 0000 0000", "болезни|сбор"),
    ],
)
def test_sensitive_goes_to_human_only(text, reason):
    import re

    d = run(text)
    assert d.status == "review"
    assert re.search(reason, " ".join(d.reasons))


@pytest.mark.parametrize(
    "text",
    [
        "Маникюр, наращивание ресниц! Запись в личку, скидка 20% на первое посещение",
        "Такси Маслянино круглосуточно, межгород, звоните",
        "Натяжные потолки под ключ, бесплатный замер, гарантия качества, пенсионерам скидка",
        "Грузоперевозки, газель, грузчики. Недорого. Работаем без выходных",
        "Новое поступление обуви! Ждём вас по адресу Ленина, 1. Большой выбор, низкие цены",
        "Разыгрываем сертификат! Условия: подпишись, поставь лайк и сделай репост",
        "Заработок на дому без вложений, доход от 5000 в день",
        "Займ до зарплаты за 5 минут, одобрим всем",
        "Акция! Промокод МАСЛО на первый заказ, переходи по ссылке clck.ru/abc",
        "Пластиковые окна, рассрочка, выезд замерщика бесплатно. Звоните!",
        "На правах рекламы. Мебель на заказ",
        "Накрутка подписчиков дёшево",
    ],
)
def test_unmarked_ads_are_rejected(text):
    d = run(text)
    assert (d.status, d.stage) == ("rejected", "реклама"), d


@pytest.mark.parametrize(
    "text,topic",
    [
        ("Продам детскую коляску, состояние хорошее, 3000 руб. Тел. 8 900 000-00-00", "market"),
        ("Продаю дрова берёзовые, колотые, остались с прошлого года, самовывоз", "market"),
        ("Отдам котят в добрые руки, к лотку приучены", "market"),
        ("Посоветуйте, где сделать маникюр в Маслянино?", "qa"),
        ("Подскажите, кто ремонтирует стиральные машины?", "qa"),
        ("Продам однокомнатную квартиру в центре, 32 кв.м, второй этаж", "housing"),
        ("Сниму дом в Маслянино на длительный срок, семья без животных", "housing"),
        ("В Маслянинскую ЦРБ требуется медсестра, оклад от 40000, соцпакет", "jobs"),
        ("Завтра с 10:00 до 16:00 в Маслянино отключение электроэнергии по улице Ленина", "utilities"),
        ("Еду в Новосибирск завтра утром, возьму двух пассажиров", "rides"),
        ("Найдены ключи возле автовокзала, вернём владельцу", "lostfound"),
        ("В Доме культуры состоится концерт, начало в 18:00, вход свободный", "events"),
        ("Штормовое предупреждение: в Маслянинском округе ожидается усиление ветра до 25 м/с", "urgent"),
        ("Администрация Маслянинского округа сообщает: завершён ремонт моста через Бердь", "news"),
    ],
)
def test_normal_posts_pass_to_right_topic(text, topic):
    d = run(text)
    assert d.status == "ok", d
    assert d.topic == topic, d


def test_marked_ad_and_labels():
    ctx = Context(source=SourceRules())
    assert process(raw("Обычный текст про дорогу в Маслянино", is_ad=True), ctx).stage == "реклама"
    text = "Такси Маслянино круглосуточно, межгород, звоните"
    freed = run(text, labelled=lambda h: False)
    assert freed.status != "rejected" and freed.ad_score == 0
    assert run("Уборка снега в Маслянино идёт по графику", labelled=lambda h: True).stage == "реклама"


def test_learning_shifts_score():
    text = "Свежий мёд с пасеки, вкусный и полезный, пишите"
    base = ads.judge(text).score
    assert ads.judge(text, learned={p: 10 for p in ads.phrases(text)}).score == base + 30


# --- чистка и мусор ---


def test_clean_removes_tails_hashtags_and_garlands():
    text = "🔥🔥🔥Открыли мост в Елбани🎉🎉\n\nПодробности завтра.\n\n👉 Подписывайтесь на наш канал https://t.me/chan\n#маслянино #новости\nПредложить новость"
    assert clean(text, ("tg", "chan")) == "Открыли мост в Елбани\n\nПодробности завтра."


def test_clean_keeps_site_links_and_inner_hashtag():
    assert (
        clean("Запись на https://gosuslugi.ru в #Маслянино") == "Запись на https://gosuslugi.ru в Маслянино"
    )


@pytest.mark.parametrize(
    "text",
    [
        "Доброе утро, Маслянино! Хорошего дня",
        "Гороскоп на завтра: Овен будет счастлив",
        "🌞🌞🌞",
        "",
        "Как прошли ваши выходные, друзья?",
        "Ура всем",
    ],
)
def test_junk(text):
    d = run(text)
    assert (d.status, d.stage) == ("rejected", "мусор"), d


def test_stop_words():
    assert junk.has_stop_word("Продам гараж", ["гараж"]) == "гараж"
    assert junk.has_stop_word("Гаражный кооператив", ["гараж"]) == ""
    assert junk.has_stop_word("Гаражный кооператив", ["гараж*"])


# --- местность ---


@pytest.mark.parametrize(
    "text",
    [
        "в Маслянине открыли мост",
        "маслянинцы победили",
        "дорога на Елбань",
        "в Большом Изыраке",
        "на Юрманке открыт сезон",
    ],
)
def test_local_forms(text):
    assert locality.check(text, source_is_local=False)[0]


@pytest.mark.parametrize(
    "text",
    [
        "масляный фильтр",
        "Масленица пришла",
        "маслянистая кожа",
        "Дубровка, Искитимский район",
        "В Искитиме открыли парк",
    ],
)
def test_not_local(text):
    assert not locality.check(text, source_is_local=False)[0]


def test_foreign_news_from_local_source():
    # местный источник пишет о соседях: решает модератор
    assert process(raw("В Бердске открыли новый каток на площади"), Context()).status == "review"
    assert (
        process(raw("В Бердске открыли новый каток"), Context(source=SourceRules(is_local=False))).stage
        == "местность"
    )
    assert locality.check("Еду в Бердск, возьму попутчиков", True) == (True, "")
    ctx = Context(source=SourceRules())
    assert process(raw("Смешное видео про котов и собак", is_repost=True), ctx).stage == "местность"


# --- дубли ---


def known(i, text, img=""):
    return dedup.Known(i, text_hash(text), normalize(text), img)


def dup(text, *ks, img=""):
    return dedup.find_duplicate(text_hash(text), normalize(text), img, list(ks))


def test_duplicates():
    text = "Завтра с 10 до 16 часов не будет воды на улице Ленина, запаситесь заранее"
    assert dup("❗️" + text.upper() + " #вода", known(1, text)) == 1
    assert dup("Внимание! " + text, known(1, text)) == 1
    assert (
        dup(text.replace("10", "9").replace("16", "15"), known(1, text)) is None
    )  # другие часы — другая новость
    assert dup("Продам велосипед", known(1, text)) is None


def test_same_picture_needs_similar_text():
    img = "ffff0000ffff0000"
    assert dup("Концерт в ДК в субботу вечером", known(1, "Концерт в ДК, суббота, вечер", img), img=img) == 1
    assert (
        dup("Отдам щенков в добрые руки, привиты", known(1, "Продаётся дом с участком и баней", img), img=img)
        is None
    )


def test_sentences_respect_abbreviations():
    assert sentences("Адрес: ул. Ленина, д. 5. Начало в 18:00. Ждём!") == [
        "Адрес: ул. Ленина, д. 5.",
        "Начало в 18:00.",
        "Ждём!",
    ]


def test_extra_keywords_from_panel():
    c = topics.choose("Лыжня на Юрманке открыта, подъёмник работает", {"own5": ["подъемник"]})
    assert c.key in ("own5", "events")


def test_private_contacts_hidden():
    d = run("Дома у Семёна течёт крыша, его телефон 8 900 000 00 00, кв. 5, Маслянино")
    assert "900" not in d.text and "кв" not in d.text
    assert d.status == "review"
