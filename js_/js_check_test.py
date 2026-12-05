"""Тесты `js_check`: блоки страницы, граф импортов, адрес поломки — офлайн.

node — системная зависимость модуля: большинство тестов подменяют `subprocess.run`
и `shutil.which` (эмулятор node с scripted stderr); временные файлы `_check` в
любом тесте переадресуются в tmp_path. Часть тестов гоняет настоящий node на
чистом синтаксисе (без сети и без чужих каталогов) и пропускается, если бинаря нет.
"""
import runpy
import shutil
import subprocess
import sys
import tempfile
import warnings
from pathlib import Path

import pytest

import js_.js_check as jc
from js_.js_check import JS_CHECK_IMPORT, _block_kind, js_check

NO_NODE = not shutil.which('node')


def _edges(body: str):
    return [m.group(2) for m in JS_CHECK_IMPORT.finditer(body)]


# ── node-эмулятор: подмена which + run; temp-файлы _check — в tmp_path ──

@pytest.fixture
def temp_in_tmp(monkeypatch, tmp_path):
    """Хромоножка node пишется в tmp_path, а не в системный /tmp."""
    real_ntf = tempfile.NamedTemporaryFile
    monkeypatch.setattr(jc.tempfile, 'NamedTemporaryFile',
                        lambda *a, suffix='', delete=True, **kw:
                        real_ntf(*a, suffix=suffix, delete=delete, dir=str(tmp_path), **kw))


class _Stub:
    """Запуск node — шпион: помнит вызовы с телом temp-файла, ответ — scripted."""

    def __init__(self, monkeypatch, which='/usr/bin/node'):
        self.calls = []
        self.outcome = (0, '')
        monkeypatch.setattr(jc.shutil, 'which', lambda name: which)
        monkeypatch.setattr(jc.subprocess, 'run', self._run)

    def _run(self, argv, **kw):
        call = {'argv': argv, 'body': Path(argv[-1]).read_text(encoding='utf-8'), 'kw': kw}
        self.calls.append(call)
        code, err = (self.outcome(call) if callable(self.outcome) else self.outcome)
        return subprocess.CompletedProcess(argv, code, stdout='', stderr=err)


@pytest.fixture
def node_stub(temp_in_tmp, monkeypatch):
    return _Stub(monkeypatch)


def _err_at(line, msg="SyntaxError: Unexpected token ';'"):
    """stderr node 24: `<файл>:<строка>`, строка, каретка, класс ошибки."""
    def make(call):
        return 1, (f"{call['argv'][-1]}:{line}\n?\n   ^\n\n{msg}\n"
                   "    at checkSyntax (node:internal/main/check_syntax:72:5)\n")
    return make


# ————— род inline-блока —————

def test_block_kind_covers_module_classic_and_non_js():
    """Род по атрибутам, как у браузера: module / скрипт / не-JS."""
    assert _block_kind(' type="module" defer') is True
    assert _block_kind('') is False                          # без type — классический скрипт
    assert _block_kind(" type='text/javascript'") is False
    assert _block_kind(' src="/static/js/app.js"') is None  # внешний — не сюда
    assert _block_kind(' type="application/json"') is None  # JSON, importmap — браузер не парсит
    assert _block_kind(' type="importmap"') is None
    assert _block_kind(' TYPE="MODULE"') is True            # регистр не важен


@pytest.mark.xfail(strict=True,
                   reason='BUG: `type=module` без кавычек — валидный HTML (браузер видит модуль), '
                          'но JS_CHECK_TYPE требует кавычки и блок считается классическим')
def test_block_kind_unquoted_type_module_is_module():
    assert _block_kind(' type=module') is True


# ————— разбор страницы на блоки (парсер подменён) —————

def test_html_page_blocks_kinds_counts_and_line_offsets(monkeypatch, tmp_path):
    """Блоки идут к парсеру своим чередом со своими номерами строк; мусор — не блоки."""
    page = tmp_path / 'page.html'
    page.write_text(
        '<!doctype html>\n'                                  # 1
        '<script src="/x.js">ignored</script>\n'             # 2 — внешний, не сюда
        '<script type="application/json">{"a":1}</script>\n'  # 3 — не JS
        '<script>\n   \n</script>\n'                         # 4-6 — пустое тело
        '<script type="module">\n'                           # 7
        "import '/static/js/a.js';\n"                        # 8
        '</script>\n'                                        # 9
        '<script>\n'                                         # 10
        "import nope from 'never.js';\n"                     # 11 — в классическом блоке импорт не связь
        '</script>\n')                                       # 12
    seen = []
    monkeypatch.setattr(jc, '_check',
                        lambda body, line0, where, module: (seen.append((line0, module, body)) or {}))

    r = js_check(page)

    assert [(line0, module) for line0, module, _ in seen] == [(7, True), (10, False)]
    assert r['blocks'] == {'module': 1, 'classic': 1}
    assert r['intact'] and r['what'] == '' and r['where'] == ''
    assert r['imported_by'] == ['/static/js/a.js']           # классический блок — вне графа


def test_module_file_counted_and_graph_sorted_deduped(monkeypatch, tmp_path):
    """.js — один модульный блок; дуги графа — отсортированный набор без повторов."""
    js = tmp_path / 'app.js'
    js.write_text("import {b} from '/static/js/b.js';\nimport '/static/js/a.js';\n"
                  "import {a} from '/static/js/a.js';\n")
    monkeypatch.setattr(jc, '_check', lambda *a: {})

    r = js_check(js)
    assert r['intact'] and r['blocks'] == {'module': 1, 'classic': 0}
    assert r['imported_by'] == ['/static/js/a.js', '/static/js/b.js']


def test_first_broken_block_wins_reporting(monkeypatch, tmp_path):
    """Битых блоков несколько — наружу выходит первый по файлу, не последний."""
    page = tmp_path / 'two.html'
    page.write_text('<script type="module">const first = ;</script>\n'
                    '<script>const second = ;</script>\n')

    def fake_check(body, line0, where, module):
        return ({} if 'first' not in body else
                {'what': 'SyntaxError: FIRST', 'where': f'{where}:{line0}', 'chunk': body.strip()})
    monkeypatch.setattr(jc, '_check', fake_check)

    r = js_check(page)
    assert not r['intact'] and r['what'] == 'SyntaxError: FIRST' and 'SECOND' not in r['what']
    assert r['where'] == f'{page}:1' and r['blocks'] == {'module': 1, 'classic': 1}


# ————— граф импортов: парсер строки (чистая логика) —————

def test_import_graph_parses_bare_from_and_template_paths():
    """Дуги — `from`, голые импорты (после), и пути из шаблона с вложенными кавычками."""
    body = ('import {x} from "/static/js/dep.js";\n'
            "import '/static/js/side.js';\n"
            "import '{{ static_url(\"js/tpl.js\") }}';\n"
            'import.meta.url;                        // не импорт\n'
            "const s = 'import fake';                // не импорт\n")
    assert _edges(body) == ['/static/js/dep.js', '/static/js/side.js',
                            '{{ static_url("js/tpl.js") }}']


@pytest.mark.xfail(strict=True,
                   reason='BUG: ленивый `from` в JS_CHECK_IMPORT скармливает парому предшествующий '
                          'побочный импорт — дуга пропадает из графа')
def test_bare_import_before_from_import_keeps_both_edges():
    body = "import '/static/js/a.js';\nimport x from '/static/js/b.js';"
    assert set(_edges(body)) == {'/static/js/a.js', '/static/js/b.js'}


# ————— _check: аргументы node, раскладка temp-файла, разбор stderr —————

def test_check_module_uses_node_check_on_mjs(node_stub, tmp_path):
    """Модуль — `node --check` по .mjs; тело дополнено пустыми строками до родного номера."""
    node_stub.outcome = _err_at(8)  # 'bad();' — вторая строка тела, дополненная до строки 8

    r = jc._check('ok = 1;\nbad();\n', line0=7, where='page.html', module=True)

    argv = node_stub.calls[0]['argv']
    assert argv[1] == '--check' and argv[2].endswith('.mjs')
    assert node_stub.calls[0]['body'].startswith('\n' * 6)       # отступ до строки 7
    assert r['what'] == "SyntaxError: Unexpected token ';'"
    assert r['where'] == 'page.html:8' and r['chunk'] == 'bad();'  # номер — родной для файла


def test_check_classic_uses_vm_script_like_browser(node_stub):
    """Классический блок — компиляция vm.Script по .js, а не `--check`."""
    r = jc._check('const a = 1;\n', line0=1, where='p.html', module=False)
    assert r == {}
    argv = node_stub.calls[0]['argv']
    assert argv[1] == '-e' and 'vm' in argv[2] and 'Script' in argv[2]
    assert argv[3].endswith('.js') and argv[-1] == argv[3]


def test_check_without_node_raises_file_not_found(node_stub, monkeypatch):
    """Нет бинаря — отдельная FileNotFoundError, а не тихий пропуск и не запуск."""
    monkeypatch.setattr(jc.shutil, 'which', lambda name: None)
    with pytest.raises(FileNotFoundError, match='node не найден'):
        jc._check('const a = 1;', line0=1, where='p.html')
    assert node_stub.calls == []                                   # node не звали вовсе


def test_check_timeout_becomes_runtime_error(node_stub, monkeypatch):
    """Зависший node не держит вызывающего: TimeoutExpired → RuntimeError."""
    def boom(argv, **kw):
        raise subprocess.TimeoutExpired(argv, timeout=kw.get('timeout'))
    monkeypatch.setattr(jc.subprocess, 'run', boom)
    with pytest.raises(RuntimeError, match='node не завершился'):
        jc._check('const a = 1;', line0=1, where='p.html')


def test_check_unknown_error_reports_raw_stderr_prefix(node_stub):
    """stderr без известного класса — наружу первые 200 символов как есть."""
    node_stub.outcome = (1, 'x' * 400)
    r = jc._check('whatever;\n', line0=1, where='p.html')
    assert r['what'] == 'x' * 200 and r['where'] == 'p.html'       # `файл:строка` нет — без номера
    assert r['chunk'] == ''


# ————— js_check целиком на подменённом node —————

def test_js_check_rejects_non_code_suffix(tmp_path):
    (tmp_path / 'notes.txt').write_text('hello')
    with pytest.raises(ValueError, match='не код'):
        js_check(tmp_path / 'notes.txt')


def test_js_check_reports_first_syntax_error_of_module_file(node_stub, tmp_path):
    js = tmp_path / 'broken.mjs'
    js.write_text('const a = 1;\nlet q = (;\n')
    node_stub.outcome = _err_at(2)
    r = js_check(js)
    assert not r['intact'] and r['where'] == f'{js}:2' and r['chunk'] == 'let q = (;'
    assert r['what'].startswith('SyntaxError') and r['imported_by'] == []


# ————— CLI —————

@pytest.mark.skipif(NO_NODE, reason='CLI зовёт настоящий node')
def test_cli_exit_zero_on_intact_and_one_on_broken(temp_in_tmp, tmp_path, monkeypatch, capsys):
    good, bad = tmp_path / 'good.js', tmp_path / 'bad.js'
    good.write_text('const a = 1;\n')
    bad.write_text('let q = (;\n')

    def run(argv, **kw):
        broken = 'q = (' in Path(argv[-1]).read_text(encoding='utf-8')
        err = f"{argv[-1]}:2\n?\n  ^\n\nSyntaxError: Unexpected token ';'\n" if broken else ''
        return subprocess.CompletedProcess(argv, 1 if broken else 0, stdout='', stderr=err)
    monkeypatch.setattr(jc.subprocess, 'run', run)

    monkeypatch.setattr(sys, 'argv', ['js_check', str(good)])
    with pytest.raises(SystemExit) as ok:
        _run_cli()
    assert ok.value.code == 0
    out = capsys.readouterr().out
    assert 'цел' in out and 'good.js' in out

    monkeypatch.setattr(sys, 'argv', ['js_check', str(good), str(bad)])
    with pytest.raises(SystemExit) as broken:
        _run_cli()
    assert broken.value.code == 1
    assert 'НЕ ЦЕЛ' in capsys.readouterr().out


def test_cli_wrong_suffix_exits_with_message(tmp_path, monkeypatch):
    (tmp_path / 'x.txt').write_text('hello')
    monkeypatch.setattr(sys, 'argv', ['js_check', str(tmp_path / 'x.txt')])
    with pytest.raises(SystemExit) as err:
        _run_cli()
    assert 'ошибка' in str(err.value) and 'не код' in str(err.value)


def _run_cli():
    """Прогнать модуль как скрипт, не ловя предупреждение о повторном импорте."""
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', RuntimeWarning)
        return runpy.run_module('js_.js_check', run_name='__main__')


# ————— настоящий node: как браузер, но без сети (пропускается без бинаря) —————

@pytest.mark.skipif(NO_NODE, reason='node — системная зависимость, как ffmpeg в adb_rec')
def test_real_node_page_maps_break_to_native_file_line(temp_in_tmp, tmp_path):
    """Главная обещанная функция: битый блок назван адресом в самом файле, не в temp."""
    page = tmp_path / 'page.html'
    page.write_text('<!doctype html>\n<html>\n<script type="module">\n'
                    "import '/static/js/notification.js';\nconst ok = 1;\n</script>\n"
                    '<script>\nbad syntax here(\n</script>\n</html>\n')
    r = js_check(page)
    assert not r['intact']
    assert r['where'] == f'{page}:8' and r['chunk'] == 'bad syntax here('
    assert r['what'].startswith('SyntaxError')
    assert r['blocks'] == {'module': 1, 'classic': 1}
    assert r['imported_by'] == ['/static/js/notification.js']


@pytest.mark.skipif(NO_NODE, reason='нужен node')
def test_real_node_classic_import_fails_like_browser(temp_in_tmp, tmp_path):
    """`import` в классическом скрипте браузер роняет — роняем и мы, хоть --check и молчит."""
    page = tmp_path / 'imp.html'
    page.write_text('<script>\nconst a = 1;\nimport x from "/static/js/y.js";\n</script>\n')
    r = js_check(page)
    assert not r['intact'] and 'Cannot use import statement outside a module' in r['what']
    assert r['where'] == f'{page}:3' and r['chunk'].startswith('import x from')


@pytest.mark.skipif(NO_NODE, reason='нужен node')
def test_real_node_intact_module_parses_clean(temp_in_tmp, tmp_path):
    """Целостный ESM (парсинг, не разрешение импортов) — intact и пустой what."""
    js = tmp_path / 'ok.mjs'
    js.write_text("import {x} from '/static/js/x.js';\nexport const y = x + `\\n`;\n")
    r = js_check(js)
    assert r == {'intact': True, 'what': '', 'where': '', 'chunk': '',
                 'imported_by': ['/static/js/x.js'], 'blocks': {'module': 1, 'classic': 0}}


@pytest.mark.skipif(NO_NODE, reason='нужен node')
@pytest.mark.xfail(strict=True,
                   reason='BUG: `type=module` без кавычек — браузер видит модуль, '
                          'js_check считает его классическим и роняет валидный модуль')
def test_real_node_unquoted_module_type_stays_module(temp_in_tmp, tmp_path):
    page = tmp_path / 'uq.html'
    page.write_text('<script type=module>\nimport {x} from "/a.js";\nexport {};\n</script>\n')
    r = js_check(page)
    assert r['intact'] and r['blocks'] == {'module': 1, 'classic': 0}
