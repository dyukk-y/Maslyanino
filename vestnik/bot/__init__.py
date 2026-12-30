"""Слой Telegram."""


def routers():
    """Порядок важен: команды → кнопки и ответы → остальное."""
    from vestnik.bot import channels, ui
    from vestnik.bot.admin import directory, home, posts, sources, topics  # noqa: F401  экраны регистрируются при импорте
    from vestnik.bot.ads import requests  # noqa: F401
    from vestnik.bot.moderation import guard
    from vestnik.bot.user import listings, menu  # noqa: F401

    # aiogram привязывает роутер к одному диспетчеру; в тестах диспетчеров несколько
    found = [channels.router, topics.router, home.router, menu.router, guard.router, ui.router, menu.fallback]
    for r in found:
        r._parent_router = None
    return found
