import os
from dotenv import load_dotenv

load_dotenv()

BOT_TOKEN: str = os.getenv("BOT_TOKEN", "")
CHECK_INTERVAL: int = int(os.getenv("CHECK_INTERVAL", "300"))
DATABASE_PATH: str = "subscriptions.db"

if not BOT_TOKEN or BOT_TOKEN == "вставьте_токен_сюда":
    raise ValueError(
        "\n\n❌ BOT_TOKEN не задан!\n"
        "Откройте файл .env и вставьте токен от @BotFather.\n"
    )
