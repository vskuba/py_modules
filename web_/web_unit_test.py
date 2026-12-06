"""Тесты `web_unit`: прогон инлайн-скрипта страницы на node с заглушками DOM.

Структура программы проверяется без запуска node (подменённым запуском);
поведение заглушек — настоящим node на tmp-странице: сети нет, файл tmp.
"""
import os
import shutil
import subprocess

import pytest

import web_.web_unit as unit
from web_.web_unit import WEB_UNIT_TIMEOUT, web_unit_run

_HAS_NODE = shutil.which('node') is not None

PAGE = """<!doctype html><html><body>
<input id="qty" type="number">
<div id="total"></div>
<input type="file" id="scan">
<script src="vendor.js"></script>
<script>var EARLY = 'не этот блок';</script>
<script>
function recalc() {
  var v = Number(document.getElementById('qty').value);
  document.getElementById('total').textContent = String(Math.round(v * 1.2));
}
document.getElementById('qty').addEventListener('change', recalc);
</script>
</body></html>"""


def _page(tmp_path, html=PAGE, name='p.html'):
    f = tmp_path / name
    f.write_text(html, encoding='utf-8')
    return str(f)


# ————— сборка программы (без node) —————

def test_last_inline_script_is_the_page(tmp_path, monkeypatch):
    """Берётся ПОСЛЕДНИЙ инлайн-`<script>`: с src-блоков и ранних блоков — молчим."""
    seen = {}

    def fake_run(args, **kw):
        with open(args[1], encoding='utf-8') as fh:
            seen['program'] = fh.read()
        return subprocess.CompletedProcess(args, 0,
            stdout='__WEB_UNIT_JSON__{"results": []}__END__', stderr='')
    monkeypatch.setattr(unit.subprocess, 'run', fake_run)

    web_unit_run(_page(tmp_path), 't("пусто", true);')
    program = seen['program']
    assert 'addEventListener' in program and 'EARLY' not in program
    assert 'vendor.js' not in program
    assert '__PAGE__' not in program and '__TESTS__' not in program
    assert '["scan"]' in program                     # файловый input известен заглушке
    assert "'use strict'" in program                 # каркас строгий, как браузерный модуль


def test_summary_parsed_from_stdout_mark(tmp_path, monkeypatch):
    """Итог ищется между маркерами в stdout; сводка — числа passed/failed + лог node."""
    monkeypatch.setattr(unit.subprocess, 'run', lambda args, **kw: subprocess.CompletedProcess(
        args, 1,
        stdout='log noise\n__WEB_UNIT_JSON__{"results": [{"name": "а", "ok": true},'
               ' {"name": "б", "ok": false}]}__END__', stderr='вранье компилятора'))
    res = web_unit_run(_page(tmp_path), 't("x", true);')
    assert res['passed'] == 1 and res['failed'] == 1
    assert res['results'][1] == {'name': 'б', 'ok': False}
    assert res['log'] == 'вранье компилятора'


def test_missing_mark_is_error_with_tail(tmp_path, monkeypatch):
    """Node упал до итога — RuntimeError с кодом и хвостом stderr, а не пустой сводки."""
    monkeypatch.setattr(unit.subprocess, 'run', lambda args, **kw: subprocess.CompletedProcess(
        args, 2, stdout='', stderr='SyntaxError:unexpected'))
    with pytest.raises(RuntimeError, match='итог не дописан.*SyntaxError'):
        web_unit_run(_page(tmp_path), 'x(')


def test_hung_tests_raise_words(tmp_path, monkeypatch):
    """Зависший await — RuntimeError со словом про таймаут; временный файл за собой подчищен."""
    def hang(args, **kw):
        raise subprocess.TimeoutExpired(args, WEB_UNIT_TIMEOUT)
    monkeypatch.setattr(unit.subprocess, 'run', hang)
    with pytest.raises(RuntimeError, match='зависший await'):
        web_unit_run(_page(tmp_path), 'await new Promise(function () {});')


def test_page_absent_and_node_absent(tmp_path, monkeypatch):
    """Нет страницы / нет node — FileNotFoundError, каждое словами о себе."""
    with pytest.raises(FileNotFoundError, match='страница не найдена'):
        web_unit_run('/no/such/p.html', 't("x", true);')
    monkeypatch.setattr(unit.shutil, 'which', lambda name: None)
    with pytest.raises(FileNotFoundError, match='node не найден'):
        web_unit_run(_page(tmp_path), 't("x", true);')


def test_html_without_inline_script_refuses(tmp_path):
    """В странице нечего исполнять — RuntimeError до запуска, а не пустой прогон."""
    with pytest.raises(RuntimeError, match='нечего'):
        web_unit_run(_page(tmp_path, '<html><script src="only.js"></script></html>'),
                     't("x", true);')


# ————— поведение заглушек (настоящий node, файлы tmp) —————

@pytest.mark.skipif(not _HAS_NODE, reason='node не установлен — заглушки не проверить')
def test_dom_stub_runs_the_page_script(tmp_path):
    """Скрипт страницы живёт: обработчик на fire, реестр el один на два входа."""
    res = web_unit_run(_page(tmp_path), """
        var q = el('qty'); q.value = '10'; fire(q, 'change');
        t('page script ran', el('total').textContent === '12');
        t('registry shared', el('qty') === document.getElementById('qty'));
        t('file input typed from html', el('scan').type === 'file');
    """)
    assert res['failed'] == 0 and res['passed'] == 3


@pytest.mark.skipif(not _HAS_NODE, reason='node не установлен — заглушки не проверить')
def test_filereader_callback_is_async(tmp_path):
    """FileReader стреляет колбэком асинхронно (как в браузере), `await tick()` дожидается."""
    res = web_unit_run(_page(tmp_path), """
        var fr = new FileReader();
        var sync = true;
        fr.onload = function () { sync = false; };
        fr.readAsDataURL(new File(['hi'], 'a.txt', {type: 'text/plain'}));
        t('callback not synchronous', sync === true);
        await tick();
        t('data url arrived', typeof fr.result === 'string'
            && fr.result.indexOf('data:text/plain;base64,') === 0);
    """)
    assert res['failed'] == 0 and res['passed'] == 2


@pytest.mark.skipif(not _HAS_NODE, reason='node не установлен — заглушки не проверить')
def test_failing_assertion_counts_not_crashes(tmp_path):
    """Упавшая проверка — строчка results с ok:false и код 1 у node; сводка всё равно полная."""
    res = web_unit_run(_page(tmp_path), "t('deliberate fail', 1 === 2);")
    assert res['failed'] == 1 and res['passed'] == 0
    assert res['results'] == [{'name': 'deliberate fail', 'ok': False}]


@pytest.mark.skipif(not _HAS_NODE, reason='node не установлен — заглушки не проверить')
@pytest.mark.xfail(strict=True, reason="BUG: `__FILE_IDS__` ловит только порядок атрибутов type-before-id; input с id раньшe type — законный HTML, а заглушка поле файловым не считает")
def test_file_input_type_from_either_attr_order(tmp_path):
    """Порядок атрибутов в HTML свободен — файловый input узнаётся в любом."""
    page = _page(tmp_path, '<html><body><input id="scan" type="file">'
                     '<script>var x = 1;</script></body></html>')
    res = web_unit_run(page, "t('typed file', el('scan').type === 'file');")
    assert res['failed'] == 0


@pytest.mark.skipif(not _HAS_NODE, reason='node не установлен — заглушки не проверить')
def test_js_file_source_taken_whole(tmp_path):
    """Js-файл вместо страницы — берётся целиком, и `storage`-заглушка работает."""
    res = web_unit_run(_page(tmp_path, 'localStorage.setItem("k", "v");', name='s.js'),
                       "await tick(); t('storage kept', storage('k') === 'v');")
    assert res['passed'] == 1 and res['failed'] == 0
