"""Тесты проверки ссылок `web_links`: extraction из прозы и вердикты статусов — офлайн.

httpx.get и time.sleep перехвачены: сеть не дёргается, паузы не спятся. На
столу — разборчивость regex'а (скобки википедии, `&amp;`, «https://www») и
границы классификации ok/ask/dead с повторами коннект-ошибки.
"""
import httpx
import pytest

from web_ import web_links


def _patch(monkeypatch, answers, sleeps=None):
    """httpx.get по таблице url → код | исключение | список-сценарий; sleep в карман."""
    calls = []

    def fake_get(url, **kw):
        calls.append((url, kw.get('headers', {}).get('User-Agent')))
        a = answers[url]
        a = a.pop(0) if isinstance(a, list) else a
        if isinstance(a, Exception):
            raise a
        return type('R', (), {'status_code': a})
    monkeypatch.setattr(web_links.httpx, 'get', fake_get)
    monkeypatch.setattr(web_links.time, 'sleep',
                        lambda s: None if sleeps is None else sleeps.append(s))
    return calls


# ————— выписка ссылок из текста —————

def test_prose_punctuaction_and_wiki_parens_recovered(tmp_path, monkeypatch):
    """Точка фразы не в url, скобка заголовка Вики возвращена, мусорные «хосты» отсечены."""
    doc = tmp_path / 'd.md'
    doc.write_text(
        'Detail: https://example.com/page.\n'
        'Wiki https://en.wikipedia.org/wiki/Ariete_(azienda) closing.\n'
        'broken https://www and http://internal only\n'
        'entity https://e.com/?a=1&amp;b=2\n', encoding='utf-8')
    answers = {'https://example.com/page': 200,
               'https://en.wikipedia.org/wiki/Ariete_(azienda)': 200,
               'https://e.com/?a=1&b=2': 200}
    calls = _patch(monkeypatch, answers)
    res = web_links.web_links_check([str(doc)], workers=2)
    assert sorted(r['url'] for r in res['rows']) == sorted(answers)
    assert 'https://www' not in ' '.join(r['url'] for r in res['rows'])


def test_duplicate_link_checked_once_where_lists_places(tmp_path, monkeypatch):
    """Повтор — один запрос; where — места до трёх, через запятую."""
    doc = tmp_path / 'd.md'
    doc.write_text('\n'.join(f'see https://x.com/a line {n}' for n in range(5)),
                   encoding='utf-8')
    calls = _patch(monkeypatch, {'https://x.com/a': 200})
    res = web_links.web_links_check([str(doc)], workers=2)
    assert res['checked'] == 1 and len(calls) == 1
    assert res['rows'][0]['where'] == \
        ','.join(f'{doc}:{n}' for n in (1, 2, 3))


def test_unreadable_file_skipped_quietly(monkeypatch):
    """Файла нет / не читается — пропуск, а не падение всего обхода."""
    _patch(monkeypatch, {})
    res = web_links.web_links_check(['/nonexistent/nope.md'], workers=1)
    assert res == {'ok': True, 'checked': 0, 'rows': [], 'dead': [], 'ask': []}


# ————— классификация ответа —————

def _one(tmp_path, monkeypatch, url, answers, sleeps=None):
    doc = tmp_path / 'd.md'
    doc.write_text(f'link {url}\n', encoding='utf-8')
    calls = _patch(monkeypatch, {url: answers}, sleeps)
    return web_links.web_links_check([str(doc)], workers=1), calls


@pytest.mark.parametrize('status,kind,note', [
    (200, 'ok', ''), (301, 'ok', ''),
    (404, 'dead', 'HTTP 404'), (410, 'dead', 'HTTP 410'),
    (401, 'ask', ''), (403, 'ask', ''), (405, 'ask', ''), (429, 'ask', ''),
    (503, 'ask', 'HTTP 503'),
])
def test_status_boundaries_between_ok_ask_dead(tmp_path, monkeypatch, status, kind, note):
    """Границы вердикта: 4xx кроме «не пущу» — смерть; 401/403/405/429/5xx — человеку."""
    res, _ = _one(tmp_path, monkeypatch, f'https://s.example/{status}', status)
    row = res['rows'][0]
    assert (row['kind'], row['note'], row['status']) == (kind, note, status)


def test_connect_error_retried_then_judged_dead(tmp_path, monkeypatch):
    """ConnectError: retries заходов с паузами, итог — dead status 0 с именем беды."""
    sleeps = []
    err = httpx.ConnectError('refused')
    res, calls = _one(tmp_path, monkeypatch, 'https://d.example/x',
                      [err] * 4, sleeps=sleeps)
    row = res['rows'][0]
    assert row['kind'] == 'dead' and row['status'] == 0
    assert row['note'] == 'ConnectError'
    assert len(calls) == 4 and len(sleeps) == 3          # пауза перед 2,3,4 заходом


def test_fleet_connect_glitch_recovered_counts_ok(tmp_path, monkeypatch):
    """Троттлинг вебархива: первая попытка отвалилась, вторая ответила — жива."""
    res, calls = _one(tmp_path, monkeypatch, 'https://w.example/snap',
                      [httpx.ConnectError('x'), 200])
    assert res['rows'][0]['kind'] == 'ok' and len(calls) == 2
    assert res['ok'] is True


def test_http_404_not_retried(tmp_path, monkeypatch):
    """404 — настоящий код, повторами не лечится: ровно один запрос."""
    res, calls = _one(tmp_path, monkeypatch, 'https://g.example/gone', 404)
    assert len(calls) == 1 and res['ok'] is False


def test_honest_ua_travels_with_every_request(tmp_path, monkeypatch):
    """Браузерный UA реестры считают ботом — шлём скриптовый с контактом."""
    res, calls = _one(tmp_path, monkeypatch, 'https://r.example/x', 200)
    assert all(h == web_links.WEB_LINKS_UA for _, h in calls)
