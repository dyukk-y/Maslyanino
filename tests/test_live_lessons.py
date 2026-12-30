"""Ошибки, найденные на настоящих постах. Тексты переписаны, имена выдуманы."""

import pytest
from helpers import raw, setup

from vestnik.db.models import Post, PostStatus
from vestnik.pipeline import ads, forbidden
from vestnik.pipeline.engine import Context, SourceRules, process
from vestnik.pipeline.topics import choose
from vestnik.services import intake

PAD = " Подробности на сайте администрации Маслянинского округа." * 6


@pytest.mark.parametrize(
    "text",
    [
        "ИДЁТ НАБОР, НУЖНЫ ЛЮДИ ДЛЯ РАБОТЫ. ДОХОД ОТ 70 000 РУБЛЕЙ В НЕДЕЛЮ",
        "Работа с 11 лет, наличие смартфона, всё зависит от тебя",
        "Приглашаю в колесо удачи! VPN на месяц и другие награды",
        "Вечером букет, в обед пицца: первые 30 дней подписка бесплатная, доставка стоит 0 рублей",
        "Одежда и обувь для школы в продаже! Разные модели, цены от 100 рублей, пишите в личку",
        "Прогулка на лыжах удалась. Реклама. ООО «Снег», ИНН 5400000000",
    ],
)
def test_ads_from_real_life_do_not_pass(text):
    assert process(raw(text), Context()).status in ("rejected", "review")


@pytest.mark.parametrize(
    "text",
    [
        "Прокуратура помогла пенсионерке сохранить квартиру. Мошенники уговорили её взять деньги под залог жилья.",
        "Шаг до тюрьмы: вам предлагают лёгкие деньги за поджог. Это ловушка, а поджог — преступление. МВД.",
        "Жильцов общежития затопило, натяжной потолок обвалился, воду откачивали всю ночь.",
        "Губернатор вручил ключи от машин врачам, такси для пациентов из сёл теперь не нужно.",
    ],
)
def test_news_with_ad_words_reaches_a_person(text):
    assert process(raw(text + PAD), Context()).status in ("ok", "review")


def test_official_meeting_is_not_intimacy():
    text = "Совещание стало площадкой для встречи руководителей и специалистов округа"
    assert not forbidden.check(text).never
    assert forbidden.check("Девушка ищет мужчину для встреч").never == "интим"


def test_children_in_achievements_go_to_a_person():
    text = "Ученик школы № 4 Иван Полевой стал одним из лучших участников олимпиады"
    assert forbidden.check(text).manual == "имена детей"
    assert forbidden.check("Ученик 4 школы Иван Полевой опять прогулял").never


@pytest.mark.parametrize(
    "text,topic",
    [
        ("Отопление и горячую воду отключат на улице Садовой сегодня с 10 до 15", "utilities"),
        ("Электрички будут ходить чаще в каникулы: опубликовано расписание поездов", "rides"),
        ("Никто не терял кошечку? Бегает у школы", "lostfound"),
        ("Нашёл банковскую карту возле остановки, отзовитесь", "lostfound"),
    ],
)
def test_topics_from_real_life(text, topic):
    assert choose(text).key == topic


def test_cancelled_alarm_is_not_urgent():
    assert choose("В округе отменили режим повышенной готовности").key != "urgent"


def test_regional_repost_goes_to_a_person_only_from_local_source():
    text = "В Новосибирской области путёвки в лагерь теперь оформляют в электронном виде"
    assert process(raw(text, is_repost=True), Context()).status == "review"
    other = Context(source=SourceRules(is_local=False))
    assert process(raw(text, is_repost=True), other).status == "rejected"


def test_warning_words_do_not_whitewash_scam():
    text = "Без вложений! Мы не мошенники, доход от 50 000 рублей в неделю. " + "Пиши в личку. " * 20
    assert ads.judge(text).score >= 70


def test_link_to_another_channel_adds_ad_points():
    text = "Новости округа читайте тут https://t.me/other_channel"
    alien = process(raw(text), Context())
    assert "ссылка на другой канал +15" in ads.judge(text, other_channels=1).reasons and alien.ad_score >= 15
    own = process(raw(text, platform="tg", source="other_channel"), Context())
    assert own.ad_score < alien.ad_score


async def test_old_post_raised_again(db):
    """Через неделю окно дублей закрыто, но поднятая старая запись всё равно не выходит."""
    sid = setup(db)
    text = "В Маслянино открыли каток у Дома культуры, вход свободный"
    await intake.take(db, sid, [raw(text, hours_ago=24 * 10)], False)
    await intake.take(db, sid, [raw(text)], False)
    with db.session() as s:
        last = s.query(Post).order_by(Post.id.desc()).first()
        assert last.status == PostStatus.REJECTED and "повторно поднятая" in last.reasons[0]


async def test_same_text_after_three_days_is_a_duplicate(db):
    sid = setup(db)
    text = "В Маслянино открыли каток у Дома культуры, вход свободный"
    await intake.take(db, sid, [raw(text, hours_ago=24 * 3)], False)
    await intake.take(db, sid, [raw(text)], False)
    with db.session() as s:
        last = s.query(Post).order_by(Post.id.desc()).first()
        assert last.status == PostStatus.DUPLICATE and last.duplicate_of


def test_urgent_leaves_own_topic_only_by_switch():
    text = "Экстренное предупреждение: в Маслянино ожидается паводок, угроза подтопления"
    for switch, topic in ((True, "urgent"), (False, "own1")):
        source = SourceRules(topic_key="own1", urgent_to_mixed=switch)
        assert process(raw(text), Context(source=source)).topic == topic
