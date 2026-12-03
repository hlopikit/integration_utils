import time
import urllib
from collections import OrderedDict
from inspect import signature
from typing import TYPE_CHECKING, Union, Optional, List, Sequence, Tuple, Any, Iterable, Dict

import six
from django.views.decorators.debug import sensitive_variables

from settings import ilogger
from integration_utils.bitrix24.functions.log_metadata import log_context, response_log_metadata
from .api_call import (
    api_call,
    convert_params,
    RawStringParam,
    DEFAULT_TIMEOUT,
)
from ..exceptions import (
    JsonDecodeBatchFailed, BatchApiCallError, ExpiredToken, BitrixTokenRefreshError,
    BitrixOauthRefreshConnectionError, BitrixOauthRefreshTimeout, BitrixOauthRefreshRequestException,
)

if TYPE_CHECKING:
    from ..models import BitrixUserToken


if not six.PY2:
    # Параметры для метода - всегда словарь или None
    ApiParams = Optional[dict]
    # Метод с параметрами - одно из:
    #  - ('user.get', None)
    #  - ('user.get', {'FILTER': {'ACTIVE': 'Y'}})
    ApiMethodAndParams = Tuple[str, ApiParams]

    # Именованный метод с параметрами - одно из:
    #  - ('users', 'user.get', None)
    #  - ('users', 'user.get', {'FILTER': {'ACTIVE': 'Y'}})
    NamedMethodAndParams = Tuple[str, str, ApiParams]

    # Параметр methods как список:
    Methods = Sequence[Union[ApiMethodAndParams, NamedMethodAndParams]]


# Лучше показать заменяющие символы, чем просто отбрасывать непонятные символы


class BatchResultDict(OrderedDict):
    @property
    def all_ok(self):  # type: () -> bool
        return not any(self.iter_errors())

    def iter_errors(self):  # type: () -> Iterable[Tuple[str, Any]]
        for name, res in self.items():
            if res['error'] is not None:
                yield name, res['error']

    @property
    def errors(self):  # type: () -> Dict[str, Any]
        return OrderedDict(self.iter_errors())

    def iter_successes(self):  # type: () -> Iterable[Tuple[str, Any]]
        for name, res in self.items():
            if res['error'] is None:
                yield name, res

    @property
    def successes(self):  # type: () -> Dict[str, Any]
        return OrderedDict(self.iter_successes())

    def __repr__(self):
        return '{}({}, all_ok={})'.format(
            type(self).__name__,
            dict.__repr__(self),
            self.all_ok,
        )


@sensitive_variables()
def convert_methods(methods):
    # type: (List[Tuple[str, str, ApiParams]]) -> List[Tuple[str, RawStringParam]]
    """
    Преобразовать список методов из json в строки, принимаемые методом batch в параметре cmd

    Пример:
    [
        # (название запроса, API-метод, параметры)
        (
            'request1',
            'crm.lead.list',
            {
                'filter': {
                    'ASSIGNED_BY_ID': 42,
                    'STATUS_ID': 1,
                },
            },
        ),
        (
            'request2',
            'crm.deal.list',
            {
                'filter': {
                    'ASSIGNED_BY_ID': 42,
                    'STAGE_ID': 2,
                },
            },
        ),
    ]

    станет:

    [
        ('request1', 'crm.lead.list?filter[ASSIGNED_BY_ID]=42%26filter[STATUS_ID]=1'),
        ('request2', 'crm.deal.list?filter[ASSIGNED_BY_ID]=42%26filter[STAGE_ID]=2'),
    ]

    Сохраняет порядок ключей, если передан OrderedDict
    """

    cmd = []

    for request_name, method, params in methods:
        if params is None:
            params = {}

        # RawStringParam - Параметр, к которому не нужно применять urlquote
        cmd.append((
            request_name,
            RawStringParam('{}?{}'.format(
                method,
                urllib.parse.quote(convert_params(params), safe='[]=')  # квотировать нужно только &
            )),
        ))

    return cmd


def to_chunks(lst, chunk_size=50):
    # type: (list, int) -> List[list]
    """Разрезает список на чанки

    :param lst: любой список
    :param chunk_size: максимальный размер чанка

    :returns: список чанков

    Usage:
        >>> to_chunks([1, 2,3, 4, 5], chunk_size=3)
        [[1, 2, 3], [4, 5]]
    """
    assert chunk_size > 0

    return [lst[i:i+chunk_size] for i in range(0, len(lst), chunk_size)]


@sensitive_variables(
    'bitrix_user_token', 'domain', 'methods', 'auth_token', 'params',
    'normalized_methods', 'maybe_named_method', 'converted_requests',
    'parts_methods', 'part', 'data', 'result_time', 'operating', 'responses',
    'name', 'seen_keys', 'safe_methods', '_',
)
def batch_api_call(
            methods,  # type: Methods
            bitrix_user_token,  # type: BitrixUserToken
            halt=0,  # type: int
            chunk_size=50,  # type: int
            timeout=DEFAULT_TIMEOUT,  # type: int
            log_prefix='',  # type: str
            refresh=True,  # type: bool
        ):  # type: (...) -> BatchResultDict
    """Пакетный POST-запрос к Bitrix24 api

    Выполняет все запросы, переданные в methods,
    в несколько итераций по 50 запросов

    Для авторизации используется bitrix_user_token

    :param bitrix_user_token: токен для выполнения запроса

    :param methods: описание методов:
    """"""
            [
                # Метод без параметров с автоматическим названием data_0
                ('user.get', None),
                # Именованный метод с параметрами
                ('lead', 'crm.lead.get', {'ID': 42}),
                # Метод с параметрами с автоматическим названием data_2
                ('crm.activity.get', {'ID': 42}),
                # Некорректный метод для проверки ошибок
                ('test_error', 'invalid.method', {'foo': 'bar'}),
            ]

    :param timeout: таймаут запроса в секундах
        NB! если токен протух и производится его обновление,
        фактически таймаут может быть в 3 раза больше.
    :param halt: Остановить выполнение дальнейших запросов,
        если в 1 случилась ошибка.
    :param chunk_size: размер чанка, по умолчанию 50 запросов в 1 батче,
        допустимые значения: от 1 до 50

    Есть отличие от batch_api_call, batch_api_call2 - результаты будут в словаре:
         BatchResultDict({
           # Этот метод выполнился без ошибки
           'method1': {'result': {...}, 'error': None},
           # а этот с ошибкой
           'method2': {'result': None: 'error': {...}},
         })
    Сколько бы ни было запросов: 50, 100, 999 - всегда ввернется
    один плоский словарь.

    Также словарь сохраняет последовательность запросов (подкласс OrderedDict)

    :return: объект с результатами, для примера из methods:
        BatchResultDict({
            'data_0': {
                'result': [... первые 50 пользователей ...],
                'error': None,
                'total': 435,  # У списочных методов
                'next': 50,  # У списочных, если не получены все результаты
            },
            'lead': {
                'result': {'ID': '42', ...},
                'error': None,
                'total': None,
                'next': None,
            },
            'data_2': {
                'result': {'ID': '42', ...},
                'error': None,
                'total': None,
                'next': None,
            },
            'test_error': {
                'result': None,
                'error': {'error': 'ERROR_METHOD_NOT_FOUND', ...},
                'total': None,
                'next': None,
            },
        }, all_ok=False)
    """
    if chunk_size < 1 or chunk_size > 50:
        raise ValueError('chunk_size must be within the range [1, 50]')

    webhook = False
    domain = getattr(bitrix_user_token, 'domain', None)
    if not domain:
        domain = bitrix_user_token.user.portal.domain

    log_tag = 'integration_utils.bitrix24.functions.batch_api_call.batch_api_call'
    log_params = log_context(domain, 'batch')

    if bitrix_user_token.web_hook_auth:
        auth_token = bitrix_user_token.web_hook_auth
        webhook = True

    else:
        app = getattr(bitrix_user_token, 'application', None)
        if app and getattr(app, 'is_webhook', False):
            auth_token = '{}/{}'.format(bitrix_user_token.user.bitrix_id, bitrix_user_token.auth_token)
            webhook = True

        else:
            auth_token = bitrix_user_token.auth_token

    if not methods:
        return BatchResultDict()

    # Добавление автоматических название методов,
    # проверка уникальности названий запросов
    normalized_methods = []
    seen_keys = set()
    i = 0
    for maybe_named_method in methods:
        if len(maybe_named_method) > 2:
            name, method, params = maybe_named_method
        else:
            method, params = maybe_named_method
            name = 'data_%d' % i
        i += 1
        if name in seen_keys:
            raise ValueError('duplicate key: {}'.format(name))
        else:
            seen_keys.add(name)
        normalized_methods.append((name, method, params))
    methods = normalized_methods

    # Кодирование под URL всех параметров методов
    converted_requests = convert_methods(methods)
    # Получаем список срезов, по 50 штук
    parts_methods = to_chunks(converted_requests, chunk_size=chunk_size)
    safe_methods = {
        name: log_context(domain, method).get('method_name', '[invalid-method]')
        for name, method, _ in normalized_methods
    }

    responses = BatchResultDict()  # Список ответов и данных

    @sensitive_variables()
    def add_response(part_request_names, part_resp):  # type: (List[str], dict) -> None
        # Добавляем запросы в словарь ответов
        res = part_resp['result']
        # Известный косяк php-сериализации json:
        # Array(0 => 'foo') становится ['foo']
        # Array() становится []
        # даже если должно быть {"0": "foo"} и {}
        for key in ('result', 'result_error', 'result_time',
                    'result_total', 'result_next'):
            if key not in res:
                # Добавляем отсутствующие ключи
                res[key] = {}
            elif isinstance(res[key], list):
                # Заменяем списки словарями, т.к. это очень неприятный момент
                res[key] = {str(index): value for index, value in enumerate(res[key])}

        for req_name in part_request_names:
            responses[req_name] = dict(
                result=res['result'].get(req_name),
                error=res['result_error'].get(req_name),
                time=res['result_time'].get(req_name),
                total=res['result_total'].get(req_name),
                next=res['result_total'].get(req_name),
            )

    # Берем по chunk_size методов и отправляем запросы
    for part in parts_methods:
        method_counts = {}
        for name, _ in part:
            method = safe_methods[name]
            method_counts[method] = method_counts.get(method, 0) + 1
        part_log_params = dict(log_params, method_counts=method_counts)
        response = api_call(
            domain=domain,
            api_method='batch',
            auth_token=auth_token,
            params={
                'cmd': OrderedDict(part), 'halt': halt
            },
            webhook=webhook,
            timeout=timeout,
        )

        try:
            data = response.json()

            try:
                operating = 0

                # Может прийти error без result или time
                # Может прийти result, но с result_error и пустым списком в result_time
                result_time = data.get('result', {}).get('result_time')
                if isinstance(result_time, dict):
                    operating = max([v.get('operating', 0) for k, v in result_time.items()])
                operating = max(operating, data.get('time', {}).get('operating', 0))

                if operating > 300:
                    log_method = ilogger.info if operating < 400 else ilogger.warning
                    log_method('method_operating', f"{part_log_params}, operating={operating}", params=part_log_params, tag=log_tag)
                    time.sleep(operating - 300)

            except Exception as e:
                ilogger.error(f'method_operating_exception_{type(e).__name__}', f"{part_log_params}, error_type={type(e).__name__}", exc_info=False, params=part_log_params, tag=log_tag)

        except ValueError:  # response - не json
            log_record = ilogger.warning(
                f'{log_prefix}json_decode_batch_failed', f"{part_log_params}, {response_log_metadata(response)}",
                params=part_log_params, tag=log_tag,
            )

            # Нет смысла возвращать None, т.к.:
            # - либо вызов проигнорируют и будет ошибка в бизнес-логике
            # - либо будут ожидать словарь и будет TypeError
            error = JsonDecodeBatchFailed(reason=response)
            error.log_record_id = getattr(log_record, 'id', None)
            raise error from None

        else:  # response - json
            error = data.get('error')
            refresh_log_record_id = None
            if error == 'expired_token' and bitrix_user_token:
                if not refresh:
                    raise ExpiredToken(status_code=response.status_code)

                # Старая модель integration_utils возвращает False и не принимает v.
                refresh_kwargs = {'timeout': timeout}
                if 'v' in signature(bitrix_user_token.refresh).parameters:
                    refresh_kwargs['v'] = 2
                try:
                    success = bitrix_user_token.refresh(**refresh_kwargs)
                except (
                    BitrixTokenRefreshError,
                    BitrixOauthRefreshConnectionError,
                    BitrixOauthRefreshTimeout,
                    BitrixOauthRefreshRequestException,
                ) as e:
                    success = False
                    refresh_log_record_id = getattr(e, 'log_record_id', None)
                if success:
                    # Если обновление токена прошло успешно, повторить запрос
                    return batch_api_call(methods, bitrix_user_token, halt=halt, chunk_size=chunk_size, timeout=timeout,
                                           log_prefix=log_prefix, refresh=False)
            if error:
                batch_error = BatchApiCallError(reason=response)
                batch_error.log_record_id = refresh_log_record_id
                raise batch_error

            add_response(part_request_names=[name for name, _ in part],
                         part_resp=data)

    return responses


# Совместимость с прежними импортами из bitrix_utils и других приложений.
_batch_api_call = batch_api_call
