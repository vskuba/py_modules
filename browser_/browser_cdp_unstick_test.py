"""Тесты поиска зависших вкладок — офлайн: список вкладок и «ответ» подменены."""
import browser_.browser_cdp_unstick as unstick


def _targets():
    return [{'id': 'A', 'url': 'https://ok.example', 'webSocketDebuggerUrl': 'ws://x/A'},
            {'id': 'B', 'url': 'https://busy.example', 'webSocketDebuggerUrl': 'ws://x/B'}]


def test_зависшая_вкладка_находится_живая_нет(monkeypatch):
    monkeypatch.setattr(unstick, '_pages', lambda cdp: _targets())
    monkeypatch.setattr(unstick, '_alive', lambda ws, timeout: not ws.endswith('/B'))
    assert unstick.browser_cdp_unresponsive('http://c') == [
        {'id': 'B', 'url': 'https://busy.example'}]


def test_все_живы_пустой_список(monkeypatch):
    monkeypatch.setattr(unstick, '_pages', lambda cdp: _targets())
    monkeypatch.setattr(unstick, '_alive', lambda ws, timeout: True)
    assert unstick.browser_cdp_unresponsive('http://c') == []


def test_закрывается_только_зависшая(monkeypatch):
    closed = []

    class _Answer:
        def read(self):
            return b'Target is closing'

    monkeypatch.setattr(unstick, '_pages', lambda cdp: _targets())
    monkeypatch.setattr(unstick, '_alive', lambda ws, timeout: not ws.endswith('/B'))
    monkeypatch.setattr(unstick.urllib.request, 'urlopen',
                        lambda url, timeout=0: closed.append(url) or _Answer())
    result = unstick.browser_cdp_unstick('http://c/')
    assert [t['id'] for t in result] == ['B']
    assert closed == ['http://c/json/close/B']
