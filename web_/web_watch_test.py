"""Тесты `web_watch`: сборка JS-тела журнала и разбор CLI — офлайн, браузер подменён.

`web_drive_page` (вход + Chromium) подменён ловушкой на аргументы: проверяется
то, что `web_watch` сочиняет сам — JSON-врезка селекторов, блоки шагов с
обнулением журнала, ловушка MutationObserver со старым значением и разбор
`--init "файл|имя|аргумент"` в `__main__` (через `runpy`, тот же процесс).
"""
import json
import runpy
import sys

import pytest

import web_.web_drive_page as page_mod
import web_.web_watch as mod
from web_.web_watch import web_watch


@pytest.fixture
def captured(monkeypatch):
    """Подмена страницы: собрать аргументы `web_drive_page` и вернуть фиктивный `value`."""
    box = {}

    def fake(url, script, *, login=None, init=None, chrome='', size=()):
        box.update(url=url, script=script, login=login, init=init,
                   chrome=chrome, size=size)
        return {'value': {'before': {}, 'steps': []}}
    monkeypatch.setattr(mod, 'web_drive_page', fake)
    return box


def _sel_json(script):
    """Селекторы, реально врезанные в `const sel = ...;`, разобраны из JS обратно."""
    line = [l for l in script.splitlines() if l.startswith('const sel = ')][0]
    return json.loads(line[len('const sel = '):].rstrip(';'))


# ————— сборка JS-тела —————

def test_watch_selectors_are_valid_json_inside_script(captured):
    """Кортеж селекторов врезается массивом, из которого JS читает те же строки."""
    result = web_watch('https://p/panel', ('#a', '.b c'))

    assert _sel_json(captured['script']) == ['#a', '.b c']
    # ответ — ровно `value` страницы, без оболочки входа/консоли
    assert result == {'before': {}, 'steps': []}


def test_unicode_and_quotes_in_selector_survive_injection(captured):
    """Кириллица не экранируется в юникод-эскейпы, кавычки экранируются: JS-строка остаётся строкой."""
    sel = 'input[placeholder="Ключ"]'
    web_watch('https://p', [sel])

    script = captured['script']
    assert _sel_json(script) == [sel]
    assert '\\u041a' not in script  # ensure_ascii=False: живым текстом, не \u-побегом


def test_step_blocks_reset_log_and_record_outcome(captured):
    """Каждый шаг: обнулить журнал, исполнить код, отложить подпись+снимок; порядок живёт."""
    web_watch('https://p', ['#x'], steps=[
        {'step': 'первый', 'js': 'click(q("#one"))'},
        {'step': 'two', 'js': 'await wait(() => ready());'},
    ])
    script = captured['script']

    # хвостовая `;` шаблона удваивается у шага со своей `;` — синтаксису не вредит
    assert ('log.length = 0; click(q("#one"));\nsteps.push({step: "первый", '
            'changes: log.slice(), visible: sum()});') in script
    assert 'log.length = 0; await wait(() => ready());;\nsteps.push' in script
    assert 'steps.push({step: "two", changes: log.slice(), visible: sum()});' in script
    assert script.index('click(q("#one"))') < script.index('await wait(')
    assert script.count('log.length = 0;') == 2  # по одному сбросу на шаг


def test_step_without_label_pushes_empty_caption(captured):
    """Шаг без подписи — пустая строка в `step`, а не `undefined` в отчёте."""
    web_watch('https://p', ['#x'], steps=[{'js': 'go();'}])

    assert 'steps.push({step: "", changes: log.slice(), visible: sum()});' \
        in captured['script']


def test_no_steps_body_unchanged_but_before_still_taken(captured):
    """Без шагов: `steps` пустой, но снимок `before` и наблюдатели остаются."""
    web_watch('https://p', ['#x'])
    script = captured['script']

    assert 'steps.push' not in script
    assert 'const before = sum();' in script
    # наблюдатели навешаны ДО снимка — иначе первая же перемена промахнётся
    assert script.index('MutationObserver') < script.index('const before = sum();')


def test_observers_record_old_values(captured):
    """Ловушка ведёт `attributeOldValue`: без неё `was` в записях — вечно null."""
    web_watch('https://p', ['#x'])

    assert '{attributes: true, attributeOldValue: true}' in captured['script']


def test_page_kwargs_forwarded(captured):
    """src позиционный, login/init/chrome/size — оболочке страницы как есть."""
    init = {'file': 'https://p/page.mjs', 'name': 'initPage'}
    web_watch('https://p/panel', ['#a'], login=False, init=init,
              chrome='/bin/ch', size=(1440, 900))

    assert captured['url'] == 'https://p/panel'
    assert captured['login'] is False and captured['init'] == init
    assert captured['chrome'] == '/bin/ch' and captured['size'] == (1440, 900)


# ————— CLI (`__main__`) —————

@pytest.fixture
def cli(monkeypatch, capsys):
    """Тот же процесс: подмена страницы в исходном модуле (from-import перетянётся)."""
    box = {}

    def fake(url, script, *, login=None, init=None, chrome='', size=()):
        box.update(url=url, login=login, init=init, steps_seen=script.count('steps.push'))
        return {'value': {'ok': True, 'why': 'правило display:grid перебивает'}}
    monkeypatch.setattr(page_mod, 'web_drive_page', fake)
    return box


def _run_cli(monkeypatch, capsys, *argv):
    # убрать уже импортированный модуль, иначе runpy предупредит о двойном импорте
    monkeypatch.delitem(sys.modules, 'web_.web_watch', raising=False)
    monkeypatch.setattr(sys, 'argv', ['web_.web_watch', *argv])
    runpy.run_module('web_.web_watch', run_name='__main__')
    return capsys.readouterr().out


def test_cli_repeats_become_watches_and_steps(monkeypatch, capsys, cli):
    """`--watch`/`--step` по повторам; шаг из CLI — подпись равна коду; вывод — JSON живым текстом."""
    out = _run_cli(monkeypatch, capsys, 'https://p/x',
                   '--watch', '#a', '--watch', '.b', '--step', 'go();')

    assert cli['url'] == 'https://p/x' and cli['steps_seen'] == 1
    # `init` пустой → None, а не пустой словарь (оболочка ждёт автопоиск при None)
    assert cli['init'] is None
    assert json.loads(out) == {'ok': True, 'why': 'правило display:grid перебивает'}


def test_cli_init_two_parts(monkeypatch, capsys, cli):
    """"файл|имя" без аргумента — два ключа, `argument` отсутствует."""
    _run_cli(monkeypatch, capsys, 'https://p', '--watch', '#a',
             '--init', 'page.mjs|initPage')

    assert cli['init'] == {'file': 'page.mjs', 'name': 'initPage'}


def test_cli_init_argument_keeps_pipes(monkeypatch, capsys, cli):
    """Третий сегмент не режется дальше: аргумент сам может несть `|`."""
    _run_cli(monkeypatch, capsys, 'https://p', '--watch', '#a',
             '--init', 'page.mjs|init|env=stage|fast')

    assert cli['init'] == {'file': 'page.mjs', 'name': 'init', 'argument': 'env=stage|fast'}


def test_cli_watch_is_required(monkeypatch, capsys, cli):
    """Без `--watch` следить не за чем — CLI обязан отказать, а не гнать пустой корпус."""
    with pytest.raises(SystemExit) as e:
        _run_cli(monkeypatch, capsys, 'https://p')

    assert e.value.code != 0 and cli == {}


@pytest.mark.xfail(strict=True, raises=IndexError,
                   reason='BUG: `--init` без разделителя (`a`) разбирается в '
                          '`__main__` без проверки длины: parts[1] — IndexError '
                          'вместо внятного отказа argparse')
def test_cli_init_single_token_rejects_cleanly(monkeypatch, capsys, cli):
    """Одно слово без `|` — опечатка, ждём SystemExit с подсказкой, а не трейсбек."""
    _run_cli(monkeypatch, capsys, 'https://p', '--watch', '#a', '--init', 'page.mjs')
