"""Тесты `text_grammar`: места текста в HTML, правка не задевающая разметку, чанки — офлайн.

LanguageTool не поднимается ни разу: `_lt_request`/`urllib` подменены, файлы
строятся в `tmp_path`. Проверяются собственные решения модуля: что считается
видимым текстом, где замена обязана промахнуться, как смещения возвращаются
в исходный файл и как правка экранируется по месту.
"""
import io
import json
import urllib.error
import urllib.parse

import pytest

import text_.text_grammar as g
from text_.text_grammar import (
    main, text_grammar_apply, text_grammar_blocks, text_grammar_check,
    text_grammar_file, text_grammar_regions, text_grammar_server,
    _escape_for, _js_literals, _lt_alive, _lt_request, _visible,
)


# ————— что считается видимым текстом —————

def test_regions_text_outside_tags_is_judged():
    """Текстовые узлы вне разметки — регионы `text`; срез = сам текст."""
    raw = '<p>Клікни</p> спраўці'
    slices = [raw[r['start']:r['end']] for r in text_grammar_regions(raw) if r['kind'] == 'text']
    assert 'Клікни' in slices and ' спраўці' in slices


def test_regions_skip_style_and_pre():
    """Внутри `<style>`/`<pre>` текста нет: ни региона, ни среза."""
    raw = '<style>.x{content:"дзіва"}</style><pre>код 漢</pre><p>текст</p>'
    pieces = [raw[r['start']:r['end']] for r in text_grammar_regions(raw)]
    assert all('дзіва' not in p and 'код' not in p for p in pieces)
    assert any('текст' in p for p in pieces)


def test_regions_comments_are_not_text():
    """HTML-комментарий — не видимый текст."""
    raw = '<!-- правь human -->'
    assert [r for r in text_grammar_regions(raw) if raw[r['start']:r['end']].strip()] == []


def test_regions_text_attrs_only_and_their_quotes():
    """Судятся title/alt с кириллицей; src с кириллицей — нет: не виден глазу."""
    raw = '<img alt="Підпис" src="/x?q=вопрос" title=\'Загаловак\'>'
    regions = {raw[r['start']:r['end']]: r for r in text_grammar_regions(raw) if r['kind'] == 'attr'}
    assert set(regions) == {'Підпис', 'Загаловак'}
    assert regions['Підпис']['quote'] == '"' and regions['Загаловак']['quote'] == "'"


def test_regions_js_literals_with_cyrillic_only_comments_skipped():
    """В `<script>` — только литералы с кириллицей; строка в комментарии — не цель."""
    raw = "<script>var a=1; // коментар \"щось\"\nvar b='привіт';</script>"
    regions = [r for r in text_grammar_regions(raw) if r['kind'] == 'js']
    assert [raw[r['start']:r['end']] for r in regions] == ['привіт']
    assert regions[0]['quote'] == "'"


def test_js_literals_escapes_and_backticks():
    """Экранированный апостроф литерал не закрывает; бэктик — тоже литерал."""
    src = "s='a\\'b'; t=`кіль`;"
    spans = [(src[s:e], q) for s, e, q in _js_literals(src, 0)]
    assert spans == [("a\\'b", "'"), ('кіль', '`')]


def test_visible_js_flattens_and_text_unescapes():
    """JS-фраза для проверки: теги, `${…}` и `\n` свёрнуты; html-сущности раскрыты."""
    assert _visible('Клікни <b>по</b> ${x} &amp; кінь', 'js') == 'Клікни по   & кінь'
    assert _visible('П&amp;Д', 'text') == 'П&Д'


# ————— блоки: строчные теги фразу не рвут —————

def test_blocks_inline_tag_merges_and_cyrillic_filter():
    """`<b>` фразу не рвёт; блок без кириллицы в проверку не идёт."""
    blocks = text_grammar_blocks('<p>Клікни <b>по</b> спраўці</p><p>ok plain</p>')
    assert [(b['text'], b['line'], b['kind']) for b in blocks] == \
        [('Клікни по спраўці', 1, 'text')]


def test_blocks_line_numbers_count_from_raw():
    """Номер строки — по сырому файлу; голый текст вне тегов — тоже блок."""
    blocks = text_grammar_blocks('заголовок\n<p>текст</p>')
    assert [(b['text'].strip(), b['line']) for b in blocks] == [('заголовок', 1), ('текст', 2)]


# ————— экранирование замены по месту —————

def test_escape_for_js_region():
    """Замена внутри JS-литерала: обратный слэш удваивается, кавычка экранируется."""
    assert _escape_for({'kind': 'js', 'quote': "'"}, "зв'язок") == "зв\\'язок"
    assert _escape_for({'kind': 'js', 'quote': "`"}, 'x ${a}') == 'x \\${a}'


def test_escape_for_attr_region():
    """Кавычка атрибута не должна его закрыть: двойная — `&quot;`, апостроф — `&#39;`."""
    assert _escape_for({'kind': 'attr', 'quote': '"'}, 'A & "B"') == 'A &amp; &quot;B&quot;'
    assert _escape_for({'kind': 'attr', "quote": "'"}, "O'k <b>") == 'O&#39;k &lt;b>'


def test_escape_for_text_html_vs_plain():
    """В html-тексте — `<`/`&`; в простом файле — без экранирования вовсе."""
    assert _escape_for({'kind': 'text'}, 'a < b & c "d"') == 'a &lt; b &amp; c "d"'
    assert _escape_for({'kind': 'text', 'html': False}, 'a < b & c') == 'a < b & c'


# ————— проверка: смещения чанков и разбор ответа —————

def test_check_remaps_offsets_across_chunks(monkeypatch):
    """Граница чанка — по абзацу; смещение находки возвращается в исходный текст."""
    chunks = []

    def fake(chunk, lang, url, disabled):
        chunks.append(chunk)
        return [{'offset': 4, 'length': 3, 'message': '', 'replacements': []}] if chunk == 'cdefghij' else []

    monkeypatch.setattr(g, '_lt_request', fake)
    monkeypatch.setattr(g, 'CHUNK_CHARS', 8)
    text = 'ab\n\ncdefghijklmnop'
    [hit] = text_grammar_check(text)
    assert chunks == ['ab\n\n', 'cdefghij', 'klmnop']
    assert hit['offset'] == 8 and hit['word'] == 'ghi'      # 4 (поза чанка) + 4 (в чанке)


def test_check_extracts_fields_and_caps_replacements(monkeypatch):
    """Из ответа LT берутся rule/category, подсказок — не больше пяти."""
    def fake(chunk, lang, url, disabled):
        return [{'offset': 0, 'length': 4,
                 'message': 'русизм', 'replacements': [{'value': str(i)} for i in range(7)],
                 'rule': {'id': 'UK_RUSISMS', 'category': {'id': 'grammar'}}}]

    monkeypatch.setattr(g, '_lt_request', fake)
    [hit] = text_grammar_check('питаня тут')
    assert hit['rule'] == 'UK_RUSISMS' and hit['category'] == 'grammar'
    assert hit['replacements'] == ['0', '1', '2', '3', '4'] and hit['message'] == 'русизм'


def test_check_empty_match_gives_empty_fields(monkeypatch):
    """Голый match без rule/message — пустые поля, а не KeyError."""
    monkeypatch.setattr(g, '_lt_request', lambda *_, **__: [{'offset': 0, 'length': 1}])
    [hit] = text_grammar_check('а')
    assert hit['rule'] == '' and hit['message'] == '' and hit['replacements'] == []


def test_check_passes_lang_url_and_disabled(monkeypatch):
    """Язык, адрес и отключённые правила доходят до запроса как есть."""
    seen = {}

    def fake(chunk, lang, url, disabled):
        seen.update(lang=lang, url=url, disabled=disabled)
        return []

    monkeypatch.setattr(g, '_lt_request', fake)
    text_grammar_check('текст', lang='uk', url='http://lt:9', disabled=('R1', 'R2'))
    assert seen == {'lang': 'uk', 'url': 'http://lt:9', 'disabled': ('R1', 'R2')}


class _Resp(io.StringIO):
    """Ответ urlopen: контекст-менеджер + читаемое JSON-тело."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def test_lt_request_builds_form_and_sends_to_v2_check(monkeypatch):
    """Форма `text`/`language`/`disabledRules` на `/v2/check` — контракт LanguageTool API."""
    sent = {}

    def fake(req, timeout=None):
        sent['url'] = req.full_url
        sent['form'] = urllib.parse.parse_qs(req.data.decode())
        return _Resp(json.dumps({'matches': [{'offset': 0, 'length': 1}]}))

    monkeypatch.setattr(g.urllib.request, 'urlopen', fake)
    assert _lt_request('привіт', 'uk', 'http://x/', ('R1', 'R2')) == [{'offset': 0, 'length': 1}]
    assert sent['url'] == 'http://x/v2/check'
    assert sent['form']['text'] == ['привіт'] and sent['form']['language'] == ['uk']
    assert sent['form']['disabledRules'] == ['R1,R2']


def test_lt_request_retries_429_then_succeeds(monkeypatch):
    """Перелимит — пауна и повтор; вторая попытка даёт ответ."""
    sleeps = []
    monkeypatch.setattr(g.time, 'sleep', sleeps.append)
    boom = urllib.error.HTTPError('http://x', 429, 'too many', {}, None)
    replies = [boom, _Resp(json.dumps({'matches': []}))]

    def fake(req, timeout=None):
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(g.urllib.request, 'urlopen', fake)
    assert _lt_request('t', 'uk', 'http://x', ()) == []
    assert sleeps == [15]                                   # 15 * (attempt+1), одна пауза


def test_lt_request_429_forever_raises(monkeypatch):
    """Четыре 429 подряд — не бесконечный цикл: на четвёртой исключение наружу."""
    monkeypatch.setattr(g.time, 'sleep', lambda _s: None)

    def fake(req, timeout=None):
        raise urllib.error.HTTPError('http://x', 429, 'too many', {}, None)

    monkeypatch.setattr(g.urllib.request, 'urlopen', fake)
    with pytest.raises(urllib.error.HTTPError):
        _lt_request('t', 'uk', 'http://x', ())


def test_lt_request_network_error_retries_three_times(monkeypatch):
    """Отвал сети — три пауны по 3 с, четвёртая попытка решает."""
    sleeps = []
    monkeypatch.setattr(g.time, 'sleep', sleeps.append)
    state = {'n': 0}

    def fake(req, timeout=None):
        state['n'] += 1
        if state['n'] <= 3:
            raise urllib.error.URLError('нет связи')
        return _Resp(json.dumps({'matches': ['ok']}))

    monkeypatch.setattr(g.urllib.request, 'urlopen', fake)
    assert _lt_request('t', 'uk', 'http://x', ()) == ['ok']
    assert sleeps == [3, 3, 3]


# ————— сервер: решение поднимать или нет —————

def _boom_run(*a, **k):
    raise AssertionError('docker трогать нельзя')


def test_server_alive_answers_are_enough(monkeypatch):
    """Отвечает — никакого docker: адрес вернули, контейнер не трогали."""
    monkeypatch.setattr(g, '_lt_alive', lambda url: True)
    monkeypatch.setattr(g.subprocess, 'run', _boom_run)
    assert text_grammar_server('http://example:8010') == 'http://example:8010'


def test_server_dead_remote_url_raises_without_docker(monkeypatch):
    """Чужой адрес молчит — это не наша поднимать: исключение, docker не зовём."""
    monkeypatch.setattr(g, '_lt_alive', lambda url: False)
    monkeypatch.setattr(g.subprocess, 'run', _boom_run)
    with pytest.raises(RuntimeError):
        text_grammar_server('http://api.example')


def test_server_starts_existing_container(monkeypatch):
    """Локальный молчит, контейнер есть — `docker start`, не `run` с нуля."""
    cmds = []
    alive = iter((False, True))
    monkeypatch.setattr(g, '_lt_alive', lambda url: next(alive))
    monkeypatch.setattr(g.subprocess, 'run',
                        lambda cmd, **kw: (cmds.append(cmd), type('R', (), {'stdout': 'languagetool'}))[1]())
    assert text_grammar_server('http://localhost:8010') == 'http://localhost:8010'
    assert ['docker', 'start', 'languagetool'] in cmds
    assert not any(cmd[:2] == ['docker', 'run'] for cmd in cmds)


def test_server_run_maps_port_from_url(monkeypatch):
    """Контейнера нет — `docker run -d` с пробросом порта из адреса."""
    cmds = []
    alive = iter((False, True))
    monkeypatch.setattr(g, '_lt_alive', lambda url: next(alive))
    monkeypatch.setattr(g.subprocess, 'run',
                        lambda cmd, **kw: (cmds.append(cmd), type('R', (), {'stdout': ''}))[1]())
    assert text_grammar_server('http://localhost:8012') == 'http://localhost:8012'
    run = next(c for c in cmds if c[:2] == ['docker', 'run'])
    assert '-p' in run and '127.0.0.1:8012:8010' in run


def test_server_timeout_raises(monkeypatch):
    """Не поднялся за отведённое время — RuntimeError с подсказкой про docker logs."""
    monkeypatch.setattr(g, '_lt_alive', lambda url: False)
    monkeypatch.setattr(g.subprocess, 'run',
                        lambda cmd, **kw: type('R', (), {'stdout': ''})())
    with pytest.raises(RuntimeError, match='docker logs'):
        text_grammar_server('http://localhost:8010', wait_s=0)


def test_lt_alive_true_only_on_status_200(monkeypatch):
    """Жив — только 200; любой прочий ответ и исключение — мертв."""
    class _Status:
        def __init__(self, status):
            self.status = status

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(g.urllib.request, 'urlopen', lambda req, timeout=None: _Status(503))
    assert _lt_alive('http://x') is False
    monkeypatch.setattr(g.urllib.request, 'urlopen', lambda req, timeout=None: _Status(200))
    assert _lt_alive('http://x') is True
    monkeypatch.setattr(g.urllib.request, 'urlopen', lambda req, timeout=None: (_ for _ in ()).throw(TimeoutError))
    assert _lt_alive('http://x') is False


# ————— файл: находки с строкой и контекстом —————

def test_file_plain_text_maps_finding_line_and_context(tmp_path, monkeypatch):
    """В .txt чанкуется склейка абзацев — строка находки считается по исходнику."""
    def fake(chunk, lang, url, disabled):
        off = chunk.find('другий')
        return [{'offset': off, 'length': 6, 'message': '', 'replacements': []}] if off >= 0 else []

    monkeypatch.setattr(g, '_lt_request', fake)
    (tmp_path / 'a.txt').write_text('абзац перший\nдругий рядок\n\nтретій абзац', encoding='utf-8')
    [hit] = text_grammar_file(str(tmp_path / 'a.txt'))
    assert hit['line'] == 1 and hit['kind'] == 'text'
    assert '⟦другий⟧' in hit['context']


def test_file_html_reports_kind_of_place(tmp_path, monkeypatch):
    """В html находка называет место: текстовый узел или атрибут."""
    monkeypatch.setattr(g, '_lt_request',
                        lambda chunk, lang, url, disabled:
                        [{'offset': chunk.find('по'), 'length': 2, 'message': '', 'replacements': []}]
                        if 'по' in chunk else [])
    (tmp_path / 'a.html').write_text('шапка\n<img alt="Підпис по кінцем">', encoding='utf-8')
    [hit] = text_grammar_file(str(tmp_path / 'a.html'))
    assert hit['kind'] == 'attr' and hit['line'] == 2 and '⟦по⟧' in hit['context']


# ————— правка: только текст, разметка целая —————

def test_apply_replaces_only_visible_text(tmp_path):
    """Видимый текст — да; URL, имя класса и форма слова — нет."""
    path = tmp_path / 'i.html'
    path.write_text('<p>вопрос</p>\n<a href="/x?q=вопрос" class="вопрос-клас">вопроси</a>',
                    encoding='utf-8')
    res = text_grammar_apply(str(path), [{'from': 'вопрос', 'to': 'питаня'}])
    assert res == [{'from': 'вопрос', 'to': 'питаня', 'hits': 1}]
    assert path.read_text(encoding='utf-8') == \
        '<p>питаня</p>\n<a href="/x?q=вопрос" class="вопрос-клас">вопроси</a>'


def test_apply_escapes_by_place(tmp_path):
    """Замена живёт в своей кавычке: JS — `\\'`, HTML-текст — `&amp;`."""
    path = tmp_path / 'i.html'
    path.write_text("<script>var s='зачинати';</script>\n<p>A &amp; B</p>", encoding='utf-8')
    res = text_grammar_apply(str(path), [{'from': 'зачинати', 'to': "з'ясувати"},
                                         {'from': 'A & B', 'to': 'X & Y'}])
    assert [r['hits'] for r in res] == [1, 1]                     # 'A & B' нашёлся и в `&amp;`
    assert path.read_text(encoding='utf-8') == \
        "<script>var s='з\\'ясувати';</script>\n<p>X &amp; Y</p>"


def test_apply_js_comment_and_code_untouched(tmp_path):
    """Слово в комментарии JS и вне литералов — не цель правки."""
    path = tmp_path / 'i.html'
    path.write_text("<script>// зачынати заўвага\nvar зачынати = 'зачынати';</script>", encoding='utf-8')
    res = text_grammar_apply(str(path), [{'from': 'зачынати', 'to': 'пачаць'}])
    assert res[0]['hits'] == 1
    text = path.read_text(encoding='utf-8')
    assert '// зачынати заўвага' in text and 'var зачынати =' in text and "'пачаць'" in text


def test_apply_dry_run_changes_nothing(tmp_path):
    """--dry-run считает попадания, файл — байт в байт прежний."""
    path = tmp_path / 'i.html'
    before = '<p>вопрос</p>'
    path.write_text(before, encoding='utf-8')
    res = text_grammar_apply(str(path), [{'from': 'вопрос', 'to': 'питаня'}], dry_run=True)
    assert res[0]['hits'] == 1
    assert path.read_text(encoding='utf-8') == before


def test_apply_plain_file_no_escaping(tmp_path):
    """Вне html никакого HTML-экранирования: `<`/`&` в правке уходят как есть."""
    path = tmp_path / 'note.txt'
    path.write_text('a<b tag', encoding='utf-8')
    res = text_grammar_apply(str(path), [{'from': 'a<b', 'to': 'c&d'}])
    assert res[0]['hits'] == 1 and path.read_text(encoding='utf-8') == 'c&d tag'


def test_apply_non_word_part_untouched_by_default(tmp_path):
    """`word` по умолчанию — границы с кириллицей: `вопрос` не трогает `вопроси`."""
    path = tmp_path / 'n.txt'
    path.write_text('вопрос и вопроси', encoding='utf-8')
    res = text_grammar_apply(str(path), [{'from': 'вопрос', 'to': 'питаня'}])
    assert res[0]['hits'] == 1 and path.read_text(encoding='utf-8') == 'питаня и вопроси'
    res = text_grammar_apply(str(path), [{'from': 'питаня', 'to': 'вопрос', 'word': False}])
    assert res[0]['hits'] == 1 and path.read_text(encoding='utf-8') == 'вопрос и вопроси'


# ————— CLI: код возврата —————

def test_cli_apply_exit_code_marks_silent_miss(tmp_path, capsys):
    """Ноль попаданий у какой-то правки — выход 1: молчаливый промах не пройдёт."""
    path = tmp_path / 'i.html'
    path.write_text('<p>є тілько це</p>', encoding='utf-8')
    fixes = tmp_path / 'f.json'
    fixes.write_text(json.dumps([{'from': 'є', 'to': 'е'},
                                 {'from': 'немає', 'to': 'нема'}]), encoding='utf-8')
    assert main(['apply', str(path), '--fixes', str(fixes)]) == 1
    assert 'без попаданий 1' in capsys.readouterr().out


def test_cli_check_text_prints_findings(monkeypatch, capsys):
    """`check --text`: адрес берётся у сервера, находки печатаются со сводкой."""
    monkeypatch.setattr(g, 'text_grammar_server', lambda url: 'http://lt:1')
    monkeypatch.setattr(g, '_lt_request',
                        lambda chunk, lang, url, disabled:
                        [{'offset': 0, 'length': 6, 'message': 'м', 'replacements': [{'value': 'п'}],
                          'rule': {'id': 'R', 'category': {'id': 'C'}}}])
    assert main(['check', '--text', 'кликни тут']) == 0
    out = capsys.readouterr().out
    assert 'кликни' in out and 'находок 1' in out and 'R:' in out
