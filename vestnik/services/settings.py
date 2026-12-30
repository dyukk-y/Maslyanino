"""Настройки, которые владелец меняет из панели. Хранятся в таблице settings, здесь — значения по умолчанию."""

from sqlalchemy.orm import Session

from vestnik.db.models import Setting

MODES = ("dry_run", "review", "auto")

DEFAULTS: dict[str, object] = {
    "mode": "dry_run",
    "stopped": False,  # стоп-кран
    "group_id": 0,  # 0 — брать GROUP_ID из .env
    "post_interval_min": 10,
    "night_from": 23,
    "night_to": 7,
    "first_import_limit": 3,
    "fresh_hours": 48,  # старше — не публикуем, только в поиск
    "ad_reject_score": 60,
    "ad_review_score": 30,
    "topic_min_confidence": 60,
    "duplicate_days": 7,
    "duplicate_similarity": 88,
    "watch_hours": 48,
    "listing_days": 14,
    "ad_terms": "Условия размещения уточняйте у администратора. Заявку можно оставить здесь.",
    "ad_remind_hours": 24,
    "welcome_text": "Добро пожаловать в «Вестник Маслянино»! Нажмите кнопку ниже, чтобы писать в группе.",
    "rules_text": "Уважайте соседей. Реклама — только через администратора. Объявления — в темы по смыслу.",
    "chat_guard": False,  # модерация чата; включает владелец
    "newcomer_hours": 24,
    "captcha_minutes": 10,
    "flood_messages": 6,
    "flood_seconds": 10,
    "raid_joins": 10,
    "raid_seconds": 60,
    "spam_delete_score": 60,
    "spam_review_score": 35,
    "warns_to_mute": 2,
    "warns_to_ban": 4,
    "mute_hours": 24,
    "warn_days": 30,
    "llm_daily_limit_rub": 30,
    "llm_rub_per_usd": 100,  # с запасом: лимит лучше недобрать, чем превысить
}


def get(s: Session, key: str):
    row = s.get(Setting, key)
    return DEFAULTS[key] if row is None else row.value


def put(s: Session, key: str, value) -> None:
    """Пишет настройку, проверяя имя и тип по значению по умолчанию."""
    default = DEFAULTS[key]
    if type(value) is not type(default):
        raise ValueError(f"{key}: нужен тип {type(default).__name__}")
    if key == "mode" and value not in MODES:
        raise ValueError(f"режим должен быть одним из {MODES}")
    if isinstance(value, int) and not isinstance(value, bool) and key != "group_id" and value < 0:
        raise ValueError(f"{key}: число не может быть отрицательным")
    if key.startswith("night_") and value > 23:
        raise ValueError("час от 0 до 23")
    row = s.get(Setting, key)
    if row is None:
        s.add(Setting(key=key, value=value))
    else:
        row.value = value


def all_values(s: Session) -> dict[str, object]:
    return {**DEFAULTS, **{r.key: r.value for r in s.query(Setting) if r.key in DEFAULTS}}
