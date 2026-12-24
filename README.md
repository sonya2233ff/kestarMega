# Kestar Property Services — локальний генератор оголошень

Консольний інструмент для **Kestar Property Services** (Vaughan, GTA).
Він зберігає шаблони оголошень, підхоплює фото з локальних папок, збирає унікальний текст
і записує чернетки в SQLite. Постинг на майданчики лишається **ручним**: програма нічого
не публікує в інтернет і не потребує API-ключів.

Контакти, послуги й фото взяті з публічних сторінок
[kestar.ca](https://kestar.ca/#quote) та [demolitionbrothers.ca](https://demolitionbrothers.ca/).
Телефон: `647-770-4820`. Email: `kestarpropertyservices@gmail.com`.
Запит ціни: https://kestar.ca/#quote

## Можливості

- YAML-шаблони в `templates/` (10+ заголовків і 10+ описів на категорію)
- Випадкова комбінація: заголовок + опис + локація + оффер
- Фото з `images/<category>/`
- SQLite: таблиці `ads` і `templates_history`
- CLI: додати одне оголошення, додати всі категорії, список, експорт

Категорії: `renovation`, `demolition`, `drywall`, `painting`, `tiling`.
Додатковий шаблон: `general`.

## Вимоги

- Python 3.11+
- Локальний диск для бази, шаблонів і фото

## Встановлення

```bash
git clone https://github.com/sonya2233ff/kestarMega.git
cd kestarMega
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

За потреби відредагуйте `config.yaml`: назва, телефон, сайт, міста, шлях до бази.

У `images/` уже лежать фото з власних об'єктів Kestar:
демонтаж, гіпсокартон, фарбування, плитка/ванна, загальні кадри.
Можна додати свої файли в ті самі папки. Підтримуються
`.jpg`, `.jpeg`, `.png`, `.webp`, `.gif`, `.bmp`.

## Команди

Додати одне оголошення:

```bash
python main.py add --category painting --location Vaughan
```

Додати по одному оголошенню для всіх категорій з `config.yaml`:

```bash
python main.py add-all
```

Переглянути збережені оголошення:

```bash
python main.py list
python main.py list --category painting --status pending
```

Експорт для ручного постингу:

```bash
python main.py export --format csv --output posts_today.csv
python main.py export --format json --output posts_today.json
python main.py export --format txt --output posts_today.txt
```

Допоміжні команди:

```bash
python main.py categories
python main.py mark --id 1 --status posted
python main.py mark --id 2 --status failed
```

Статуси в базі: `pending`, `posted`, `failed`.
Нові чернетки завжди створюються як `pending`.

## Структура

```text
kestarMega/
├── main.py
├── config.yaml
├── requirements.txt
├── README.md
├── db/
│   ├── __init__.py
│   └── database.py
├── generators/
│   ├── __init__.py
│   └── text_generator.py
├── templates/
│   ├── renovation.yaml
│   ├── demolition.yaml
│   ├── drywall.yaml
│   ├── painting.yaml
│   ├── tiling.yaml
│   └── general.yaml
└── images/
    ├── renovation/
    ├── demolition/
    ├── drywall/
    ├── painting/
    ├── tiling/
    └── general/
```

База за замовчуванням: `kestar.db` у корені репозиторію.

## Таблиці SQLite

`ads`: `id`, `platform`, `category`, `title`, `description`, `location`, `status`, `posted_at`, `created_at`

`templates_history`: `id`, `category`, `template_used`, `variations_count`

## Помилки

Команда завершується з кодом `1` і коротким повідомленням, якщо:

- немає `config.yaml` або шаблону категорії
- YAML пошкоджений
- у шаблоні менше 10 заголовків чи описів
- SQLite або файл експорту недоступні для запису

## Обмеження

Інструмент готує текст і список локальних фото. Він не логіниться на Kijiji, Facebook
чи інші майданчики і не надсилає оголошення автоматично.

Тексти описують реальні послуги з сайту: внутрішній демонтаж, гіпсокартон,
косметичний ремонт і фарбування в рамках turnover. Плитка в шаблонах — це
зняття плитки, демонтаж ванної та готові душові з фото робіт, а не окрема
реклама плиточника.
