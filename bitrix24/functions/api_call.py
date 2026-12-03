import time
import urllib
from typing import Tuple, Union
from urllib.parse import urlparse

import requests
from django.conf import settings
from django.utils.encoding import force_str
from django.views.decorators.debug import sensitive_variables

try:
    from requests import JSONDecodeError
except ImportError:
    # В старых версиях requests не было своей ошибки.
    # Использовалась ошибка из модуля json.
    from json import JSONDecodeError

from integration_utils.bitrix24.exceptions import BitrixConnectionError, BitrixTimeout, BitrixRequestException, BitrixApiServerError, BitrixApiError

ConnectionToBitrixError = BitrixConnectionError

from integration_utils.bitrix24.functions.log_metadata import log_context, response_log_metadata

from settings import ilogger

# Таймаут запроса по-умолчанию:
# 1 минута, потому что наш nginx все равно отрубает обработчики после 1 минуты,
# если все-таки нужно выполнить ожидаемо очень долгий запрос,
# например в кроне, можно явно передать большее значение или даже None.
DEFAULT_TIMEOUT = 60


class RawStringParam:
    # Параметр, к которому не нужно применять urlquote

    def __init__(self, value):
        self.value = value

    __unicode__ = __str__ = lambda self: self.value
    __repr__ = lambda self: '<RawStringParam %r>' % self.value


@sensitive_variables(
    'url', 'converted_params', 'files', 'location', 'json_response',
    'old_domain', 'new_domain',
)
def call_with_retries(url, converted_params,
                      retries_on_503=20, sleep_on_503_time=0.5,
                      timeout=DEFAULT_TIMEOUT, files=None):
    """
    Вызвать метод Битрикс в несколько попыток при неудаче.

    :raises BitrixConnectionError: Проблема с соединением или ошибка SSL при запросе requests
    :raises BitrixTimeout: Таймаут запроса requests
    :raises BitrixRequestException: Ошибка HTTP-сервера при запросе requests
    :raises BitrixApiServerError: Ошибка HTTP-сервера Битрикс или ошибка API без JSON-ответа
    """
    verify = getattr(settings, 'B24API_IGNORE_SSL_VERIFICATION', True)
    log_params = log_context(url)

    try:
        # В истории Git есть фикс бага от 2021 года для crm.item и crm.type.
        # Если баг снова появится - можно восстановить из Git.
        # Дата commit-а с удалением кода фикса - 19.03.2025.
        response = requests.post(
            url,
            converted_params,
            auth=getattr(settings, 'B24_HTTP_BASIC_AUTH', None),
            timeout=timeout,
            files=files,
            allow_redirects=False,
            verify=verify
        )
    except requests.ConnectionError as e:
        raise BitrixConnectionError(requests_connection_error=e) from None
    except requests.Timeout as e:
        raise BitrixTimeout(requests_timeout=e, timeout=timeout) from None
    except requests.RequestException as e:
        raise BitrixRequestException(requests_exception=e) from None
    else:
        # Ошибка Nginx - 403 Forbidden
        if response.status_code == 403 and 'nginx' in response.text:
            json_response = {
                'error': 'Nginx 403 Forbidden',
                'error_description': 'Nginx 403 Forbidden',
            }
            raise BitrixApiServerError(has_resp=False, json_response=json_response, status_code=response.status_code, message='Nginx 403 Forbidden')
        # Ошибка Битрикс - 500 Internal Server Error (не json)
        if response.status_code == 500 and response.text == 'Internal Server Error':
            json_response = {
                'error': 'Bitrix 500 Internal Server Error',
                'error_description': 'Bitrix 500 Internal Server Error',
            }
            raise BitrixApiServerError(has_resp=False, json_response=json_response, status_code=response.status_code, message='Bitrix 500 Internal Server Error')
        if response.status_code == 503:
            if retries_on_503 > 0:
                ilogger.debug('retry_on_503', f"{log_params}, retries_left={retries_on_503}, delay={sleep_on_503_time}", params=log_params)
                if sleep_on_503_time:
                    time.sleep(sleep_on_503_time)
                return call_with_retries(
                    url=url,
                    converted_params=converted_params,
                    retries_on_503=retries_on_503 - 1,
                    sleep_on_503_time=sleep_on_503_time + 0.25,
                    timeout=timeout,
                )
            else:
                ilogger.warn('retry_503_exceeded', f"{log_params}, delay={sleep_on_503_time}", params=log_params)

        elif response.status_code in [301, 302]:
            location = response.headers.get('location')
            if location:
                old_domain = urlparse(url).netloc
                new_domain = urlparse(location).netloc

                if old_domain != new_domain:
                    ilogger.debug('retry_on_301_302', f"old_domain={log_params['portal_domain']}, new_domain={log_context(location)['portal_domain']}")

                    return call_with_retries(
                        url=location,
                        converted_params=converted_params,
                        retries_on_503=retries_on_503,
                        sleep_on_503_time=sleep_on_503_time,
                        timeout=timeout,
                        files=files,
                    )

            ilogger.warn('retry_on_301_302_failed', f"{log_params}, redirect={log_context(location)}", params=log_params)

    return response


# Для совместимости со старым именем функции.
call_with_fall_to_http = call_with_retries


@sensitive_variables()
def convert_params(form_data):
    """
    Рекурсивно, с помощью функции recursive_traverse проходит словарь/кортеж/список,
    превращая его в параметры, понятные битриксу.

    Обычный вызов
    >>> convert_params({'field': {'hello': 'world'}})
    'field[hello]=world'

    Вызов со списком
    >>> convert_params([{'field': 'hello'}, {'field': 'world'}])
    '0[field]=hello&1[field]=world'

    Обычный вызов
    >>> convert_params({'auth': 123, 'field': {'hello': 'world'}})
    'auth=123&field[hello]=world'

    Экранирование ключей
    >>> convert_params({'FILTER': {'>=PRICE': 15}})
    'FILTER[%3E%3DPRICE]=15'

    Экранирование значений
    >>> convert_params({'FIELDS': {'POST_TITLE': "[1] + 1 == 11 // true"}})
    'FIELDS[POST_TITLE]=%5B1%5D%20%2B%201%20%3D%3D%2011%20//%20true'

    и т.д.
    """

    def recursive_traverse(values, key=None):

        """
        При первом вызове key ничему не равен, затем к нему будут добавляться новые ключи.
        '' => 'field' => 'field[hello]' => 'field[hello][there]' => ...

        Если values - строка, то возвращается строка вида 'key=values', иначе в список собираются такие же ключи и
        собираются в строку вида 'key=value&key=value' и т.д.
        """

        collection_t = dict, list, tuple,
        list_like_t = list, tuple,

        params = []

        if not isinstance(values, collection_t):
            # Скалярное значение
            values = '' if values is None else values

            if not isinstance(values, RawStringParam):
                # Приводим числа и ленивые строки к обычной строке.
                values = urllib.parse.quote(force_str(values))
            else:
                values = str(values)

            return u'%s=%s' % (key, values)

        if key is not None and isinstance(values, collection_t) and not values:
            # Для некоторых методов обязательно указывать пустые параметры,
            # например https://dev.1c-bitrix.ru/rest_help/tasks/task/item/list.php
            # Из доков:
            #     Однако, если какие-то параметры нужно пропустить,
            #     то их все равно нужно передать, но в виде пустых массивов:
            #     ORDER[]=&FILTER[]=&PARAMS[]=&SELECT[]=
            return u'%s[]=' % key

        # Создание итератора ключей и значений словаря/списка/кортежа
        # (для списка и кортежа ключами становятся индексы)
        if isinstance(values, list_like_t):
            iterable = enumerate(values)
        elif isinstance(values, dict):
            iterable = values.items()
        else:
            raise TypeError(values)

        # Тут происходит добавление вложенности ключам и рекурсивный вызов
        for inner_key, v in iterable:

            # Кодируется только вложенная часть ключа,
            # т.к. внешняя бывает только при рекурсивном вызове и уже
            # может содержать квадратные скобки, которые мы хотим сохранить
            inner_key = urllib.parse.quote(force_str(inner_key))

            if key is not None:
                inner_key = u'%s[%s]' % (key, inner_key)

            result = recursive_traverse(v, inner_key)
            if isinstance(result, list):
                params.append(u'&'.join(result))
            else:
                params.append(result)

        return params

    return u'&'.join(recursive_traverse(form_data))


@sensitive_variables(
    'domain', 'api_method', 'auth_token', 'params',
    'converted_params', 'hook_key', 'url', 'data', 'data_time', 'operating',
)
def api_call(domain, api_method, auth_token, params=None, webhook=False, timeout=DEFAULT_TIMEOUT):
    """POST-запрос к Bitrix24 api

    :param domain: Полный адрес домена (it-solution.bitrix24.ru)
    :param api_method: Имя метода (task.item.add)
    :param auth_token: Токен пользователя
    :param params: Словарь параметров. Может содержать просто ключ-значение,
        либо списки, кортежи или опять словари.
        Все это может быть перемешано.
    :param webhook: Метода вызывается через webhook, auth_token в этом случае:
        "{bitrix_id пользователя}/{ключ webhook'а}"
    :param timeout: По умолчанию 60 секунд, если нужно убрать таймаут,
        можно передать None, хотя возможно лучше передать просто большое
        значение, например 30 * 60 (полчаса)

    :returns: Объект ответа библиотеки requests
    """

    log_tag = 'integration_utils.bitrix24.functions.api_call'
    log_params = log_context(domain, api_method)

    # Работаем с копией, чтобы не подмешивать `auth` в исходный словарь вызывающего кода.
    params = dict(params or {})

    hook_key = ''
    if webhook:
        hook_key = '{}/'.format(auth_token)

    else:
        params['auth'] = auth_token

    converted_params = convert_params(params).encode('utf-8')
    url = f'https://{domain}/rest/{hook_key}{api_method}.json'

    response = call_with_retries(url, converted_params, timeout=timeout)

    if api_method != 'batch':
        try:
            data = response.json()
        except JSONDecodeError:
            log_record = ilogger.warning(
                'response_json_decode_error', f"{log_params}, {response_log_metadata(response)}", params=log_params, tag=log_tag,
            )
            # Ответ возвращается вызывающему коду, который создаёт исключение API.
            response.bitrix_error_log_record_id = getattr(log_record, 'id', None)
        except Exception as e:
            ilogger.error(f'response_json_exception_{type(e).__name__}', f"{log_params}, error_type={type(e).__name__}", exc_info=False, params=log_params, tag=log_tag)
        else:
            data_time = data.get('time', None)
            if data_time and isinstance(data_time, dict):
                operating = data_time.get('operating', 0)
                if operating > 300:
                    log_method = ilogger.info if operating < 400 else ilogger.warning
                    log_method('method_operating', f"{log_params}, operating={operating}", params=log_params, tag=log_tag)

    t = time.time()

    ilogger.info('bitrix_request', f"{t}\n{log_params}, parameter_count={len(params)}, webhook={bool(webhook)}", params=log_params, tag=log_tag)

    try:
        ilogger.info('bitrix_response', f"{t}\n{log_params}, {response_log_metadata(response)}", params=log_params, tag=log_tag)
    except Exception as e:
        ilogger.error(f'bitrix_response_{type(e).__name__}', f"{t}\n{log_params}, error_type={type(e).__name__}", exc_info=False, params=log_params, tag=log_tag)

    return response


@sensitive_variables(
    'domain', 'api_method', 'auth_token', 'web_hook_auth', 'params',
    'payload', 'hook_key', 'url', 'message', 'json_response',
)
def api_call_v3(
    domain: str,
    api_method: str,
    auth_token: str = None,
    web_hook_auth: str = None,
    params: dict = None,
    timeout: Union[int, float, Tuple[float, float]] = DEFAULT_TIMEOUT,
):
    """
    POST-запрос к REST API 3.0 Битрикс24.
    В случае ошибки - кидаем исключение.

    :raise ValueError: Неправильное значение аргумента.
    :raise BitrixConnectionError: requests.ConnectionError/SSLError.
    :raise BitrixTimeout: requests.Timeout.
    :raise BitrixRequestException: requests.RequestException.
    :raise BitrixApiServerError: Ответ не является JSON.
    :raise BitrixApiError: JSON-ответ содержит "error".
    """

    log_tag = 'integration_utils.bitrix24.functions.api_call.api_call_v3'
    log_params = log_context(domain, api_method)

    if not isinstance(domain, str) or not domain:
        raise ValueError("must provide domain as a non-empty string")

    if not isinstance(api_method, str) or not api_method:
        raise ValueError("must provide api_method as a non-empty string")

    if not (isinstance(auth_token, str) and auth_token) and not (isinstance(web_hook_auth, str) and web_hook_auth):
        raise ValueError("must provide either auth_token or web_hook_auth as a non-empty string")

    if params is None:
        payload = {}
    elif isinstance(params, dict):
        payload = dict(params)
    else:
        raise ValueError(f"params must be dict or None, got {type(params)!r}")

    hook_key = ''
    if web_hook_auth:
        hook_key = f'{web_hook_auth}/'
    else:
        payload['auth'] = auth_token

    url = f'https://{domain}/rest/api/{hook_key}{api_method}'

    try:
        response = requests.post(
            url,
            json=payload,
            headers={
                'Content-Type': 'application/json',
                'Accept': 'application/json',
            },
            auth=getattr(settings, 'B24_HTTP_BASIC_AUTH', None),
            timeout=timeout,
            allow_redirects=False,
            verify=getattr(settings, 'B24API_IGNORE_SSL_VERIFICATION', True),
        )
    except requests.ConnectionError as e:
        raise BitrixConnectionError(requests_connection_error=e) from None
    except requests.Timeout as e:
        raise BitrixTimeout(requests_timeout=e, timeout=timeout) from None
    except requests.RequestException as e:
        raise BitrixRequestException(requests_exception=e) from None

    status_code = response.status_code
    message = response.text

    try:
        json_response = response.json()
    except JSONDecodeError:
        raise BitrixApiServerError(has_resp='deprecated', json_response=None, status_code=status_code, message=message) from None

    if json_response.get('error'):
        raise BitrixApiError(has_resp='deprecated', json_response=json_response, status_code=status_code, message=message)

    t = time.time()

    ilogger.info('bitrix_request', f"{t}\n{log_params}, parameter_count={len(payload)}, webhook={bool(web_hook_auth)}", params=log_params, tag=log_tag)

    try:
        ilogger.info('bitrix_response', f"{t}\n{log_params}, {response_log_metadata(response)}", params=log_params, tag=log_tag)
    except Exception as e:
        ilogger.error(f'bitrix_response_{type(e).__name__}', f"{t}\n{log_params}, error_type={type(e).__name__}", exc_info=False, params=log_params, tag=log_tag)

    return json_response
