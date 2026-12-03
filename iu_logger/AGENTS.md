# Использование TelegramLogger

## Подключение

Определи настройки логгера в `settings.py` или `local_settings.py` проекта.
Если используется `local_settings.py`, его настройки должны быть доступны
через `django.conf.settings`.

Пример настроек:

```python
import logging

TELEGRAM_LOG_BOT_TOKEN = '<токен бота>'
TELEGRAM_LOG_CHAT_ID = -1001234567890
TELEGRAM_LOG_USERNAMES = ['alice', '@bob']
TELEGRAM_LOG_LEVEL = logging.WARNING
TELEGRAM_LOG_TOPICS = {logging.ERROR: 123, logging.CRITICAL: 123}
TELEGRAM_LOG_NAME = None
TELEGRAM_LOG_TIMEOUT = (3.5, 10)
TELEGRAM_API_BASE_URL = 'https://tgpr1.it-solution.ru/tapi/bot'
TELEGRAM_LOG_MAX_QUEUE_SIZE = 100
```

Укажи реальные токен, ID чата, usernames и ID тем. Если темы не нужны,
передай пустой словарь. Бот должен иметь право писать в выбранный чат и темы.
Не сохраняй реальные токены в Git.

Создай один экземпляр логгера на процесс приложения в отдельном модуле
проекта, например `project_logger.py`, и переиспользуй его. Не создавай
новый экземпляр при каждом вызове логирования.

```python
from django.conf import settings

from integration_utils.iu_logger.classes import TelegramLogger

iloger = TelegramLogger(
    token=settings.TELEGRAM_LOG_BOT_TOKEN,
    chat_id=settings.TELEGRAM_LOG_CHAT_ID,
    usernames=settings.TELEGRAM_LOG_USERNAMES,
    level=settings.TELEGRAM_LOG_LEVEL,
    topics=settings.TELEGRAM_LOG_TOPICS,
    name=settings.TELEGRAM_LOG_NAME,
    timeout=settings.TELEGRAM_LOG_TIMEOUT,
    telegram_api_base_url=settings.TELEGRAM_API_BASE_URL,
    max_queue_size=settings.TELEGRAM_LOG_MAX_QUEUE_SIZE,
)
```

В остальных модулях импортируй готовый экземпляр `iloger` из модуля,
в котором он создан.

## Настройки

- `token` и `chat_id` — обязательные параметры. Храни реальный токен
  в приватных настройках проекта.
- `usernames` — обязательный итерируемый набор строк с @ или без него.
  Передай `[]`, если упоминания не нужны. Упоминания добавляются для
  ERROR и CRITICAL.
- `level` — минимальный уровень. Для рабочего чата начни с
  `logging.WARNING` или `logging.ERROR`. По умолчанию используется DEBUG.
- `topics` — словарь, где ключом служит числовой уровень из `logging`,
  а значением — ID темы. Для уровня без ID, с `None` или `0` сообщение
  отправляется в указанный чат без выбора темы.
- `name` — подпись логгера. Если её не задать, используется имя вызывающего
  модуля.
- `timeout` — таймауты соединения и чтения в секундах. По умолчанию
  `(3.5, 10)`. Одно число задаёт оба таймаута.
- `telegram_api_base_url` — базовый адрес Bot API без токена и завершающего
  слеша. По умолчанию `https://api.telegram.org/bot`. В примере подключения
  используется `https://tgpr1.it-solution.ru/tapi/bot`.
- `max_queue_size` — максимум принятых незавершённых записей, включая
  выполняющуюся задачу, по умолчанию 100. При полной очереди новые записи
  пропускаются. Одна запись может состоять из нескольких сообщений Telegram.

## Методы логирования

```python
iloger.debug(message, context=None)
iloger.info(message, context=None)
iloger.warning(message, context=None)
iloger.error(message, context=None)
iloger.critical(message, context=None)
iloger.log(level, message, context=None)
```

`message` — текст сообщения, `context` — необязательный словарь
с дополнительными данными, `level` — числовой уровень из `logging`.
Записи ниже установленного минимального уровня пропускаются.

`TelegramLogger` не является стандартным `logging.Logger`. Метода
`exception()` и аргументов `exc_info`, `extra`, `stack_info`, `stacklevel`
нет. Для передачи дополнительных данных используй `context`.

## Запись ошибок

Вызови метод нужного уровня, например `warning()` или `error()`.
В сообщении укажи, какая операция не удалась. В `context` передавай
небольшой словарь с нужными для разбора ID и статусами.

```python
from project_logger import iloger

try:
    save_record(record_id)
except ValueError:
    iloger.error(
        'Не удалось сохранить запись',
        context={'record_id': record_id},
    )
    raise
```

При вызове внутри `except` логгер автоматически добавляет traceback
независимо от уровня логирования. В примере `raise` передаёт исходное
исключение вызывающему коду. Выбирай способ обработки исключения по
правилам приложения.

Логгер не выполняет автоматическое маскирование конфиденциальных данных
в сообщении, `context`, тексте исключения и traceback. Не допускай
попадания в чат токенов, паролей и персональных данных, которые не должны
передаваться в Telegram.

## Обработка ошибок логгера

Исключения при форматировании, постановке задачи в очередь и отправке
сообщений перехватываются логгером. Диагностическая информация выводится
через `RuntimeWarning`. Автоматические повторные попытки отправки не
предусмотрены. Если отправка одной части длинного сообщения завершилась
ошибкой, логгер продолжает отправлять оставшиеся части.

## Ожидание отправки

Отправка идёт в фоне, в отдельном потоке. В обработчиках запросов достаточно
вызвать метод логирования. В конце скрипта или при штатной остановке
приложения вызови `iloger.shutdown()`, чтобы прекратить приём новых записей
и дождаться очереди.

`iloger.flush()` ждёт опустошения очереди и оставляет логгер доступным для
новых записей. `iloger.shutdown(wait=False)` отменяет задачи, которые ещё
в очереди. Уже начатая отправка продолжится.

После вызова `shutdown()` логгер больше не принимает новые записи.
Для возобновления логирования потребуется создать новый экземпляр.

Ожидание означает завершение попыток отправки, а не гарантированную
доставку. Если Telegram вернул ошибку, запись может не дойти.
