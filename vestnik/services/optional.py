"""Необязательные модули. Каждый включается только своим ключом в .env и без него не мешает работе."""

import logging
from html import escape

from vestnik.collectors.base import CollectError
from vestnik.db.models import Setting, Source
from vestnik.services import llm
from vestnik.services.sources import looks_local

log = logging.getLogger(__name__)
MAX_MARKER = "max_updates_marker"


async def attach(app) -> list[str]:
    """Подключает то, что включено. Возвращает названия подключённого."""
    env, on = app.env, []
    if model := llm.make(app.db, env.llm_api_key.get_secret_value(), env.llm_model):
        app.ask_topic = model.choose
        on.append(f"языковая модель {model.model}")
    if token := env.max_bot_token.get_secret_value():
        from vestnik.collectors.max_bot import MaxBotCollector

        app.registry.extra["max", "botapi"] = MaxBotCollector(app.registry.http, token)
        on.append("MAX Bot API")
    if env.telethon_enabled and await _telethon(app):
        on.append("Telethon")
    if on:
        log.info("подключено: %s", ", ".join(on))
    return on


def telethon_client(env):
    from vestnik.collectors.telethon_reader import make_client

    return make_client(
        env.data_dir / "telethon.session", env.telethon_api_id, env.telethon_api_hash.get_secret_value()
    )


async def _telethon(app) -> bool:
    """Без ошибок наружу: сбой этого модуля не должен мешать запуску бота."""
    try:
        from vestnik.collectors.telethon_reader import TelethonCollector

        client = telethon_client(app.env)
        await client.connect()
        if not await client.is_user_authorized():
            await client.disconnect()
            log.warning("Telethon: вход не выполнен. Запустите: python -m vestnik telethon-login")
            return False
    except ImportError:
        log.warning('TELETHON_ENABLED включён, но модуль не установлен: pip install -e ".[telethon]"')
        return False
    except Exception as err:
        log.warning("Telethon не подключён: %s", type(err).__name__)
        return False
    app.registry.extra["tg", "telethon"] = TelethonCollector(client)
    return True


async def detach(app) -> None:
    if reader := app.registry.extra.pop(("tg", "telethon"), None):
        await reader.client.disconnect()


async def max_channels(app) -> None:
    """Бота добавили в канал MAX — канал появляется в источниках на паузе."""
    reader = app.registry.extra.get(("max", "botapi"))
    if reader is None:
        return
    with app.db.session() as s:
        row = s.get(Setting, MAX_MARKER)
        marker = row.value if row else 0
    try:
        found, marker = await reader.new_channels(marker)
        infos = []
        for chat_id in found:
            try:
                infos.append(await reader.check(chat_id))
            except CollectError as err:
                log.info("канал MAX %s пропущен: %s", chat_id, err)
    except CollectError as err:
        log.warning("%s", err)
        return
    added = []
    with app.db.session() as s:
        for info in infos:
            known = s.query(Source).filter_by(platform="max", ext_id=info.ext_id).first()
            if known is None:
                src = Source(
                    platform="max",
                    ext_id=info.ext_id,
                    url=info.url,
                    title=info.title,
                    method=info.method,
                    enabled=False,
                    is_local=looks_local(info.title, []),
                )
                s.add(src)
                added.append(info.title)
        s.merge(Setting(key=MAX_MARKER, value=marker))
    for title in added:
        await app.tell_staff(
            "sources",
            f"Бот добавлен в канал MAX «{escape(title)}». Он на паузе. Включить: /admin → Источники.",
        )
