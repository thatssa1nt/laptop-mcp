# laptop-mcp

Лёгкий Python MCP-сервер (Streamable HTTP + `stdio`) для удалённой диагностики, чтения/записи файлов и глубокой оптимизации Windows-ноутбука по локальной сети (LAN) или `localhost`.

Работает с **Antigravity** и любыми MCP-клиентами, поддерживающими [Streamable HTTP](https://modelcontextprotocol.io/specification/2025-03-26/basic/transports#streamable-http). Потребляет ~35–45 МБ ОЗУ — подходит даже для сильно лагающих ноутбуков с 8 ГБ RAM.

## Быстрая установка на ноутбук (Windows 10 / 11)

Открой **PowerShell** на ноутбуке (можно обычный — скрипт сам запросит права Администратора для правила Firewall и системной чистки) и выполни одну команду:

```powershell
[Net.ServicePointManager]::SecurityProtocol = 'Tls12'; irm https://raw.githubusercontent.com/thatssa1nt/laptop-mcp/main/scripts/install.ps1 | iex
```

Не нужны ни Git, ни заранее установленный Python — установщик сам скачает проект в `%LOCALAPPDATA%\laptop-mcp`, поставит `uv` и портативный Python, сгенерирует локальный секретный токен в `.env`, откроет порт `8765` в Windows Firewall **только для локальной подсети (`LocalSubnet`)** и запустит сервер.

После запуска в окне терминала появится готовый JSON-блок вида:

```json
{
  "mcpServers": {
    "laptop": {
      "url": "http://192.168.1.50:8765/s/<RANDOM_TOKEN>/mcp"
    }
  }
}
```

Скопируй этот блок в `~/.gemini/config/mcp_config.json` на основном ПК (или отправь URL агенту).

## Доступные MCP-инструменты (18 тулов)

### Файлы и диск
- `fs_list` — список файлов и папок с размерами и датами (сортировка по имени/размеру/дате).
- `fs_read` — чтение файлов с пагинацией по строкам и авто-определением кодировки (`UTF-8`, `CP1251`, `CP866`).
- `fs_write` — создание/запись файла (по умолчанию делает резервную копию `.bak` перед перезаписью).
- `fs_edit` — точечная замена текста в конфиге/скрипте с бэкапом `.bak`.
- `fs_move` — перемещение/переименование файлов и папок.
- `fs_delete` — удаление файла/папки с поддержкой `dry_run=True` и защитой системных путей.
- `disk_hogs` — поиск самых тяжёлых папок + проверка типовых кэшей Windows (`Temp`, `SoftwareDistribution`, кэши браузеров, `hiberfil.sys`, `pagefile.sys`).

### Диагностика и администрирование Windows
- `sys_overview` — CPU, RAM, файл подкачки, диски (**SSD vs HDD**), схема питания, uptime, права Админа.
- `top_processes` — топ процессов по RAM, CPU или Disk I/O.
- `startup_and_tasks` — автозагрузка (реестр `Run`, папки Startup) и активные задачи Планировщика.
- `services_and_apps` — службы Windows, установленные программы и UWP/Store bloatware.
- `kill_process` — завершение зависших процессов (защищает критические системные процессы и сам сервер).
- `create_restore_point` — создание точки восстановления Windows **до** системных правок.
- `run_command` — выполнение команд PowerShell / CMD с UTF-8, таймаутом и защитой от разрушительных команд (`format`, `diskpart`, удаление корня/`System32`).

### Просмотр экрана по запросу (DXcam до 120 FPS, 0% нагрузки в простое)
- `screen_snapshot` — разовый скриншот через DXGI (`dxcam`, авто-фоллбэк на `mss`) без запуска фонового стрима.
- `screen_stream_start` — включает живой захват экрана до **120 FPS** (DXGI Desktop Duplication) и открывает защищённую веб-страницу просмотра `/s/<TOKEN>/viewer` + поток `/s/<TOKEN>/stream.mjpeg`.
- `screen_stream_stop` — полностью останавливает захват и освобождает ресурсы GPU/CPU обратно до 0%.
- `screen_stream_status` — статус стрима, активный бэкенд (`dxcam`/`mss`), реальный FPS и ссылки.

### Автозапуск (скрытый, от Админа, с доступом к экрану)
```powershell
powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\laptop-mcp\scripts\enable-autostart.ps1"
```

## Безопасность

- **Никаких секретов в репозитории**: случайный токен генерируется локально в `.env` при первом запуске на ноутбуке.
- **Проверка токена** через постоянное время (`hmac.compare_digest`): принимается как секретный путь `/s/<TOKEN>/mcp` (для клиентов без кастомных заголовков), так и `Authorization: Bearer <TOKEN>` на `/mcp`.
- **DNS-rebinding защита включена**: разрешены только `localhost`, `127.0.0.1`, локальные LAN IP и hostname ноутбука.
- **Windows Firewall**: правило `LaptopMCP-LAN` разрешает входящие подключения на порт `8765` только из `LocalSubnet`.
- **Защита путей и процессов**: запрещено удалять корень диска, `C:\Windows`, `System32`, `SysWOW64`, `WinSxS`, профиль пользователя целиком и убивать критические системные процессы.

## Повторный запуск и удаление

- Повторный запуск с правами Администратора: `%LOCALAPPDATA%\laptop-mcp\scripts\start-admin.bat`
- Полное удаление (вместе с правилом Firewall):
  ```powershell
  powershell -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\laptop-mcp\scripts\uninstall.ps1"
  ```

## Локальная разработка и тесты

```powershell
uv sync
uv run pytest -v
uv run laptop-mcp --host 127.0.0.1 --port 8765
```
