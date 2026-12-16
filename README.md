# STALZONE Auction Monitor

Десктопное приложение для мониторинга выгодных лотов на перепродажу и анализа рынка STALCRAFT / STALZONE через официальный API EXBO (`eapi.stalzone.net` / `dapi.stalzone.com`).

## Возможности
- **Поиск по категориям или всему аукциону:** выберите нужные категории (Артефакты, Ресурсы и крафт, Костюмы, Оружие и т.д.) без ручного ввода каждого предмета.
- **Избранное (Watchlist):** быстрый поиск по русским названиям, закрепление приоритетных позиций и ручная целевая цена за штуку.
- **Фильтры по качеству и заточке:** фильтрация лотов по редкости (Обычный — Легенда) и диапазону уровня заточки (`+0`…`+15`).
- **Обозреватель рынка и истории цен (Market Explorer):**
  - Поиск по полному каталогу предметов с фильтрацией по категориям и редкости.
  - Интерактивный график истории цен с кластеризацией и масштабированием (`24ч` / `7д` / `30д` / `Всё`).
  - Стакан активных лотов, лента последних продаж, сводка по тирам (качество/заточка) и автообновление.
- **Ускоренный многопоточный скан:**
  - Keep-Alive пул потоков с адаптивным лимитером скорости (`Осторожно` / `Быстро` / `Авто-макс`).
  - Ленивая загрузка `/history`: история продаж запрашивается только при наличии активных лотов с выкупом и кэшируется на диск.
  - Авто-отсев пустых и неторгуемых позиций (`data/dead_cache.json`, `data/non_auction.json`) и кнопка «Сброс пустых».
- **Честный расчёт выгоды:** медиана реальных продаж с анти-RMT фильтрацией аномалий, учётом качества и заточки (`qlt`/`ptn`) и комиссии аукциона (по умолчанию 5%).
- **Обновления с GitHub и Changelog:** кнопка версии в верхней панели позволяет проверить новые релизы на GitHub, скачать и установить обновление в два клика, а также просмотреть историю изменений ([CHANGELOG.md](CHANGELOG.md)).
- **Удобство:** сортировка по любому столбцу, копирование названия предмета в буфер обмена двойным кликом, звуковое оповещение о новых выгодных лотах.

## Запуск

### Вариант 1 — Готовый `.exe` (Windows)
1. Скачайте `STALZONE-Auction-Monitor.exe` из раздела [Releases](https://github.com/pokemoniii/stalzone-auction-monitor/releases).
2. Запустите файл — при первом запуске приложение автоматически создаст локальную папку `data/` рядом с `.exe` и загрузит каталог предметов.

### Вариант 2 — Из исходников (Python 3.11+)
```bash
pip install -r requirements.txt
python main.py
```
На Windows также можно запустить `run.bat`.

## Demo vs Prod API и хранение ключей
- **Demo (`dapi.stalzone.com`):** работает сразу без ключей на публичном демо-токене EXBO (отдаёт тестовые синтетические лоты — удобно для проверки интерфейса).
- **Prod (`eapi.stalzone.net`):** для работы с живым аукционом нажмите **⚙ API** и введите `Client ID` и `Client Secret` (получить можно бесплатно через официального Telegram-бота EXBO `@stalzone_api_bot`, команда `/newapp`), либо задайте переменные окружения `STALZONE_CLIENT_ID`, `STALZONE_CLIENT_SECRET`, `STALZONE_BEARER_TOKEN`.
- Учётные данные API сохраняются отдельно в `%LOCALAPPDATA%\StalzoneAuctionMonitor\credentials.json`, а пользовательские настройки и кэши — в локальной папке `data/`.

## Тесты и сборка `.exe`
Запуск модульных тестов:
```bash
python test_monitor.py
python test_loot.py
python test_builds.py
python test_buyout.py
python test_player.py
```

Сборка автономного `.exe` через PyInstaller:
```bash
python -m PyInstaller --noconfirm --clean --onefile --windowed --icon "assets/app_icon.ico" --add-data "CHANGELOG.md;." --add-data "assets/app_icon.ico;assets" --add-data "assets/app_icon.png;assets" --add-data "assets/custom_icons;assets/custom_icons" --add-data "assets/loot_bundle;assets/loot_bundle" --exclude-module tkinter --name STALZONE-Auction-Monitor main.py
```

## Лицензия
Проект распространяется под лицензией [MIT](LICENSE).
