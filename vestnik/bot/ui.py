"""Экраны и кнопки лички.

Экран объявляется так: `@screen("имя", "право")`. Право проверяется здесь при каждом нажатии и при
каждом ответе текстом, поэтому старая кнопка в чате бывшего админа ничего не сделает.
"""

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from html import escape

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters.callback_data import CallbackData
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    CallbackQuery,
    InaccessibleMessage,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    LinkPreviewOptions,
    Message,
)

from vestnik.bot.context import App
from vestnik.services.decisions import AlreadyDecided, NotAllowed

log = logging.getLogger(__name__)
router = Router(name="ui")
router.message.filter(F.chat.type == "private")


class Act(CallbackData, prefix="a"):
    act: str
    id: int = 0
    arg: str = ""


class Ask(StatesGroup):
    waiting = State()


Rows = list[list[InlineKeyboardButton]]


@dataclass(slots=True)
class Page:
    text: str
    rows: Rows = field(default_factory=list)
    toast: str = ""
    photo: str = ""

    @property
    def markup(self) -> InlineKeyboardMarkup:
        return InlineKeyboardMarkup(inline_keyboard=self.rows)


@dataclass(slots=True)
class Ctx:
    app: App
    user_id: int
    state: FSMContext
    id: int = 0
    arg: str = ""
    message: Message | None = None  # ответ пользователя, если экран его ждал
    data: dict = field(default_factory=dict)
    name: str = ""

    async def ask(self, handler: str, text: str, back: tuple | None = None, **data) -> Page:
        """Спрашивает текст или фото; ответ придёт в обработчик `@reply(handler)`."""
        await self.state.set_state(Ask.waiting)
        await self.state.set_data({"handler": handler, **data})
        rows = [[btn("✖️ Отмена", *(back or ("cancel",)))]]
        return Page(text, rows)


Handler = Callable[[Ctx], Awaitable["Page | str | None"]]
SCREENS: dict[str, tuple[str, Handler]] = {}
REPLIES: dict[str, tuple[str, Handler]] = {}


def screen(name: str, permission: str = ""):
    def wrap(fn: Handler) -> Handler:
        assert name not in SCREENS, name
        SCREENS[name] = (permission, fn)
        return fn

    return wrap


def reply(name: str, permission: str = ""):
    def wrap(fn: Handler) -> Handler:
        assert name not in REPLIES, name
        REPLIES[name] = (permission, fn)
        return fn

    return wrap


def btn(text: str, act: str, id: int = 0, arg: str = "") -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=Act(act=act, id=id, arg=str(arg)).pack())


def link(text: str, url: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, url=url)


def grid(buttons: list[InlineKeyboardButton], width: int = 2) -> Rows:
    return [buttons[i : i + width] for i in range(0, len(buttons), width)]


def e(value) -> str:
    return escape(str(value), quote=False)


async def show(message: Message, page: Page, edit: bool = False) -> None:
    options = {
        "reply_markup": page.markup,
        "parse_mode": "HTML",
        "link_preview_options": LinkPreviewOptions(is_disabled=True),
    }
    if edit:
        try:
            await message.edit_text(page.text, **options)
            return
        except TelegramBadRequest as err:
            if "not modified" in str(err):
                return
            # карточку с фото нельзя превратить в текст: пришлём новую
    await message.answer(page.text, **options)


async def run(name: str, table: dict, ctx: Ctx) -> "Page | str | None":
    permission, handler = table[name]
    if permission and not ctx.app.can(ctx.user_id, permission):
        return "Недостаточно прав."
    try:
        return await handler(ctx)
    except AlreadyDecided:
        return "Уже обработано."
    except NotAllowed as err:
        return str(err)


@router.callback_query(Act.filter())
async def pressed(q: CallbackQuery, callback_data: Act, app: App, state: FSMContext) -> None:
    if callback_data.act not in SCREENS:
        await q.answer("Кнопка устарела. Откройте меню заново: /start", show_alert=True)
        return
    if q.message is None or q.message.chat.type != "private":
        await q.answer()
        return
    if callback_data.act != "keep":
        data = await state.get_data()
        await state.clear()
    else:
        data = {}
    ctx = Ctx(
        app, q.from_user.id, state, callback_data.id, callback_data.arg, data=data, name=q.from_user.full_name
    )
    result = await run(callback_data.act, SCREENS, ctx)
    if isinstance(result, str):
        await q.answer(result[:200], show_alert=len(result) > 40)
        return
    await q.answer(result.toast[:200] if result else "")
    if result and not isinstance(q.message, InaccessibleMessage):
        await show(q.message, result, edit=True)


@router.message(Ask.waiting)
async def answered(message: Message, app: App, state: FSMContext) -> None:
    if message.text and message.text.startswith("/"):
        await state.clear()
        await message.answer("Ввод отменён. Нажмите команду ещё раз.")
        return
    data = await state.get_data()
    name = data.get("handler", "")
    if name not in REPLIES:
        await state.clear()
        return
    ctx = Ctx(
        app,
        message.from_user.id,
        state,
        data.get("id", 0),
        message=message,
        data=data,
        name=message.from_user.full_name,
    )
    result = await run(name, REPLIES, ctx)
    if isinstance(result, str):
        await message.answer(e(result), parse_mode="HTML")
    elif result:
        await show(message, result)


@screen("cancel")
async def _cancel(ctx: Ctx) -> Page:
    from vestnik.bot.user.menu import home

    return await home(ctx)


@screen("noop")
async def _noop(ctx: Ctx) -> None:
    return None
