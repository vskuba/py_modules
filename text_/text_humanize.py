"""
Переписать текст, написанный ИИ, живым понятным языком — для отчётов и репортов.

Текст модели узнаётся по канцеляриту и воде: «является важным аспектом»,
«осуществлять взаимодействие», «стоит отметить, что», «в заключение», лестницы
из трёх одинаковых пунктов, тире через слово. Здесь такой текст переписывает
локальная модель (`~/.claude/bin/gx10`) — на том же языке, короткими фразами,
без воды, **не меняя фактов**. Это правка стиля, а не перевод: для перевода
есть `html_.html_translate`.

Охрана — как у перевода отчёта: переписанному не верим на слово.
Текст/markdown: блоки кода, `inline`-код и URL уходят в заглушки и возвращаются
на место; не вернулась заглушка или разошлись числа, PASS/FAIL, число заголовков
и пунктов — один повтор, потом отказ. HTML: тот же рез по `<h2>` и сверка тегов,
что у перевода (`html_translate_html`, чужой системный промпт).

CLI:

    python -m text_.text_humanize report.md                # → report.human.md
    python -m text_.text_humanize report.html --keep HeroPayments
    cat draft.txt | python -m text_.text_humanize - --tone friendly
"""
import argparse
import os
import re
import subprocess
import sys
from collections import Counter
from html.parser import HTMLParser

TEXT_HUMANIZE_BIN = os.environ.get('GX10_BIN', os.path.expanduser('~/.claude/bin/gx10'))
TEXT_HUMANIZE_TOKENS = 6000
TEXT_HUMANIZE_TIMEOUT = 600
TEXT_HUMANIZE_CHUNK = 3000   # знаков на запрос: больше — модель начинает «пересказывать»
TEXT_HUMANIZE_TEMP = '0.5'   # при 0.2 канцелярит переписывается теми же словами
TEXT_HUMANIZE_TONES = {
    'plain': 'neutral and plain, like a competent colleague writing to a colleague',
    'friendly': 'warm and conversational, but still precise',
    'formal': 'calm and businesslike, without bureaucratic phrases',
}
TEXT_HUMANIZE_LANGS = {'ru': 'Russian', 'en': 'English', 'uk': 'Ukrainian'}

TEXT_HUMANIZE_SYSTEM = """You rewrite text that sounds machine-written into clear human prose. \
Write in {lang}, the same language as the input. Tone: {tone}. \
Rules: keep EVERY fact, number, name and conclusion; add nothing new and drop no fact. \
Use short direct sentences and concrete words. Cut filler: "it is important to note", \
"in conclusion", "plays a key role", "is an important aspect", chains of three parallel items \
made for rhythm, repeated restating of the same point, empty openers and closers. \
Replace bureaucratic noun phrases with verbs ("perform analysis" -> "analyse"). \
Avoid em-dashes, rhetorical questions and emoji unless the input has them. \
Keep the structure: same headings, same list items in the same order. \
Tokens like §1§ are placeholders: copy each one exactly once, unchanged. \
Never translate or alter code, JSON, URLs, ids, uuids, numbers, field names, PASS and FAIL. \
{keep}{glossary}Output ONLY the rewritten text, no comments, no markdown fences around it."""

TEXT_HUMANIZE_HTML_NOTE = """ The input is a list of HTML snippets, each starts with a marker like @@7@@. \
Return EVERY snippet under the same marker, in the same order, one marker per snippet. \
Keep inline tags (<b>, <i>, <a href=…>, <code>, <span>) and their attributes exactly, around the same words. \
Never add or remove a tag."""
TEXT_HUMANIZE_MIN_ITEM = 40    # короче — ярлык или заголовок, переписывать нечего
TEXT_HUMANIZE_BATCH = 2500     # знаков текста на запрос в html-режиме
_BLOCKS = frozenset('p li td th summary figcaption dd dt h1 h2 h3 h4 h5 h6 blockquote'.split())
_CONTAINERS = frozenset("""div section article aside header footer main nav ul ol table thead tbody tr
details figure pre svg script style""".split())

_HTML_HINT = re.compile(r'<(?:/?(?:p|div|h[1-6]|ul|ol|li|table|body|html|section))\b', re.I)
_PLACEHOLDER = re.compile(r'§(\d+)§')
_PROTECT = re.compile(r'```.*?```|`[^`\n]+`|https?://[^\s)>\]]*[^\s)>\].,;:!?]', re.S)
_NUMBER = re.compile(r'\d+(?:[.,]\d+)?')
_WORDS_KEEP = re.compile(r'\b(?:PASS|FAIL)\b')
_LIST_ITEM = re.compile(r'^\s*(?:[-*+]|\d+[.)])\s', re.M)
_HEADING = re.compile(r'^#{1,6}\s', re.M)


def text_humanize(text: str, lang: str = '', fmt: str = 'auto', tone: str = 'plain',
                  keep=(), glossary=(), call=None) -> dict:
    """Переписать ИИ-текст понятным человеческим языком; вернуть {'text', 'fmt', 'chunks', 'retried'}.

    Язык не меняется: `lang` только подсказывает модели, пусто — определяется по
    кириллице. `fmt`: `text`/`md` (строка за строкой, заглушки для кода и ссылок)
    или `html` (по `<h2>`, сверка тегов); `auto` — по виду текста. `call(text, system)
    -> str` подменяет модель — тесты живут без бинаря.

    Args:
        tone: `plain` (умолчание), `friendly`, `formal`.
        keep: слова, которые трогать нельзя (продуктовые имена).
        glossary: {'термин': 'как писать'} или список «термин = как писать».

    ⚠ Не сошлись числа, PASS/FAIL, заголовки или пункты — один повтор, затем
    RuntimeError: молча «улучшенный» отчёт с другими цифрами хуже упавшего.
    ⚠ Правит стиль, а не содержание: если в исходнике ошибка — она останется.
    """
    call = call or text_humanize_gx10
    lang = lang or _guess_lang(text)
    fmt = _pick_fmt(text) if fmt == 'auto' else fmt
    system = _system(lang, tone, keep, glossary)
    if fmt == 'html':
        return _humanize_html(text, system + TEXT_HUMANIZE_HTML_NOTE, call)
    return _humanize_plain(text, fmt, system, call)


def text_humanize_file(src_file: str, out_file: str = '', **kwargs) -> dict:
    """Файл отчёта → переписанный файл (`<имя>.human<.расширение>` рядом, если `out_file` пуст).

    `src_file == '-'` читает stdin и пишет в stdout (тогда `out` в ответе пуст).
    """
    if src_file == '-':
        got = text_humanize(sys.stdin.read(), **kwargs)
        sys.stdout.write(got['text'])
        return {**got, 'out': ''}
    base, ext = os.path.splitext(src_file)
    out_file = out_file or f'{base}.human{ext}'
    with open(src_file, encoding='utf-8') as fh:
        got = text_humanize(fh.read(), fmt=kwargs.pop('fmt', 'auto') if ext not in ('.html', '.htm')
                            else 'html', **kwargs)
    with open(out_file, 'w', encoding='utf-8') as fh:
        fh.write(got['text'])
    return {**got, 'out': out_file}


def text_humanize_leaves(html_text: str) -> list:
    """Где в HTML живёт текст абзацев, пунктов и ячеек: список (начало, конец) внутренностей.

    Разметка у исходника и у переписанного совпадает, поэтому k-й элемент одного — k-й другого.
    """
    return _leaf_spans(html_text)


def text_humanize_gx10(text: str, system: str, bin_path: str = TEXT_HUMANIZE_BIN,
                       timeout: float = TEXT_HUMANIZE_TIMEOUT) -> str:
    """Один кусок через gx10: материал в stdin, правила — системным промптом."""
    instruction = 'Rewrite this text following the rules. Output only the rewritten text.'
    try:
        proc = subprocess.run([bin_path, '-s', system, '-t', str(TEXT_HUMANIZE_TOKENS),
                               '--temp', TEXT_HUMANIZE_TEMP, '--timeout', str(int(timeout)),
                               instruction],
                              input=text, capture_output=True, text=True, timeout=timeout + 60)
    except FileNotFoundError:
        raise RuntimeError(f'нет бинаря модели: {bin_path} (GX10_BIN?)') from None
    except subprocess.TimeoutExpired:
        raise RuntimeError(f'модель молчит дольше {timeout} s') from None
    answer = re.sub(r'^```(?:\w+)?\s*\n|\n\s*```\s*$', '', proc.stdout.strip())
    if not answer:
        raise RuntimeError(f'пустой ответ модели: {proc.stderr[-300:]}')
    return answer


# ── приватное ──


def _humanize_html(html_text: str, system: str, call) -> dict:
    """HTML: модели уходит только текст абзацев/пунктов/ячеек, разметка страницы не трогается.

    Не прошедший сверку элемент остаётся как был (`kept` в счёте), страница не падает.
    """
    spans = [(a, b) for a, b in _leaf_spans(html_text)
             if len(re.sub(r'<[^>]+>', '', html_text[a:b]).strip()) >= TEXT_HUMANIZE_MIN_ITEM]
    items = {i: re.sub(r'\s+', ' ', html_text[a:b]).strip() for i, (a, b) in enumerate(spans)}
    new, retried, kept = {}, [], 0
    for batch in _batches(items):
        got = _ask_items(batch, system, call)
        bad = [i for i in batch if i not in got or _item_diff(batch[i], got[i])]
        if bad:
            retried.extend(bad)
            again = _ask_items({i: batch[i] for i in bad}, system, call)
            got.update({i: again[i] for i in bad if i in again and not _item_diff(batch[i], again[i])})
        for i in batch:
            if i in got and not _item_diff(batch[i], got[i]):
                new[i] = got[i]
            else:
                kept += 1
    out, pos = [], 0
    for i, (a, b) in enumerate(spans):
        out.append(html_text[pos:a])
        out.append(new.get(i, html_text[a:b]))
        pos = b
    out.append(html_text[pos:])
    return {'text': ''.join(out), 'fmt': 'html', 'chunks': len(items), 'retried': retried,
            'changed': len(new), 'kept': kept}


def _ask_items(batch: dict, system: str, call) -> dict:
    payload = '\n'.join(f'@@{i}@@ {t}' for i, t in batch.items())
    answer = call(payload, system)
    parts = re.split(r'^@@(\d+)@@[ \t]*', answer, flags=re.M)
    return {int(parts[k]): parts[k + 1].strip() for k in range(1, len(parts) - 1, 2)
            if int(parts[k]) in batch}


def _batches(items: dict):
    cur, size = {}, 0
    for i, t in items.items():
        if cur and size + len(t) > TEXT_HUMANIZE_BATCH:
            yield cur
            cur, size = {}, 0
        cur[i] = t
        size += len(t)
    if cur:
        yield cur


def _item_diff(src: str, out: str) -> list:
    """Расхождение одного элемента: теги, содержимое `<code>`, числа, PASS/FAIL."""
    tags = Counter(re.findall(r'</?[a-zA-Z][a-zA-Z0-9]*', src)) != Counter(re.findall(r'</?[a-zA-Z][a-zA-Z0-9]*', out))
    codes = sorted(re.findall(r'<code[^>]*>.*?</code>', src)) != sorted(re.findall(r'<code[^>]*>.*?</code>', out))
    refs = sorted(re.findall(r'(?:href|src)="[^"]*"', src)) != sorted(re.findall(r'(?:href|src)="[^"]*"', out))
    plain = _diff(re.sub(r'<[^>]+>', '', src), re.sub(r'<[^>]+>', '', out))
    return (['теги'] if tags else []) + (['code'] if codes else []) + (['ссылки'] if refs else []) + plain


def _leaf_spans(html_text: str) -> list:
    """Внутренности «листовых» блоков (абзац, пункт, ячейка…) как пары (начало, конец) в тексте."""
    starts = [0]
    for line in html_text.split('\n'):
        starts.append(starts[-1] + len(line) + 1)
    found, stack = [], []   # stack: [tag, внутренность с, есть ли вложенный блок]

    class _P(HTMLParser):
        def _off(self):
            line, col = self.getpos()
            return starts[line - 1] + col

        def handle_starttag(self, tag, attrs):
            if tag in _BLOCKS or tag in _CONTAINERS:
                for frame in stack:
                    frame[2] = True
                stack.append([tag, self._off() + len(self.get_starttag_text()), False])

        def handle_endtag(self, tag):
            if (tag in _BLOCKS or tag in _CONTAINERS) and stack and stack[-1][0] == tag:
                frame = stack.pop()
                if tag in _BLOCKS and not frame[2]:
                    found.append((frame[1], self._off()))

    _P(convert_charrefs=False).feed(html_text)
    return found


def _humanize_plain(text: str, fmt: str, system: str, call) -> dict:
    masked, saved = _mask(text)
    chunks = _chunks(masked)
    done, retried = [], []
    for i, chunk in enumerate(chunks, 1):
        out = call(chunk, system)
        for attempt in (1, 2):
            diffs = _diff(chunk, out)
            if not diffs:
                break
            if attempt == 1:
                retried.append(i)
                out = call(chunk, system)
        if diffs:
            raise RuntimeError(f'кусок {i}/{len(chunks)} переписан с потерей: ' + '; '.join(diffs))
        done.append(out.strip())
    result = '\n\n'.join(done)
    result = _PLACEHOLDER.sub(lambda m: saved[int(m.group(1))], result)
    return {'text': result + ('\n' if text.endswith('\n') else ''), 'fmt': fmt,
            'chunks': len(chunks), 'retried': retried}


def _mask(text: str):
    """Код и ссылки → `§N§`; вернуть (текст с заглушками, список оригиналов)."""
    saved = []

    def take(match):
        saved.append(match.group(0))
        return f'§{len(saved) - 1}§'
    return _PROTECT.sub(take, text), saved


def _chunks(masked: str) -> list:
    """Абзацы, склеенные до `TEXT_HUMANIZE_CHUNK` знаков; абзац не режется."""
    out, cur = [], ''
    for para in re.split(r'\n\s*\n', masked.strip()):
        if cur and len(cur) + len(para) > TEXT_HUMANIZE_CHUNK:
            out.append(cur)
            cur = ''
        cur = f'{cur}\n\n{para}' if cur else para
    return out + [cur] if cur else out


def _diff(src: str, out: str) -> list:
    """Что потеряно или изменено при переписывании: пусто — всё на месте."""
    diffs = []
    pairs = (('заглушки', _PLACEHOLDER), ('числа', _NUMBER), ('PASS/FAIL', _WORDS_KEEP),
             ('заголовки', _HEADING), ('пункты списка', _LIST_ITEM))
    for name, rx in pairs:
        a, b = sorted(rx.findall(src)), sorted(rx.findall(out))
        if a != b:
            diffs.append(f'{name}: было {len(a)}, стало {len(b)}')
    return diffs


def _system(lang: str, tone: str, keep, glossary) -> str:
    keep_part = f'Names that must stay exactly as written: {", ".join(keep)}. ' if keep else ''
    if glossary:
        pairs = [f'{k} = {v}' for k, v in glossary.items()] if isinstance(glossary, dict) \
            else [str(one) for one in glossary]
        glossary_part = 'Fixed terms: ' + '; '.join(pairs) + '. '
    else:
        glossary_part = ''
    return TEXT_HUMANIZE_SYSTEM.format(lang=TEXT_HUMANIZE_LANGS.get(lang, lang),
                                       tone=TEXT_HUMANIZE_TONES.get(tone, tone),
                                       keep=keep_part, glossary=glossary_part)


def _guess_lang(text: str) -> str:
    from text_.text_cyrillic import text_cyrillic_has
    return 'ru' if text_cyrillic_has(text) else 'en'


def _pick_fmt(text: str) -> str:
    return 'html' if _HTML_HINT.search(text) else 'md'


def _cli(argv=None):
    ap = argparse.ArgumentParser(prog='python -m text_.text_humanize',
                                 description='переписать ИИ-текст понятным человеческим языком')
    ap.add_argument('src', help='файл (.md/.txt/.html) или - для stdin')
    ap.add_argument('--out', default='', help='куда лечь; по умолчанию <имя>.human.<расш>')
    ap.add_argument('--lang', default='', help='язык текста (ru, en, uk); пусто — по кириллице')
    ap.add_argument('--tone', default='plain', help='plain | friendly | formal | своя фраза')
    ap.add_argument('--keep', action='append', default=[], help='слово не трогать; можно несколько')
    ns = ap.parse_args(argv)
    try:
        got = text_humanize_file(ns.src, ns.out, lang=ns.lang, tone=ns.tone, keep=ns.keep)
    except (RuntimeError, ValueError, OSError) as exc:
        print(f'отказ: {exc}', file=sys.stderr)
        return 1
    print(f"{got['out'] or '<stdout>'}: {got['fmt']}, кусков {got['chunks']}, "
          f"повторов {len(got['retried'])}" + (f", оставлено как было {got['kept']}" if got.get('kept') else ''), file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(_cli())
