"""Ошибки, найденные на настоящих постах. Тексты переписаны, имена выдуманы."""

import pytest
from helpers import raw

from vestnik.pipeline import ads, forbidden
from vestnik.pipeline.engine import Context, SourceRules, process
from vestnik.pipeline.topics import choose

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
