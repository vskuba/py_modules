import json
import logging
import sys
import time
import uuid
from logging.handlers import RotatingFileHandler

import httpx
from pathlib import Path
from pythonjsonlogger.json import JsonFormatter

from config.config import config_get

level = logging.INFO
logger: logging.Logger = logging.getLogger()
trace_id: str = str(uuid.uuid4())
datetime_dict: dict[str, int] = {}


def logger_info(msg: str, **kwargs):
    """Записать строку в журнал — основной способ подать голос из кода.

    Args:
        msg: сообщение; длиннее 50 000 символов обрезается.
        **kwargs: дополнительные поля JSON-записи (тело запроса, заголовки, статус) —
            в файл идут полностью, в плоский вывод `docker logs` не попадают.

    ⚠ `trace_id` берётся из модульной переменной, одной на процесс: параллельные
    задачи пишут под общей меткой, пока её не сменит `logger_reset_trace_id`.

    ⚠ Имя историческое, префикса namespace в нём нет (`logger_`, а не `logging_`).
    Переименование сломает соседние проекты — имя не трогают.
    """
    logger.info(msg[:50000], extra={'trace_id': trace_id} | kwargs)


def logger_exception(msg: str, exc: BaseException | None = None, **kwargs):
    """Пишет исключение с трейсбеком. Зовут из-под `except`.

    `logger_info` сохраняет только текст, а по тексту до причины не докопаться:
    «'NoneType' object has no attribute 'get'» не показывает, где именно.
    Исключение можно передать явно в `exc=` — когда обработка не текущая,
    например исключение приехало из `asyncio.gather(..., return_exceptions=True)`.

    Вне `except` вызов законен и пишется без трейсбека: `exc_info=True` там
    находит `(None, None, None)` и просто молча ничего не добавляет.
    """
    logger.error(msg[:50000], exc_info=exc if exc is not None else True,
                 extra={'trace_id': trace_id} | kwargs)


def logging_init():
    """Включить журнал приложения — файл с ротацией плюс плоский дубль в stdout.

    Зовётся один раз на старте. Файл — `data/log/app.log`, JSON-строками, по 10 МБ
    с семью кусками в запасе; тот же поток уходит в stdout плоским текстом, чтобы
    ошибки были видны в `docker logs` без захода в контейнер.

    ⚠ Обработчики **добавляются**, а не заменяются: второй вызов удвоит каждую
    строку журнала.

    ⚠ `httpx` и `httpcore` намеренно приглушены до WARNING: на INFO они печатают
    полный адрес запроса, а у Telegram Bot API токен стоит прямо в пути — так
    секрет уже попадал в журнал.
    """
    # Устанавливаем минимальный уровень логирования для главного логгера
    logger.setLevel(level)

    formatter = JsonFormatter(
        fmt="%(asctime)s %(levelname)s %(name)s %(threadName)s %(message)s",
        rename_fields={"levelname": "severity", "asctime": "timestamp"},
        json_ensure_ascii=False
    )

    # Твой обязательный файловый хендлер
    log_handler = RotatingFileHandler(
        _logging_filename_get(),
        maxBytes=10 * 1024 * 1024,
        backupCount=7
    )
    log_handler.setFormatter(formatter)
    logger.addHandler(log_handler)

    # Дубль в stdout, чтобы ошибки были видны в `docker logs <container>`:
    # без него единственный способ узнать о проблеме - открыть data/log/app.log
    # внутри контейнера. Формат плоский, а не JSON: extra-поля (тела HTTP-запросов,
    # заголовки) остаются только в файле и не забивают вывод docker.
    stdout_handler = logging.StreamHandler(sys.stdout)
    stdout_handler.setFormatter(logging.Formatter(
        fmt='%(asctime)s %(levelname)s %(name)s %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    ))
    logger.addHandler(stdout_handler)

    # 3. Настройка сторонних библиотек
    for lib in [
        "github",
        "urllib3",
        "mcp",
        'pydantic_ai',
        'xai_sdk',
        'stdio_client',
        "mcp.client.stdio",
        "anyio"
    ]:
        lib_logger = logging.getLogger(lib)
        lib_logger.setLevel(level)

    # httpx на INFO печатает строку «HTTP Request: METHOD URL статус» — и вместе
    # с ней всё, что лежит в самом адресе. У Telegram Bot API токен стоит прямо
    # в пути (`/bot<token>/sendMessage`), поэтому каждый вызов бота клал секрет
    # в `data/log/app.log`, в `docker logs` и в вывод cron-джобов. Поймано на
    # ежедневном отчёте уборки логов Cronicle.
    #
    # Диагностическая ценность этой строки невелика: код ответа и так виден по
    # месту вызова, а тела запросов пишут хуки `log_request_body` /
    # `log_response_body` там, где они нужны. Ошибки самой библиотеки на WARNING
    # никуда не деваются.
    for lib in ("httpx", "httpcore"):
        logging.getLogger(lib).setLevel(logging.WARNING)

    logger_info('📝 логирование включено', status='ready')


async def log_request_body(request: httpx.Request):
    """Хук httpx: записать исходящий запрос целиком — метод, адрес, заголовки, тело.

    Вешается клиенту как `event_hooks={'request': [log_request_body]}`.

    Args:
        request: запрос, который вот-вот уйдёт.

    ⚠ Дописывает в запрос заголовок `Datetime` с отметкой времени — по нему
    `log_response_body` считает длительность. Без этого хука длительности не будет.

    ⚠ Тело пишется **как есть**, вместе с ключами и паролями, если они в нём лежат.
    Вешать только там, где это осознанно нужно.
    """
    request.headers['Datetime'] = str(int(time.time()))

    body = await request.aread()
    logger_info(
        f"🌐📤 HTTP Request: {request.method} {request.url}\n\n",
        body=body.decode(errors='ignore'),
        headers=dict(request.headers)
    )


async def log_response_body(response: httpx.Response):
    """Хук httpx: записать ответ — статус, длительность, тело, а у LLM ещё и диалог.

    Вешается как `event_hooks={'response': [log_response_body]}`. Запрос от
    pydantic-ai опознаётся по `user-agent`: тогда в журнал дополнительно ложится
    переписка ролями (👤 человек, 🧠 модель, 🔧 инструмент) и счётчик `total_tokens`.

    Args:
        response: полученный ответ.

    ⚠ Тело читается целиком через `aread()` — на потоковом ответе это его
    материализует.

    ⚠ Длительность считается по заголовку `Datetime`, который ставит
    `log_request_body`: без парного хука её в записи не окажется.
    """
    body_response = await response.aread()
    request = response.request

    request_time = None
    if 'Datetime' in request.headers:
        request_time = time.time() - float(request.headers['Datetime'])

    http_status = response.status_code
    http_status_icon = '✅' if http_status == 200 else '⚠️'
    request_time_message = f", время запроса {request_time:.2f}s" if request_time is not None else ''

    logger_info(
        f"🌐📥 {http_status_icon} HTTP Response: {response.status_code}{request_time_message}",
        body=body_response.decode(errors='ignore'),
        headers=dict(response.headers),
        duration=request_time
    )

    dialog = []
    total_tokens = 0
    if 'user-agent' in request.headers and 'pydantic-ai/' in request.headers['user-agent']:
        try:
            request_json_data = json.loads(request.content)
            if 'messages' in request_json_data:
                messages = request_json_data['messages']

                # Безопасно пытаемся распарсить JSON ответа от LLM
                try:
                    response_json_data = json.loads(body_response.decode(errors='ignore'))
                    if response_json_data.get('choices') and response_json_data['choices'][0].get('message'):
                        messages = messages + [response_json_data['choices'][0]['message']]

                    if response_json_data.get('usage') and response_json_data['usage'].get('total_tokens'):
                        total_tokens = response_json_data['usage']['total_tokens']
                except json.JSONDecodeError:
                    # Если сервер вернул не JSON (ошибка шлюза/сети), просто не добавляем ответ в диалог
                    pass

                for m in messages:
                    role = '🧠' if m['role'] == 'assistant' else ('🔧' if m['role'] == 'tool' else '👤')
                    replica = m.get('reasoning') or m.get('content') or ''
                    tool_calls = []
                    if 'tool_calls' in m and m['tool_calls']:
                        for tc in m['tool_calls']:
                            tool_calls.append(f"🔧 {tc['function']['name']} -> ({tc['function']['arguments']})")
                    if tool_calls:
                        replica += '\n\n' + '\n'.join(tool_calls)
                    dialog.append(f"\n{role}: {replica}\n")
        except json.JSONDecodeError:
            # На случай, если сам исходящий запрос от pydantic-ai оказался поврежден
            pass

    if dialog:
        # заголовок — отдельная строка, а не второй аргумент: без конкатенации два
        # литерала склеивались и заголовок становился разделителем join
        title = f"👤-🧠 Текущая история общения: {'(total_tokens: ' + str(total_tokens) + ')' if total_tokens > 0 else ''}"
        logger_info(title + '\n' + '\n'.join(dialog))


def logger_reset_trace_id():
    """Начать новую сквозную метку `trace_id` — обычно в начале обработки запроса.

    ⚠ Метка лежит в модульной переменной, одна на процесс: сброс видят **все**
    задачи, а не только та, что его сделала. Параллельные обработчики в одном
    процессе перетирают метку друг другу.
    """
    global trace_id
    trace_id = str(uuid.uuid4())


def _logging_filename_get() -> str:
    """
    Получаем имя файла для логов
    """
    filename = '/'.join([
        config_get('data_dir'),
        config_get('log_dir'),
        f'app.log'
    ])
    file_path = Path(filename)
    file_path.parent.mkdir(parents=True, exist_ok=True)

    return filename
