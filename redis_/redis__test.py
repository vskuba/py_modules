"""`redis__test`: адрес клиента и чтение строк — офлайн, без Redis-сервера.

Сервер не поднимается: `Redis.from_url` заводится молча, сокет не открывается (это
отдельный тест-страховка), а `redis_text` — чистая функция над тем, что вернул `get`.
Проверяется то, что в живом Redis всплывает только чужим `401`: значение обязано
приходить строкой, а не питоновским `b'…'`, и клиент на процесс один.
"""
import socket
import sys
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла, и `import redis_` спотыкается
# о соседний `redis_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

import redis_.redis_ as mod
from redis_.redis_ import redis_conn_get, redis_text


# ————— строка из того, что вернул get —————


def test_redis_text_returns_decoded_bytes_not_their_repr():
    """Главная грабля модуля: `str(b'token')` — это `b'token'` с буквой `b`, а не значение."""
    raw = b'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9'
    assert redis_text(raw) == 'eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9'
    assert redis_text(raw) != str(raw) and not redis_text(raw).startswith("b'")


def test_redis_text_keeps_non_ascii():
    """UTF-8 из Redis доезжает как есть, без `\\x…`-лесенки и без потерь."""
    assert redis_text('токен-панель'.encode('utf-8')) == 'токен-панель'


def test_redis_text_broken_bytes_replace_instead_of_raising():
    """Битая кодировка — символ замены, а не `UnicodeDecodeError`: чтение кэша не роняет запрос."""
    assert redis_text(b'caf\xe9') == 'caf\ufffd'


def test_redis_text_none_and_empty_become_default():
    """`None` (ключа нет) и пустое значение — `default`; без него пустая строка."""
    assert redis_text(None) == '' and redis_text(b'') == '' and redis_text('') == ''
    assert redis_text(None, default='<нет>') == '<нет>'
    assert redis_text(b'', default='<нет>') == '<нет>'


def test_redis_text_scalars_come_out_as_text():
    """Число — текст значения: `0` это `'0'`, а не пустота, `default` сюда не подставляется."""
    assert redis_text(42) == '42'
    assert redis_text(0) == '0'
    assert redis_text(b'0', default='<нет>') == '0'


# ————— клиент: адрес из окружения, один на процесс —————


def test_redis_conn_get_falls_back_to_default_address(monkeypatch):
    """Без `REDIS_URL` — адрес по умолчанию из докстринга: хост `redis`, порт 6379."""
    _fresh_client(monkeypatch)
    kw = redis_conn_get().connection_pool.connection_kwargs
    assert (kw['host'], kw['port']) == ('redis', 6379)


def test_redis_conn_get_reads_url_from_env(monkeypatch):
    """`REDIS_URL` разбирается целиком: хост, порт и номер базы доезжают до пула."""
    _fresh_client(monkeypatch, 'redis://cache-host:6380/3')
    kw = redis_conn_get().connection_pool.connection_kwargs
    assert (kw['host'], kw['port'], kw.get('db', 0)) == ('cache-host', 6380, 3)


def test_redis_conn_get_makes_one_client_per_process(monkeypatch):
    """Клиент лежит в модульной переменной: второй вызов отдаёт тот же объект, даже если адрес поменяли."""
    _fresh_client(monkeypatch, 'redis://first-host:6379')
    first = redis_conn_get()
    monkeypatch.setenv('REDIS_URL', 'redis://second-host:6379')
    assert redis_conn_get() is first


def test_redis_conn_get_client_returns_bytes_by_design(monkeypatch):
    """Клиент заведён без `decode_responses` — поэтому строки из него читают только через `redis_text`."""
    _fresh_client(monkeypatch)
    assert redis_conn_get().connection_pool.connection_kwargs.get('decode_responses', False) is False


def test_redis_conn_get_empty_url_fails_loud_and_is_not_remembered(monkeypatch):
    """Пустая `REDIS_URL` умолчанием молча не подменяется: адрес не разобран — явная ошибка."""
    _fresh_client(monkeypatch, '')
    with pytest.raises(ValueError, match='must specify one of the following schemes'):
        redis_conn_get()
    assert mod._conn is None  # сломанный клиент в модуле не остался — починят env, заработает


def test_redis_client_setup_opens_no_socket(monkeypatch):
    """Страховка офлайна: `from_url` сокет не открывает — адрес в env может быть и живым."""
    _fresh_client(monkeypatch, 'redis://127.0.0.1:6379')
    _no_sockets(monkeypatch)
    assert redis_conn_get() is not None


# ————— помощники —————


def _fresh_client(monkeypatch, url=None):
    """Клиент с нуля: кэш модуля обнулён (вернётся после теста), `REDIS_URL` задана или снята."""
    monkeypatch.setattr(mod, '_conn', None)
    if url is None:
        monkeypatch.delenv('REDIS_URL', raising=False)
    else:
        monkeypatch.setenv('REDIS_URL', url)


def _no_sockets(monkeypatch):
    """Любой выход в сеть в этом тесте — сразу ошибка, а не тихий запрос к живому серверу."""
    def _boom(*_args, **_kwargs):
        raise AssertionError('тест полез в сеть')

    monkeypatch.setattr(socket, 'socket', _boom)
    monkeypatch.setattr(socket, 'create_connection', _boom)
