# Phoenix UI & Privacy Overhaul — план

Ветка: `feature/ui-privacy-overhaul`. Базовый HEAD: `2e92b48` (main).
Ограничения: существующие 119 тестов зелёные, русский язык по умолчанию,
мультиязычность сохраняется, вендорный `novacoin-master/` не трогаем.

## 1. Интерфейс

| Что | Решение |
| --- | --- |
| Стиль | плоская тёмная сетка, монохромная графика (графит + белый акцент), радиусы 4–8 px, плотные отступы, только 1 px границы, без градиентов |
| Тема | `phoenix` переводится в монохром; `aurora`/`daylight` остаются альтернативами; кастомные цвета и WCAG-проверки сохраняются |
| Главная | строка KPI → карточка баланса → график истории баланса по дням → график цены и объёма NVC → последние операции + сеть |
| История баланса | новый SQLite `balance_history.db` (`core/history.py`): ежедневный снимок total/available/pending/immature, upsert за день, график 30 дней |
| Рынок NVC | CoinPaprika (публичный, без ключа): `tickers/nvc-novacoin` + `historical?interval=1d`; кэш JSON на диск с SHA-256, при отсутствии сети — последний кэш с пометкой «данные из кэша» |
| ASCII-фон | `ui/widgets/ascii_coin.py`: предрасчёт 72 кадров (≈6 fps), монета-эллипс с буквой N, только `█▓▒░▐▌▀▄` и текст; отключается в настройках (`appearance/ascii_coin`) |
| Композиция | фон рисуется под прозрачными страницами (карточки непрозрачные), сайдбар/шапка плотные |

## 2. Приватность и безопасность

| Что | Решение |
| --- | --- |
| Режим приватности | `PrivacyManager`: кнопка, blur зарегистрированных значений, автоскрытие при потере фокуса (`privacy/auto_hide`), автоскрытие по PrintScreen, восстановление при возврате фокуса |
| Скриншоты | Windows: `SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE=0x11)`; при отказе — фолбэк на автоскрытие + затемнение; статус в настройках |
| Хранилище секретов | `core/security.py::SecretVault`: XChaCha20-Poly1305 (PyNaCl), ключ из пароля Argon2id (fallback scrypt), JSON-envelope, атомарная запись, проверка тега = проверка целостности |
| Парольная защита | опциональный пароль; при наличии — экран блокировки при старте, автоблокировка по таймауту (`privacy/auto_lock_minutes`), кнопка «Заблокировать», зачистка ключа в памяти |
| Прокси-пароль | миграция из INI в vault при установке пароля; `Settings.effective_proxy()` читает vault, если он разблокирован |
| Логи | `RedactionFilter` вырезает password/secret/token/private/passphrase из сообщений и traceback |
| Целостность | AEAD-тег vault, SHA-256 кэша рынка, `PRAGMA quick_check` для истории; повреждённый кэш игнорируется |
| Антифишинг | `normalize_address`: NFKC, удаление пробелов/zero-width/bidi, проверка base58check; предупреждение о похожем адресе из recent recipients (address poisoning) |
| Крупные транзакции | `LargeTransactionWarning`: порог 1000 NVC или комиссия ≥5%; в диалоге подтверждения требуется явная галочка |

## 3. Этапы

1. `core/security.py`, `core/history.py`, `core/market.py`, `core/ascii.py` + unit-тесты.
2. Тема и QSS (монохром, плотность), ASCII-фон, прозрачные страницы.
3. Главная: два графика, кэш рынка, запись истории.
4. Приватность: автоскрытие, PrintScreen, screen guard, метки адресов/хэшей.
5. Vault + экран блокировки + автоблокировка + настройки приватности.
6. Подтверждение крупных транзакций, нормализация адреса, redaction логов.
7. `pytest`, `tools/screenshot_gui.py`, ручная проверка, коммиты, push.

## 4. Тесты

Новые: `tests/test_security.py` (vault roundtrip/wrong password/tamper/lock/redaction,
normalize_address, large tx), `tests/test_history.py` (upsert, series, integrity),
`tests/test_market.py` (парсинг, кэш, offline, checksum), `tests/test_ascii.py`
(кадры, только разрешённые символы, остановка таймера), расширение `test_ui.py`
(графики главной, ascii toggle, автоскрытие, lock screen, market fallback).

## 5. Риски

- CoinPaprika может ограничивать запросы → таймаут 6 с, кэш, без блокировки UI.
- `SetWindowDisplayAffinity` недоступен в offscreen/тестах → мягкий фолбэк.
- PyNaCl/Argon2 отсутствуют в окружении → явная ошибка при создании vault,
  приложение без пароля работает как раньше.


## 6. Статус реализации (2026-12-04)

- Готово: монохромная тема и плотная сетка, ASCII-фон с переключателем,
  график истории баланса (SQLite) и график курса/объёма с дисковым кешем,
  режим приватности с автозатемнением при потере фокуса и PrintScreen,
  защита окна от захвата (`WDA_EXCLUDEFROMCAPTURE`), `SecretVault`
  (Argon2id + XChaCha20-Poly1305) с миграцией пароля прокси, экран
  блокировки и автоблокировка, проверка целостности, нормализация адреса,
  предупреждение о похожем адресе и подтверждение крупных переводов,
  фильтрация секретов в логах.
- Тесты: 156 passed (`pytest`, offscreen), включая `test_security.py`,
  `test_history.py`, `test_market.py`, `test_ascii.py`, `test_ui_privacy.py`.
- Скриншоты: `docs/screenshots/overview-dashboard.png`,
  `overview-privacy.png`, `settings-appearance.png`, `settings-security.png`,
  `lock-screen.png`, `confirm-large-transaction.png`, кадры ASCII-монеты.
- Ограничения: CoinPaprika закрыла бесплатный исторический эндпоинт (402),
  поэтому длинная история курса накапливается локально, а текущая цена
  берется из CoinGecko; защита от скриншотов работает только на Windows;
  шифруются секреты (пароль прокси и будущие), история баланса остается
  локальной SQLite без секретов; новые строки интерфейса - на русском,
  остальные языки используют существующие каталоги и русский fallback.
