# Kestar Property Services — локальний генератор оголошень

Консольний інструмент для **Kestar Property Services** (Vaughan, GTA).
Він зберігає шаблони оголошень, підхоплює фото з локальних папок, збирає унікальний текст
і записує чернетки в SQLite. Чернетки можна публікувати на Kijiji або Facebook
Marketplace через Playwright після заповнення `accounts.yaml`.

Контакти, послуги й фото взяті з публічних сторінок
[kestar.ca](https://kestar.ca/#quote) та [demolitionbrothers.ca](https://demolitionbrothers.ca/).
Телефон: `647-770-4820`. Email: `kestarpropertyservices@gmail.com`.
Запит ціни: https://kestar.ca/#quote

## Можливості

- YAML-шаблони в `templates/` (10+ заголовків і 10+ описів на категорію)
- Випадкова комбінація: заголовок + опис + локація + оффер
- Фото з `images/<category>/`
- SQLite: таблиці `ads` і `templates_history`
- CLI: додати одне оголошення, додати всі категорії, список, експорт, статистика, постинг
- Планувальник `scheduler.py` для автоматичної публікації чернеток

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
python -m playwright install chromium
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
python main.py list --category painting --status draft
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

Статуси в базі: `draft`, `posted`, `failed`.
Нові чернетки завжди створюються як `draft`.
Старий статус `pending` при відкритті бази переноситься в `draft`.

Статистика:

```bash
python main.py stats
```

Перед постингом запустіть звичайний Google Chrome з віддаленим налагодженням
і залиште це вікно відкритим. Playwright підключається до вже відкритого Chrome
на порту `9222` і не запускає окремий браузер.

Windows (PowerShell), після повного закриття Chrome:

```powershell
& "C:\Program Files\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9222 --user-data-dir="$env:LOCALAPPDATA\kestar-chrome"
```

У цьому вікні увійдіть на Kijiji і Facebook. Якщо сайт просить код з email,
введіть його один раз у цьому Chrome. Потім запускайте постинг, не закриваючи Chrome.

Playwright-селектори лишаються основним шляхом. Локальна vision-модель
потрібна лише тоді, коли обов'язкове поле або кнопка не знайдені. Знімок
сторінки йде тільки на Ollama на цьому комп'ютері (`http://127.0.0.1:11434`).
Платні хмарні API не використовуються, логін і пароль у модель не надсилаються.

Windows: встановіть Ollama, завантажте малу локальну модель і залиште її запущеною.

```powershell
irm https://ollama.com/install.ps1 | iex
ollama pull moondream
```

Після встановлення Ollama працює у фоні і слухає `http://127.0.0.1:11434`.
Залиште Ollama запущеним, поки постите оголошення. Замість `moondream` можна
взяти `llava`: `ollama pull llava`, потім `$env:KESTAR_VISION_MODEL="llava"`.
Якщо селектори спрацювали, Ollama не викликається і може бути вимкнена.
Якщо обов'язковий елемент не знайдено, а Ollama не запущена, постинг
завершується з явною помилкою і не блокує звичайний шлях селекторів.

Опублікувати одне оголошення (потрібні логін і пароль у `accounts.yaml`,
якщо сесія в Chrome ще не увійшла):

```bash
python main.py post --id 1 --platform kijiji
python main.py post --id 1 --platform facebook --dry-run
```

За замовчуванням Kijiji сам обирає категорію Services за чернеткою.
Щоб вибрати категорію вручну, додайте `--choose-category`. Після заголовка
постинг зупиняється на кроці категорії і чекає, поки оператор вибере її
у вже відкритому вікні Chrome. Далі форма заповнюється як звичайно.
Якщо після цього вибору Kijiji вимагає оплату, постинг зупиняється і
повідомляє, що потрібна оплата. Оплату скрипт не проводить.

```bash
python main.py post --id 1 --platform kijiji --choose-category
python main.py post --id 1 --platform kijiji --choose-category --dry-run
python scheduler.py --once --choose-category
python scheduler.py --choose-category
```

Планувальник:

```bash
python scheduler.py
python scheduler.py --once
python main.py schedule
```

## Структура

```text
kestarMega/
├── main.py
├── scheduler.py
├── config.yaml
├── accounts.yaml
├── requirements.txt
├── README.md
├── db/
│   ├── __init__.py
│   └── database.py
├── generators/
│   ├── __init__.py
│   └── text_generator.py
├── posters/
│   ├── base.py
│   ├── facebook.py
│   ├── kijiji.py
│   └── vision.py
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

`ads`: `id`, `platform`, `category`, `title`, `description`, `location`, `status`, `posted_at`, `created_at`, `post_url`, `error_log`, `schedule_at`

`templates_history`: `id`, `category`, `template_used`, `variations_count`

## Помилки

Команда завершується з кодом `1` і коротким повідомленням, якщо:

- немає `config.yaml` або шаблону категорії
- YAML пошкоджений
- у шаблоні менше 10 заголовків чи описів
- SQLite або файл експорту недоступні для запису

## Обмеження

Чернетки можна публікувати на Kijiji або Facebook Marketplace через Playwright,
який підключається до вже відкритого Chrome на `http://127.0.0.1:9222`.
Якщо Chrome не слухає цей порт, `start()` завершується з явною помилкою.
Заповніть `accounts.yaml` на випадок, якщо сесія в Chrome ще не увійшла.
Без логіна й пароля команди `post` і `schedule` завершуються з помилкою
і не змінюють статус чернетки, доки немає збереженої сесії. Стара адреса
Kijiji `/p-ad.html` зараз повертає 404; постинг відкриває
`https://www.kijiji.ca/p-select-category.html`. Без входу ця адреса
перенаправляє на `id.kijiji.ca`. Після входу Kijiji спочатку просить
заголовок оголошення і кнопку Next, потім показує дерево категорій
кнопками, а не випадний список Category. Чернетки Kestar ідуть у
Services → Skilled Trades → відповідну підкатегорію послуги.
З `--choose-category` автоматичний вибір не виконується: оператор сам
клікає категорію в Chrome, після чого постинг продовжується.
Після категорії постинг заповнює форму деталей, додає фото з оголошення
(WebP конвертується в JPEG, бо Kijiji приймає JPEG/PNG/GIF/BMP) і ставить
локацію з міста оголошення або `Vaughan, ON`, якщо адреси немає. Kijiji
приймає локацію як поштовий індекс або адресу зі списку підказок.
`--dry-run` заповнює форму і не публікує оголошення. Без входу в Kijiji
форму деталей у цьому середовищі перевірити не можна.
Якщо Playwright не знаходить обов'язкове поле чи кнопку, постинг робить
знімок і питає локальну модель `moondream` через Ollama, куди клікнути
або що заповнити. Chrome як і раніше підключається на порту `9222`.

Тексти описують реальні послуги з сайту: внутрішній демонтаж, гіпсокартон,
косметичний ремонт і фарбування в рамках turnover. Плитка в шаблонах — це
зняття плитки, демонтаж ванної та готові душові з фото робіт, а не окрема
реклама плиточника.
