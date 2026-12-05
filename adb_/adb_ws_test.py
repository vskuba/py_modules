"""Тесты WebSocket-клиента: рукопожатие, кадры, сообщение из фрагментов — офлайн, на подставном сокете.

Никаких сокетов наружу: `create_connection` подменён, байты ответа кладутся в
`FakeSock`, который по `recv` отдаёт их по кусочкам. Проверяется протокольная
механика: заголовок рукопожатия, маскирование и длина клиентских кадров, сборка
сообщения до FIN, ответ на ping, ошибки close/маски/обрыва.
"""
import base64
import struct

import pytest

import adb_.adb_ws as ws
from adb_.adb_ws import adb_ws_open, adb_ws_recv, adb_ws_send

# Корректный ответ сервера на рукопожатие; accept-строка — из примера RFC 6455.
H101 = (b'HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\n'
        b'Connection: Upgrade\r\nSec-WebSocket-Accept: s3pPLMBiTxaQ9kYGzzhZRbK+xOo=\r\n\r\n')


class FakeSock:
    """Сокет-подделка: `recv` выбирает байты из потока (по `chunk` за раз), `sendall` записывает."""

    def __init__(self, stream=b'', chunk=99999):
        self.buf = bytearray(stream)
        self.chunk = chunk
        self.sent = bytearray()

    def recv(self, count):
        n = min(count, self.chunk, len(self.buf))
        data = bytes(self.buf[:n])
        del self.buf[:n]
        return data

    def sendall(self, data):
        self.sent += data


def _srv(opcode, payload=b'', fin=True, masked=False):
    """Серверный кадр как на проводе: FIN|opcode, длина (короткая/126/127), опально — флаг маски."""
    head = bytearray([(0x80 if fin else 0) | opcode])
    if len(payload) < 126:
        head.append(len(payload) | (0x80 if masked else 0))
    elif len(payload) < 65536:
        head.append(126 | (0x80 if masked else 0))
        head += struct.pack('!H', len(payload))
    else:
        head.append(127 | (0x80 if masked else 0))
        head += struct.pack('!Q', len(payload))
    return bytes(head) + payload + (b'\x00' * 4 if masked else b'')


def _client_decode(frame):
    """Клиентский кадр с провода: (opcode, payload) + проверка, что лишнего нет и маска стоит."""
    assert frame[0] & 0x80, 'кадр обязан быть с FIN'
    assert frame[1] & 0x80, 'клиентский кадр обязан быть замаскирован'
    n = frame[1] & 0x7F
    off = 2
    if n == 126:
        n = struct.unpack('!H', frame[2:4])[0]
        off = 4
    elif n == 127:
        n = struct.unpack('!Q', frame[2:10])[0]
        off = 10
    mask = frame[off:off + 4]
    body = frame[off + 4:off + 4 + n]
    assert len(frame) == off + 4 + n, 'в кадре не осталось лишнего'
    return frame[0] & 0x0F, bytes(b ^ mask[i % 4] for i, b in enumerate(body))


def _serve(monkeypatch, sock):
    """`create_connection` — на подставной сокет; возвращает сам сокет для проверки байтов."""
    monkeypatch.setattr(ws.socket, 'create_connection', lambda addr, timeout=None: sock)
    return sock


# ————— рукопожатие —————

def test_open_sends_rfc_handshake_and_returns_socket(monkeypatch):
    """Запрос рукопожатия: маршрут, Host, заголовки Upgrade и валидный ключ из 16 байт."""
    sock = _serve(monkeypatch, FakeSock(H101))
    assert adb_ws_open('ws://127.0.0.1:9222/devtools/page/ABC') is sock
    request = bytes(sock.sent).decode('ascii')
    first, _, rest = request.partition('\r\n')
    assert first == 'GET /devtools/page/ABC HTTP/1.1'
    assert 'Host: 127.0.0.1:9222' in rest
    assert 'Upgrade: websocket' in rest and 'Connection: Upgrade' in rest
    assert 'Sec-WebSocket-Version: 13' in rest
    key = [line.split(': ')[1] for line in rest.split('\r\n') if line.startswith('Sec-WebSocket-Key')][0]
    assert len(base64.b64decode(key)) == 16


def test_open_keeps_query_in_path(monkeypatch):
    """Запрос в URL — часть маршрута, иначе DevTools ответит на пустой путь."""
    sock = _serve(monkeypatch, FakeSock(H101))
    adb_ws_open('ws://h:1/devtools/page/X?trace=1')
    assert bytes(sock.sent).startswith(b'GET /devtools/page/X?trace=1 HTTP/1.1\r\n')


def test_open_defaults_to_port_80(monkeypatch):
    """Порт в URL не указан — стандартный незащищённый 80."""
    seen = []
    monkeypatch.setattr(ws.socket, 'create_connection',
                        lambda addr, timeout=None: seen.append(addr) or FakeSock(H101))
    adb_ws_open('ws://devtools.local/page')
    assert seen == [('devtools.local', 80)]


def test_open_rejects_non_101(monkeypatch):
    """Ответ не 101 — рукопожатие отклонено с текстом ответа, а не молчаливый мусорный сокет."""
    _serve(monkeypatch, FakeSock(b'HTTP/1.1 404 Not Found\r\nContent-Length: 0\r\n\r\n'))
    with pytest.raises(RuntimeError, match='отклонено'):
        adb_ws_open('ws://h:1/devtools/page/gone')


def test_open_dropped_handshake_raises(monkeypatch):
    """Связь оборвалась до конца заголовков — ошибка, а не зависание."""
    _serve(monkeypatch, FakeSock(b'HTTP/1.1 101 Switching Protocols\r\n'))
    with pytest.raises(RuntimeError, match='оборвано'):
        adb_ws_open('ws://h:1/p')


# ————— отправка кадров —————

def test_send_masks_text_frame():
    """Короткое сообщение: FIN|0x1, MASK|len, 4-байт маска; на проводе текст читается только после demask."""
    sock = FakeSock()
    adb_ws_send(sock, 'abc')
    opcode, payload = _client_decode(bytes(sock.sent))
    assert opcode == 0x1 and payload == b'abc'


@pytest.mark.parametrize('size', [125, 126, 65535, 65536])
def test_send_chooses_length_form_at_boundaries(size):
    """Границы кодировки длины: <126 коротко, дальше 2 и 8 байт; полезная нагрузка не портится."""
    sock = FakeSock()
    adb_ws_send(sock, 'x' * size)
    opcode, payload = _client_decode(bytes(sock.sent))
    assert opcode == 0x1 and payload == b'x' * size


def test_send_counts_utf8_bytes_not_chars():
    """Длина в заголовке — байты utf-8, иначе сервер обрежет не-ASCII сообщение."""
    sock = FakeSock()
    adb_ws_send(sock, 'привет')
    opcode, payload = _client_decode(bytes(sock.sent))
    assert sock.sent[1] & 0x7F == 12
    assert payload.decode('utf-8') == 'привет'


# ————— приём сообщений —————

def test_recv_returns_simple_text_message():
    """Один кадр с FIN — готовое сообщение."""
    assert adb_ws_recv(FakeSock(_srv(0x1, b'{"id":1}'))) == '{"id":1}'


def test_recv_assembles_fragments_until_fin():
    """Ответ нарезан кадрами: continuation-кадры склеиваются в одно сообщение."""
    sock = FakeSock(_srv(0x1, b'pri', fin=False) + _srv(0x0, b'v', fin=False) + _srv(0x0, b'et', fin=True))
    assert adb_ws_recv(sock) == 'privet'


@pytest.mark.parametrize('size', [126, 300, 70000])
def test_recv_reads_extended_lengths(size):
    """Длины 126 и 127 форм: 2 и 8 байт расширения — сколько обещано, столько и прочитано."""
    assert adb_ws_recv(FakeSock(_srv(0x1, b'y' * size))) == 'y' * size


def test_recv_survives_byte_at_a_time_delivery():
    """Ответ приходит по одному байту за recv — `_recv_exact` добирает кадр до конца."""
    assert adb_ws_recv(FakeSock(_srv(0x1, b'ok'), chunk=1)) == 'ok'


def test_recv_answers_ping_with_masked_pong():
    """Ping сервера обязан получить pong с тем же payload — иначе DevTools рвёт соединение."""
    sock = FakeSock(_srv(0x9, b'piu') + _srv(0x1, b'ok'))
    assert adb_ws_recv(sock) == 'ok'
    opcode, payload = _client_decode(bytes(sock.sent))
    assert opcode == 0xA and payload == b'piu'


def test_recv_close_raises():
    """Close от сервера — ошибка, а не пустая строка как настоящее сообщение."""
    with pytest.raises(RuntimeError, match='закрыт сервером'):
        adb_ws_recv(FakeSock(_srv(0x8)))


def test_recv_rejects_masked_server_frame():
    """Замаскированный кадр от сервера — нарушение RFC; раскодировать его молча нельзя."""
    with pytest.raises(RuntimeError, match='замаскировал'):
        adb_ws_recv(FakeSock(_srv(0x1, b'hi', masked=True)))


def test_recv_raises_on_cut_midframe():
    """Связь оборвалась на середине сообщения — ошибка, а не укороченный текст."""
    with pytest.raises(RuntimeError, match='оборвана'):
        adb_ws_recv(FakeSock(_srv(0x1, b'abcdef')[:-2]))


# ————— известные дефекты (не чиним, отмечаем) —————

@pytest.mark.xfail(strict=True, reason='BUG: adb_ws_open читает ответ блоками по 4096 и выбрасывает '
                   'байты первого кадра, пришедшего сразу после заголовков, — события сервера, '
                   'начавшиеся в ту же секунду, теряются')
def test_open_keeps_frame_that_came_with_headers(monkeypatch):
    """Первый кадр в том же пакете, что и 101-ответ, обязан дожить до первого `adb_ws_recv`."""
    _serve(monkeypatch, FakeSock(H101 + _srv(0x1, b'event')))
    sock = adb_ws_open('ws://h:1/devtools/page/ABC')
    assert adb_ws_recv(sock) == 'event'


@pytest.mark.xfail(strict=True, reason='BUG: путь `ws://host` без маршрута даёт кривую строку '
                   'запроса `GET  HTTP/1.1` (два пробела) вместо `GET / HTTP/1.1` — сервер отвечает 400')
def test_open_empty_path_defaults_to_root(monkeypatch):
    """URL без пути — маршрут обязан свернуться в `/`, иначе HTTP-запрос невалиден."""
    sock = _serve(monkeypatch, FakeSock(H101))
    adb_ws_open('ws://h')
    assert bytes(sock.sent).startswith(b'GET / HTTP/1.1\r\n')
