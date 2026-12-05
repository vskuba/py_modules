"""Тесты создания страницы и вложений Confluence; HTTP подменён, сеть не нужна."""
import sys
import xml.etree.ElementTree as ET

import pytest

from confluence_ import confluence_api
from jira_ import jira_api


def _assert_well_formed(storage: str):
    """storage XHTML — корректный XML (Confluence битый не примет)."""
    ET.fromstring(f'<root xmlns:ac="a" xmlns:ri="r">{storage}</root>')


def test_jira_api_multipart_has_xsrf_header_and_file_parts(tmp_path):
    """Обоим продуктам нужен `X-Atlassian-Token: no-check`; PDF уходит с application/pdf."""
    png, pdf = tmp_path / 'a.png', tmp_path / 'r.pdf'
    png.write_bytes(b'PNG')
    pdf.write_bytes(b'PDF')

    raw, headers = jira_api.jira_api_multipart([str(png), str(pdf)])

    assert headers['X-Atlassian-Token'] == 'no-check'
    assert b'filename="a.png"\r\nContent-Type: image/png' in raw
    assert b'filename="r.pdf"\r\nContent-Type: application/pdf' in raw


def test_confluence_api_page_create_posts_storage_under_parent(monkeypatch):
    """Страница — v2 `pages` с числовым id пространства, родителем и телом storage."""
    calls = []
    monkeypatch.setattr(confluence_api, 'confluence_api_space', lambda key, env=None: {'id': '42'})
    monkeypatch.setattr(confluence_api, 'jira_api_request',
                        lambda *a, **k: calls.append((a, k)) or {'id': '777'})

    page = confluence_api.confluence_api_page_create('CAS', 234422617, 'T', '<p>x</p>', env={'url': 'https://site.test'})

    (method, path), kwargs = calls[0]
    assert (method, path, page['id']) == ('POST', 'wiki/api/v2/pages', '777')
    assert kwargs['body']['spaceId'] == '42' and kwargs['body']['parentId'] == '234422617'
    assert kwargs['body']['body'] == {'representation': 'storage', 'value': '<p>x</p>'}
    assert kwargs['product'] == 'confluence'


def test_confluence_api_attach_uses_v1_multipart(monkeypatch, tmp_path):
    """Вложения — v1 `child/attachment` тем же multipart; наружу — список `results`."""
    shot = tmp_path / 's.png'
    shot.write_bytes(b'PNG')
    seen = {}
    monkeypatch.setattr(confluence_api, 'jira_api_request',
                        lambda *a, **k: seen.update(path=a[1], headers=k['headers'])
                        or {'results': [{'id': 'att1', 'title': 's.png'}]})

    out = confluence_api.confluence_api_attach('777', [str(shot)], env={'url': 'https://site.test'})

    assert seen['path'] == 'wiki/rest/api/content/777/child/attachment'
    assert seen['headers']['X-Atlassian-Token'] == 'no-check'
    assert out == [{'id': 'att1', 'title': 's.png'}]


def test_confluence_api_page_update_bumps_version_and_keeps_title(monkeypatch):
    """Новая версия = текущая + 1; без заголовка остаётся прежний (v2 без версии отвечает 409)."""
    seen = {}
    monkeypatch.setattr(confluence_api, 'confluence_api_page',
                        lambda page, env=None: {'title': 'Old', 'version': {'number': 3}})
    monkeypatch.setattr(confluence_api, 'jira_api_request',
                        lambda *a, **k: seen.update(method=a[0], path=a[1], body=k['body']) or {'id': '777'})

    confluence_api.confluence_api_page_update('777', '<p>y</p>', message='m', env={'url': 'https://site.test'})

    assert (seen['method'], seen['path']) == ('PUT', 'wiki/api/v2/pages/777')
    assert seen['body']['version'] == {'number': 4, 'message': 'm'} and seen['body']['title'] == 'Old'


def test_confluence_api_page_create_sets_full_width_appearance(monkeypatch):
    """`appearance` ставит оба свойства ширины: без них страница выходит узкой, по центру."""
    calls = []
    monkeypatch.setattr(confluence_api, 'confluence_api_space', lambda key, env=None: {'id': '42'})
    monkeypatch.setattr(confluence_api, 'jira_api_request',
                        lambda *a, **k: calls.append((a[1], k.get('body'))) or {'id': '777'})

    confluence_api.confluence_api_page_create('CAS', 1, 'T', '<p/>', env={'url': 'https://site.test'},
                                              appearance='full-width')

    props = [body for path, body in calls if body and path.endswith('/properties')]
    assert {p['key'] for p in props} == {'content-appearance-draft', 'content-appearance-published'}
    assert all(p['value'] == 'full-width' for p in props)


# ── markdown → storage ────────────────────────────────────────────────────────


def test_confluence_api_markdown_storage_table_and_lists_are_well_formed():
    """Таблица, нумерованный и вложенный списки → корректный XHTML storage."""
    storage = confluence_api.confluence_api_markdown_storage(
        '| a | b |\n|---|---|\n| 1 | 2 |\n\n1. one\n    * nested\n        1. deep\n')
    assert '<table>' in storage and '<th>a</th>' in storage and '<td>1</td>' in storage
    assert '<ol>' in storage and '<ul>' in storage and '<li>deep</li>' in storage
    _assert_well_formed(storage)


def test_confluence_api_markdown_storage_fenced_code_becomes_code_macro():
    """```lang → макрос `code` с `language` и CDATA без HTML-сущностей; инлайн — `<code>`."""
    storage = confluence_api.confluence_api_markdown_storage(
        '```python\nif a < b:\n    print("x")\n```\n\ninline `y > 0` code\n')
    assert '<ac:structured-macro ac:name="code">' in storage
    assert '<ac:parameter ac:name="language">python</ac:parameter>' in storage
    assert '<![CDATA[if a < b:\n    print("x")\n]]>' in storage
    assert 'class="language-' not in storage
    assert '<code>y &gt; 0</code>' in storage
    _assert_well_formed(storage)


def test_confluence_api_markdown_storage_code_without_language_has_no_parameter():
    """``` без языка — тот же макрос, но без параметра `language`."""
    storage = confluence_api.confluence_api_markdown_storage('```\nplain\n```\n')
    assert '<ac:structured-macro ac:name="code">' in storage
    assert 'ac:name="language"' not in storage
    assert '<![CDATA[plain\n]]>' in storage
    _assert_well_formed(storage)


def test_confluence_api_markdown_storage_splits_cdata_terminator():
    """]]>" в коде не должен закрывать CDATA: разрезаем как `]]]]><![CDATA[>`."""
    storage = confluence_api.confluence_api_markdown_storage('```\nx = "]]>"\n```\n')
    assert ']]]]><![CDATA[>' in storage
    root = ET.fromstring(f'<root xmlns:ac="a" xmlns:ri="r">{storage}</root>')
    body = root.find('.//{a}plain-text-body')
    assert body.text == 'x = "]]>"\n'


def test_confluence_api_markdown_title_takes_first_h1_line():
    """`# Title` первой непустой строкой — заголовок и текст без неё; иначе пусто."""
    title, body = confluence_api.confluence_api_markdown_title("\n\n# Заголовок\n\nПривет\n")
    assert title == 'Заголовок' and body == 'Привет\n'
    assert confluence_api.confluence_api_markdown_title("## Только H2\n\nтекст") == \
        ('', "## Только H2\n\nтекст")
    assert confluence_api.confluence_api_markdown_title("текст\n\n# Позже")[0] == ''


# ── ширина страницы ───────────────────────────────────────────────────────────


def _appearance_calls(monkeypatch, props: list) -> list:
    calls = []

    def fake(method, path, body=None, **kw):
        calls.append((method, path, body))
        return {'results': props} if method == 'GET' else {}

    monkeypatch.setattr(confluence_api, 'jira_api_request', fake)
    return calls


def test_confluence_api_page_appearance_creates_missing_properties(monkeypatch):
    """Свойств ширины нет — два POST с ключом и значением; вернётся карта после изменений."""
    calls = _appearance_calls(monkeypatch, [])

    out = confluence_api.confluence_api_page_appearance('777', 'full-width', env={'url': 'u'})

    posts = {b['key']: b['value'] for m, p, b in calls if m == 'POST'}
    assert posts == {'content-appearance-draft': 'full-width', 'content-appearance-published': 'full-width'}
    assert [m for m, _, _ in calls if m == 'PUT'] == []
    assert out == {'content-appearance-draft': 'full-width', 'content-appearance-published': 'full-width'}


def test_confluence_api_page_appearance_updates_other_value_with_next_version(monkeypatch):
    """Другое значение — PUT свойства с версией +1, а не второй POST."""
    props = [{'id': 'p1', 'key': 'content-appearance-draft', 'value': 'fixed-width', 'version': {'number': 2}},
             {'id': 'p2', 'key': 'content-appearance-published', 'value': 'fixed-width', 'version': {'number': 7}}]
    calls = _appearance_calls(monkeypatch, props)

    confluence_api.confluence_api_page_appearance('777', 'full-width', env={'url': 'u'})

    puts = {p.rsplit('/', 1)[-1]: b['version'] for m, p, b in calls if m == 'PUT'}
    assert puts == {'p1': {'number': 3}, 'p2': {'number': 8}}
    assert [m for m, _, _ in calls if m == 'POST'] == []


def test_confluence_api_page_appearance_skips_equal_values(monkeypatch):
    """Значения уже равны — идемпотентность: ни PUT, ни POST, только GET."""
    props = [{'id': 'p1', 'key': 'content-appearance-draft', 'value': 'full-width', 'version': {'number': 1}},
             {'id': 'p2', 'key': 'content-appearance-published', 'value': 'full-width', 'version': {'number': 1}}]
    calls = _appearance_calls(monkeypatch, props)

    confluence_api.confluence_api_page_appearance('777', 'full-width', env={'url': 'u'})

    assert [m for m, _, _ in calls if m != 'GET'] == []


# ── публикация markdown ───────────────────────────────────────────────────────


def test_confluence_api_markdown_publish_creates_page_under_parent(monkeypatch, tmp_path):
    """Создание: H1 — заголовок (из тела убран), POST страницы с parentId, ширина full-width."""
    md_file = tmp_path / 'doc.md'
    md_file.write_text("# Титул\n\nТекст\n", encoding='utf-8')
    calls = []

    def fake(method, path, body=None, **kw):
        calls.append((method, path, body))
        if method == 'GET':
            return {'results': []}
        return {'id': '777', 'title': (body or {}).get('title', '')}

    monkeypatch.setattr(confluence_api, 'confluence_api_space', lambda key, env=None: {'id': '42'})
    monkeypatch.setattr(confluence_api, 'jira_api_request', fake)

    result = confluence_api.confluence_api_markdown_publish(str(md_file), space_key='CAS',
                                                            parent_id='234422617',
                                                            env={'url': 'https://site.test'})

    method, path, body = calls[0]
    assert (method, path) == ('POST', 'wiki/api/v2/pages')
    assert body['title'] == 'Титул' and body['parentId'] == '234422617'
    assert '<p>Текст</p>' in body['body']['value'] and '<h1>' not in body['body']['value']
    props = {b['key']: b['value'] for m, p, b in calls if m == 'POST' and p.endswith('/properties')}
    assert props == {'content-appearance-draft': 'full-width', 'content-appearance-published': 'full-width'}
    assert result == {'id': '777', 'title': 'Титул', 'action': 'created',
                      'url': 'https://site.test/wiki/pages/viewpage.action?pageId=777'}


def test_confluence_api_markdown_publish_updates_page_with_next_version(monkeypatch):
    """Обновление по id из ссылки: PUT страницы версией +1, заголовок без `title` — прежний."""
    monkeypatch.setattr(confluence_api, 'confluence_api_page',
                        lambda page, env=None: {'title': 'Old', 'version': {'number': 3}})
    calls = []

    def fake(method, path, body=None, **kw):
        calls.append((method, path, body))
        if method == 'GET':
            return {'results': []}
        return {'id': '777', 'title': (body or {}).get('title', '')}

    monkeypatch.setattr(confluence_api, 'jira_api_request', fake)

    result = confluence_api.confluence_api_markdown_publish(
        'новый текст', page_id='https://site.test/wiki/spaces/CAS/pages/777/Title',
        appearance='', message='обновил', env={'url': 'https://site.test'})

    method, path, body = calls[-1]
    assert (method, path) == ('PUT', 'wiki/api/v2/pages/777')
    assert body['title'] == 'Old' and body['version'] == {'number': 4, 'message': 'обновил'}
    assert result['action'] == 'updated' and result['title'] == 'Old'
    assert result['url'] == 'https://site.test/wiki/pages/viewpage.action?pageId=777'


def test_confluence_api_markdown_publish_requires_exactly_one_target(monkeypatch):
    """Ни одного адресата, оба сразу или только `--space` — ValueError без единого запроса."""
    monkeypatch.setattr(confluence_api, 'jira_api_request',
                        lambda *a, **k: pytest.fail('при ошибке адресата API не трогается'))

    for kwargs in ({}, {'page_id': '777', 'space_key': 'CAS', 'parent_id': '1'}, {'space_key': 'CAS'}):
        with pytest.raises(ValueError):
            confluence_api.confluence_api_markdown_publish('# T\n\nx', env={'url': 'u'}, **kwargs)


def test_confluence_cli_publish_dry_makes_no_api_calls(monkeypatch, tmp_path, capsys):
    """`--dry` печатает заголовок и storage XHTML, ни env, ни API не дёргая."""
    md_file = tmp_path / 'doc.md'
    md_file.write_text("# Заголовок\n\nТело\n", encoding='utf-8')

    def boom(*a, **k):
        raise AssertionError('dry не должен обращаться к API')

    monkeypatch.setattr(confluence_api, 'jira_api_request', boom)
    monkeypatch.setattr(confluence_api, 'jira_api_env', boom)
    monkeypatch.setattr(sys, 'argv', ['confluence_api', 'publish', str(md_file), '--dry'])

    confluence_api._confluence_main()

    out = capsys.readouterr().out
    assert 'title: Заголовок' in out and '<p>Тело</p>' in out
