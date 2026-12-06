"""Тесты `socketio_v2`: адрес рукопожатия, разбор кадров, пинги и состояния сокета — офлайн.

Живого сервера нет: `websockets.connect` подменён, сокет — подставной `_FakeWs`
с очередью кадров и журналом отправки. Проверяется настоящее устройство протокола:
`EIO=3` в адресе, нумерованные ack-кадры, понг на серверный пинг, пинг клиента
в срок, отказ пространства и закрытие сокета на любом выходе.
"""
import asyncio
import json

import pytest
import websockets
from websockets.exceptions import ConnectionClosed

import socketio_.socketio_v2 as mod
from socketio_.socketio_v2 import (SOCKETIO_V2_FRAME_MAX, SOCKETIO_V2_OPEN_SEC,
                                   SocketIoV2, SocketIoV2Error, socketio_v2_open,
                                   _address, _closed, _event, _handshake)


# ————— адрес рукопожатия —————

def _query_of(address):
    """Строка запроса адреса в виде словаря — порядок пар не важен."""
    from urllib.parse import parse_qsl, urlsplit

    return dict(parse_qsl(urlsplit(address).query))


def test_address_appends_eio3_and_websocket():
    """Голый адрес получает `EIO=3&transport=websocket` — второе поколение, вебсокет."""
    addr = _address('wss://chat.example.com/socket.io/', None)
    assert addr.startswith('wss://chat.example.com/socket.io/')
    assert _query_of(addr) == {'EIO': '3', 'transport': 'websocket'}


def test_address_keeps_own_query_and_overrides_generation():
    """Свой токен доезжает, а чужие `EIO`/`transport` из ссылки пересилены."""
    addr = _address('wss://h/socket.io/?token=abc&EIO=4&transport=polling',
                    {'token': 'xyz'})
    assert _query_of(addr) == {'token': 'xyz', 'EIO': '3', 'transport': 'websocket'}


def test_address_drops_none_and_stringifies_values():
    """`None` в запросе — параметра нет вовсе, числа едут текстом."""
    assert _query_of(_address('wss://h/sio', {'token': None, 'room': 7})) == \
        {'room': '7', 'EIO': '3', 'transport': 'websocket'}


def test_address_empty_path_becomes_root_and_fragment_dropped():
    """Пустой путь — `/`, якорь страницы в рукопожатие не летит."""
    addr = _address('wss://h#chat', None)
    assert addr.startswith('wss://h/?') and '#' not in addr


# ————— разбор кадра события —————

def test_event_plain_frame_parsed():
    """`42["имя", доводы…]` — в пару `(имя, доводы)`."""
    assert _event('42["message",{"type":"cl_ch_all"}]') == \
        ('message', [{'type': 'cl_ch_all'}])


def test_event_ack_number_between_head_and_body_skipped():
    """Номер подтверждения между `42` и `[` (`427[…]`, `420[…]`) — не часть имени."""
    assert _event('427["e",1]') == ('e', [1])
    assert _event('420["e"]') == ('e', [])


def test_event_without_args_and_unicode_in_args_kept():
    """Событие без доводов — пустой список; кириллица в доводах не экранируется."""
    assert _event('42["ping"]') == ('ping', [])
    assert _event('42["m","привет"]') == ('m', ['привет'])


def test_event_first_element_always_stringified():
    """Сервер прислал имя числом — имя всё равно текст, доводы на месте."""
    assert _event('42[1,"x"]') == ('1', ['x'])


def test_event_service_and_malformed_frames_are_none():
    """Пинг/понг/connect/отказ, бинарный кадр, битый JSON и пустой список — не событие."""
    for raw in ('2', '3', '40', '44nope', b'42["e"]', '42', '42123',
                '42[ошибка', '42{"a":1}', '42[]'):
        assert _event(raw) is None, raw


# ————— параметры рукопожатия в соединении —————

def test_socket_sid_and_ping_defaults():
    """`sid` — текстом (и пустым при нету); `pingInterval` — из миллисекунд в секунды."""
    async def check():
        bare = SocketIoV2(_FakeWs(), {})
        assert bare.sid == '' and bare._ping_every == 25.0

        fast = SocketIoV2(_FakeWs(), {'sid': 7, 'pingInterval': 45000})
        assert fast.sid == '7' and fast._ping_every == 45.0

        # ноль как «нет значения» — умолчание 25 с; слишком частый — не чаще раза в секунду
        zero = SocketIoV2(_FakeWs(), {'pingInterval': 0})
        assert zero._ping_every == 25.0
        assert SocketIoV2(_FakeWs(), {'pingInterval': 100})._ping_every == 1.0
    asyncio.run(check())


def test_closed_exposes_real_connection_closed():
    """`except _closed()` ловит именно `websockets.exceptions.ConnectionClosed`."""
    assert _closed() is ConnectionClosed


# ————— отправка события —————

def test_emit_frame_shape_and_unicode():
    """Событие — ровно один кадр `42[имя, доводы…]`, кириллица без юникод-ескейпов."""
    async def check():
        ws = _FakeWs()
        sock = SocketIoV2(ws, {})
        await sock.emit('message', {'text': 'привет'}, 'хвост')
        assert len(ws.sent) == 1
        frame = ws.sent[0]
        assert frame.startswith('42') and json.loads(frame[2:]) == \
            ['message', {'text': 'привет'}, 'хвост']
        assert 'привет' in frame and '\\u' not in frame
    asyncio.run(check())


# ————— чтение следующего события —————

def _sock(frames=(), hello=None, ping_at='far'):
    """Соединение с подставным сокетом; `ping_at` — far (пинг не мешает) / now."""
    sock = SocketIoV2(_FakeWs(frames), hello or {})
    if ping_at == 'far':
        sock._ping_at = float('inf')
    else:
        sock._ping_at = asyncio.get_running_loop().time() - 0.1
    return sock


def test_next_returns_event_skipping_service_frames():
    """Понг на серверный пинг, служебный `40` проглочен, событие — на выходе."""
    async def check():
        sock = _sock(['3', '40', '42["e",{"a":1}]'])
        assert await sock.next(1) == ('e', [{'a': 1}])
        assert sock.ws.sent == []
    asyncio.run(check())


def test_next_answers_every_server_ping_with_pong():
    """Пропущенный понг — сервер закрывает сокет: на каждый `2` обязан быть `3`."""
    async def check():
        sock = _sock(['2', '2', '42["e"]'])
        assert await sock.next(1) == ('e', [])
        assert sock.ws.sent == ['3', '3']
    asyncio.run(check())


def test_next_sends_client_ping_when_due_and_reschedules():
    """В Engine.IO 3 пинг шлёт клиент: срок наступил — `2` ушёл, срок сдвинулся."""
    async def check():
        sock = _sock(['42["e"]'], {'pingInterval': 25000}, ping_at='now')
        assert await sock.next(1) == ('e', [])
        assert sock.ws.sent == ['2']
        assert sock._ping_at > asyncio.get_running_loop().time()
    asyncio.run(check())


def test_next_timeout_raises_after_deadline():
    """Молчаливый сервер — `asyncio.TimeoutError` по сроку, без лишней отправки."""
    async def check():
        sock = _sock([])
        with pytest.raises(asyncio.TimeoutError):
            await sock.next(0.05)
        assert sock.ws.sent == []
    asyncio.run(check())


def test_next_closed_raises_socketio_error():
    """Обрыв посреди чтения — `SocketIoV2Error`, а не голое исключение websockets."""
    async def check():
        sock = _sock([ConnectionClosed(None, None)])
        with pytest.raises(SocketIoV2Error, match='закрыл'):
            await sock.next(1)
    asyncio.run(check())


@pytest.mark.xfail(strict=True, reason='BUG: next() глотает отказ пространства `44…`: '
                                       'по докстрингу обязан кидать SocketIoV2Error, '
                                       'а кидает asyncio.TimeoutError')
def test_next_namespace_error_raises_socketio_error():
    """`44` в середине сессии — отказ пространством, тот же путь, что при рукопожатии."""
    async def check():
        sock = _sock(['44unauthorized'])
        with pytest.raises(SocketIoV2Error):
            await sock.next(0.2)
    asyncio.run(check())


# ————— рукопожатие —————

def test_handshake_returns_hello_after_open_and_connect():
    """`0{…}` запоминается, `40` — конец; посторонние кадры до `40` не мешают."""
    hello = '{"sid":"s1","pingInterval":25000}'
    for frames in ([f'0{hello}', '40'], ['2', f'0{hello}', '40']):
        assert asyncio.run(_handshake(_FakeWs(frames))) == \
            {'sid': 's1', 'pingInterval': 25000}


def test_handshake_connect_without_open_is_empty_hello():
    """Сервер не расписался до `40` — рукопожатие всё равно удалось, hello пустой."""
    assert asyncio.run(_handshake(_FakeWs(['40']))) == {}


def test_handshake_namespace_rejection_named():
    """`44` — отказ с причиной, текст сервера в сообщении."""
    with pytest.raises(SocketIoV2Error, match='NoAuth'):
        asyncio.run(_handshake(_FakeWs(['0{"sid":"s"}', '44{"message":"NoAuth"}'])))


def test_handshake_closed_raises():
    """Обрыв при рукопожатии — тоже `SocketIoV2Error`."""
    with pytest.raises(SocketIoV2Error, match='рукопожатии'):
        asyncio.run(_handshake(_FakeWs([ConnectionClosed(None, None)])))


def test_handshake_timeout_raises(monkeypatch):
    """Молчание дольше срока — «не прислал рукопожатие», срок берётся из константы."""
    monkeypatch.setattr(mod, 'SOCKETIO_V2_OPEN_SEC', 0.05)
    with pytest.raises(SocketIoV2Error, match='рукопожатие'):
        asyncio.run(_handshake(_FakeWs([])))


# ————— открытие соединения —————

def _stub_connect(ws=None, error=None):
    """Подмена `websockets.connect`: адрес и доводы — в `seen`, сокет — оттуда же."""
    seen = {}

    async def connect(address, **kwargs):
        seen['address'], seen['kwargs'] = address, kwargs
        if error:
            raise error
        return ws

    return connect, seen


def test_open_success_yields_socket_and_closes_on_exit(monkeypatch):
    """Сценарий целиком: рукопожатие, `sid`, лимит кадра, гарантированное закрытие."""
    ws = _FakeWs(['0{"sid":"s1","pingInterval":25000}', '40'])
    connect, seen = _stub_connect(ws)
    monkeypatch.setattr(websockets, 'connect', connect)

    async def check():
        async with socketio_v2_open('wss://h/socket.io/', {'token': 't1'}) as sock:
            assert sock.sid == 's1' and sock._ping_every == 25.0
            assert not ws.closed
        assert ws.closed

    asyncio.run(check())
    assert _query_of(seen['address']) == {'token': 't1', 'EIO': '3',
                                         'transport': 'websocket'}
    assert seen['kwargs'] == {'additional_headers': None,
                              'max_size': SOCKETIO_V2_FRAME_MAX,
                              'open_timeout': SOCKETIO_V2_OPEN_SEC}
    # потолок кадра выше умолчания `websockets` в 1 МБ — иначе длинная переписка рвётся
    assert SOCKETIO_V2_FRAME_MAX == 2 ** 24


def test_open_passes_headers_and_none_for_empty(monkeypatch):
    """Заголовки — в `additional_headers`; пустые — `None`, чтобы не слать мусор."""
    for headers, expected in (({'Origin': 'https://h'}, {'Origin': 'https://h'}), ({}, None)):
        ws = _FakeWs(['0{}', '40'])
        connect, seen = _stub_connect(ws)
        monkeypatch.setattr(websockets, 'connect', connect)

        async def check(headers=headers):
            async with socketio_v2_open('wss://h/sio', headers=headers):
                pass

        asyncio.run(check())
        assert seen['kwargs']['additional_headers'] == expected


def test_open_connect_failure_wrapped(monkeypatch):
    """Сокет не открылся — причина и тип видны в `SocketIoV2Error`."""
    connect, _ = _stub_connect(error=OSError('refused'))
    monkeypatch.setattr(websockets, 'connect', connect)

    async def check():
        async with socketio_v2_open('wss://h/sio'):
            pytest.fail('подключиться не должно')

    with pytest.raises(SocketIoV2Error, match='OSError.*refused'):
        asyncio.run(check())


def test_open_refused_namespace_closes_socket(monkeypatch):
    """Отказ пространства после рукопожатия — ошибка и закрытый сокет."""
    ws = _FakeWs(['0{"sid":"s"}', '44no room'])
    connect, _ = _stub_connect(ws)
    monkeypatch.setattr(websockets, 'connect', connect)

    async def check():
        async with socketio_v2_open('wss://h/sio'):
            pytest.fail('отказанное пространство не отдаёт сокет')

    with pytest.raises(SocketIoV2Error, match='no room'):
        asyncio.run(check())
    assert ws.closed


def test_open_closes_socket_even_when_body_raises(monkeypatch):
    """Тело `async with` осыпалось — сокет всё равно закрыт."""
    ws = _FakeWs(['0{}', '40'])
    connect, _ = _stub_connect(ws)
    monkeypatch.setattr(websockets, 'connect', connect)

    async def check():
        async with socketio_v2_open('wss://h/sio'):
            raise RuntimeError('тело чата')

    with pytest.raises(RuntimeError, match='тело'):
        asyncio.run(check())
    assert ws.closed


# ————— подставной сокет —————

class _FakeWs:
    """Сокет `websockets`: очередь входящих кадров, журнал отправки, флаг закрытия.

    Элемент очереди — кадр или исключение; на пустой очереди `recv` висит,
    как живой сокет без входящих (ожидание срежет `wait_for` вызывающего).
    """

    def __init__(self, frames=()):
        self.frames = list(frames)
        self.sent = []
        self.closed = False

    async def send(self, data):
        self.sent.append(data)

    async def recv(self):
        if not self.frames:
            await asyncio.sleep(3600)
        item = self.frames.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    async def close(self):
        self.closed = True
