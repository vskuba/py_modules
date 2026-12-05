"""
Confluence Cloud (REST v2): страница текстом, дерево пространства, выгрузка, поиск CQL.

Родился, чтобы пройти пространство CAS (Cashier) целиком и сверить с ним
локальную документацию: в браузере 200 страниц не прочитать, а API отдаёт
тело в storage-формате (XHTML с макросами `ac:`), который глазами не читается.

## Доступ (проверено на protonixltd.atlassian.net/wiki, 2026-11)

Тот же сайт и тот же токен, что у Jira: `JIRA_URL`, `JIRA_EMAIL`,
`JIRA_API_TOKEN` из `.env.local`, запросы — `jira_api_request(...,
product='confluence')` (прямой адрес `{JIRA_URL}/wiki/...`, на 401 — шлюз
`api.atlassian.com/ex/confluence/{cloudId}`). Классический токен (без
scopes) Confluence видит сразу; scoped — только с confluence-scopes.

* **Номер в ссылке — это id страницы**: `/wiki/spaces/CAS/pages/1019904001/…`
  → `1019904001`; `confluence_api_page_id` вынимает его из ссылки.
* **Список страниц — `/spaces/{id}/pages`, а id пространства — не ключ**:
  `CAS` переводится в числовой id запросом `/spaces?keys=CAS`.
* **Пагинация — `_links.next`** (курсор), относительный путь от сайта.
* **Тело — `body-format=storage`**: таблицы, макросы кода (`ac:structured-macro
  ac:name="code"`), ссылки на страницы (`ac:link` → `ri:page`). Перевод в
  markdown-подобный текст — `confluence_api_storage_text`; вложения и
  картинки становятся пометкой `[вложение: имя]`.
* Поиск — v1 `rest/api/search?cql=` (в v2 CQL нет).

## Что здесь есть

* `confluence_api_page_id` — id из ссылки или строки.
* `confluence_api_space` — пространство по ключу (`id`, `name`).
* `confluence_api_pages` — все текущие страницы пространства (id, title, parentId, версия).
* `confluence_api_page` / `confluence_api_page_text` — страница сырым JSON / текстом.
* `confluence_api_tree` — дерево страниц отступами.
* `confluence_api_export` — всё пространство в каталог: `<id>.md` + `index.tsv`.
* `confluence_api_search` — CQL-поиск.
* `confluence_api_storage_text` — storage XHTML → текст.
* `confluence_api_page_create` / `confluence_api_page_update` / `confluence_api_attach` — создать, обновить страницу и приложить файлы (публикация — только по просьбе).
* `confluence_api_page_appearance` — ширина страницы (полные свойства, идемпотентно).
* `confluence_api_markdown_storage` / `confluence_api_markdown_title` — markdown → storage XHTML и заголовок из H1.
* `confluence_api_markdown_publish` — опубликовать .md-файл как страницу (создать или обновить).

CLI:

    python -m confluence_.confluence_api page https://…/wiki/spaces/CAS/pages/1019904001/…
    python -m confluence_.confluence_api tree CAS
    python -m confluence_.confluence_api export CAS /tmp/cas
    python -m confluence_.confluence_api search 'space = CAS AND text ~ "payout"'
    python -m confluence_.confluence_api publish doc.md --space CAS --parent 1019904001
    python -m confluence_.confluence_api publish doc.md --page 777 --dry

`--root` — каталог проекта с `.env.local` (по умолчанию текущий).
"""
import argparse
import html
import json
import os
import re
import sys
import urllib.parse

from bs4 import BeautifulSoup, NavigableString, Tag

from jira_.jira_api import jira_api_env, jira_api_multipart, jira_api_request
from tool_.tool_cli import ToolArgumentParser


def confluence_api_page_id(text: str) -> str:
    """id страницы из ссылки `…/pages/<id>/…`, `?pageId=<id>` или голого числа.

    Raises:
        ValueError: числа в строке нет.
    """
    match = re.search(r'/pages/(\d+)', text) or re.search(r'pageId=(\d+)', text) \
        or re.fullmatch(r'\s*(\d+)\s*', text)
    if not match:
        raise ValueError(f'в «{text}» нет id страницы Confluence')
    return match.group(1)


def confluence_api_space(key: str, env: dict | None = None) -> dict:
    """Пространство по ключу (`CAS`): `id`, `key`, `name`, `homepageId`.

    Raises:
        RuntimeError: пространства нет или нет прав.
    """
    found = _confluence_get('wiki/api/v2/spaces', {'keys': key}, env).get('results', [])
    if not found:
        raise RuntimeError(f'пространство {key} не найдено или недоступно')
    return found[0]


def confluence_api_pages(space_key: str, env: dict | None = None) -> list:
    """Все текущие страницы пространства: `id`, `title`, `parentId`, `version`, `updated`."""
    space = confluence_api_space(space_key, env)
    pages, path, params = [], f"wiki/api/v2/spaces/{space['id']}/pages", {'limit': 250, 'status': 'current'}
    while path:
        page = _confluence_get(path, params, env)
        for item in page.get('results', []):
            pages.append({'id': item['id'], 'title': item['title'], 'parentId': item.get('parentId'),
                          'version': item.get('version', {}).get('number'),
                          'updated': item.get('version', {}).get('createdAt', '')})
        path, params = _confluence_next(page)
    return pages


def confluence_api_page(page: str, env: dict | None = None) -> dict:
    """Страница сырым JSON с телом в storage-формате; `page` — id или ссылка."""
    return _confluence_get(f'wiki/api/v2/pages/{confluence_api_page_id(page)}',
                           {'body-format': 'storage'}, env)


def confluence_api_page_text(page: dict, base_url: str = '') -> str:
    """Страница текстом: заголовок, версия, ссылка, тело."""
    head = [f"# {page['title']}",
            f"id {page['id']} · версия {page.get('version', {}).get('number')} · "
            f"{page.get('version', {}).get('createdAt', '')[:10]}"]
    if base_url:
        head.append(f"{base_url}/wiki/pages/viewpage.action?pageId={page['id']}")
    body = page.get('body', {}).get('storage', {}).get('value', '')
    return '\n'.join(head) + '\n\n' + confluence_api_storage_text(body)


def confluence_api_tree(pages: list) -> str:
    """Дерево страниц отступами (по `parentId`); сироты — от корня."""
    ids = {p['id'] for p in pages}
    children: dict = {}
    for p in pages:
        parent = p['parentId'] if p['parentId'] in ids else None
        children.setdefault(parent, []).append(p)
    lines = []

    def walk(parent, depth):
        for p in sorted(children.get(parent, []), key=lambda x: x['title'].lower()):
            lines.append(f"{'  ' * depth}{p['title']}  [{p['id']}]")
            walk(p['id'], depth + 1)

    walk(None, 0)
    return '\n'.join(lines)


def confluence_api_export(space_key: str, out_dir: str, env: dict | None = None) -> list:
    """Всё пространство в каталог: `<id>.md` на страницу, `index.tsv` (id, parent, версия, дата, путь заголовков).

    Возвращает список страниц (как `confluence_api_pages`) с полем `path`.
    """
    env = env or jira_api_env()
    os.makedirs(out_dir, exist_ok=True)
    pages = confluence_api_pages(space_key, env)
    by_id = {p['id']: p for p in pages}
    for p in pages:
        chain, cur = [], p
        while cur:
            chain.append(cur['title'])
            cur = by_id.get(cur['parentId'])
        p['path'] = ' / '.join(reversed(chain))
        text = confluence_api_page_text(confluence_api_page(p['id'], env), env['url'])
        with open(os.path.join(out_dir, f"{p['id']}.md"), 'w') as fh:
            fh.write(f"путь: {p['path']}\n{text}\n")
    with open(os.path.join(out_dir, 'index.tsv'), 'w') as fh:
        for p in sorted(pages, key=lambda x: x['path']):
            fh.write(f"{p['id']}\t{p['parentId'] or ''}\t{p['version']}\t{p['updated'][:10]}\t{p['path']}\n")
    return pages


def confluence_api_search(cql: str, limit: int = 50, env: dict | None = None) -> list:
    """CQL-поиск (v1 `rest/api/search`): `id`, `title`, `space`, `excerpt`, `url`."""
    found = _confluence_get('wiki/rest/api/search', {'cql': cql, 'limit': limit}, env)
    out = []
    for r in found.get('results', []):
        content = r.get('content', {})
        out.append({'id': content.get('id'), 'title': content.get('title') or r.get('title'),
                    'space': r.get('resultGlobalContainer', {}).get('title', ''),
                    'excerpt': re.sub(r'@@@\w*@@@', '', r.get('excerpt', '')).strip(),
                    'url': r.get('url', '')})
    return out


def confluence_api_page_create(space_key: str, parent_id: str, title: str, storage: str,
                               env: dict | None = None, appearance: str = '') -> dict:
    """Создать страницу под `parent_id`; тело — storage XHTML. Вернёт JSON страницы (`id`, `_links`).

    ⚠ Публикация: страницу видят все, кому видно пространство, — звать только по просьбе.
    Картинка из вложения в теле — `<ac:image><ri:attachment ri:filename="x.png"/></ac:image>`;
    само вложение кладёт `confluence_api_attach` (можно и после создания — ссылка по имени).
    `appearance` (`full-width` / `fixed-width`) — ширина страницы: это не разметка, а свойства
    `content-appearance-published` и `-draft`; без них страница узкая, по центру.
    """
    env = env or jira_api_env()
    space = confluence_api_space(space_key, env)
    page = jira_api_request('POST', 'wiki/api/v2/pages', body={
        'spaceId': space['id'], 'status': 'current', 'title': title, 'parentId': str(parent_id),
        'body': {'representation': 'storage', 'value': storage}}, env=env, product='confluence')
    if appearance:
        confluence_api_page_appearance(page['id'], appearance, env)
    return page


def confluence_api_page_update(page_id: str, storage: str, title: str = '', message: str = '',
                               env: dict | None = None) -> dict:
    """Заменить тело страницы (storage XHTML) новой версией; заголовок — прежний, если не задан.

    ⚠ Публикация, как и создание. Номер версии берётся из текущей страницы (+1): v2 без него
    отвечает 409. Вложения не трогаются — картинки по имени продолжают работать.
    """
    env = env or jira_api_env()
    current = confluence_api_page(page_id, env)
    return jira_api_request('PUT', f'wiki/api/v2/pages/{page_id}', body={
        'id': str(page_id), 'status': 'current', 'title': title or current['title'],
        'body': {'representation': 'storage', 'value': storage},
        'version': {'number': int(current['version']['number']) + 1, 'message': message}},
        env=env, product='confluence')


def confluence_api_page_appearance(page_id: str, appearance: str = 'full-width',
                                   env: dict | None = None) -> dict:
    """Ширину страницы (`full-width` / `fixed-width`) — идемпотентно, обоим свойствам.

    Ширина — не разметка, а свойства `content-appearance-draft` и `content-appearance-published`;
    без них страница узкая, по центру. Существующее другое значение получает новую версию (PUT),
    отсутствующее — POST; равное целевому не трогается вовсе.

    Возвращает `{ключ свойства: значение}` после изменений.
    """
    env = env or jira_api_env()
    props = _confluence_get(f'wiki/api/v2/pages/{page_id}/properties', None, env).get('results', [])
    for key in ('content-appearance-draft', 'content-appearance-published'):
        prop = next((p for p in props if p.get('key') == key), None)
        if prop and prop.get('value') == appearance:
            continue
        if prop:
            jira_api_request('PUT', f"wiki/api/v2/pages/{page_id}/properties/{prop['id']}", body={
                'key': key, 'value': appearance,
                'version': {'number': int(prop.get('version', {}).get('number', 0)) + 1}},
                env=env, product='confluence')
        else:
            jira_api_request('POST', f'wiki/api/v2/pages/{page_id}/properties',
                             body={'key': key, 'value': appearance}, env=env, product='confluence')
    return {key: appearance for key in ('content-appearance-draft', 'content-appearance-published')}


def confluence_api_attach(page_id: str, paths: list, env: dict | None = None) -> list:
    """Приложить файлы к странице; вернёт вложения (`id`, `title`).

    ⚠ Публикация, как и страница. В v2 загрузки нет — v1 `rest/api/content/{id}/child/attachment`
    с тем же multipart, что у Jira (`jira_api_multipart`).
    """
    env = env or jira_api_env()
    raw, headers = jira_api_multipart(paths)
    result = jira_api_request('POST', f'wiki/rest/api/content/{page_id}/child/attachment',
                              env=env, timeout=60, raw=raw, headers=headers, product='confluence')
    return (result or {}).get('results', [])


def confluence_api_markdown_storage(md: str) -> str:
    """Markdown → Confluence storage XHTML: таблицы, fenced code, вложенные списки.

    Движок — python-markdown (`markdown` импортируется внутри функции — нужен только
    для публикации), расширения `tables`, `fenced_code`, `sane_lists`, вывод — XHTML.
    Fenced-блоки (```lang) становятся макросом `code` с параметром `language` (без него
    код едет обычным текстом); `<pre><code>` без языка — тот же макрос без параметра.
    Инлайн-код остаётся `<code>`. Результат — well-formed XML: битый storage
    Confluence отклоняет при сохранении.
    """
    import markdown

    body = markdown.markdown(md, extensions=['tables', 'fenced_code', 'sane_lists'],
                             output_format='xhtml')
    return _CONFLUENCE_FENCE_RE.sub(_confluence_code_macro, body)


def confluence_api_markdown_title(md: str) -> tuple[str, str]:
    """Заголовок из первой непустой строки `# Title` и markdown без неё (с левым сдвигом).

    Без H1 первой строкой — `('', md)`: заголовок тогда берут параметром.
    """
    lines = md.split('\n')
    for i, line in enumerate(lines):
        if not line.strip():
            continue
        match = re.fullmatch(r'#\s+(.*\S)', line.strip())
        if match:
            return match.group(1), '\n'.join(lines[i + 1:]).lstrip()
        break
    return '', md


def confluence_api_markdown_publish(source: str, space_key: str = '', parent_id: str = '',
                                    page_id: str = '', title: str = '',
                                    appearance: str = 'full-width', message: str = '',
                                    env: dict | None = None) -> dict:
    """Опубликовать Markdown-файл (или сам markdown) как страницу: создать или обновить.

    ⚠ Публикация: страницу увидят все, кому видно пространство, — звать только по просьбе.
    Ширина по умолчанию `full-width` — узкие страницы по центру не нужны; `appearance=''` —
    не трогать текущую.

    `source` — путь к .md-файлу или markdown текстом (файл, если `os.path.isfile`).
    Заголовок: явный `title`, иначе H1 из текста (тогда он убран из тела), при
    обновлении без них — прежний. Ровно один адресат: `page_id` (id или ссылка) —
    обновить, `space_key` + `parent_id` — создать под родителем.

    Возвращает `{'id', 'title', 'url', 'action': 'created'|'updated'}`.

    Raises:
        ValueError: адресат не один (или ни одного), либо у новой страницы нет заголовка.
    """
    env = env or jira_api_env()
    if bool(page_id) == bool(space_key and parent_id):
        raise ValueError('нужен ровно один адресат: `page_id` (обновить) '
                         'или `space_key` с `parent_id` (создать)')
    md = _confluence_md_text(source)
    md_title, body = confluence_api_markdown_title(md)
    title = title or md_title
    storage = confluence_api_markdown_storage(body)
    if page_id:
        page_id = confluence_api_page_id(page_id)
        page = confluence_api_page_update(page_id, storage, title=title, message=message, env=env)
        if appearance:
            confluence_api_page_appearance(page_id, appearance, env)
        action = 'updated'
    else:
        if not title:
            raise ValueError('заголовка нет: в тексте нет H1 строки `# Title`, а `title` не задан')
        page = confluence_api_page_create(space_key, confluence_api_page_id(parent_id), title,
                                         storage, env=env, appearance=appearance)
        action = 'created'
    page_id = str(page.get('id') or page_id)
    url = f"{env['url']}/wiki/pages/viewpage.action?pageId={page_id}" if env.get('url') else ''
    return {'id': page_id, 'title': page.get('title') or title, 'url': url, 'action': action}


def confluence_api_storage_text(storage: str) -> str:
    """Storage XHTML Confluence → markdown-подобный текст."""
    soup = BeautifulSoup(storage or '', 'html.parser')
    text = _confluence_node(soup)
    return re.sub(r'\n{3,}', '\n\n', text).strip()


def _confluence_get(path, params, env):
    return jira_api_request('GET', path, params=params, env=env, product='confluence')


def _confluence_next(page):
    nxt = page.get('_links', {}).get('next')
    if not nxt:
        return None, None
    parsed = urllib.parse.urlparse(nxt)
    return parsed.path.lstrip('/'), dict(urllib.parse.parse_qsl(parsed.query))


def _confluence_node(node) -> str:
    if isinstance(node, NavigableString):
        return re.sub(r'\s+', ' ', str(node))
    if not isinstance(node, Tag):
        return ''
    name = node.name
    if name == 'ac:structured-macro':
        macro = node.get('ac:name', '')
        body = node.find('ac:plain-text-body')
        if body is not None:
            lang = node.find('ac:parameter', {'ac:name': 'language'})
            return f"\n```{lang.get_text() if lang else ''}\n{body.get_text()}\n```\n"
        rich = node.find('ac:rich-text-body')
        inner = _confluence_children(rich) if rich else ''
        if macro in ('info', 'note', 'warning', 'tip', 'panel', 'expand'):
            return f'\n[{macro}] {inner.strip()}\n'
        return inner or (f'[{macro}]' if macro not in ('toc', 'children', 'anchor') else '')
    if name == 'ac:link':
        page = node.find('ri:page')
        label = node.find(['ac:plain-text-link-body', 'ac:link-body'])
        title = page.get('ri:content-title', '') if page else ''
        return f"[{(label.get_text() if label else '') or title}]"
    if name == 'ac:image':
        att = node.find('ri:attachment')
        return f"[картинка: {att.get('ri:filename', '') if att else ''}]"
    if name in ('ri:attachment',):
        return f"[вложение: {node.get('ri:filename', '')}]"
    if name == 'ac:adf-extension':
        # ADF-панель: содержимое в ac:adf-content, ac:adf-fallback — его же HTML-дубль
        kind = node.find('ac:adf-attribute', {'key': 'panel-type'})
        content = node.find('ac:adf-content')
        inner = _confluence_children(content).strip() if content else ''
        return f"\n[{kind.get_text() if kind else 'panel'}] {inner}\n" if inner else ''
    if name == 'ac:task':
        body = node.find('ac:task-body')
        status = node.find('ac:task-status')
        mark = 'x' if status and status.get_text() == 'complete' else ' '
        return f"- [{mark}] {_confluence_children(body).strip() if body else ''}\n"
    if name in ('ac:parameter', 'ac:placeholder', 'ac:adf-attribute', 'ac:adf-fallback',
                'ac:task-id', 'ac:task-uuid', 'ac:task-status'):
        return ''
    if name == 'br':
        return '\n'
    if name == 'a':
        label, href = node.get_text().strip(), node.get('href', '')
        return f'{label} ({href})' if href and href != label else (label or href)
    if name == 'code':
        return f'`{node.get_text()}`'
    if name == 'pre':
        return f'\n```\n{node.get_text()}\n```\n'
    if re.fullmatch(r'h[1-6]', name):
        return '\n' + '#' * (int(name[1]) + 1) + ' ' + _confluence_children(node).strip() + '\n\n'
    if name == 'li':
        return '- ' + _confluence_children(node).strip().replace('\n', '\n  ') + '\n'
    if name in ('ul', 'ol'):
        return '\n' + _confluence_children(node) + '\n'
    if name == 'tr':
        cells = [_confluence_children(c).strip().replace('\n', ' ').replace('|', '\\|')
                 for c in node.find_all(['td', 'th'], recursive=False)]
        return '| ' + ' | '.join(cells) + ' |\n'
    if name == 'table':
        return '\n' + _confluence_children(node) + '\n'
    if name in ('p', 'div', 'blockquote'):
        return _confluence_children(node).strip() + '\n\n'
    return _confluence_children(node)


def _confluence_children(node) -> str:
    return ''.join(_confluence_node(c) for c in node.children)


_CONFLUENCE_FENCE_RE = re.compile(r'<pre><code(?: class="language-([^"\s]+)")?>(.*?)</code></pre>', re.S)


def _confluence_code_macro(match) -> str:
    """`<pre><code class="language-X">` из fenced_code → макрос `code` с CDATA."""
    lang, code = match.group(1), html.unescape(match.group(2))
    code = code.replace(']]>', ']]]]><![CDATA[>')  # `]]>` закрыл бы CDATA раньше времени
    param = f'<ac:parameter ac:name="language">{lang}</ac:parameter>' if lang else ''
    return (f'<ac:structured-macro ac:name="code">{param}'
            f'<ac:plain-text-body><![CDATA[{code}]]></ac:plain-text-body></ac:structured-macro>')


def _confluence_md_text(source: str) -> str:
    """Markdown из `source`: содержимое файла, если это путь к нему, иначе сама строка."""
    if os.path.isfile(source):
        with open(source) as fh:
            return fh.read()
    return source


def _confluence_main():
    parser = ToolArgumentParser(description='Confluence Cloud: страница, дерево, выгрузка, поиск.')
    parser.add_argument('--root', default='.', help='каталог проекта с .env.local')
    sub = parser.add_subparsers(dest='cmd', required=True)
    p_page = sub.add_parser('page', help='страница текстом')
    p_page.add_argument('page', help='id или ссылка')
    p_page.add_argument('--json', action='store_true')
    p_tree = sub.add_parser('tree', help='дерево пространства')
    p_tree.add_argument('space')
    p_export = sub.add_parser('export', help='всё пространство в каталог')
    p_export.add_argument('space')
    p_export.add_argument('out_dir')
    p_search = sub.add_parser('search', help='CQL-поиск')
    p_search.add_argument('cql')
    p_search.add_argument('--limit', type=int, default=50)
    p_publish = sub.add_parser('publish', help='опубликовать Markdown-файл как страницу')
    p_publish.add_argument('file', help='.md-файл или markdown текстом')
    p_publish.add_argument('--space', default='', help='ключ пространства (создание)')
    p_publish.add_argument('--parent', default='', help='родитель: id или ссылка (создание)')
    p_publish.add_argument('--page', default='', help='страница: id или ссылка (обновление)')
    p_publish.add_argument('--title', default='', help='заголовок вместо H1 из файла')
    p_publish.add_argument('--width', default='full-width', choices=['full-width', 'fixed-width', 'none'],
                           help='ширина страницы; none — не трогать')
    p_publish.add_argument('--message', default='', help='комментарий к версии (обновление)')
    p_publish.add_argument('--dry', action='store_true', help='заголовок и storage XHTML, без запросов к API')
    args = parser.parse_args()

    try:
        if args.cmd == 'publish' and args.dry:
            md_title, body = confluence_api_markdown_title(_confluence_md_text(args.file))
            print(f'title: {args.title or md_title}')
            print(confluence_api_markdown_storage(body))
            return
        env = jira_api_env(args.root)
        if args.cmd == 'page':
            page = confluence_api_page(args.page, env)
            print(json.dumps(page, ensure_ascii=False, indent=2) if args.json
                  else confluence_api_page_text(page, env['url']))
        elif args.cmd == 'tree':
            print(confluence_api_tree(confluence_api_pages(args.space, env)))
        elif args.cmd == 'export':
            pages = confluence_api_export(args.space, args.out_dir, env)
            print(f'{len(pages)} страниц → {args.out_dir} (index.tsv)')
        elif args.cmd == 'search':
            for r in confluence_api_search(args.cql, args.limit, env):
                print(f"{r['id']}\t{r['space']}\t{r['title']}\t{r['excerpt'][:120]}")
        elif args.cmd == 'publish':
            result = confluence_api_markdown_publish(
                args.file, space_key=args.space, parent_id=args.parent, page_id=args.page,
                title=args.title, appearance='' if args.width == 'none' else args.width,
                message=args.message, env=env)
            print(f"{result['action']} {result['id']} {result['url']}")
    except (RuntimeError, ValueError) as err:
        sys.exit(f'confluence: {err}')


if __name__ == '__main__':
    _confluence_main()
