"""Ни один пост не должен подвесить бота: процесс один, а шаблон Python посреди работы не прервать."""

import subprocess
import sys

import pytest

PIECES = {
    "гирлянда": "🕊️",
    "гирлянда с пробелами": "🎹 ",
    "разные знаки": "🥁🎹🎺❗️➡️",
    "пробелы": " ",
    "строки": " \n",
    "одно слово": "слово ",
    "без пробелов": "а",
    "латиница": "a",
    "цифры": "8 383 ",
    "цена": "100 руб ",
    "рассказ": "расскажите про ",
    "ник": "@nick ",
    "имена": "Иван Полевой ",
    "хештеги": "#тег ",
    "ссылка": "https://t.me/a/1 ",
    "знаки": "?! ",
    "тире": "- ",
    "розыгрыш": "розыгрыш подпишись ",
    "дрова": "дрова ",
    "кавычки": "«а» ",
}
RUN = """
import sys, time
sys.path.insert(0, "tests")
from helpers import raw
from vestnik.pipeline.engine import Context, process
from vestnik.publisher.render import compose, render
text = sys.argv[1] * int(sys.argv[2])
for t in (text, "Новость. " + text, text + " конец?", "Новость " + text + " конец"):
    process(raw(t), Context())
    render(*compose(t), [])
"""


@pytest.mark.parametrize("name", PIECES)
def test_nasty_text_does_not_hang(name):
    piece = PIECES[name]
    # отдельный процесс, потому что зависший шаблон изнутри не остановить
    subprocess.run([sys.executable, "-c", RUN, piece, str(4000 // len(piece))], check=True, timeout=20)
