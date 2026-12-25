# Аудит-Lite Клининг

Лёгкий сервис контроля качества уборки для клининговых компаний с 3–30 объектами коммерческой уборки (БЦ, офисы, ТЦ, франшизы).

**Что делает продукт:** AI собирает черновик чек-листа, проверяющий с телефона проходит проверку с фото и распознаванием бумажного журнала, из провалов создаются задачи с фото «после», а заказчик получает отчёт по ссылке.

## Стек

Python 3.12, FastAPI, Jinja2, HTMX, SQLAlchemy 2.0, Alembic, PostgreSQL 16, Pydantic v2, Pillow, httpx → Yandex AI Studio, pytest, ruff, Docker Compose, Yandex Cloud.

## Быстрый старт

```bash
cp .env.example .env   # при необходимости заполнить ключи
docker compose up -d --build
# приложение: http://localhost:8000
```

При старте применяются миграции и создаются демо-данные. Если порт 8000 занят: `APP_PORT=8010 docker compose up -d --build`.

## Демо-доступы

При `DEMO_MODE=true` аккаунты показаны на `/login` (пароль у всех `demo12345`):

- `owner@demo.local` — владелец
- `worker@demo.local` — исполнитель (Мария)

## Карта репозитория

| Файл / папка | Что внутри |
|---|---|
| `app/main.py` | FastAPI-приложение, middleware, подключение роутеров и `/api/health` |
| `app/config.py` | настройки из переменных окружения |
| `app/models.py` | SQLAlchemy-модели: компании, пользователи, объекты, шаблоны, проверки, задачи, фото, заявки, события, AI-лог |
| `app/routers/` | роуты: `public.py` — лендинг, форма, публичный отчёт; `auth.py` — вход/регистрация; `dashboard.py`, `points.py`, `team.py` — кабинет; `templates.py` — шаблоны и AI-черновик; `inspections.py`, `photos.py` — проверки, OCR и фото; `tasks.py` — задачи |
| `app/services/` | логика: `ai.py` — Yandex AI Studio; `ocr_parsers.py` — даты и пропуски журнала; `scoring.py` — балл; `task_state.py` — статусы задач; `storage.py` — фото в S3/локально; `events.py` — события воронки |
| `app/templates/` | Jinja2-шаблоны: лендинг, кабинет, отчёт, формы |
| `app/static/` | стили `css/app.css` и статика |
| `alembic/` | миграции БД |
| `tests/` | тесты скоринга и статусов задач |
| `Dockerfile`, `docker-compose.yml`, `scripts/start.sh` | сборка, запуск и миграции в Docker |
| `docs/` | архитектура, продукт, журнал AI, GTM и рабочие материалы |

## Воронка событий

События продуктовой воронки пишутся в таблицу `events`: `user_registered` → `template_created` → `inspection_completed` → `task_created` (плюс служебные `member_added`, `task_closed`, `ocr_applied`, `report_viewed`). Конверсии по workspace считаются запросом:

```sql
SELECT
  count(DISTINCT workspace_id) FILTER (WHERE name = 'user_registered') AS registered,
  count(DISTINCT workspace_id) FILTER (WHERE name = 'template_created') AS template_created,
  count(DISTINCT workspace_id) FILTER (WHERE name = 'inspection_completed') AS inspection_completed,
  count(DISTINCT workspace_id) FILTER (WHERE name = 'task_created') AS task_created
FROM events;
```

## Публичный адрес

https://bba48627tj6ujldog82l.containers.yandexcloud.net/

## Проверки

```bash
uv run ruff check .
uv run pytest          # тесты ключевой логики: подсчёт балла и статусы задач
```
