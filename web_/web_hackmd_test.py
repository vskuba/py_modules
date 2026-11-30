"""Тест парсера оглавления и выгрузки книги HackMD; HTTP подменён, сети нет."""
import pytest

from web_ import web_hackmd

# Fixture: три вида ссылок из живого оглавления + дубль, якорь, чужой хост,
# якорная ссылка, картинка и ссылка внутри fenced-кода.
TOC = """Book Title
===

Contents
---
- [1. Introduction to Papaya Pay API](/191T4S03TUW3_BOSw7V5zg)
- [2. Integration Process Flow](/kmlhfCKWR_a6O6YIzgaKEg#flow)
- [1. Again, same note](/191T4S03TUW3_BOSw7V5zg)
- [3. Legacy note](https://hackmd.io/@PapayaAsia/integrationdocs/%2Flonglegacy0note1idX)
- [Status page](https://status.example.com/hackmd-integrations)
- [Top](#contents)

```
[fake note in code](/aaaaaaaaaaaaaaaaaaaaaa)
```
![logo](/bbbbbbbbbbbbbbbbbbbbbb)
"""


def test_toc_keeps_order_dedupes_and_strips_anchors():
    """Три вида ссылок сводятся к id; дубль, якорь, чужой хост и fenced-код — вне списка."""
    notes = web_hackmd.web_hackmd_toc(TOC)

    assert [n['note_id'] for n in notes] == [
        '191T4S03TUW3_BOSw7V5zg', 'kmlhfCKWR_a6O6YIzgaKEg',
        '/longlegacy0note1idX']
    assert notes[0]['title'] == '1. Introduction to Papaya Pay API'
    assert notes[1]['title'] == '2. Integration Process Flow'


def test_book_downloads_rewrites_index_and_concatenates(monkeypatch, tmp_path):
    """Каталог: NN-slug.md по числу заметок, index.md с местными ссылками, all.md с заголовками."""
    toc_url = 'https://hackmd.io/@PapayaAsia/integrationdocs/download'

    def fake_get(url, timeout, retries=4):
        if url == toc_url:
            return TOC.encode()
        assert url.endswith('/download')
        return f'body of {url}'.encode()
    monkeypatch.setattr(web_hackmd, '_web_hackmd_get', fake_get)
    monkeypatch.setattr(web_hackmd.time, 'sleep', lambda s: None)

    rows = web_hackmd.web_hackmd_book('https://hackmd.io/@PapayaAsia/integrationdocs',
                                      str(tmp_path))

    assert [r['bytes'] > 0 for r in rows] == [True, True, True]
    assert rows[2]['note_id'] == '/longlegacy0note1idX'
    names = sorted(p.name for p in tmp_path.iterdir())
    assert names == ['01-1-introduction-to-papaya-pay-api.md',
                     '02-2-integration-process-flow.md',
                     '03-3-legacy-note.md', 'all.md', 'index.md']
    index = (tmp_path / 'index.md').read_text()
    assert '(01-1-introduction-to-papaya-pay-api.md)' in index
    # недубль: обе ссылки на одну заметку ведут в один файл; чужое не тронуто
    assert index.count('(01-1-introduction-to-papaya-pay-api.md)') == 2
    assert 'https://status.example.com/hackmd-integrations' in index
    assert '(/bbbbbbbbbbbbbbbbbbbbbb)' in index
    allmd = (tmp_path / 'all.md').read_text()
    assert allmd.count('# 1. Introduction to Papaya Pay API') == 1
    assert allmd.count('body of https://hackmd.io/') == 3


def test_book_skips_dead_note_keeps_others(monkeypatch, tmp_path):
    """Снятая заметка — строка с пустым path, а не падение всей выгрузки."""
    def fake_get(url, timeout, retries=4):
        if url.endswith('/book/download'):
            return TOC.encode()
        if 'kmlhfCKWR' in url:
            raise RuntimeError('https://hackmd.io/kmlhfCKWR_a6O6YIzgaKEg/download: HTTP 404')
        return b'x'
    monkeypatch.setattr(web_hackmd, '_web_hackmd_get', fake_get)
    monkeypatch.setattr(web_hackmd.time, 'sleep', lambda s: None)

    rows = web_hackmd.web_hackmd_book('https://hackmd.io/@u/book', str(tmp_path))

    assert [r['path'] != '' for r in rows] == [True, False, True]
    assert not (tmp_path / '02-2-integration-process-flow.md').exists()
    # битую ссылку index.md оставляет внешней, а не местной
    assert '(/kmlhfCKWR_a6O6YIzgaKEg#flow)' in (tmp_path / 'index.md').read_text()


def test_get_retries_network_but_not_404(monkeypatch):
    """Коннект-ошибка пересидивается повтором, 404 повторяется не больше одного кода."""
    import httpx
    calls = []

    def flaky(url, **kw):
        calls.append(url)
        if len(calls) == 1:
            raise httpx.ConnectError('boom')
        return httpx.Response(200, content=b'markdown', request=httpx.Request('GET', url))
    monkeypatch.setattr(web_hackmd.httpx, 'get', flaky)
    monkeypatch.setattr(web_hackmd.time, 'sleep', lambda s: None)

    assert web_hackmd._web_hackmd_get('https://hackmd.io/x/download', 5) == b'markdown'
    assert len(calls) == 2

    calls.clear()

    def dead(url, **kw):
        calls.append(url)
        return httpx.Response(404, request=httpx.Request('GET', url))
    monkeypatch.setattr(web_hackmd.httpx, 'get', dead)

    with pytest.raises(RuntimeError, match='HTTP 404'):
        web_hackmd._web_hackmd_get('https://hackmd.io/gone/download', 5)
    assert len(calls) == 1
