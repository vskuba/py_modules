"""HackMD-книга целиком в markdown: оглавление → заметки → index.md и all.md.

Страница книги (`https://hackmd.io/@user/bookname`) отдаёт только оглавление,
и руками это обходится так: сохранил оглавление, для каждой ссылки дописал
`/download`, получил сырой markdown заметки. Ссылок в книге десятки, а закладки
сгорают — здесь один вызов, та же механика.

Грабли, из-за которых это не один regex по оглавлению:
* оглавление книги — тоже заметка: markdown лежит по тому же адресу с
  `/download`, а сама страница — HTML;
* заметка в оглавлении ссылки бывает в трёх видах: относительный id
  (`(/191T4S03TUW3_BOSw7V5zg)`), с якорем (`(/kmlhfCKWR_a6O6YIzgaKEg#anchor)` —
  якорь снимаем, это место внутри заметки, а не другая заметка), и полный
  адрес с закодированным id (`https://hackmd.io/@user/<book>/%2F<noteId>` —
  `%2F` распаковывается в `/`, и id заметки начинается с косой черты);
* одна заметка попадается в оглавлении несколько раз — качаем один раз,
  все ссылки в `index.md` ведут в один файл;
* 404 повтором не лечится (заметки правда нет), сетевую ошибку и 429/5xx —
  лечится: тот же порядок, что у `web_links.py`, повтор с нарастающей паузой.

## Что здесь есть

* `web_hackmd_book` — книга в каталог: `NN-<slug>.md` на заметку, `index.md`
  (оглавление с местными ссылками) и `all.md` (всё одной простынёй — скармливать модели).
* `web_hackmd_toc` — разметка оглавления: заметки в порядке следования, без якорей и дублей.

CLI:

    python -m web_.web_hackmd https://hackmd.io/@PapayaAsia/integrationdocs --out /tmp/book
"""
import argparse
import re
import sys
import time
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

import httpx

# Браузерный UA без персональных контактов: HackMD отдаёт `/download` и «curl'у»,
# но с generic-строкой меньше шансов упереться в фильтр заглушек (грань соседей:
# `web_grab.py`).
WEB_HACKMD_UA = ('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 '
                 '(KHTML, like Gecko) Chrome/124.0 Safari/537.36')
# markdown-ссылка; `(?<!!)` — картинки `![..](..)` не заметки
WEB_HACKMD_LINK = re.compile(r'(?<!!)\[([^\]]*)\]\(([^)\s]+)\)')
# id заметки HackMD: base64-подобная строка; старые id начинаются с `/`
# (в ссылках это `%2F` в начале сегмента)
WEB_HACKMD_ID = re.compile(r'/?[A-Za-z0-9_-]{16,}')
# fenced-код в оглавлении: примеры ссылок в нём — не заметки
WEB_HACKMD_FENCE = re.compile(r'```.*?(```|$)', re.S)
WEB_HACKMD_TIMEOUT = 30.0
WEB_HACKMD_DELAY = 0.5  # вежливость к живому сайту: пауза между заметками


def web_hackmd_book(url: str, out_dir: str, *, delay: float = WEB_HACKMD_DELAY,
                    timeout: float = WEB_HACKMD_TIMEOUT) -> list:
    """Книгу HackMD в каталог: markdown каждой заметки + `index.md` + `all.md`.

    Args:
        url: адрес книги (`https://hackmd.io/@user/bookname`); `/download`
            к нему дописывает сам модуль — дописывать не нужно.
        out_dir: каталог, куда писать (создаётся).
        delay: пауза между запросами заметок, секунд.
        timeout: секунд на запрос.

    Returns:
        [{'title', 'note_id', 'path', 'bytes'}] по заметкам в порядке оглавления;
        у недотянутой заметки `path` пуст и `bytes` ноль — книга не должна
        падать из-за одной снятой страницы.

    Файлы: `NN-<slug>.md` на заметку (нумерация — порядок оглавления),
    `index.md` — оглавление, где внешние ссылки заменены на местные, и
    `all.md` — все заметки подряд с заголовками и адресами-источниками, чтобы
    целиком влезать в контекст модели. Ссылки на чужие хосты в `index.md`
    остаются как были.
    """
    parts = urlsplit(url)
    if not parts.scheme or not parts.netloc:
        raise ValueError(f'ожидается полный адрес книги, а не «{url}»')
    base = f'{parts.scheme}://{parts.netloc}'
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    toc = _web_hackmd_get(f'{base}{parts.path.rstrip("/")}/download',
                          timeout).decode('utf-8', 'replace')
    notes = web_hackmd_toc(toc, parts.netloc)
    files: dict[str, str] = {}
    rows = []
    for n, note in enumerate(notes, 1):
        name = f'{n:02d}-{_web_hackmd_slug(note["title"], note["note_id"])}.md'
        addr = f'{base}/{quote(note["note_id"], safe="")}/download'
        try:
            body = _web_hackmd_get(addr, timeout)
            (out / name).write_bytes(body)
        except RuntimeError as err:
            print(f'пропуск {note["note_id"]}: {err}', file=sys.stderr)
            rows.append({'title': note['title'], 'note_id': note['note_id'],
                         'path': '', 'bytes': 0})
        else:
            files[note['note_id']] = name
            rows.append({'title': note['title'], 'note_id': note['note_id'],
                         'path': str(out / name), 'bytes': len(body)})
        time.sleep(delay)

    (out / 'index.md').write_text(_web_hackmd_local(toc, files, parts.netloc),
                                  encoding='utf-8')
    (out / 'all.md').write_text(
        '\n\n---\n\n'.join(
            f'# {r["title"]}\n\n> {base}/{quote(r["note_id"], safe="")}/download\n\n'
            f'{(out / files[r["note_id"]]).read_text(encoding="utf-8").strip()}'
            for r in rows if r['path']), encoding='utf-8')
    return rows


def web_hackmd_toc(md: str, host: str = 'hackmd.io') -> list:
    """Разметка оглавления книги: [{'title', 'note_id'}] в порядке следования.

    Три вида ссылок на заметку (`/id`, `/id#anchor`, `https://host/.../%2Fid`)
    сводятся к одному id; якоря снимаются, повторы убираются (первое вхождение
    и его заголовок остаются), fenced-код и чужие хосты не разбираются.
    """
    out, seen = [], set()
    for m in WEB_HACKMD_LINK.finditer(WEB_HACKMD_FENCE.sub('', md)):
        note_id = _web_hackmd_note_id(m.group(2), host)
        if note_id and note_id not in seen:
            seen.add(note_id)
            out.append({'title': m.group(1).strip() or note_id,
                        'note_id': note_id})
    return out


# ── детали реализации ──

def _web_hackmd_get(url: str, timeout: float, retries: int = 4) -> bytes:
    """GET с повторами: сетевую ошибку и 429/5xx пересидеть, 404 не повторять.

    Тот же порядок, что у `_web_links_get`: HTTP-код 4xx — настоящий (заметки
    правда нет), а коннект-ошибка и 429/5xx — чаще троттлинг, чем смерть;
    перед приговором `retries` заходов с нарастающей паузой.
    """
    why = ''
    for n in range(retries):
        if n:
            time.sleep(min(1.5 * 2 ** (n - 1), 8.0))
        try:
            r = httpx.get(url, headers={'User-Agent': WEB_HACKMD_UA},
                          follow_redirects=True, timeout=timeout)
        except httpx.HTTPError as err:
            why = type(err).__name__
            continue
        if r.status_code < 400:
            return r.content
        why = f'HTTP {r.status_code}'
        if r.status_code < 500 and r.status_code != 429:
            break
    raise RuntimeError(f'{url}: {why}')


def _web_hackmd_note_id(href: str, host: str) -> str:
    """id заметки из ссылки оглавления; '' — это не заметка книги.

    Берём последний сегмент пути и распаковываем `%2F`: относительный `/id`
    даёт `id`, полный адрес с `%2Fid` даёт `/id`. Якорь (`#…`) отсекает
    `urlsplit` до пути; чужой хост — не заметка.
    """
    parts = urlsplit(href)
    if parts.netloc and parts.netloc != host \
            and not parts.netloc.endswith('.' + host):
        return ''
    note_id = unquote(parts.path.rsplit('/', 1)[-1])
    return note_id if WEB_HACKMD_ID.fullmatch(note_id) else ''


def _web_hackmd_local(toc: str, files: dict, host: str) -> str:
    """Оглавление с заменой заметочных ссылок на местные файлы.

    Чужие хосты и недотянутые заметки (`files` без id) остаются как были —
    `index.md` обязан читаться и без сети по остальным.
    """
    def sub(m):
        note_id = _web_hackmd_note_id(m.group(2), host)
        name = files.get(note_id, '') if note_id else ''
        return m.group(0) if not name else f'[{m.group(1)}]({name})'
    return WEB_HACKMD_LINK.sub(sub, toc)


def _web_hackmd_slug(title: str, note_id: str) -> str:
    """Имя файла от заголовка: латиница и дефисы; пусто — id заметки."""
    slug = re.sub(r'[^A-Za-z0-9]+', '-', title).strip('-').lower()[:48].rstrip('-')
    return slug or note_id.strip('/').strip('-') or 'note'


if __name__ == '__main__':
    _P = argparse.ArgumentParser(
        description='HackMD-книга целиком в markdown: заметки, index.md, all.md.')
    _P.add_argument('url', help='адрес книги, https://hackmd.io/@user/bookname')
    _P.add_argument('--out', required=True, help='каталог, куда писать')
    _P.add_argument('--delay', type=float, default=WEB_HACKMD_DELAY,
                    help='пауза между заметками, секунд')
    _a = _P.parse_args()
    try:
        _rows = web_hackmd_book(_a.url, _a.out, delay=_a.delay)
    except (RuntimeError, ValueError) as err:
        sys.exit(f'hackmd: {err}')
    for _r in _rows:
        if not _r['path']:
            print(f'не скачано: {_r["title"]} [{_r["note_id"]}]')
    print(f'{sum(1 for _r in _rows if _r["path"])} заметок → {_a.out} '
          f'(index.md, all.md)')
    raise SystemExit(0 if all(_r['path'] for _r in _rows) else 1)
