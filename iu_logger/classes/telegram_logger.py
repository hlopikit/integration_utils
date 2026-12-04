import inspect
import json
import logging
import math
import os
import sys
import traceback
import warnings
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime
from html import escape
from threading import Condition
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

from integration_utils.iu_logger.classes.base_logger import BaseLogger


class TelegramLogger(BaseLogger):
    """
    Отправляет лог в Telegram-чат в фоне.

    token — токен бота.
    chat_id — чат или канал.
    usernames — кого упомянуть в error и critical. Итерируемый набор строк, @ можно не писать.
    topics — необязательно, словарь {уровень logging: id топика}.
    level — минимальный уровень логирования.
    timeout — таймауты соединения и чтения в секундах. Одно число задаёт оба таймаута.
    name — сохранён для совместимости; тип события в сообщении задаётся log_type.
    telegram_api_base_url — адрес Bot API. По умолчанию https://api.telegram.org/bot.
    max_queue_size — максимум принятых незавершённых записей. Дальше новые пропускаются.
    """

    def __init__(
        self,
        token: str,
        chat_id: Union[int, str],
        usernames: Iterable[str],
        topics: Optional[Dict[int, Optional[int]]] = None,
        level: int = logging.DEBUG,
        timeout: Union[float, Tuple[float, float]] = (3.5, 10),
        name: Optional[str] = None,
        telegram_api_base_url: str = 'https://api.telegram.org/bot',
        max_queue_size: int = 100,
    ):
        if not (isinstance(token, str) and token.strip()):
            raise ValueError('token is required')

        if not chat_id:
            raise ValueError('chat_id is required')

        if isinstance(usernames, (str, bytes)) or not isinstance(usernames, Iterable):
            raise TypeError('usernames must be an iterable of strings')

        normalized_usernames = []
        for user in usernames:
            if not isinstance(user, str):
                raise ValueError('usernames must contain non-empty strings')
            username = user.strip().lstrip('@').strip()
            if not username:
                raise ValueError('usernames must contain non-empty strings')
            normalized_usernames.append(f'@{username}')

        if isinstance(timeout, (int, float)):
            timeout = (timeout, timeout)
        if not isinstance(timeout, tuple) or len(timeout) != 2:
            raise ValueError('timeout must be a number or a (connect, read) tuple')
        if any(
            not isinstance(value, (int, float)) or isinstance(value, bool)
            or not math.isfinite(value) or value <= 0
            for value in timeout
        ):
            raise ValueError('timeout values must be positive finite numbers')

        if not telegram_api_base_url:
            raise ValueError('telegram_api_base_url is required')

        if not isinstance(max_queue_size, int) or isinstance(max_queue_size, bool) or max_queue_size < 1:
            raise ValueError('max_queue_size must be a positive integer')

        self._token = token
        self.chat_id = chat_id
        self.usernames = tuple(dict.fromkeys(normalized_usernames))
        self.topics = dict(topics or {})
        self.level = level
        self.timeout = timeout
        self.name = name
        self.telegram_api_base_url = telegram_api_base_url
        self.max_queue_size = max_queue_size
        self._executor: Optional[ThreadPoolExecutor] = None
        self._bot = None
        self._pending = 0
        self._closed = False
        self._lock = Condition()

    def log(self, log_level: int, log_type: str, message: Optional[str] = None, tag: Optional[str] = None,
            params: Optional[Dict[str, Any]] = None, *args, **kwargs):
        """
        Отправить событие log_type с сообщением и дополнительными параметрами.
        :param log_level: числовой уровень logging.
        :param log_type: стабильное имя события без ID и других переменных.
        :param message: текст сообщения.
        :param tag: путь до функции или другой источник события.
        :param params: дополнительные данные для диагностики.
        :param args: дополнительные позиционные аргументы BaseLogger; не используются.
        :param kwargs: дополнительные именованные аргументы BaseLogger; не используются.
        """
        try:
            self._log(log_level, log_type, message, tag, params)
        except Exception as e:
            self._warn('Log processing failed', e)

    def _log(self, level: int, log_type: str, message: Optional[str], tag: Optional[str],
             params: Optional[Dict[str, Any]]):
        if level < self.level:
            return None

        frame = inspect.currentframe()

        try:
            frame = frame.f_back if frame is not None else None

            logger_files = {__file__, inspect.getfile(BaseLogger)}
            while frame and frame.f_code.co_filename in logger_files:
                frame = frame.f_back

            if frame is None:
                caller = ('', '', '', 0)
            else:
                caller = (
                    frame.f_globals.get('__name__', ''),
                    frame.f_code.co_filename,
                    frame.f_code.co_name,
                    frame.f_lineno,
                )
        finally:
            del frame

        exc_info = sys.exc_info()
        exception = ''.join(traceback.format_exception(*exc_info)) if exc_info[0] else None
        del exc_info

        messages = self._format(level, log_type, message, tag, params, caller, exception)

        with self._lock:
            if self._closed:
                return None

            if self._pending >= self.max_queue_size:
                self._warn('TelegramLogger queue is full, message dropped')
                return None

            if self._executor is None:
                self._executor = ThreadPoolExecutor(
                    max_workers=1,
                    thread_name_prefix='telegram-logger',
                )

            self._pending += 1

            try:
                task = self._executor.submit(self._deliver, messages, self.topics.get(level))
            except Exception as e:
                self._pending -= 1

                if not self._pending:
                    self._lock.notify_all()

                self._warn('Enqueue failed', e)

                return None

            task.add_done_callback(self._task_done)

    def _task_done(self, _task: Future):
        with self._lock:
            self._pending -= 1
            if not self._pending:
                self._lock.notify_all()

    def flush(self):
        """
        Дождаться завершения попыток отправки принятых записей.
        """
        with self._lock:
            while self._pending:
                self._lock.wait()

    def shutdown(self, wait: bool = True):
        """
        Прекратить приём логов и остановить фоновую отправку.
        :param wait: дождаться очереди; иначе отменить ещё не начатые записи.
        """

        with self._lock:
            self._closed = True
            executor = self._executor

        if executor is not None:
            executor.shutdown(wait=wait, cancel_futures=not wait)

    def _format(
        self,
        level: int,
        log_type: str,
        message: Optional[str],
        tag: Optional[str],
        params: Optional[Dict[str, Any]],
        caller: Tuple[str, str, str, int],
        exception: Optional[str],
    ) -> List[str]:
        _module, path, function, line = caller

        sections = [
            ('Level', f'#{logging.getLevelName(level)}', '', ''),
            ('Type', log_type, '<code>', '</code>'),
            ('Date', datetime.now().astimezone().isoformat(timespec='seconds'), '', ''),
            ('Message', message if message is not None else '', '<i>', '</i>'),
            ('Path', path, '<code>', '</code>'),
            ('Function', function, '<code>', '</code>'),
            ('Line', line, '', ''),
        ]

        if tag:
            sections.insert(2, ('Tag', tag, '<code>', '</code>'))

        if exception:
            sections.append((
                'Exception',
                exception,
                '<pre><code class="language-python">',
                '</code></pre>',
            ))

        if params is not None:
            # При сбое сериализации сохраняем основное сообщение и доступный текст параметров.
            try:
                params_text = json.dumps(params, ensure_ascii=False, default=str)
            except Exception as e:
                self._warn('Params serialization failed', e)
                try:
                    params_text = str(params)
                except Exception as e:
                    self._warn('Params text conversion failed', e)
                    params_text = '<unprintable params>'

            sections.append((
                'Extra fields',
                params_text,
                '<pre><code class="language-json">',
                '</code></pre>',
            ))

        if level in (logging.ERROR, logging.CRITICAL) and self.usernames:
            sections.insert(1, ('', ' '.join(self.usernames), '', ''))

        messages = []
        current = ''
        current_size = 0

        for label, text, opening, closing in sections:
            # Суррогаты из surrogateescape экранируем, чтобы сохранить отправляемую запись.
            text = str(text).encode('utf-8', errors='backslashreplace').decode('utf-8')

            for start in range(0, len(text), 1800):
                chunk = text[start:start + 1800]

                if label:
                    separator = '\n' if opening.startswith('<pre>') else ' '
                    block = f'<b>{label}:</b>{separator}{opening}{escape(chunk)}{closing}'
                else:
                    block = f'{opening}{escape(chunk)}{closing}'

                # Длина для Bot API считается в UTF-16, лимит сообщения — 4096
                block_size = len(chunk.encode('utf-16-le')) // 2

                if label:
                    block_size += len(label) + 2

                if current:
                    candidate = f'{current}\n{block}'
                    candidate_size = current_size + 1 + block_size
                else:
                    candidate = block
                    candidate_size = block_size

                if current and candidate_size > 4096:
                    messages.append(current)
                    current = block
                    current_size = block_size
                else:
                    current = candidate
                    current_size = candidate_size

        if current:
            messages.append(current)

        return messages

    def _deliver(self, messages: List[str], topic: Optional[int]):
        try:
            if self._bot is None:
                # Telegram-зависимости нужны только при первой отправке.
                from integration_utils.vendors.telegram import Bot
                from integration_utils.vendors.telegram.utils.request import Request

                self._bot = Bot(
                    self._token,
                    base_url=self.telegram_api_base_url,
                    request=Request(
                        connect_timeout=self.timeout[0],
                        read_timeout=self.timeout[1],
                    ),
                )

            for text in messages:
                try:
                    self._bot.send_message(
                        chat_id=self.chat_id,
                        text=text,
                        parse_mode='HTML',
                        message_thread_id=topic or None,
                        timeout=self.timeout[1],
                    )
                except Exception as e:
                    self._warn('Delivery failed', e)

        except Exception as e:
            self._warn('Delivery failed', e)

    def _warn(self, message: str, error: Optional[BaseException] = None):
        """
        Записать сбой логгера без повторной отправки через Telegram.
        """
        log_tag = 'telegram_logger.TelegramLogger'
        diagnostic = f'{log_tag}: {message}'
        if error is not None:
            error_traceback = ''.join(traceback.format_exception(type(error), error, error.__traceback__))
            diagnostic = f'{diagnostic}\n{error_traceback}'
        diagnostic = diagnostic.replace(self._token, '<hidden>')

        try:
            warnings.warn(diagnostic, RuntimeWarning, stacklevel=2)
        except Exception as e:
            # Фильтр warnings может превратить предупреждение в исключение.
            warning_traceback = ''.join(traceback.format_exception(type(e), e, e.__traceback__))
            fallback = f'{diagnostic}\nWarning emission failed:\n{warning_traceback}'
            fallback = fallback.replace(self._token, '<hidden>')
            try:
                os.write(2, f'{fallback}\n'.encode('utf-8', errors='backslashreplace'))
            except OSError:
                # При закрытом stderr доступного канала диагностики больше нет.
                pass
