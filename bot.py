"""
Telegram-бот мониторинга цен на Wildberries и Ozon.
Запуск: python bot.py
"""
import asyncio
import logging

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ConversationHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from config import BOT_TOKEN, CHECK_INTERVAL
from database import (
    add_subscription,
    delete_subscription,
    get_all_subscriptions,
    get_user_subscriptions,
    init_db,
    mark_notified,
    update_price,
)
import wb_api
import ozon_api

logging.basicConfig(
    format="%(asctime)s │ %(levelname)-8s │ %(message)s",
    level=logging.INFO,
)
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

# Состояния диалога
CHOOSE_MP, SEARCHING, SELECTING, PRICING = range(4)

MP_EMOJI = {"wb": "🟣", "ozon": "🔵"}
MP_NAME  = {"wb": "Wildberries", "ozon": "Ozon"}


# ────────────────────────── helpers ──────────────────────────

def mp_label(mp: str) -> str:
    return f"{MP_EMOJI[mp]} {MP_NAME[mp]}"


# ────────────────────────── команды ──────────────────────────

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "👋 *Привет! Я слежу за ценами на Wildberries и Ozon.*\n\n"
        "Просто напишите название товара — и я найду лучшую цену.\n\n"
        "📋 *Команды:*\n"
        "/list — мои подписки\n"
        "/delete — удалить подписку\n"
        "/cancel — отменить\n"
        "/help — справка",
        parse_mode="Markdown",
    )


async def cmd_help(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "📖 *Как пользоваться:*\n\n"
        "1️⃣ Напишите название товара\n"
        "2️⃣ Выберите маркетплейс: Wildberries или Ozon\n"
        "3️⃣ Выберите товар из списка\n"
        "4️⃣ Введите целевую цену\n"
        "5️⃣ Готово — пришлю уведомление когда цена упадёт!\n\n"
        f"⏱ Проверка каждые *{CHECK_INTERVAL // 60} мин.*",
        parse_mode="Markdown",
    )


async def cmd_list(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    subs = get_user_subscriptions(update.effective_user.id)
    if not subs:
        await update.message.reply_text(
            "📭 Нет активных подписок.\n\nНапишите название товара, чтобы начать!"
        )
        return

    lines = ["📋 *Ваши подписки:*\n"]
    for s in subs:
        below = s["current_price"] < s["target_price"]
        status = "🟢 ниже цели!" if below else "🔴 выше цели"
        mp = mp_label(s["marketplace"])
        lines.append(
            f"{mp} • [{s['product_name'][:50]}]({s['product_url']})\n"
            f"  💰 Сейчас: *{s['current_price']:,.0f} ₽* | "
            f"🎯 Цель: *{s['target_price']:,.0f} ₽* — {status}\n"
        )
    await update.message.reply_text(
        "\n".join(lines),
        parse_mode="Markdown",
        disable_web_page_preview=True,
    )


async def cmd_delete(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    subs = get_user_subscriptions(update.effective_user.id)
    if not subs:
        await update.message.reply_text("📭 Нет активных подписок.")
        return

    keyboard = [
        [InlineKeyboardButton(
            f"❌ {MP_EMOJI[s['marketplace']]} {s['product_name'][:35]}… {s['target_price']:,.0f} ₽",
            callback_data=f"del_{s['id']}",
        )]
        for s in subs
    ]
    keyboard.append([InlineKeyboardButton("↩️ Отмена", callback_data="del_cancel")])
    await update.message.reply_text(
        "Выберите подписку для удаления:",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )


async def del_callback(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    q = update.callback_query
    await q.answer()
    if q.data == "del_cancel":
        await q.edit_message_text("↩️ Отменено.")
        return
    sub_id = int(q.data.split("_")[1])
    if delete_subscription(sub_id, update.effective_user.id):
        await q.edit_message_text("✅ Подписка удалена.")
    else:
        await q.edit_message_text("❌ Ошибка. Попробуйте снова.")


async def cmd_cancel(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    ctx.user_data.clear()
    await update.message.reply_text("↩️ Отменено.")
    return ConversationHandler.END


# ────────────────── ConversationHandler: поиск ──────────────────

async def step1_search(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    """Шаг 1: пользователь написал название товара."""
    query = update.message.text.strip()
    if not query:
        return ConversationHandler.END

    ctx.user_data["query"] = query

    # Предлагаем выбор маркетплейса
    keyboard = [
        [
            InlineKeyboardButton("🟣 Wildberries", callback_data="mp_wb"),
            InlineKeyboardButton("🔵 Ozon",        callback_data="mp_ozon"),
        ],
        [InlineKeyboardButton("🔀 Оба (найти дешевле)", callback_data="mp_both")],
        [InlineKeyboardButton("❌ Отмена", callback_data="mp_cancel")],
    ]
    await update.message.reply_text(
        f"🔍 Ищем *«{query}»*\n\nГде искать?",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )
    return CHOOSE_MP


async def step2_choose_mp(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    """Шаг 2: выбор маркетплейса."""
    q = update.callback_query
    await q.answer()

    if q.data == "mp_cancel":
        await q.edit_message_text("↩️ Отменено.")
        return ConversationHandler.END

    mp_choice = q.data.replace("mp_", "")  # "wb", "ozon", "both"
    query = ctx.user_data.get("query", "")

    await q.edit_message_text(f"🔍 Ищу *«{query}»*…", parse_mode="Markdown")

    # Запускаем поиск
    if mp_choice == "wb":
        results = await wb_api.search(query, limit=8)
    elif mp_choice == "ozon":
        results = await ozon_api.search(query, limit=8)
    else:  # both
        wb_res, oz_res = await asyncio.gather(
            wb_api.search(query, limit=6),
            ozon_api.search(query, limit=6),
        )
        results = sorted(wb_res + oz_res, key=lambda x: x["price"])[:10]

    if not results:
        await q.edit_message_text(
            "❌ Ничего не найдено. Попробуйте другой запрос.",
            parse_mode="Markdown",
        )
        return ConversationHandler.END

    ctx.user_data["products"] = results

    # Строим список
    lines = [f"🛍 *«{query}»* — от дешёвых к дорогим:\n"]
    keyboard = []
    for i, p in enumerate(results, 1):
        emoji = MP_EMOJI[p["marketplace"]]
        short_name = f"{p['brand']} {p['name']}"[:55] if p["brand"] else p["name"][:55]
        lines.append(f"`{i}.` {emoji} *{p['price']:,.0f} ₽* — {short_name}")
        btn = f"{i}. {emoji} {p['price']:,.0f} ₽ — {short_name[:28]}"
        keyboard.append([InlineKeyboardButton(btn, callback_data=f"pick_{i - 1}")])

    keyboard.append([InlineKeyboardButton("❌ Отмена", callback_data="pick_cancel")])

    await q.edit_message_text(
        "\n".join(lines),
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )
    return SELECTING


async def step3_pick_product(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    """Шаг 3: пользователь выбрал товар."""
    q = update.callback_query
    await q.answer()

    if q.data == "pick_cancel":
        await q.edit_message_text("↩️ Отменено.")
        return ConversationHandler.END

    idx = int(q.data.split("_")[1])
    products = ctx.user_data.get("products", [])
    if idx >= len(products):
        await q.edit_message_text("❌ Ошибка. Начните заново.")
        return ConversationHandler.END

    p = products[idx]
    ctx.user_data["selected"] = p

    emoji = MP_EMOJI[p["marketplace"]]
    mp_name = MP_NAME[p["marketplace"]]
    name_full = f"{p['brand']} — {p['name']}" if p["brand"] else p["name"]
    suggested = int(p["price"] * 0.9)

    await q.edit_message_text(
        f"✅ *Выбран товар:*\n\n"
        f"{emoji} *{mp_name}*\n"
        f"📦 {name_full[:80]}\n"
        f"🔗 [Открыть]({p['url']})\n"
        f"💰 Текущая цена: *{p['price']:,.0f} ₽*\n\n"
        f"📉 Введите *целевую цену* в рублях.\n"
        f"Уведомлю, как только цена станет _ниже_ этой суммы.\n\n"
        f"Подсказка: `{suggested:,}` (−10%)",
        parse_mode="Markdown",
        disable_web_page_preview=True,
    )
    return PRICING


async def step4_set_price(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    """Шаг 4: пользователь ввёл целевую цену."""
    raw = (
        update.message.text.strip()
        .replace(",", "").replace(" ", "")
        .replace("₽", "").replace("р", "").replace(".", "")
    )

    try:
        target = float(raw)
        if target <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text(
            "❌ Введите сумму цифрами. Например: `1500`",
            parse_mode="Markdown",
        )
        return PRICING

    p = ctx.user_data.get("selected")
    if not p:
        await update.message.reply_text("❌ Данные потеряны. Начните заново.")
        return ConversationHandler.END

    product_name = f"{p['brand']} {p['name']}" if p["brand"] else p["name"]

    ok = add_subscription(
        user_id=update.effective_user.id,
        chat_id=update.effective_chat.id,
        marketplace=p["marketplace"],
        product_id=str(p["id"]),
        product_name=product_name[:100],
        product_url=p["url"],
        current_price=p["price"],
        target_price=target,
        brand=p.get("brand", ""),
    )

    emoji = MP_EMOJI[p["marketplace"]]
    mp_name = MP_NAME[p["marketplace"]]

    if ok:
        diff = p["price"] - target
        if diff > 0:
            pct = diff / p["price"] * 100
            note = f"📉 Ожидаемая скидка: *{pct:.0f}%*"
        else:
            note = "⚠️ Цель выше текущей цены — уведомлю в ближайшее время!"

        await update.message.reply_text(
            f"✅ *Подписка оформлена!*\n\n"
            f"{emoji} *{mp_name}*\n"
            f"📦 {product_name[:70]}\n"
            f"💰 Сейчас: *{p['price']:,.0f} ₽*\n"
            f"🎯 Цель: *{target:,.0f} ₽*\n"
            f"{note}\n\n"
            f"🔔 Пришлю уведомление, как только цена упадёт!",
            parse_mode="Markdown",
        )
    else:
        await update.message.reply_text("ℹ️ Вы уже подписаны на этот товар.")

    ctx.user_data.clear()
    return ConversationHandler.END


# ────────────────── Фоновая проверка цен ──────────────────

async def price_monitor_job(ctx: ContextTypes.DEFAULT_TYPE) -> None:
    subs = get_all_subscriptions()
    if not subs:
        return

    logger.info("Проверяю цены: %d подписок", len(subs))

    for s in subs:
        try:
            mp = s["marketplace"]
            if mp == "wb":
                new_price = await wb_api.get_price(s["product_id"])
            elif mp == "ozon":
                new_price = await ozon_api.get_price(s["product_id"])
            else:
                new_price = None
        except Exception as e:
            logger.error("Ошибка получения цены: %s", e)
            await asyncio.sleep(1)
            continue

        if new_price is None:
            await asyncio.sleep(0.5)
            continue

        old_price = s["current_price"]
        target    = s["target_price"]
        notified  = bool(s["notified"])

        if abs(new_price - old_price) > 0.5:
            update_price(s["id"], new_price)
            logger.info(
                "%s pid=%s: %s → %s ₽ (цель %s ₽)",
                s["marketplace"], s["product_id"], old_price, new_price, target,
            )

        if new_price < target and not notified:
            emoji   = MP_EMOJI.get(s["marketplace"], "🛒")
            mp_name = MP_NAME.get(s["marketplace"], s["marketplace"])
            try:
                await ctx.bot.send_message(
                    chat_id=s["chat_id"],
                    text=(
                        f"🔔 *Цена упала ниже вашей цели!*\n\n"
                        f"{emoji} *{mp_name}*\n"
                        f"📦 {s['product_name']}\n"
                        f"💰 Новая цена: *{new_price:,.0f} ₽*\n"
                        f"🎯 Ваша цель: *{target:,.0f} ₽*\n"
                        f"📉 Было: {old_price:,.0f} ₽\n\n"
                        f"🛒 [Открыть товар]({s['product_url']})"
                    ),
                    parse_mode="Markdown",
                )
                mark_notified(s["id"])
                logger.info(
                    "Уведомление отправлено user_id=%s, %s pid=%s",
                    s["user_id"], s["marketplace"], s["product_id"],
                )
            except Exception as e:
                logger.error("Ошибка отправки уведомления: %s", e)

        await asyncio.sleep(0.8)


# ────────────────── Точка входа ──────────────────

def main() -> None:
    init_db()

    app = Application.builder().token(BOT_TOKEN).build()

    conv = ConversationHandler(
        entry_points=[
            MessageHandler(filters.TEXT & ~filters.COMMAND, step1_search)
        ],
        states={
            CHOOSE_MP:  [CallbackQueryHandler(step2_choose_mp,    pattern=r"^mp_")],
            SELECTING:  [CallbackQueryHandler(step3_pick_product,  pattern=r"^pick_")],
            PRICING:    [MessageHandler(filters.TEXT & ~filters.COMMAND, step4_set_price)],
        },
        fallbacks=[CommandHandler("cancel", cmd_cancel)],
        per_message=False,
        conversation_timeout=300,
    )

    app.add_handler(CommandHandler("start",  cmd_start))
    app.add_handler(CommandHandler("help",   cmd_help))
    app.add_handler(CommandHandler("list",   cmd_list))
    app.add_handler(CommandHandler("delete", cmd_delete))
    app.add_handler(CommandHandler("cancel", cmd_cancel))
    app.add_handler(CallbackQueryHandler(del_callback, pattern=r"^del_"))
    app.add_handler(conv)

    app.job_queue.run_repeating(
        price_monitor_job,
        interval=CHECK_INTERVAL,
        first=30,
    )

    logger.info("✅ Бот запущен! Маркетплейсы: WB + Ozon | Интервал: %d сек.", CHECK_INTERVAL)
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
