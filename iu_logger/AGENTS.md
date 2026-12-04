# Использование TelegramLogger

## Подключение

В `settings.py` задай логгер по умолчанию до `check_settings(locals())`:

```python
from integration_utils.iu_logger.classes import MuteLogger
from its_utils.base_django_settings import check_settings

# Остальные настройки проекта.
logger = MuteLogger()

check_settings(locals())
```

В `local_settings.py` переопредели `logger` готовым экземпляром
`TelegramLogger` или другого наследника `BaseLogger`. Параметры выбранного
логгера, в том числе секретные, задавай в этом же приватном файле.

Пример `local_settings.py`:

```python
import logging

from integration_utils.iu_logger.classes import TelegramLogger

TELEGRAM_LOG_BOT_TOKEN = '<токен бота>'
TELEGRAM_LOG_CHAT_ID = -1001234567890
TELEGRAM_LOG_USERNAMES = ['alice', '@bob']
TELEGRAM_LOG_LEVEL = logging.WARNING
TELEGRAM_LOG_TOPICS = {logging.ERROR: 123, logging.CRITICAL: 123}
TELEGRAM_LOG_TIMEOUT = (3.5, 10)
TELEGRAM_API_BASE_URL = 'https://tgpr1.it-solution.ru/tapi/bot'
TELEGRAM_LOG_MAX_QUEUE_SIZE = 100

logger = TelegramLogger(
    token=TELEGRAM_LOG_BOT_TOKEN,
    chat_id=TELEGRAM_LOG_CHAT_ID,
    usernames=TELEGRAM_LOG_USERNAMES,
    level=TELEGRAM_LOG_LEVEL,
    topics=TELEGRAM_LOG_TOPICS,
    timeout=TELEGRAM_LOG_TIMEOUT,
    telegram_api_base_url=TELEGRAM_API_BASE_URL,
    max_queue_size=TELEGRAM_LOG_MAX_QUEUE_SIZE,
)
```

Укажи реальные токен, ID чата, usernames и ID тем. Если темы не нужны,
передай пустой словарь. Бот должен иметь право писать в выбранный чат и темы.
Не сохраняй реальные токены и `local_settings.py` с секретами в Git.

`check_settings(locals())` переносит локальные настройки вместе с готовым
`logger` в `settings.py`; затем применяет `private_settings.py`, который
тоже может переопределить этот экземпляр. После вызова не присваивай
`logger` заново. Если локального переопределения нет, останется `MuteLogger`.
Создание `TelegramLogger` не запускает отправку: поток и бот создаются
при первом принятом сообщении.

В прикладном коде импортируй готовый экземпляр:

```python
from settings import logger
```

Переиспользуй его, не создавай новый логгер при каждом вызове логирования.
Имя `ilogger` относится к отдельному `ItsLogger`, который назначается
внутри `check_settings()`. Для описанной схемы используй имя `logger`.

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
- `name` — сохранён для совместимости. В сообщении поле `Type` содержит
  переданный при вызове `log_type`; отдельного поля `Logger` нет.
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
logger.debug(log_type, message=None, tag=None, params=None)
logger.info(log_type, message=None, tag=None, params=None)
logger.warning(log_type, message=None, tag=None, params=None)
logger.error(log_type, message=None, tag=None, params=None)
logger.critical(log_type, message=None, tag=None, params=None)
logger.log(log_level, log_type, message=None, tag=None, params=None)
```

`log_type` — обязательное стабильное имя события без ID и других переменных.
`message` — необязательный текст сообщения, `tag` — путь до функции или другой
источник события, `params` — словарь с дополнительными данными,
`log_level` — числовой уровень из `logging`.
Тип события выводится в поле `Type`, переданный тег — в поле `Tag`.
Названия коротких полей и их значения размещаются на одной строке,
поля разделяются одним переносом строки. JSON в `params` выводится без
отступов; traceback и блок параметров сохраняют отдельные блоки кода.
Записи ниже установленного минимального уровня пропускаются.

`TelegramLogger` наследует методы уровней от `BaseLogger`, но не является
стандартным `logging.Logger`. Метода
`exception()` и аргументов `exc_info`, `extra`, `stack_info`, `stacklevel`
нет. Для передачи дополнительных данных используй `params`.

## Запись ошибок

Вызови метод нужного уровня, например `warning()` или `error()`.
В сообщении укажи, какая операция не удалась. В `params` передавай
небольшой словарь с нужными для разбора ID и статусами.

```python
from settings import logger

try:
    save_record(record_id)
except ValueError:
    logger.error(
        'record_save_failed',
        'Не удалось сохранить запись',
        tag='records.save_record',
        params={'record_id': record_id},
    )
    raise
```

При вызове внутри `except` логгер автоматически добавляет traceback
независимо от уровня логирования. В примере `raise` передаёт исходное
исключение вызывающему коду. Выбирай способ обработки исключения по
правилам приложения.

Логгер не выполняет автоматическое маскирование конфиденциальных данных
в сообщении, `params`, тексте исключения и traceback. Не допускай
попадания в чат токенов, паролей и персональных данных, которые не должны
передаваться в Telegram.

## Обработка ошибок логгера

Исключения при форматировании, постановке задачи в очередь и отправке
сообщений перехватываются логгером. Диагностическая информация выводится
через `RuntimeWarning` с текстом исключения и traceback; токен текущего бота
маскируется. Если вывод предупреждения вызывает исключение, исходная ошибка
и ошибка вывода записываются в stderr. При сбое сериализации `params`
основное сообщение сохраняется, а параметры передаются текстом или заменяются
заглушкой. Telegram-зависимости загружаются только при первой отправке.
Автоматические повторные попытки отправки не
предусмотрены. Если отправка одной части длинного сообщения завершилась
ошибкой, логгер продолжает отправлять оставшиеся части.

## Ожидание отправки

Отправка идёт в фоне, в отдельном потоке. В обработчиках запросов достаточно
вызвать метод логирования. В конце скрипта или при штатной остановке
приложения вызови `logger.shutdown()`, чтобы прекратить приём новых записей
и дождаться очереди.

`logger.flush()` ждёт опустошения очереди и оставляет логгер доступным для
новых записей. `logger.shutdown(wait=False)` отменяет задачи, которые ещё
в очереди. Уже начатая отправка продолжится.

После вызова `shutdown()` логгер больше не принимает новые записи.
Для возобновления логирования потребуется создать новый экземпляр.

Ожидание означает завершение попыток отправки, а не гарантированную
доставку. Если Telegram вернул ошибку, запись может не дойти.
