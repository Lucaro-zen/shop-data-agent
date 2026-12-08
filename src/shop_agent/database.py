from __future__ import annotations

import hashlib
import json
import os
import random
import sqlite3
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

SCHEMA_PATH = Path(__file__).with_name("schema.sql")
POSTGRES_SCHEMA_PATH = Path(__file__).with_name("schema_postgresql.sql")
MONTH_COUNTS = {"2025-01": 160, "2025-02": 170, "2025-03": 180,
                "2025-04": 220, "2025-05": 150, "2025-06": 240}
TABLES = ("customers", "products", "orders", "order_items", "payments", "returns")
COST_RATIOS = {"Electronics": .78, "Home": .66, "Beauty": .58, "Sports": .70}


def _random_date(rng: random.Random, month: str) -> date:
    year, mon = map(int, month.split("-"))
    next_month = date(year + (mon == 12), 1 if mon == 12 else mon + 1, 1)
    days = (next_month - date(year, mon, 1)).days
    return date(year, mon, 1) + timedelta(days=rng.randrange(days))


def resolve_database(target: str | Path | None = None) -> str:
    """Явный --db имеет приоритет; затем DSN, PostgreSQL env или локальный SQLite."""
    if target is not None and str(target):
        return str(target)
    if os.getenv("DATABASE_URL"):
        return os.environ["DATABASE_URL"]
    if os.getenv("DB_BACKEND", "sqlite").strip().lower() == "postgresql":
        user = quote_plus(os.getenv("DB_USER", "shop_admin"))
        password = quote_plus(os.getenv("DB_PASSWORD", ""))
        host = os.getenv("DB_HOST", "postgres")
        port = os.getenv("DB_PORT", "5432")
        name = quote_plus(os.getenv("DB_NAME", "shop_data"))
        return f"postgresql://{user}:{password}@{host}:{port}/{name}"
    return os.getenv("DB_PATH", "data/shop.db")


def backend_for(target: str | Path | None = None) -> str:
    value = resolve_database(target).lower()
    if value.startswith(("postgresql://", "postgres://")):
        return "postgresql"
    return "sqlite"


def normalize_value(value: Any) -> Any:
    """Единый JSON-friendly вид чисел и дат для SQLite/PostgreSQL evidence."""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def normalize_row(row: dict[str, Any]) -> dict[str, Any]:
    return {key: normalize_value(value) for key, value in row.items()}


def _generate_dataset(seed: int) -> dict[str, list[tuple[Any, ...]]]:
    rng = random.Random(seed)
    regions = ["North", "South", "East", "West"]
    customers = [(i, rng.choice(regions), "business" if rng.random() < .18 else "retail",
                  f"2024-{rng.randint(1, 12):02d}-{rng.randint(1, 28):02d}")
                 for i in range(1, 241)]

    category_prices = {"Electronics": (80, 900), "Home": (25, 280),
                       "Beauty": (12, 100), "Sports": (20, 350)}
    products = []
    for i in range(1, 41):
        category = list(category_prices)[(i - 1) // 10]
        low, high = category_prices[category]
        unit_price = round(rng.uniform(low, high), 2)
        unit_cost = round(unit_price * COST_RATIOS[category], 2)
        products.append((i, f"{category} product {i}", category, unit_price, unit_cost))

    orders, items, payments, returns = [], [], [], []
    order_id = item_id = payment_id = return_id = 0
    for month, count in MONTH_COUNTS.items():
        for _ in range(count):
            order_id += 1
            order_date = _random_date(rng, month)
            status = rng.choices(["completed", "cancelled", "pending"], [0.90, 0.05, 0.05])[0]
            orders.append((order_id, rng.randint(1, len(customers)), order_date.isoformat(),
                           status, rng.choices(["web", "mobile", "offline"], [.5, .35, .15])[0]))
            gross = 0.0
            for _ in range(rng.randint(1, 3)):
                item_id += 1
                # В мае Electronics дополнительно проседает: спрос смещён к другим категориям.
                if month == "2025-05" and rng.random() < .55:
                    product_id = rng.randint(11, 40)
                else:
                    product_id = rng.randint(1, 40)
                category = products[product_id - 1][2]
                quantity = rng.randint(1, 4)
                unit_price = products[product_id - 1][3]
                unit_cost = products[product_id - 1][4]
                discount = rng.choices([0, .05, .10, .15], [.55, .2, .2, .05])[0]
                items.append((item_id, order_id, product_id, quantity, unit_price, discount, unit_cost))
                item_gross = round(quantity * unit_price * (1 - discount), 2)
                gross += item_gross
                return_probability = .22 if month == "2025-05" and category == "Electronics" else .025
                if status == "completed" and rng.random() < return_probability:
                    return_id += 1
                    returns.append((return_id, item_id,
                                    (order_date + timedelta(days=rng.randint(1, 12))).isoformat(),
                                    rng.choice(["defect", "wrong_size", "not_as_expected", "other"]),
                                    round(item_gross * rng.uniform(.5, 1), 2)))
            payment_id += 1
            payment_status = {"completed": "paid", "cancelled": "cancelled", "pending": "pending"}[status]
            payments.append((payment_id, order_id, round(gross, 2), payment_status,
                             order_date.isoformat() if status == "completed" else None))
    return {"customers": customers, "products": products, "orders": orders,
            "order_items": items, "payments": payments, "returns": returns}


def _dataset_digest(dataset: dict[str, list[tuple[Any, ...]]]) -> str:
    canonical = json.dumps(dataset, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _monthly_sql(backend: str) -> str:
    month = "strftime('%Y-%m', o.order_date)" if backend == "sqlite" else "to_char(o.order_date, 'YYYY-MM')"
    return f"""
        SELECT {month} AS month,
               ROUND(SUM(oi.quantity * oi.unit_price * (1 - oi.discount)), 2) AS revenue,
               ROUND(SUM(oi.quantity * (oi.unit_price * (1 - oi.discount) - oi.unit_cost)), 2) AS gross_profit
        FROM orders o JOIN order_items oi ON oi.order_id = o.order_id
        WHERE o.status = 'completed'
        GROUP BY month ORDER BY month
    """


def _first_value(row: Any) -> Any:
    if isinstance(row, dict):
        return next(iter(row.values()))
    return row[0]


def _row_counts(conn: Any) -> dict[str, int]:
    return {table: int(_first_value(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()))
            for table in TABLES}


def _monthly(conn: Any, backend: str) -> list[dict[str, Any]]:
    rows = conn.execute(_monthly_sql(backend)).fetchall()
    output = []
    for row in rows:
        values = dict(row) if hasattr(row, "keys") else {"month": row[0], "revenue": row[1], "gross_profit": row[2]}
        output.append(normalize_row(values))
    return output


def _manifest(dataset: dict[str, list[tuple[Any, ...]]], seed: int, database: str,
              counts: dict[str, int], monthly: list[dict[str, Any]]) -> dict[str, Any]:
    return {"seed": seed, "database": database, "dataset_sha256": _dataset_digest(dataset),
            "row_counts": counts,
            "monthly_completed_revenue": {row["month"]: row["revenue"] for row in monthly},
            "monthly_gross_profit": {row["month"]: row["gross_profit"] for row in monthly}}


def _init_sqlite(db_path: str | Path, seed: int, force: bool) -> dict[str, Any]:
    path = Path(db_path)
    if path.exists() and not force:
        raise FileExistsError(f"{path} уже существует; для пересоздания добавьте --force")
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    dataset = _generate_dataset(seed)
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    placeholders = {
        "customers": "?, ?, ?, ?", "products": "?, ?, ?, ?, ?", "orders": "?, ?, ?, ?, ?",
        "order_items": "?, ?, ?, ?, ?, ?, ?", "payments": "?, ?, ?, ?, ?", "returns": "?, ?, ?, ?, ?",
    }
    for table in TABLES:
        conn.executemany(f"INSERT INTO {table} VALUES ({placeholders[table]})", dataset[table])
    violations = conn.execute("PRAGMA foreign_key_check").fetchall()
    if violations:
        raise RuntimeError(f"Ошибки целостности: {violations[:3]}")
    conn.commit()
    counts = _row_counts(conn)
    # sqlite.Row нужен только здесь, чтобы сохранить имена колонок в manifest.
    conn.row_factory = sqlite3.Row
    monthly = _monthly(conn, "sqlite")
    conn.close()
    manifest = _manifest(dataset, seed, str(path), counts, monthly)
    manifest["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    manifest_path = path.with_suffix(".manifest.json")
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    return manifest


def _configure_postgres_reader(conn: Any, database_name: str) -> None:
    """Создаёт отдельную роль для agent/Gradio; вызывается только admin init-service."""
    reader = os.getenv("POSTGRES_READER_USER", "shop_reader")
    password = os.getenv("POSTGRES_READER_PASSWORD")
    if not password:
        return
    if not reader.replace("_", "").isalnum():
        raise ValueError("POSTGRES_READER_USER может содержать только буквы, цифры и _")
    from psycopg import sql
    role = sql.Identifier(reader)
    role_exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (reader,)).fetchone()
    if role_exists:
        conn.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(role, sql.Literal(password)))
    else:
        conn.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(role, sql.Literal(password)))
    conn.execute(sql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(role))
    conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(database_name), role))
    conn.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role))
    conn.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA public TO {}").format(role))
    conn.execute(sql.SQL("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO {}").format(role))


def _init_postgresql(database_url: str, seed: int, force: bool) -> dict[str, Any]:
    try:
        import psycopg
    except ImportError as exc:
        raise RuntimeError("Для PostgreSQL установите psycopg[binary] из requirements.txt") from exc
    dataset = _generate_dataset(seed)
    conn = psycopg.connect(database_url, connect_timeout=5)
    try:
        if force:
            conn.execute("DROP TABLE IF EXISTS returns, payments, order_items, orders, products, customers CASCADE")
        conn.execute(POSTGRES_SCHEMA_PATH.read_text(encoding="utf-8"))
        counts = _row_counts(conn)
        if any(counts.values()) and not all(counts.values()):
            raise RuntimeError(f"База заполнена частично: {counts}. Исправьте её или используйте --force")
        if not any(counts.values()):
            placeholders = {table: ", ".join(["%s"] * len(dataset[table][0])) for table in TABLES}
            for table in TABLES:
                with conn.cursor() as cursor:
                    cursor.executemany(f"INSERT INTO {table} VALUES ({placeholders[table]})", dataset[table])
            conn.commit()
        counts = _row_counts(conn)
        database_name = conn.execute("SELECT current_database()").fetchone()[0]
        _configure_postgres_reader(conn, database_name)
        conn.commit()
        conn.row_factory = __import__("psycopg.rows", fromlist=["dict_row"]).dict_row
        monthly = _monthly(conn, "postgresql")
        return _manifest(dataset, seed, "postgresql", counts, monthly)
    finally:
        conn.close()


def init_db(db_path: str | Path | None = None, seed: int = 42, force: bool = False) -> dict[str, Any]:
    target = resolve_database(db_path)
    if backend_for(target) == "postgresql":
        return _init_postgresql(target, seed, force)
    return _init_sqlite(target, seed, force)


def open_readonly(db_path: str | Path | None = None) -> Any:
    target = resolve_database(db_path)
    if backend_for(target) == "postgresql":
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise RuntimeError("Для PostgreSQL установите psycopg[binary] из requirements.txt") from exc
        conn = psycopg.connect(target, connect_timeout=3, row_factory=dict_row)
        conn.read_only = True
        return conn
    path = Path(target).resolve()
    if not path.exists():
        raise FileNotFoundError(f"База не найдена: {path}. Сначала запустите init-db")
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=.2)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def foreign_key_violations(conn: Any, backend: str) -> int:
    if backend == "sqlite":
        return len(conn.execute("PRAGMA foreign_key_check").fetchall())
    checks = [
        "SELECT COUNT(*) FROM orders o LEFT JOIN customers c ON c.customer_id=o.customer_id WHERE c.customer_id IS NULL",
        "SELECT COUNT(*) FROM order_items i LEFT JOIN orders o ON o.order_id=i.order_id WHERE o.order_id IS NULL",
        "SELECT COUNT(*) FROM order_items i LEFT JOIN products p ON p.product_id=i.product_id WHERE p.product_id IS NULL",
        "SELECT COUNT(*) FROM payments p LEFT JOIN orders o ON o.order_id=p.order_id WHERE o.order_id IS NULL",
        "SELECT COUNT(*) FROM returns r LEFT JOIN order_items i ON i.order_item_id=r.order_item_id WHERE i.order_item_id IS NULL",
    ]
    return sum(int(_first_value(conn.execute(query).fetchone())) for query in checks)


def database_healthcheck(db_path: str | Path | None = None) -> dict[str, Any]:
    target = resolve_database(db_path)
    backend = backend_for(target)
    conn = open_readonly(target)
    try:
        counts = _row_counts(conn)
        violations = foreign_key_violations(conn, backend)
        monthly = _monthly(conn, backend)
    finally:
        conn.close()
    readonly_conn = open_readonly(target)
    readonly_error = None
    try:
        readonly_conn.execute(
            "INSERT INTO products(product_id, product_name, category, unit_price, unit_cost) "
            "VALUES (999, 'readonly-check', 'Home', 1, 0.5)")
    except Exception as exc:
        readonly_error = str(exc)
    finally:
        readonly_conn.close()
    if violations:
        raise RuntimeError(f"Нарушена целостность: {violations}")
    if not all(counts.values()):
        raise RuntimeError(f"Есть пустые таблицы: {counts}")
    if not readonly_error:
        raise RuntimeError("База не открылась в read-only режиме")
    return {"status": "OK", "backend": backend, "row_counts": counts,
            "foreign_key_violations": 0, "readonly": True, "monthly_metrics": monthly}
