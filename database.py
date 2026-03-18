import sqlite3
import logging
from config import DATABASE_PATH

logger = logging.getLogger(__name__)


def _conn() -> sqlite3.Connection:
    c = sqlite3.connect(DATABASE_PATH, check_same_thread=False)
    c.row_factory = sqlite3.Row
    return c


def init_db() -> None:
    c = _conn()
    c.execute("""
        CREATE TABLE IF NOT EXISTS subscriptions (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id       INTEGER NOT NULL,
            chat_id       INTEGER NOT NULL,
            marketplace   TEXT    NOT NULL DEFAULT 'wb',
            product_id    TEXT    NOT NULL,
            product_name  TEXT    NOT NULL,
            product_url   TEXT    NOT NULL,
            current_price REAL    NOT NULL,
            target_price  REAL    NOT NULL,
            brand         TEXT    DEFAULT '',
            notified      INTEGER DEFAULT 0,
            created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    """)
    c.commit()
    c.close()
    logger.info("БД инициализирована")


def add_subscription(
    user_id: int,
    chat_id: int,
    marketplace: str,
    product_id: str,
    product_name: str,
    product_url: str,
    current_price: float,
    target_price: float,
    brand: str = "",
) -> bool:
    """Вернёт False если такая подписка уже есть."""
    c = _conn()
    try:
        exists = c.execute(
            "SELECT id FROM subscriptions WHERE user_id=? AND product_id=? AND marketplace=?",
            (user_id, product_id, marketplace),
        ).fetchone()
        if exists:
            return False
        c.execute(
            """INSERT INTO subscriptions
               (user_id, chat_id, marketplace, product_id, product_name,
                product_url, current_price, target_price, brand)
               VALUES (?,?,?,?,?,?,?,?,?)""",
            (user_id, chat_id, marketplace, product_id, product_name,
             product_url, current_price, target_price, brand),
        )
        c.commit()
        return True
    finally:
        c.close()


def get_all_subscriptions() -> list:
    c = _conn()
    try:
        return c.execute("SELECT * FROM subscriptions").fetchall()
    finally:
        c.close()


def get_user_subscriptions(user_id: int) -> list:
    c = _conn()
    try:
        return c.execute(
            "SELECT * FROM subscriptions WHERE user_id=? ORDER BY created_at DESC",
            (user_id,),
        ).fetchall()
    finally:
        c.close()


def update_price(sub_id: int, new_price: float) -> None:
    """Обновить цену. Сбросить notified, если цена снова поднялась выше цели."""
    c = _conn()
    try:
        c.execute(
            """UPDATE subscriptions SET
                   current_price = ?,
                   notified = CASE WHEN ? >= target_price THEN 0 ELSE notified END
               WHERE id=?""",
            (new_price, new_price, sub_id),
        )
        c.commit()
    finally:
        c.close()


def mark_notified(sub_id: int) -> None:
    c = _conn()
    try:
        c.execute("UPDATE subscriptions SET notified=1 WHERE id=?", (sub_id,))
        c.commit()
    finally:
        c.close()


def delete_subscription(sub_id: int, user_id: int) -> bool:
    c = _conn()
    try:
        cur = c.execute(
            "DELETE FROM subscriptions WHERE id=? AND user_id=?",
            (sub_id, user_id),
        )
        c.commit()
        return cur.rowcount > 0
    finally:
        c.close()
