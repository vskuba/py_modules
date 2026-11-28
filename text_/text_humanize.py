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
        from html_.html_translate import html_translate_html
        got = html_translate_html(text, lang=lang, call=call, system=system)
        return {'text': got['html'], 'fmt': fmt, 'chunks': got['chunks'], 'retried': got['retried']}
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
          f"повторов {len(got['retried'])}", file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(_cli())
