# PostgreSQL и файлы без Supabase

Режим `SERVICE_SOURCE=postgres` использует обычный PostgreSQL и приватный файловый каталог.
Для заявок и вложений не нужны REST API, Auth или Storage Supabase. Dify остаётся
отдельной зависимостью бота. Учётные записи приложения и роли по-прежнему проверяет bridge.

## Что восстановлено локально

Из исходного архива восстановлены схемы **public, auth, storage**, их данные,
ограничения, индексы и триггеры. `auth` сохранена для существующих UUID профилей и
внешних ключей; сервер Supabase Auth не запускается. `storage.objects` — сохранённый
каталог метаданных. Служебные схемы GraphQL/Realtime/Vault и членство в публикации
Supabase Realtime не используются. Исходный полный архив сохранён отдельно.

На момент исходной копии: 675 заявок, 93 ЖК, 587 квартир, 20 профилей,
1 165 записей истории, 278 записей media. 425 реальных объектов (1 334 278 844 байта)
скопированы из трёх бакетов: request-media, request-history, closing-private.
Метаданные и сами файлы считаются отдельно: в Storage есть объекты без записи media.
Все файлы сохранены, в том числе закрывающие документы; специализированные сценарии
закрывающих документов исходного DoorApp этим переносом не реализуются.

При работе с локальной копией тестовые заявки добавляются только туда.
Эта копия не синхронизируется обратно с Supabase.

## Настройки worker

```dotenv
SERVICE_SOURCE=postgres
SERVICE_DATABASE_URL=postgresql://entryx_service:URL_ENCODED_PASSWORD@service-db:5432/entryx_service
SERVICE_FILES_DIR=/data/service-files
SERVICE_TASKS_DB=/data/service-tasks.db
```

Ключи `SERVICE_SUPABASE_URL/KEY` в этом режиме не используются.
`SERVICE_DATABASE_URL` хранить только в приватном env worker; bridge нужен только
`SERVICE_API_URL` и общий `SERVICE_API_SECRET`.

Операции с таблицами ограничены списком; SQL-параметры передаются отдельно от SQL.
Заявки, квартиры, media и история доступны для записи; профили и ЖК — для чтения.
Для worker создаётся отдельный PostgreSQL-пользователь без superuser/bypassrls;
доступ задаётся политиками на нужных таблицах. Версии `updated_at` проверяются
на уровне SQL, чтобы старая карточка не перезаписала свежие изменения.

## Файлы

Файл определяется парой `bucket + исходный ключ`. На диске используется SHA256
этой пары: `service-files/objects/<первые 2 символа>/<hash>`. Исходные ключи в БД
не переписываются, поэтому старые и новые вложения открываются одинаково.
Файлы не раздаются общим публичным каталогом: доступ проверяется через карточку.
Новые файлы пишутся в свой каталог; очистка после ошибки БД не затрагивает старые.

Перенос Storage:

```bash
# SOURCE_SUPABASE_URL и SOURCE_SUPABASE_KEY передать через защищённое окружение.
python tools/migrate_service_storage.py \
  --manifest /private/storage-manifest.json \
  --destination service-api/data/app/service-files
```

Нужен manifest со списком `{bucket,name,size,etag}` из той же копии БД.
Скрипт сравнивает размеры/ETag, сохраняет SHA256 и проверяет уже скачанные файлы
при повторном запуске. Отчёт — `migration-report.json`, индекс — `migration-index.json`.
При изменении исходных объектов после snapshot скрипт не считает их успешно перенесёнными.
Не публиковать manifest/index: имена объектов могут содержать данные клиентов.

## Перенос на хостинг

**До переключения:** временно остановить изменение заявок в DoorApp, сделать свежий
дамп и manifest, докопировать изменившиеся файлы. Старая копия не включает записи,
добавленные после момента выгрузки. Согласованно сохранить service SQLite из bridge
(назначения, задачи, переписку, договорные данные) в новый app volume через
`tools/migrate_service_data.py --runtime-root /data`; не заменять их пустыми базами.

В `bridge/.env` нужны случайные значения `SERVICE_API_SECRET`, `SERVICE_DB_ADMIN_PASSWORD`
и `SERVICE_DB_PASSWORD`. Для последнего использовать URL-safe пароль, например
`secrets.token_urlsafe(40)`, потому что Compose вставляет его в URL.
В `service-api/.env` сохранить настройки Dify; Supabase-ключи worker больше не нужны.

Каталоги постоянных данных:

- `service-api/data/postgres` — PostgreSQL (владелец контейнера Postgres);
- `service-api/data/app` — SQLite, договорные файлы и `service-files` (UID 10001);
- `service-api/data/restore-logs` — приватные логи восстановления;
- `service-api/backups/database.dump` — архив для первичного восстановления, вне Git.

Не выполнять `chown -R 10001` для всей `service-api/data`: внутри отдельно находится
volume PostgreSQL. Менять владельца только `service-api/data/app`.
Не монтировать каталог нативной Windows PostgreSQL в Linux-контейнер: переносить
логическим архивом и восстанавливать заново.

Из `bridge`, с установленным Docker Compose, на текущем сервере:

```bash
compose_service() {
  docker compose -f docker-compose.yml -f compose.server.yaml \
    -f compose.service-api.yaml -f compose.service-api.server.yaml \
    -f compose.service-postgres.yaml "$@"
}
mkdir -p ../service-api/data/app ../service-api/backups
sudo chown -R 10001:10001 ../service-api/data/app
compose_service up -d service-db
compose_service run --rm --build service-restore
compose_service up -d --build bridge service-api
```

Восстановление создаёт **новую** базу `entryx_service`. Если она уже существует,
скрипт останавливается; ничего не удаляет и не перезаписывает.
Служебные role definitions создаются без LOGIN; Auth Supabase с ними не запускается.
Для повторной миграции выбрать новое имя целевой базы и согласованно изменить URL.
Текущие Twenty/Dify контейнеры пересоздавать не требуется.

**CI/CD:** тесты уже поднимают PostgreSQL 17 и проверяют адаптер. Текущий серверный
`server-deploy.sh` всё ещё обновляет только bridge. Перед production-переключением
добавить в deploy и rollback сборку service-api, указанные Compose overlays и проверку
его health/readiness. Автоматически выполнять первичное восстановление при каждом
deploy нельзя. Первое переключение и свежий snapshot — отдельная операция.

## Проверка и откат

Проверить количество всех таблиц, чтение старых вложений, создание/повтор создания,
назначение, права исполнителя, загрузку нового фото, отчёт, проверку и закрытие.
У `/health` проверяется живость процесса; доступ к PostgreSQL проверять отдельно
авторизованным запросом списка/карточки.

Бэкап: `pg_dump` своей PostgreSQL + весь `data/app` (особенно SQLite и service-files)
+ приватные env в защищённом хранилище. Копирование одного volume PostgreSQL на ходу
не заменяет согласованный бэкап. Периодически проверять восстановление.

Откат образа не переносит данные обратно в Supabase. После начала работы в своей
БД обратное переключение требует отдельно перенести новые записи и файлы;
иначе пользователи увидят старое состояние. Оригинальную Supabase пока сохранить.

## Тесты

Обычный набор: `python -m unittest discover -s bridge/tests -p 'test_*.py' -v`.
Для native-тестов передать `SERVICE_TEST_DATABASE_URL` отдельной **пустой** БД с именем,
заканчивающимся `_test`; тесты откажутся использовать непустую БД или другое имя.
CI создаёт такую БД автоматически. Тестовые пароли из workflow используются только
в изолированном CI-контейнере и не подходят для production.
