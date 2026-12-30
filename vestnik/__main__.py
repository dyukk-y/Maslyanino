"""python -m vestnik [run | doctor | preview <ссылка>]"""

import argparse
import asyncio
import re
import sys
from pathlib import Path

from vestnik.config import env
from vestnik.services.logs import setup_logging


async def doctor() -> int:
    from vestnik.app import make_app
    from vestnik.services.doctor import run_checks

    app = make_app(env())
    try:
        checks = await run_checks(app, deep=True)
    finally:
        await app.registry.close()
        if app.bot:
            await app.bot.session.close()
        app.db.close()
    for c in checks:
        print("✅" if c.ok else "⚠️ " if c.soft else "❌", c.text)
    bad = sum(not c.ok and not c.soft for c in checks)
    print("\nВсё готово к работе." if not bad else f"\nНужно исправить: {bad}.")
    return 1 if bad else 0


async def preview(link: str, own_topic: bool, limit: int) -> int:
    from vestnik.collectors.base import CollectError
    from vestnik.collectors.registry import Registry
    from vestnik.services.preview import build_page
    from vestnik.services.sources import preview_link

    registry = Registry(env().vk_service_key.get_secret_value(), env().vk_api_version)
    try:
        info, results = await preview_link(registry, link, limit)
    except CollectError as e:
        print(f"❌ {e}")
        return 1
    finally:
        await registry.close()
    out = Path("preview")
    out.mkdir(exist_ok=True)
    path = out / f"{info.platform}-{re.sub(r'[^A-Za-z0-9_-]', '_', info.ext_id)}.html"
    path.write_text(build_page(info, results, own_topic), encoding="utf-8")
    counts = {}
    for _, d in results:
        counts[d.status] = counts.get(d.status, 0) + 1
    print(
        f"{info.title}: постов {len(results)}, вышло бы {counts.get('ok', 0)}, на проверку {counts.get('review', 0)}, не вышло бы {len(results) - counts.get('ok', 0) - counts.get('review', 0)}"
    )
    print(f"Страница: {path}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(prog="vestnik", description="Бот «Вестник Маслянино»")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("run", help="запустить бота (по умолчанию)")
    sub.add_parser("doctor", help="проверить настройку")
    pv = sub.add_parser("preview", help="показать, что вышло бы из источника")
    pv.add_argument("link")
    pv.add_argument("--own-topic", action="store_true", help="как в теме одного сообщества, без пометки")
    pv.add_argument("--limit", type=int, default=30)
    args = p.parse_args()

    settings = env()
    setup_logging(
        settings.log_level if args.cmd in (None, "run") else "ERROR", settings.secrets(), settings.data_dir
    )
    if args.cmd == "doctor":
        return asyncio.run(doctor())
    if args.cmd == "preview":
        return asyncio.run(preview(args.link, args.own_topic, args.limit))
    from vestnik.app import main as run

    asyncio.run(run(settings))
    return 0


if __name__ == "__main__":
    sys.exit(main())
