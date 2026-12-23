"""Хранилище в Telegram: программы, сайты, хосты и другие файлы.

Добавляет, переносит и удаляет только владелец. Остальные смотрят и скачивают.

Версия для хостинга. На диске ничего не хранит: файлы лежат в Telegram,
а их список (storage.json) - в закреплённом сообщении чата с владельцем.

Переменные окружения:
  BOT_TOKEN - токен от @BotFather
  OWNER_ID  - числовой ID владельца
"""
import asyncio
import io
import json
import os
import sys

from aiogram import Bot, Dispatcher, F
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramRetryAfter
from aiogram.filters import Command, CommandStart
from aiogram.types import (
    BufferedInputFile,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaDocument,
    KeyboardButton,
    Message,
    ReplyKeyboardMarkup,
)

TOKEN = os.getenv("BOT_TOKEN", "").strip()
OWNER_ID = int(os.getenv("OWNER_ID", "0").strip() or 0)
DB_NAME = "storage.json"
PAGE = 10  # сколько файлов показывать на одной странице

# Разделы. Новые добавляйте в конец списка.
CATEGORIES = ["Программы", "Сайты", "Хосты", "Другое"]
DEFAULT = len(CATEGORIES) - 1

dp = Dispatcher()
dp.message.filter(F.chat.type == "private")  # в группах бот молчит

menu = ReplyKeyboardMarkup(
    keyboard=[
        [KeyboardButton(text="Программы"), KeyboardButton(text="Сайты")],
        [KeyboardButton(text="Хосты"), KeyboardButton(text="Другое")],
        [KeyboardButton(text="Помощь")],
    ],
    resize_keyboard=True,
)

HELP = (
    "Пришлите мне файл или ссылку, и я их сохраню.\n"
    "Подпись к файлу станет его названием.\n\n"
    "Кнопки разделов показывают сохранённое.\n"
    "Любое слово в чате ищет по названиям.\n\n"
    "Не открепляйте и не удаляйте сообщение с файлом storage.json: в нём список сохранённого."
)

GUEST_HELP = (
    "Здесь можно посмотреть и скачать файлы.\n\n"
    "Кнопки разделов показывают список.\n"
    "Любое слово в чате ищет по названиям."
)
LINK = r"(?i)^https?://\S+"


# ---------- Данные ----------

db = {"next_id": 1, "items": {}}
list_message_id: int | None = None  # закреплённое сообщение со списком
version = saved_version = 0
lock = asyncio.Lock()


def merge(raw: bytes) -> int:
    """Добавляет записи из storage.json. Возвращает, сколько добавлено."""
    new = []
    for x in json.loads(raw.decode("utf-8-sig"))["items"].values():
        source = "file_id" if "file_id" in x else "url"
        cat = x.get("cat", DEFAULT)
        if not isinstance(cat, int) or not 0 <= cat < len(CATEGORIES):
            cat = DEFAULT
        new.append({"cat": cat, "name": str(x["name"]), source: str(x[source])})
    known = {x.get("file_id") or x.get("url") for x in db["items"].values()}
    added = 0
    for item in new:
        if (item.get("file_id") or item.get("url")) not in known:
            put(item)
            added += 1
    return added


def put(item: dict) -> str:
    item_id = str(db["next_id"])
    db["next_id"] += 1
    db["items"][item_id] = item
    return item_id


async def download(bot: Bot, file_id: str) -> bytes:
    buffer = io.BytesIO()
    await bot.download(file_id, destination=buffer)
    return buffer.getvalue()


async def load(bot: Bot) -> None:
    """Читает список из закреплённого сообщения."""
    global list_message_id
    try:
        pinned = (await bot.get_chat(OWNER_ID)).pinned_message
    except TelegramBadRequest:
        print("Чат с владельцем не найден. Проверьте OWNER_ID и нажмите «Старт» в боте.")
        return
    document = getattr(pinned, "document", None)
    if document is None or document.file_name != DB_NAME:
        print("Закреплённого списка нет, начинаю с пустого.")
        return
    data = json.loads(await download(bot, document.file_id))
    db["items"], db["next_id"] = data["items"], data["next_id"]
    list_message_id = pinned.message_id
    print(f"Список загружен, записей: {len(db['items'])}")


async def push(bot: Bot) -> None:
    """Обновляет файл списка в закреплённом сообщении или создаёт это сообщение."""
    global list_message_id
    raw = json.dumps(db, ensure_ascii=False, indent=2).encode("utf-8")
    caption = "Список сохранённого. Не открепляйте и не удаляйте."
    if list_message_id is not None:
        try:
            media = InputMediaDocument(media=BufferedInputFile(raw, DB_NAME), caption=caption)
            await bot.edit_message_media(media=media, chat_id=OWNER_ID, message_id=list_message_id)
            return
        except TelegramBadRequest as error:
            if "not modified" in str(error):
                return
            print("Старое сообщение со списком недоступно, создаю новое:", error)
    sent = await bot.send_document(
        OWNER_ID, BufferedInputFile(raw, DB_NAME), caption=caption, disable_notification=True
    )
    await bot.pin_chat_message(OWNER_ID, sent.message_id, disable_notification=True)
    list_message_id = sent.message_id


async def save(bot: Bot) -> str:
    """Сохраняет список в Telegram. Возвращает пустую строку или предупреждение."""
    global version, saved_version
    version += 1
    mine = version
    async with lock:
        if saved_version >= mine:  # изменение уже попало в предыдущую запись
            return ""
        for _ in range(4):
            current = version
            try:
                await push(bot)
                saved_version = current
                return ""
            except TelegramRetryAfter as error:
                await asyncio.sleep(error.retry_after + 1)
            except TelegramAPIError as error:
                print("Не удалось сохранить список:", error)
                await asyncio.sleep(2)
    return "\n\nВнимание: список не записался в Telegram. Повторите позже."


# ---------- Кнопки ----------

def button(text: str, data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=data)


def category_buttons(item_id: str) -> InlineKeyboardMarkup:
    row = [button(name, f"cat:{item_id}:{i}") for i, name in enumerate(CATEGORIES)]
    return InlineKeyboardMarkup(inline_keyboard=[row[:2], row[2:]])


def item_buttons(item_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[button("В другой раздел", f"move:{item_id}"), button("Удалить", f"del:{item_id}")]]
    )


def list_view(cat: int, page: int) -> tuple[str, InlineKeyboardMarkup | None]:
    found = [(i, x) for i, x in db["items"].items() if x["cat"] == cat][::-1]
    if not found:
        return f"{CATEGORIES[cat]}: пока пусто.", None
    pages = (len(found) - 1) // PAGE + 1
    page = max(0, min(page, pages - 1))
    rows = [[button(x["name"][:60], f"get:{i}")] for i, x in found[page * PAGE:(page + 1) * PAGE]]
    nav = []
    if page > 0:
        nav.append(button("← Новее", f"list:{cat}:{page - 1}"))
    if page < pages - 1:
        nav.append(button("Старее →", f"list:{cat}:{page + 1}"))
    if nav:
        rows.append(nav)
    text = f"{CATEGORIES[cat]}: {len(found)}. Нажмите, чтобы получить."
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


# ---------- Доступ ----------

def is_owner(event: Message | CallbackQuery) -> bool:
    return event.from_user is not None and event.from_user.id == OWNER_ID


@dp.message(F.pinned_message)
async def ignore_pin(message: Message):
    """Служебное сообщение «закреплено» не требует ответа."""


def is_guest(event: Message | CallbackQuery) -> bool:
    return not is_owner(event)


@dp.message(is_guest, ~F.text | F.text.regexp(LINK))
async def guest_upload(message: Message):
    await message.answer("Добавлять файлы может только владелец. Вам доступны просмотр и скачивание.")


# ---------- Сообщения ----------

@dp.message(CommandStart())
@dp.message(Command("help"))
@dp.message(F.text == "Помощь")
async def help_(message: Message):
    if not OWNER_ID:
        await message.answer(f"Ваш ID: {message.from_user.id}\nДобавьте его на хостинге в переменную OWNER_ID.")
        return
    await message.answer(HELP if is_owner(message) else GUEST_HELP, reply_markup=menu)


@dp.message(is_owner, F.document.file_name == DB_NAME)
async def restore(message: Message, bot: Bot):
    """Переносит записи из присланного storage.json."""
    try:
        added = merge(await download(bot, message.document.file_id))
    except (ValueError, KeyError, TypeError, AttributeError):
        await message.answer("Не могу прочитать этот список.")
        return
    warning = await save(bot) if added else ""
    await message.answer(f"Перенесено записей: {added}.{warning}", reply_markup=menu)


@dp.message(is_owner, F.document)
async def save_file(message: Message, bot: Bot):
    name = (message.caption or message.document.file_name or "Без названия").strip().splitlines()[0]
    item_id = put({"cat": DEFAULT, "name": name[:200], "file_id": message.document.file_id})
    warning = await save(bot)
    await message.answer(f"Сохранено: {name[:200]}\nВ какой раздел?{warning}", reply_markup=category_buttons(item_id))


@dp.message(is_owner, F.photo | F.video | F.audio | F.voice | F.animation)
async def not_a_file(message: Message):
    await message.answer("Отправьте это как файл: скрепка → «Файл».")


@dp.message(F.text.in_(CATEGORIES))
async def show_category(message: Message):
    text, markup = list_view(CATEGORIES.index(message.text), 0)
    await message.answer(text, reply_markup=markup)


@dp.message(is_owner, F.text.regexp(LINK))
async def save_link(message: Message, bot: Bot):
    # Первое слово - ссылка, остальное - название
    url, _, title = message.text.strip().partition(" ")
    if "\n" in url:
        url, _, title = message.text.strip().partition("\n")
    name = " ".join(title.split()) or url
    item_id = put({"cat": DEFAULT, "name": name[:200], "url": url})
    warning = await save(bot)
    await message.answer(f"Ссылка сохранена: {name[:200]}\nВ какой раздел?{warning}", reply_markup=category_buttons(item_id))


@dp.message(F.text)
async def search(message: Message):
    query = message.text.lower().strip()
    found = [(i, x) for i, x in db["items"].items() if query in x["name"].lower()][::-1][:30]
    if not found:
        hint = " Чтобы сохранить, пришлите файл или ссылку." if is_owner(message) else ""
        await message.answer("Ничего не нашёл." + hint)
        return
    rows = [[button(x["name"][:60], f"get:{i}")] for i, x in found]
    await message.answer("Нашёл:", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


# ---------- Нажатия на кнопки ----------

@dp.callback_query(F.data.startswith("list:"))
async def turn_page(call: CallbackQuery):
    _, cat, page = call.data.split(":")
    text, markup = list_view(int(cat), int(page))
    await call.message.edit_text(text, reply_markup=markup)
    await call.answer()


@dp.callback_query()
async def item_action(call: CallbackQuery, bot: Bot):
    action, item_id, *rest = call.data.split(":")
    if action != "get" and not is_owner(call):
        await call.answer("Это может только владелец.")
        return
    item = db["items"].get(item_id)
    if item is None:
        await call.answer("Уже удалено.")
        return
    await call.answer()
    if action == "get":
        controls = item_buttons(item_id) if is_owner(call) else None
        if "file_id" in item:
            await call.message.answer_document(item["file_id"], caption=item["name"], reply_markup=controls)
        else:
            text = item["url"] if item["name"] == item["url"] else f"{item['name']}\n{item['url']}"
            await call.message.answer(text, reply_markup=controls)
    elif action == "cat":
        item["cat"] = int(rest[0])
        warning = await save(bot)
        await call.message.edit_text(f"{item['name']}\nРаздел: {CATEGORIES[item['cat']]}{warning}")
    elif action == "move":
        await call.message.answer(f"{item['name']}\nВ какой раздел?", reply_markup=category_buttons(item_id))
    elif action == "del":
        sure = [[button("Да, удалить", f"yes:{item_id}"), button("Отмена", f"no:{item_id}")]]
        await call.message.answer(
            f"Удалить «{item['name']}»?", reply_markup=InlineKeyboardMarkup(inline_keyboard=sure)
        )
    elif action == "yes":
        del db["items"][item_id]
        warning = await save(bot)
        await call.message.edit_text(f"Удалено из списка: {item['name']}{warning}")
    elif action == "no":
        await call.message.edit_text(f"Оставил: {item['name']}")


# ---------- Запуск ----------

async def main():
    sys.stdout.reconfigure(line_buffering=True)  # чтобы логи появлялись сразу
    if not TOKEN:
        raise SystemExit("Не задана переменная BOT_TOKEN.")
    async with Bot(TOKEN) as bot:
        me = await bot.get_me()
        if OWNER_ID:
            await load(bot)
        else:
            print("Не задана переменная OWNER_ID. Напишите боту, он пришлёт ваш ID.")
        await bot.delete_webhook()
        print(f"Бот @{me.username} запущен.")
        await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
