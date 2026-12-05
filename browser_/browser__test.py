"""Тесты разового CLI `browser_`: разбор команд, коды возврата, запись кадра — офлайн.

Пула и браузера нет: старт/стоп, сессия и сами команды подменены. Проверяется то,
что CLI решает сам: какой код вернуть, что положить на диск, что напечатать, и
гасится ли сессия при любой развилке.
"""
import asyncio
import base64
import json

import pytest

import browser_.browser_ as cli


# ————— запись data:-строки на диск —————

def test_data_write_decodes_payload(tmp_path):
    target = tmp_path / 'shot.jpg'
    cli._data_write('data:image/jpeg;base64,' + base64.b64encode(b'AB\x00\x01').decode(),
                    str(target))

    assert target.read_bytes() == b'AB\x00\x01'


def test_data_write_without_comma_writes_empty(tmp_path):
    """Строка без запятой — пустой файл, а не падение на разборе."""
    target = tmp_path / 'empty.bin'
    cli._data_write('не-строка', str(target))

    assert target.read_bytes() == b''


# ————— развилки команд —————

def test_shot_success_writes_file_and_returns_zero(tmp_path, harness):
    target = tmp_path / 'page.jpg'
    raw = b'JPEGDATA'
    harness.capture = {'image': 'data:image/jpeg;base64,' + base64.b64encode(raw).decode(),
                       'bytes': len(raw), 'error': ''}

    rc = cli.browser_main(['shot', 'https://example.com', str(target), '--full'])

    assert rc == 0
    assert target.read_bytes() == raw
    assert harness.calls[-1] == 'stop'
    # `--full` дошёл до capture-модуля флагом, а не потерялся в разборе
    assert harness.capture_kwargs['full_page'] is True


def test_shot_error_returns_one_and_still_closes(tmp_path, harness):
    harness.capture = {'image': '', 'bytes': 0, 'error': 'элемент не найден'}

    rc = cli.browser_main(['shot', 'https://example.com', str(tmp_path / 'x.jpg')])

    assert rc == 1
    assert 'stop' in harness.calls and 'close' in harness.calls


@pytest.mark.parametrize('command', ['read', 'shot', 'snapshot'])
def test_every_command_goes_to_the_same_url_and_closes(command, tmp_path, harness):
    """Все одиночные команды идут через один goto с module-таймаутом и гасят сессию."""
    harness.read_result = {'error': '', 'title': 'T', 'url': 'u', 'text': 'x', 'links': []}
    harness.snapshot_result = {'snapshot': '-', 'elements': []}
    harness.capture = {'image': '', 'bytes': 0, 'error': 'нет'}

    args = [command, 'https://example.com'] + (
        [str(tmp_path / 'f.jpg')] if command == 'shot' else [])
    cli.browser_main(args)

    assert harness.got == [('https://example.com', cli.BROWSER_GOTO_TIMEOUT_MS)]
    assert harness.calls[-2:] == ['close', 'stop']


def test_command_prints_title_text_and_links(capsys, harness):
    harness.read_result = {'error': '', 'title': 'Заголовок', 'url': 'https://e.com',
                           'text': 'тело',
                           'links': [{'text': '', 'href': 'https://a'},
                                     {'text': 'сю', 'href': 'https://b'}]}

    rc = cli.browser_main(['read', 'https://e.com', '--links'])

    out = capsys.readouterr().out
    assert rc == 0
    assert '# Заголовок' in out and 'тело' in out
    assert '- (без текста) → https://a' in out
    assert '- сю → https://b' in out


def test_command_error_returns_one(capsys, harness):
    harness.read_result = {'error': 'страница мертва', 'title': '', 'url': '',
                           'text': '', 'links': []}

    assert cli.browser_main(['read', 'https://e.com']) == 1


def test_run_maps_vars_skips_garbage_and_returns_status(tmp_path, capsys, harness):
    """`--var a=b` доезжает до движка, строка без `=` молча отброшена, `failed` → 1."""
    scenario_file = tmp_path / 's.json'
    scenario_file.write_text(json.dumps(
        {'name': 'проба', 'steps': [{'action': 'wait_ms', 'value': '1'}]}), encoding='utf-8')
    harness.scenario_result = {'status': 'failed', 'steps': [], 'duration_ms': 7,
                               'url': 'u', 'extract': {}}

    rc = cli.browser_main(['run', str(scenario_file), '--var', 'login=demo', '--var', 'беззнака'])

    assert rc == 1
    assert harness.variables == {'login': 'demo'}
    assert 'failed' in capsys.readouterr().out


def test_run_ok_returns_zero(capsys, tmp_path, harness):
    scenario_file = tmp_path / 's.json'
    scenario_file.write_text(json.dumps(
        {'name': 'ok', 'steps': [{'action': 'wait_ms', 'value': '1'}]}), encoding='utf-8')
    harness.scenario_result = {'status': 'ok', 'steps': [], 'duration_ms': 1,
                               'url': 'u', 'extract': {'a': 'b'}}

    assert cli.browser_main(['run', str(scenario_file)]) == 0
    assert 'собрано' in capsys.readouterr().out


def test_keyboard_interrupt_exits_130(harness, monkeypatch):
    harness.fail_on_start = KeyboardInterrupt

    assert cli.browser_main(['read', 'https://e.com']) == 130


# ————— подставные —————

class _Harness:
    """Слепок пула сессий: вызовы в `calls`, настройки результатов — полями."""

    def __init__(self):
        self.calls = []
        self.got = []
        self.read_result = None
        self.snapshot_result = None
        self.capture = None
        self.scenario_result = None
        self.capture_kwargs = {}
        self.variables = None
        self.fail_on_start = None

    async def start(self):
        if self.fail_on_start:
            raise self.fail_on_start
        self.calls.append('start')

    async def stop(self):
        self.calls.append('stop')

    async def session_open(self, name='', **_):
        self.calls.append('open')
        return {'session_id': 's1'}

    def session_get(self, sid):
        harness = self

        class _Page:
            async def goto(self, url, wait_until='', timeout=0):
                harness.got.append((url, timeout))
        return {'page': _Page()}

    async def session_close(self, sid):
        self.calls.append('close')

    async def read_page(self, page, selector='body', links=False, limit=0):
        return self.read_result

    async def snapshot_take(self, session_id='', selector='body', interactive_only=True,
                            keep_session=False):
        return self.snapshot_result

    async def capture_shot(self, page, selector='', full_page=False, quality=0):
        self.capture_kwargs = {'selector': selector, 'full_page': full_page}
        return self.capture

    async def capture_pdf(self, page):
        return {'pdf': '', 'bytes': 0, 'error': 'нет'}

    async def scenario_run(self, scenario, variables=None):
        self.variables = variables
        return self.scenario_result


@pytest.fixture
def harness(monkeypatch):
    h = _Harness()
    monkeypatch.setattr(cli, 'browser_pool_start', h.start)
    monkeypatch.setattr(cli, 'browser_pool_stop', h.stop)
    monkeypatch.setattr(cli, 'browser_pool_session_open', h.session_open)
    monkeypatch.setattr(cli, 'browser_pool_session_get', h.session_get)
    monkeypatch.setattr(cli, 'browser_pool_session_close', h.session_close)
    monkeypatch.setattr(cli, 'browser_read_page', h.read_page)
    monkeypatch.setattr(cli, 'browser_snapshot_take', h.snapshot_take)
    monkeypatch.setattr(cli, 'browser_capture_shot', h.capture_shot)
    monkeypatch.setattr(cli, 'browser_capture_pdf', h.capture_pdf)
    monkeypatch.setattr(cli, 'browser_scenario_run', h.scenario_run)
    return h
