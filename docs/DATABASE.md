# База данных

## 1. Зачем синтетический датасет

База создаётся детерминированным генератором. В Docker Compose это PostgreSQL 16.11 в отдельном сервисе с зафиксированным image digest; для локальной разработки доступен SQLite. Это даёт:

- одинаковые данные у автора, проверяющего и CI;
- заранее известные бизнес-аномалии;
- безопасные эксперименты с SQL и сбоями;
- независимый gold SQL для числовой оценки.

Источник истины — `src/shop_agent/schema.sql`, `src/shop_agent/schema_postgresql.sql` и `src/shop_agent/database.py`, а не бинарный файл или Docker volume.

## 2. Создание и пересоздание

### Docker Compose

```bash
cd docker
docker compose up -d
```

`db-init` автоматически создаёт схему и заполняет только пустые таблицы. Он получает admin credentials, создаёт отдельную роль `shop_reader` и завершается. Gradio и CLI получают только reader credentials. Повторный `up` идемпотентен и не очищает volume.

### Локальный SQLite

```bash
python -m shop_agent.cli init-db --force
```

Параметры:

```bash
python -m shop_agent.cli --db data/other.db init-db --seed 42 --force
```

Без `--force` существующая база не удаляется. Seed меняет случайную последовательность генератора; для приложенных результатов используется 42.

После создания появляются:

```text
data/shop.db
data/shop.manifest.json
```

Manifest содержит SHA-256 SQLite-файла, `dataset_sha256` канонических сгенерированных строк, число строк, месячную выручку и валовую прибыль. `dataset_sha256` позволяет сравнить исходный набор между SQLite и PostgreSQL. SHA бинарного SQLite-файла не является кроссплатформенной золотой константой. В PostgreSQL manifest возвращается в stdout `db-init`, а не создаётся как файл внутри volume.

## 3. Схема

```text
customers ──< orders >── order_items >── products
                 │              │
                 │              └──< returns
                 └── payments (1:1)
```

### `customers`

| Поле | Смысл |
|---|---|
| `customer_id` | PK |
| `region` | North, South, East, West |
| `segment` | retail или business |
| `created_at` | Дата создания |

### `products`

| Поле | Смысл |
|---|---|
| `product_id` | PK |
| `product_name` | Название |
| `category` | Electronics, Home, Beauty, Sports |
| `unit_price` | Каталожная цена |
| `unit_cost` | Учебная себестоимость единицы товара |

### `orders`

| Поле | Смысл |
|---|---|
| `order_id` | PK |
| `customer_id` | FK на клиента |
| `order_date` | Дата ISO `YYYY-MM-DD` |
| `status` | completed, cancelled, pending |
| `channel` | web, mobile, offline |

### `order_items`

| Поле | Смысл |
|---|---|
| `order_item_id` | PK |
| `order_id` | FK на заказ |
| `product_id` | FK на товар |
| `quantity` | Количество |
| `unit_price` | Цена на момент заказа |
| `discount` | Скидка от 0 до 1 |
| `unit_cost` | Себестоимость единицы на момент заказа |

### `payments`

Один платёж на заказ: `amount`, `payment_status`, `paid_at`. В учебных метриках выручка считается по позициям, а не по платежам, чтобы определение было явным и одинаковым во всех сценариях.

### `returns`

Возврат привязан к `order_item_id`, а не ко всему заказу. Поэтому возвраты по категориям не дублируются на заказы с несколькими категориями.

## 4. Контрольные значения

При seed=42:

| Таблица | Строк |
|---|---:|
| customers | 240 |
| products | 40 |
| orders | 1120 |
| order_items | 2277 |
| payments | 1120 |
| returns | 64 |

Месяцы заказов: январь–июнь 2025. В апреле 220 заказов, в мае 150, в июне 240. В мае дополнительно смещён спрос с Electronics и повышена вероятность возврата по этой категории. Статусы `cancelled` и `pending` не входят в выручку completed-заказов.

Контрольные агрегаты, одинаковые для SQLite и PostgreSQL:

| Месяц | Выручка completed | Валовая прибыль |
|---|---:|---:|
| 2025-01 | 202066.79 | 47878.85 |
| 2025-02 | 185416.88 | 44106.31 |
| 2025-03 | 219360.31 | 50616.21 |
| 2025-04 | 246358.45 | 58706.61 |
| 2025-05 | 127101.93 | 34275.80 |
| 2025-06 | 262026.48 | 62510.62 |

## 5. Бизнес-определения

### Валовая выручка completed-заказов

```sql
SUM(oi.quantity * oi.unit_price * (1 - oi.discount))
```

с условием:

```sql
o.status = 'completed'
```

### Валовая прибыль completed-заказов

```sql
SUM(oi.quantity * (oi.unit_price * (1 - oi.discount) - oi.unit_cost))
```

также только при `o.status = 'completed'`. Себестоимость хранится в позиции заказа, чтобы последующее изменение каталога не переписывало историю. Это **валовая**, а не чистая прибыль: возвраты, налоги, логистика и операционные расходы не вычитаются.

### Число заказов и единиц

```sql
COUNT(DISTINCT o.order_id) AS orders_count,
SUM(oi.quantity) AS units_sold
```

`DISTINCT` предотвращает умножение числа заказов на количество позиций. Эти метрики описывают продажи покупателям. Таблиц поставщиков и закупок у поставщиков нет.

### Период

Для дат используются полуоткрытые интервалы:

```sql
o.order_date >= '2025-04-01' AND o.order_date < '2025-07-01'
```

Это надёжнее `BETWEEN`, если позднее появится время.

### Средний чек

Сначала выручка агрегируется до одной строки на заказ, затем считается `AVG(order_revenue)`. Нельзя усреднять позиции заказа — это другая метрика.

### Повторный клиент

Клиент с минимум двумя completed-заказами внутри одного периода. Знаменатель — все клиенты минимум с одним completed-заказом в том же периоде.

### Доля возвратов

```text
SUM(refund_amount) / SUM(gross_item_revenue) × 100%
```

для позиций completed-заказов выбранного периода. Возврат связывается через `order_item_id`.

## 6. Проверка

```bash
python -m shop_agent.cli check-db
```

Команда:

- открывает БД в read-only режиме;
- считает строки;
- выполняет `PRAGMA foreign_key_check` в SQLite либо независимые FK orphan checks в PostgreSQL;
- убеждается, что `INSERT` запрещён отдельным read-only подключением;
- возвращает месячную выручку и валовую прибыль.

Ручной SQL через Python, если SQLite CLI не установлен:

```bash
python - <<'PY'
import sqlite3
conn = sqlite3.connect('file:data/shop.db?mode=ro', uri=True)
conn.row_factory = sqlite3.Row
for row in conn.execute('''
    SELECT strftime('%Y-%m', o.order_date) AS month,
           ROUND(SUM(oi.quantity * oi.unit_price * (1 - oi.discount)), 2) AS revenue
    FROM orders o
    JOIN order_items oi ON oi.order_id = o.order_id
    WHERE o.status = 'completed'
    GROUP BY month ORDER BY month
'''):
    print(dict(row))
conn.close()
PY
```

Если установлен `sqlite3`:

```bash
sqlite3 -readonly data/shop.db ".tables"
sqlite3 -readonly data/shop.db "SELECT status, COUNT(*) FROM orders GROUP BY status;"
```

### PostgreSQL из Compose

```bash
cd docker
docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
```

Для внешнего SQL-клиента на самом сервере: host `localhost`, port `5433`. Агент подключается не к этому published port, а к `postgres:5432` внутри `shop-net`. Reader role имеет `default_transaction_read_only=on` и только `SELECT`; admin role используется только `db-init`.

## 7. Как добавить свои данные

1. Измените оба DDL — `schema.sql` и `schema_postgresql.sql`, сохранив ограничения и индексы.
2. Измените генератор и контрольные значения.
3. Добавьте новые таблицы в `ALLOWED_TABLES` только после проверки угроз.
4. Обновите `SCHEMA_DOC` в `planners.py`.
5. Добавьте gold SQL и пользовательские сценарии.
6. Запустите `pytest` и полный smoke.

Не редактируйте базу вручную между сравниваемыми прогонами: agent и baseline должны видеть одинаковые данные.
