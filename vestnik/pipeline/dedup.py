"""Дубли: точный хеш, похожесть текста, перцептивный хеш картинки."""

import io
import re
from dataclasses import dataclass

import imagehash
from PIL import Image
from rapidfuzz import fuzz


@dataclass(slots=True)
class Known:
    """Уже виденный пост в окне поиска дублей."""

    id: int
    text_hash: str
    norm_text: str
    image_hash: str = ""


def image_hash(data: bytes) -> str:
    try:
        with Image.open(io.BytesIO(data)) as img:
            if img.width * img.height > 50_000_000:
                return ""
            return str(imagehash.phash(img.convert("RGB")))
    except (OSError, ValueError, Image.DecompressionBombError):
        return ""


def _distance(a: str, b: str) -> int:
    return bin(int(a, 16) ^ int(b, 16)).count("1") if a and b and len(a) == len(b) else 64


def _different_facts(a: str, b: str) -> bool:
    """«Отключение 12 января» и «отключение 15 января» — разные новости при почти одинаковом тексте."""
    na, nb = set(re.findall(r"\d+", a)), set(re.findall(r"\d+", b))
    return bool(na - nb and nb - na)


def similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    score = fuzz.token_sort_ratio(a, b)
    short, long_ = sorted((a, b), key=len)
    if len(short) >= 120 and len(long_) < len(short) * 4:
        # один паблик добавил вступление или обрезал конец
        score = max(score, fuzz.partial_ratio(short, long_) - 5)
    return score


def find_duplicate(
    text_hash: str, norm_text: str, img: str, known: list[Known], threshold: int = 88
) -> int | None:
    best: tuple[float, int] | None = None
    for k in known:
        if text_hash and text_hash == k.text_hash:
            return k.id
        same_image = _distance(img, k.image_hash) <= 6
        if _different_facts(norm_text, k.norm_text):
            continue
        score = similarity(norm_text, k.norm_text)
        both_short = len(norm_text) < 40 and len(k.norm_text) < 40
        if score >= threshold or (
            same_image and (score >= 60 or (both_short and score >= 40) or not (norm_text and k.norm_text))
        ):
            if best is None or score > best[0]:
                best = (score, k.id)
    return best[1] if best else None
