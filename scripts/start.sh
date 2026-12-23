#!/bin/sh
set -eu

# Контейнер стартует из /app; локально скрипт можно запускать из любого места.
cd "$(dirname "$0")/.."

# В Serverless Containers миграции можно отключить (RUN_MIGRATIONS=0),
# пока облачная БД ещё не подключена.
if [ "${RUN_MIGRATIONS:-1}" = "1" ]; then
  alembic upgrade head
  python -m app.seed
fi

exec uvicorn app.main:app \
  --host 0.0.0.0 \
  --port "${PORT:-8000}" \
  --proxy-headers \
  --forwarded-allow-ips="*"
