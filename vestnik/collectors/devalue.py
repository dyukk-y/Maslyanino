"""Распаковка данных SvelteKit (`__data.json`).

Все значения лежат в одном массиве, а поля объектов и элементы списков хранят номера
элементов этого массива. Отрицательные номера — особые значения.
"""

import json
from datetime import datetime
from typing import Any

SPECIAL = {-1: None, -2: None, -3: float("nan"), -4: float("inf"), -5: float("-inf"), -6: -0.0}


def unflatten(values: list) -> Any:
    done: dict[int, Any] = {}

    def get(i: Any) -> Any:
        if isinstance(i, bool) or not isinstance(i, int):
            raise ValueError(f"вместо номера элемента пришло {i!r}")
        if i < 0:
            if i not in SPECIAL:
                raise ValueError(f"неизвестное особое значение {i}")
            return SPECIAL[i]
        if i in done:
            return done[i]
        value = values[i]
        if isinstance(value, dict):
            done[i] = obj = {}  # запоминаем до обхода: ссылки бывают круговыми
            for k, v in value.items():
                obj[k] = get(v)
        elif isinstance(value, list):
            if value and isinstance(value[0], str):
                done[i] = typed(value)
            else:
                done[i] = arr = []
                arr.extend(get(v) for v in value)
        else:
            done[i] = value
        return done[i]

    def typed(value: list) -> Any:
        tag, *rest = value
        if tag == "Date":
            return datetime.fromisoformat(rest[0]) if rest and rest[0] else None
        if tag == "Set":
            return [get(v) for v in rest]
        if tag == "Map":
            return {get(k): get(v) for k, v in zip(rest[::2], rest[1::2], strict=True)}
        if tag == "BigInt":
            return int(rest[0])
        if tag in ("null", "Object"):
            pairs = rest if tag == "null" else rest[1:]
            return {k: get(v) for k, v in zip(pairs[::2], pairs[1::2], strict=False)}
        return get(rest[0]) if rest and isinstance(rest[0], int) else (rest[0] if rest else None)

    if not isinstance(values, list) or not values:
        raise ValueError("пустой массив данных")
    return get(0)


def parse_data_json(text: str) -> list[Any]:
    """Данные всех узлов страницы. Бросает ValueError, если это не формат SvelteKit."""
    first, _, _rest = text.strip().partition("\n")  # дальше построчно идут отложенные куски
    page = json.loads(first)
    if not isinstance(page, dict) or not isinstance(page.get("nodes"), list):
        raise ValueError("нет списка nodes")
    out = []
    for node in page["nodes"]:
        if isinstance(node, dict) and node.get("type") == "data":
            out.append(unflatten(node["data"]))
    return out
