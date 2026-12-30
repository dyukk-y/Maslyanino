"""Чистка текста: хвосты паблика, лишние хештеги, ссылки на себя, гирлянды эмодзи."""

import re

from vestnik.collectors.links import parse_link
from vestnik.pipeline.text import EMOJI, HASHTAG, URL, low

EMOJI_EDGE = EMOJI.pattern[:-2] + r"\s]"

# строка целиком — призыв паблика, а не новость
TAIL_LINE = re.compile(
    r"подпи(?:сывай|шись|шитесь|саться|ска)|предложи(?:ть|те)? (?:нам )?(?:свою )?новост|прислать новост|присылайте (?:свои )?(?:новост|фото|видео)"
    r"|(?:став(?:ь|ьте)|жми(?:те)?) (?:лайк|класс|сердечк|палец)|делай(?:те)? репост|сделай(?:те)? репост|поделись с друзьями|поделитесь (?:записью|с друзьями)"
    r"|вступай(?:те)? в (?:нашу )?групп|наш(?:а)? (?:канал|группа|чат|телеграм|тг|макс|max|вк)\b|мы в (?:telegram|телеграм|тг|макс|max|вк|вконтакте|одноклассник|соцсет)"
    r"|наш (?:telegram|телеграм)|включ(?:и|ите) уведомлени|анонимно (?:в )?(?:лс|сообщени)|разместить (?:объявлени|рекламу)|по вопросам рекламы|читайте (?:нас|также)"
    r"|не забудьте подписаться|будьте в курсе (?:всех )?(?:новостей|событий)|источник:|^фото:|^видео:|^#?анон(?:имно)?$|^репост$"
)
KEYCAP = re.compile("([0-9])\ufe0f?\u20e3")
# один набор знаков, а не «(эмодзи+ пробелы*)+»: на гирлянде из 20 знаков такой шаблон зависал насмерть
EDGES = re.compile(rf"^{EMOJI_EDGE}+|{EMOJI_EDGE}+$")
MAX_TAIL = 140


def _is_tail(line: str) -> bool:
    text = low(EMOJI.sub("", line)).strip(" \t-—–|•·.!:")
    if not text:
        return True
    return len(text) <= MAX_TAIL and bool(TAIL_LINE.search(text))


def _emoji(text: str) -> str:
    """Одиночный знак внутри строки оставляем, гирлянды и украшения по краям убираем."""
    text = KEYCAP.sub(r"\1. ", text)
    text = EDGES.sub("", text)
    return EMOJI.sub(lambda m: m[0] if len(m[0].replace("\ufe0f", "")) == 1 else " ", text)


def clean(text: str, own: tuple[str, str] | None = None) -> str:
    """`own` — (площадка, ID) самого источника: ссылки на него выбрасываем."""
    text = text.replace("\r", "").replace("\xa0", " ").replace("\u200b", "")

    def url(m: re.Match) -> str:
        link = parse_link(m[0])
        return "" if link and (own is None or link == own or link[0] in ("tg", "max")) else m[0]

    lines = []
    for line in text.split("\n"):
        if _is_tail(line):
            lines.append("")
            continue
        line = URL.sub(url, line)
        # строка из одних хештегов уходит целиком, хештег внутри фразы становится словом
        line = (
            ""
            if not HASHTAG.sub("", line).strip(" .,|")
            else HASHTAG.sub(lambda m: m[0][1:].split("@")[0].replace("_", " "), line)
        )
        line = _emoji(line)
        lines.append(re.sub(r"[ \t]{2,}", " ", line).strip())
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    text = re.sub(r"([!?])\1{1,}", r"\1", text)
    return re.sub(r"\s+([,.!?])", r"\1", text)
