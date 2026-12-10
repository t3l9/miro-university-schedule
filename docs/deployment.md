# Воспроизводимая установка и обновление

## Поддерживаемое окружение

Референсный интерпретатор — **CPython 3.14.6**, закреплён в `.python-version`.
Минимальная поддерживаемая линия — 3.14; 3.15 и другие реализации Python пока не
поддерживаются. Для повторения проверок используйте именно 3.14.6. `run.py` проверяет
линию интерпретатора; `scripts/check_python.py` позволяет проверить её до запуска.

Целевые ОС: macOS и Linux с glibc (CI: macOS 14 и Ubuntu 24.04). Windows, Alpine/musl,
сетевые файловые системы и несколько серверов с общей БД не входят в этот способ
поставки. Сервис не требует сборки JavaScript: HTML/CSS/JS, иконки и шрифты находятся
в `app/static`. Native-пакеты Python устанавливаются из готовых wheels.

| Набор | Установка | Состав |
| --- | --- | --- |
| Runtime | `requirements.txt` | FastAPI, Uvicorn, Pydantic, requests, dotenv, Pillow и транзитивные зависимости |
| Test | `requirements-dev.txt` | Весь runtime + HTTP-клиент для unittest/API; без браузерного инструмента |
| Browser | `requirements-browser.txt` | Весь test + Playwright |
| Lock tools | `requirements-lock-tools.txt` | Отдельное окружение сопровождения для pip-tools; не нужно на сервере |

Все наборы ссылаются на `requirements/*.txt`: полное дерево с точными `==` и SHA-256
пакетов. Исходные прямые зависимости — `requirements/*.in`. Test ограничен runtime
lock, browser — test lock, поэтому наборы не меняют версии базовых библиотек.
Uvicorn используется с обычным h11; необязательные standard extras не требуются.
Установка с `--require-hashes --only-binary=:all:` проверяет артефакты и не запускает
сборку зависимостей из исходников. При отсутствии подходящего wheel установка
завершится ошибкой вместо неявного перехода к локальной сборке.

## Чистая установка

Установите CPython 3.14.6 выбранным менеджером Python. Не используйте виртуальное
окружение другого проекта и не переносите `.venv` между ОС или путями релизов.
Из корня этой копии репозитория:

```sh
python3.14 -m venv .venv
.venv/bin/python scripts/check_python.py
.venv/bin/python -m pip install --require-hashes --only-binary=:all: -r requirements.txt
.venv/bin/python -m pip check
cp .env.example .env
.venv/bin/python run.py
```

Основной редактор: `http://127.0.0.1:5001/`, контракт: `/docs` и `/openapi.json`.
Для локальной разработки можно задать `APP_RELOAD=1`. Поддерживаемый production-вход:

```sh
.venv/bin/python run.py --production
```

Он всегда запускает **один worker** и отключает reload даже при `APP_RELOAD=1`.
Не запускайте рядом второй процесс, `uvicorn --workers N` или ручной worker публикации.
Межпроцессные транзакции и lease остаются защитой от гонок, но масштабирование требует
отдельной эксплуатационной проверки и пока не является поддерживаемой конфигурацией.

## Данные и конфигурация

| Переменная | Production-путь / назначение |
| --- | --- |
| `PLANNER_STORAGE_FILE` | `/var/lib/university-schedule/planner-storage.json` — источник первоначального импорта; рабочая БД рядом, с суффиксом `.sqlite3` |
| `STORAGE_FILE` | `/var/lib/university-schedule/cnvs-storage.json` — независимая недельная модель, рабочая БД рядом |
| `BACKUP_DIR` | `/var/lib/university-schedule/backups` — полные копии доски и резервные копии обновлений |
| `CNVS_BOARD_ID`, `CNVS_BOARD_KEY` | Параметры внешней доски; ключ может быть пустым |
| `APP_HOST`, `APP_PORT` | `127.0.0.1`, `5001` |

Пути обеих моделей и имена файлов должны различаться. В production задавайте
абсолютные пути вне каталога релиза. SQLite, WAL/SHM и файлы `.operations` должны
находиться на одном локальном диске с правом записи для пользователя сервиса.
JSON рядом с уже созданной БД не является актуальным хранилищем: его замена не
перезаписывает БД. История и задания публикации находятся внутри SQLite.

Секреты и данные не включаются в релиз. Системное окружение имеет приоритет над
`.env`; в production не копируйте локальный `.env` в каталог приложения. API не
содержит авторизации, поэтому конфигурация слушает loopback. Удалённый доступ
требует настроенного защищённого доступа к этому интерфейсу.

## Linux: systemd

Готовый unit: `deploy/university-schedule.service`; настройки:
`deploy/production.env.example`. Это конфигурация для одного Linux-хоста с systemd.
Она не устанавливается автоматически.

Администратор создаёт пользователя `university-schedule`, принадлежащие ему
`/var/lib/university-schedule` и `backups` с режимом 700. Код и `.venv` размещаются
в `/opt/university-schedule/releases/<release-id>` и доступны сервису для чтения.
`/opt/university-schedule/current` — ссылка на выбранный релиз. Для каждого релиза
создаётся собственная `.venv` по runtime lock. Базовый Python также должен находиться
в доступном сервису системном каталоге (например, `/opt` или `/usr/local`): unit
закрывает доступ к home-каталогам, включая установленный там Python через pyenv. Файл окружения устанавливается как
`/etc/university-schedule.env`, владелец root, режим 600. Unit копируется в
`/etc/systemd/system/university-schedule.service`, затем:

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now university-schedule
curl --fail http://127.0.0.1:5001/api/health
curl --fail http://127.0.0.1:5001/api/ready
curl --fail http://127.0.0.1:5001/api/planner
sudo journalctl -u university-schedule -n 100 --no-pager
```

Первый GET здоровья не проверяет cnvs.app; GET расписания проверяет доступность
локальной БД и HTTP-контракта. `/api/ready` отдельно проверяет обе БД и исполнителя; подробности в [performance-observability.md](performance-observability.md). Unit использует штатный lifespan FastAPI, отдельный
пользователь, локальные данные, закрытый каталог `/tmp`, read-only код и мягкое
завершение процесса. На macOS поддерживается foreground-запуск той же команды;
автозапуск через launchd в поставку пока не входит.

## Обновление и откат

1. Подготовьте новый неизменяемый каталог релиза и новую `.venv`. Установите runtime
   по его lock, выполните проверки в отдельном тестовом окружении. Не обновляйте
   зависимости в работающей `.venv`.
2. Проверьте `/api/planner/publication` и `/api/board/operation`: дождитесь публикации,
   завершите/отмените незавершённую недельную операцию штатным API. Остановите сервис
   (`systemctl stop university-schedule`) и убедитесь, что все его процессы завершились.
3. До первого запуска нового кода создайте резервную копию обеих БД. Подставьте
   **новый** каталог релиза вместо `<new-release>`; команда читает конфигурацию,
   но не открывает репозиторий с миграцией:

   ```sh
   sudo sh -c 'set -a; . /etc/university-schedule.env; set +a; /opt/university-schedule/releases/<new-release>/.venv/bin/python /opt/university-schedule/releases/<new-release>/scripts/backup_data.py --stopped'
   ```

   Копирование идёт через SQLite Backup API, с `quick_check`, режимами 700/600 и
   SHA-256 в `manifest.json`. Manifest с `complete=true` появляется только после
   успешного копирования обеих БД и имеющихся исходных JSON. При ошибке обновление
   останавливают; каталог без manifest не считается готовой копией. Не копируйте
   только `.sqlite3` из работающего сервиса без WAL. Старый релиз сохраните.
4. Пока сервис остановлен, переключите `current` на новый каталог. Запустите сервис;
   миграции SQLite выполнятся транзакционно. Проверьте GET `/api/health`, `/api/ready`, `/api/planner`,
   `/api/planner/history`, `/api/board/operation`, прежние ревизию, занятия и ссылку
   последней публикации. Не запускайте публикацию как тест обновления: она создаёт
   внешнюю доску.
5. При сбое остановите новый процесс. Для отката восстановите **обе БД из одной
   завершённой копии в новый пустой каталог данных**, проверьте хеши из manifest и
   владельца/права, укажите новые абсолютные пути в `/etc/university-schedule.env`.
   Переключите код на соответствующий старый релиз и запустите. Не запускайте старый
   код поверх уже мигрированной БД и не оставляйте WAL/SHM от другой версии.

Копия содержит персональные данные расписания; храните её с теми же правами доступа,
что и рабочую БД. Срок и место внешнего хранения копий определяет владелец сервиса.
Для извлечения отдельной учебной ревизии без отката всей версии см.
[recovery-history.md](recovery-history.md).

## Тесты и CI

```sh
.venv/bin/python -m pip install --require-hashes --only-binary=:all: -r requirements-dev.txt
.venv/bin/python -m unittest discover -s tests -v
.venv/bin/python -m pip install --require-hashes --only-binary=:all: -r requirements-browser.txt
.venv/bin/python -m playwright install --only-shell chromium
.venv/bin/python tests/run_browser.py
```

На Linux могут потребоваться системные библиотеки Chromium:
`python -m playwright install --with-deps --only-shell chromium` (в CI используется
этот вариант). Chromium скачивается для зафиксированной версии Playwright;
конкретная revision браузера включена в его пакет. Системный Chrome не выбирается
автоматически. Только для диагностики можно явно задать
`PLAYWRIGHT_CHROMIUM_EXECUTABLE=/absolute/path/to/browser`; такой запуск не заменяет
проверку с версионным Chromium.

`tests/run_browser.py resources editor` запускает выбранные сценарии; без аргументов
запускаются все шесть. Каждый получает временные БД, свободный порт и запрет внешних
операций cnvs.app. Импортирование browser_editor больше не пишет на фиксированный
порт. `browser_visual.py` также использует изолированный сервер.

`.github/workflows/checks.yml` устанавливает окружения из lock с хешами, выполняет
`pip check`, unittest, синтаксическую проверку JS и все браузерные сценарии на macOS
и Ubuntu с Python из `.python-version`. Actions закреплены по commit SHA.
Удалённый workflow требует отправки репозитория в GitHub; наличие файла не означает,
что он уже выполнен там. CI не развёртывает сервис и не публикует доски.

## Обновление зависимостей

Создайте отдельное окружение для `requirements-lock-tools.txt` с `--require-hashes`.
Измените прямые версии в `.in`, затем выполните:

```sh
/path/to/lock-env/bin/python scripts/compile_locks.py
```

Скрипт регенерирует runtime → test → browser → lock-tools, сохраняя прежние
транзитивные версии, когда ограничения позволяют. Для намеренного обновления
транзитивной версии используйте pip-compile с `--upgrade-package <name>` для нужного
профиля, затем снова весь скрипт. Изучите diff lock, повторите чистую установку,
`pip check`, unit и browser проверки на обеих ОС. Lock-файлы не заменяют регулярную
проверку исправлений безопасности. Публикуемый релиз включает `.in`, lock-файлы,
`.python-version`, статические файлы и инструкции; `.venv`, `.env`, БД и backup
из релиза исключаются.

## Что проверено локально

На macOS arm64, CPython 3.14.6 выполнены чистые установки runtime → test → browser
с `--require-hashes --only-binary=:all:`, `pip check`, 109 unittest/API-проверок и все
шесть браузерных сценариев с Chromium headless shell из Playwright (без системного
Chrome). Четыре lock-файла регенерируются побайтно одинаково закреплённым pip-tools.
Отдельно проверен реальный `run.py --production` на временных данных: один процесс,
reload отключён при APP_RELOAD=1, GET health/planner/OpenAPI и штатное завершение.
Проверены копирование данных из WAL и неизменность источников backup.

Linux CI и запуск systemd на этом Mac не выполнялись. Unit подготовлен для
администраторской установки; удалённый CI запустится после отправки репозитория.

Остановка публикации: grace задаёт `PUBLICATION_SHUTDOWN_SECONDS` (default=10).
После grace отзывается владение незавершённым заданием; сетевой POST не повторяется
автоматически. При увеличении grace обеспечьте запас TimeoutStopSec сверх grace +
30 секунд на SQLite lock. Неизменяемые static-URL меняются при старте нового релиза;
обновите открытые вкладки после выкладки. Журналы запросов и заданий — JSON с request_id.
