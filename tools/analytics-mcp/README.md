# Entryx Analytics MCP

Сервер работает локально через stdio в Windows. Каждый вызов заново читает сводку Entryx по HTTPS. Доступны только entryx_current и entryx_report. У сервера нет инструментов для редактирования, доступа к документам, чтения переписки или выполнения произвольных запросов.

## Установка для текущего пользователя

Выполните из корня проекта в PowerShell.

```powershell
$dir = Join-Path $env:LOCALAPPDATA 'Entryx/analytics-mcp'
New-Item -ItemType Directory -Force $dir | Out-Null
Copy-Item tools/analytics-mcp/*.py $dir
uv venv --python 3.11 "$dir/venv"
$python = "$dir/venv/Scripts/python.exe"
uv pip install --python $python -r tools/analytics-mcp/requirements.txt
& $python -I "$dir/pair.py"
claude mcp add --scope local --transport stdio entryx-analytics -- $python -I "$dir/server.py"
```

Для Claude Desktop добавьте в mcpServers запись entryx-analytics с command, равным абсолютному пути к python.exe из окружения, и args из двух элементов, -I и абсолютного пути к server.py. Полностью перезапустите приложение. Не добавляйте пароли и ключи в конфигурацию Claude.

## Доступ и выборки

Владелец доступа — администратор Entryx. Повторный запуск pair.py заменяет его предыдущий ключ аналитики. Ключ действует 90 дней и хранится с защитой Windows DPAPI. Для досрочного отзыва запустите pair.py с --revoke. На сервере хранится хеш. Смена версии учётной записи или потеря прав администратора блокируют ключ.

Данные сводки уходят выбранному клиенту ИИ при вызове инструмента. Claude получает агрегаты по ролям и стадиям. Выборка unmarked исключает названия с признаками демо и тестов, marked содержит только отмеченные названия, all объединяет их. Фильтр по названию неточен. Отчёты на сайте используют собственную фильтрацию, потому итог может отличаться. Открытые задачи и монтаж относятся к моменту вызова. Периоды 7, 30, 90, 180 и 365 дней относятся к историческим показателям. Если paid_missing_amount больше нуля, сумма по оплаченным сделкам неполна.
