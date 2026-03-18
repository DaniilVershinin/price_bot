"""
Telegram-бот мониторинга цен на Wildberries и Ozon.
Запуск: python bot.py
"""
import asyncio
import logging
import re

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
CHOOSE_MP, SELECTING, PRICING = range(3)

MP_EMOJI = {"wb": "🟣", "ozon": "🔵"}
MP_NAME  = {"wb": "Wildberries", "ozon": "Ozon"}


# ─── Определение типа входящего сообщения ────────────────────────

def _detect_url_type(text: str) -> tuple[str, str]:
    """
    Если сообщение содержит ссылку на товар — возвращает (тип, product_id).
    Иначе возвращает ('search', text).
    """
    text = text.strip()
    if "wildberries.ru" in text or "wb.ru" in text:
        pid = wb_api.extract_wb_id_from_url(text)
        if pid:
            return "wb_url", pid
    if "ozon.ru" in text:
        pid = ozon_api.extract_ozon_id_from_url(text)
        if pid:
            return "ozon_url", pid
    return "search", text


# ─── Базовые команды ─────────────────────────────────────────────

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    await update.message.reply_text(
        "👋 *Привет! Я слежу за ценами на Wildberries и Ozon.*\n\n"
        "Просто напишите название товара или вставьте ссылку с WB / Ozon.\n\n"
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
        "1️⃣ Напишите название или вставьте ссылку на товар с WB/Ozon\n"
        "2️⃣ Выберите маркетплейс (если нужен поиск)\n"
        "3️⃣ Выберите нужный товар из списка\n"
        "4️⃣ Введите целевую цену\n"
        "5️⃣ Готово — пришлю уведомление когда цена упадёт!\n\n"
        f"⏱ Проверка каждые *{CHECK_INTERVAL // 60} мин.*\n\n"
        "💡 *Совет:* Если по запросу ничего не находит — попробуйте:\n"
        "• Написать короче: `Triangle TE307` вместо полного названия\n"
        "• Написать кириллицей: `шины Triangle` \n"
        "• Вставить прямую ссылку с сайта",
        parse_mode="Markdown",
    )


async def cmd_list(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    subs = get_user_subscriptions(update.effective_user.id)
    if not subs:
        await update.message.reply_text(
            "📭 Нет активных подписок.\n\nНапишите название товара или вставьте ссылку!"
        )
        return
    lines = ["📋 *Ваши подписки:*\n"]
    for s in subs:
        below = s["current_price"] < s["target_price"]
        status = "🟢 ниже цели!" if below else "🔴 выше цели"
        mp = f"{MP_EMOJI.get(s['marketplace'], '🛒')} {MP_NAME.get(s['marketplace'], s['marketplace'])}"
        lines.append(
            f"{mp} • [{s['product_name'][:50]}]({s['product_url']})\n"
            f"  💰 *{s['current_price']:,.0f} ₽* | 🎯 *{s['target_price']:,.0f} ₽* — {status}\n"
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
            f"❌ {MP_EMOJI.get(s['marketplace'],'🛒')} {s['product_name'][:38]}… {s['target_price']:,.0f} ₽",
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


# ─── ConversationHandler ─────────────────────────────────────────

async def step1_input(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    """Шаг 1: пользователь написал название или ссылку."""
    text = update.message.text.strip()
    if not text:
        return ConversationHandler.END

    kind, value = _detect_url_type(text)

    # ── Ссылка на WB ──────────────────────────────────────────────
    if kind == "wb_url":
        msg = await update.message.reply_text("🔍 Получаю данные товара с Wildberries…")
        product = await wb_api.get_product_by_id(value)
        if not product:
            await msg.edit_text(
                "❌ Не удалось получить данные с Wildberries.\n\n"
                "Попробуйте скопировать ссылку заново или напишите название товара."
            )
            return ConversationHandler.END
        ctx.user_data["products"] = [product]
        await _show_product_confirm(msg, product)
        return SELECTING

    # ── Ссылка на Ozon ────────────────────────────────────────────
    if kind == "ozon_url":
        msg = await update.message.reply_text("🔍 Получаю данные товара с Ozon…")
        product = await ozon_api.get_product_by_id(value)
        if not product:
            # Ozon иногда не отдаёт по ID — показываем кнопку поиска
            await msg.edit_text(
                "❌ Не удалось получить данные с Ozon по этой ссылке.\n\n"
                "Попробуйте написать *название товара* в поиск.",
                parse_mode="Markdown",
            )
            return ConversationHandler.END
        ctx.user_data["products"] = [product]
        await _show_product_confirm(msg, product)
        return SELECTING

    # ── Текстовый поиск ───────────────────────────────────────────
    ctx.user_data["query"] = value
    keyboard = [
        [
            InlineKeyboardButton("🟣 Wildberries", callback_data="mp_wb"),
            InlineKeyboardButton("🔵 Ozon",        callback_data="mp_ozon"),
        ],
        [InlineKeyboardButton("🔀 Оба сразу",     callback_data="mp_both")],
        [InlineKeyboardButton("❌ Отмена",         callback_data="mp_cancel")],
    ]
    await update.message.reply_text(
        f"🔍 Ищем *«{value}»*\n\nГде искать?",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )
    return CHOOSE_MP


async def _show_product_confirm(msg, product: dict) -> None:
    """Показать карточку одного товара (при вставке ссылки) и кнопку выбора."""
    emoji = MP_EMOJI.get(product["marketplace"], "🛒")
    mp_name = MP_NAME.get(product["marketplace"], "")
    name = f"{product['brand']} — {product['name']}" if product["brand"] else product["name"]
    suggested = int(product["price"] * 0.9)
    keyboard = [
        [InlineKeyboardButton("✅ Подписаться на этот товар", callback_data="pick_0")],
        [InlineKeyboardButton("❌ Отмена", callback_data="pick_cancel")],
    ]
    await msg.edit_text(
        f"{emoji} *{mp_name}*\n\n"
        f"📦 {name[:80]}\n"
        f"🔗 [Открыть товар]({product['url']})\n"
        f"💰 Текущая цена: *{product['price']:,.0f} ₽*\n\n"
        f"Нажмите «Подписаться» и введите целевую цену\n"
        f"Подсказка: `{suggested:,}` (−10%)",
        parse_mode="Markdown",
        disable_web_page_preview=True,
        reply_markup=InlineKeyboardMarkup(keyboard),
    )


async def step2_choose_mp(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    """Шаг 2: выбор маркетплейса и запуск поиска."""
    q = update.callback_query
    await q.answer()

    if q.data == "mp_cancel":
        await q.edit_message_text("↩️ Отменено.")
        return ConversationHandler.END

    mp_choice = q.data.replace("mp_", "")
    query = ctx.user_data.get("query", "")
    await q.edit_message_text(f"🔍 Ищу *«{query}»*…", parse_mode="Markdown")

    wb_results, oz_results = [], []
    warn_parts = []

    if mp_choice in ("wb", "both"):
        wb_results = await wb_api.search(query, limit=6)
        if not wb_results and mp_choice == "wb":
            await q.edit_message_text(
                f"❌ Wildberries ничего не нашёл по запросу *«{query}»*\n\n"
                "💡 *Попробуйте:*\n"
                "• Написать короче: только модель без бренда\n"
                "• Написать кириллицей\n"
                "• Вставить ссылку на конкретный товар с сайта WB\n"
                "• Поискать на Ozon",
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("🔵 Попробовать Ozon", callback_data="mp_ozon"),
                    InlineKeyboardButton("❌ Отмена", callback_data="mp_cancel"),
                ]]),
            )
            return CHOOSE_MP

    if mp_choice in ("ozon", "both"):
        oz_results = await ozon_api.search(query, limit=6)
        if not oz_results and mp_choice == "ozon":
            await q.edit_message_text(
                f"❌ Ozon ничего не нашёл по запросу *«{query}»*\n\n"
                "💡 *Попробуйте:*\n"
                "• Написать короче\n"
                "• Вставить ссылку на конкретный товар с сайта Ozon\n"
                "• Поискать на Wildberries",
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("🟣 Попробовать WB", callback_data="mp_wb"),
                    InlineKeyboardButton("❌ Отмена", callback_data="mp_cancel"),
                ]]),
            )
            return CHOOSE_MP

    results = sorted(wb_results + oz_results, key=lambda x: x["price"])[:10]

    if mp_choice == "both":
        if wb_results and not oz_results:
            warn_parts.append("⚠️ _Ozon не ответил_")
        elif oz_results and not wb_results:
            warn_parts.append("⚠️ _WB не ответил_")

    if not results:
        await q.edit_message_text(
            f"❌ Ничего не найдено по *«{query}»*\n\n"
            "💡 Попробуйте:\n"
            "• Другое написание запроса\n"
            "• Вставить ссылку с сайта напрямую",
            parse_mode="Markdown",
        )
        return ConversationHandler.END

    ctx.user_data["products"] = results

    warn_str = "  " + " | ".join(warn_parts) if warn_parts else ""
    lines = [f"🛍 *«{query}»*{warn_str}\n"]
    keyboard = []
    for i, p in enumerate(results, 1):
        emoji = MP_EMOJI.get(p["marketplace"], "🛒")
        name_short = (f"{p['brand']} {p['name']}" if p["brand"] else p["name"])[:52]
        lines.append(f"`{i}.` {emoji} *{p['price']:,.0f} ₽* — {name_short}")
        btn = f"{i}. {emoji} {p['price']:,.0f} ₽ — {name_short[:30]}"
        keyboard.append([InlineKeyboardButton(btn, callback_data=f"pick_{i - 1}")])

    keyboard.append([InlineKeyboardButton("❌ Отмена", callback_data="pick_cancel")])
    await q.edit_message_text(
        "\n".join(lines),
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )
    return SELECTING


async def step3_pick(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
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

    emoji = MP_EMOJI.get(p["marketplace"], "🛒")
    mp_name = MP_NAME.get(p["marketplace"], "")
    name_full = f"{p['brand']} — {p['name']}" if p["brand"] else p["name"]
    suggested = int(p["price"] * 0.9)

    await q.edit_message_text(
        f"✅ *Выбран товар:*\n\n"
        f"{emoji} *{mp_name}*\n"
        f"📦 {name_full[:80]}\n"
        f"🔗 [Открыть]({p['url']})\n"
        f"💰 Текущая цена: *{p['price']:,.0f} ₽*\n\n"
        f"📉 Введите *целевую цену* в рублях.\n"
        f"Пришлю уведомление когда станет *ниже* этой суммы.\n\n"
        f"Подсказка: `{suggested:,}` (−10%)",
        parse_mode="Markdown",
        disable_web_page_preview=True,
    )
    return PRICING


async def step4_price(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> int:
    """Шаг 4: пользователь ввёл целевую цену."""
    raw = re.sub(r"[^\d]", "", update.message.text.strip())
    try:
        target = float(raw)
        if target <= 0:
            raise ValueError
    except ValueError:
        await update.message.reply_text(
            "❌ Введите сумму цифрами, например: `5000`",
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

    emoji = MP_EMOJI.get(p["marketplace"], "🛒")
    mp_name = MP_NAME.get(p["marketplace"], "")

    if ok:
        diff = p["price"] - target
        note = (
            f"📉 Ожидаемая скидка: *{diff / p['price'] * 100:.0f}%*"
            if diff > 0
            else "⚠️ Цель выше текущей цены — уведомлю скоро!"
        )
        await update.message.reply_text(
            f"✅ *Подписка оформлена!*\n\n"
            f"{emoji} *{mp_name}*\n"
            f"📦 {product_name[:70]}\n"
            f"💰 Сейчас: *{p['price']:,.0f} ₽*\n"
            f"🎯 Цель: *{target:,.0f} ₽*\n"
            f"{note}\n\n"
            f"🔔 Пришлю уведомление как только цена упадёт!",
            parse_mode="Markdown",
        )
    else:
        await update.message.reply_text("ℹ️ Вы уже подписаны на этот товар.")

    ctx.user_data.clear()
    return ConversationHandler.END


# ─── Фоновый мониторинг ──────────────────────────────────────────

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
            logger.info("%s pid=%s: %s → %s ₽", s["marketplace"], s["product_id"], old_price, new_price)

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
                logger.info("Уведомление → user_id=%s %s pid=%s", s["user_id"], mp, s["product_id"])
            except Exception as e:
                logger.error("Ошибка отправки: %s", e)

        await asyncio.sleep(0.8)


# ─── Точка входа ─────────────────────────────────────────────────

def main() -> None:
    init_db()
    app = Application.builder().token(BOT_TOKEN).build()

    conv = ConversationHandler(
        entry_points=[MessageHandler(filters.TEXT & ~filters.COMMAND, step1_input)],
        states={
            CHOOSE_MP: [CallbackQueryHandler(step2_choose_mp, pattern=r"^mp_")],
            SELECTING: [CallbackQueryHandler(step3_pick,      pattern=r"^pick_")],
            PRICING:   [MessageHandler(filters.TEXT & ~filters.COMMAND, step4_price)],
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

    app.job_queue.run_repeating(price_monitor_job, interval=CHECK_INTERVAL, first=30)

    logger.info("✅ Бот запущен! WB + Ozon | Интервал: %d сек.", CHECK_INTERVAL)
    app.run_polling(drop_pending_updates=True)


if __name__ == "__main__":
    main()
