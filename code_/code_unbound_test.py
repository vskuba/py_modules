"""Тесты `code_unbound`: чтение локальной переменной до первого присваивания — офлайн, на фикстурах.

Инструмент судит по AST, поэтому всё проверяется на исходниках-образцах, которые
кладутся в `tmp_path`: сеть, git и живые проекты не нужны. Отдельными тестами —
обещания молчать (comprehension, лямбды, циклы, `global`) и одна находка на каждую
развилку (`_branchy`).
"""
import sys
import textwrap
from pathlib import Path

import pytest

from code_.code_unbound import CODE_UNBOUND_SKIP, code_unbound, main

# ————— основной разбор: порядок строк —————

def test_code_unbound_flags_read_before_bind(tmp_path):
    """Чтение локального имени выше его первого связывания — находка с обоими номерами."""
    got = _scan(tmp_path, '''
        def collect(p):
            refs = pick(seed)
            seed = p['seed']
            return refs
    ''')
    [row] = got
    assert (row['func'], row['name']) == ('collect', 'seed')
    assert (row['read'], row['bound']) == (3, 4)
    assert row['file'].endswith('mod.py')


def test_code_unbound_clean_order_is_silent(tmp_path):
    """Связал, потом прочитал — порядка не нарушено, находок нет."""
    assert _scan(tmp_path, '''
        def collect(p):
            seed = p['seed']
            return pick(seed)
    ''') == []


def test_code_unbound_params_bound_at_entry(tmp_path):
    """Параметры связаны входом в функцию: любое их чтение ниже `def` — не находка."""
    assert _scan(tmp_path, '''
        def f(a, /, b, *args, c=1, **kw):
            print(a, b, args, c, kw)
            b = 2
    ''') == []


def test_code_unbound_global_declared_is_silent(tmp_path):
    """`global` снимает локальность: имя не наше, порядок строк не судим."""
    assert _scan(tmp_path, '''
        seed = 0

        def f():
            global seed
            print(seed)
            seed = 1
    ''') == []


def test_code_unbound_binder_forms_count_as_bindings(tmp_path):
    """`for`/`with as`/`except as`/`import`/`:=`/`def` связывают имя — чтение ниже молчит."""
    assert _scan(tmp_path, '''
        def f(items, path):
            import json
            for i in items:
                print(i)
            with open(path) as fh:
                print(fh)
            try:
                pass
            except OSError as err:
                print(err)
            if (n := len(items)) > 2:
                print('big')
            print(n, json)

        def later():
            pass
        print(later)
    ''') == []


def test_code_unbound_match_as_binds(tmp_path):
    """`match ... as` связывает: чтение выше — находка, ниже — молчание."""
    assert _names(_scan(tmp_path, '''
        def f(cmd):
            print(target)
            match cmd:
                case [_, target]:
                    pass
    ''')) == ['target']
    assert _scan(tmp_path, '''
        def f(cmd):
            match cmd:
                case [_, target]:
                    pass
            print(target)
    ''') == []


def test_code_unbound_comprehension_has_own_scope(tmp_path):
    """Цели comprehension — не наши имена; чтения внутри — наши (comprehension та же строка)."""
    assert _scan(tmp_path, '''
        def f(rows):
            return {k: v for k, v in rows.items()}

        def g(rows):
            return [max(t.height for t in r) for r in rows]
    ''') == []
    assert _names(_scan(tmp_path, '''
        def f(items):
            m = [seed for x in items]
            seed = 1
    ''')) == ['seed']


def test_code_unbound_nested_def_and_lambda_run_later(tmp_path):
    """Вложенная функция и lambda читают ПОТОМ: снаружи молчим, внутри — свой порядок судим."""
    assert _scan(tmp_path, '''
        def f():
            g = lambda: seed

            def inner():
                return seed

            seed = 1
            return g, inner
    ''') == []
    [row] = _scan(tmp_path, '''
        def outer():
            seed = 1

            def inner():
                print(seed)
                seed = 2
    ''')
    assert (row['func'], row['name'], row['read'], row['bound']) == ('inner', 'seed', 6, 7)


def test_code_unbound_class_body_runs_now(tmp_path):
    """Тело класса исполняется сразу: чтение из него считается; присваивание в классе — не наше."""
    assert _names(_scan(tmp_path, '''
        def f():
            class C:
                v = seed
            seed = 1
    ''')) == ['seed']
    assert _scan(tmp_path, '''
        def f():
            class C:
                seed = 1
            print(seed)
    ''') == []


# ————— второй разбор: связывание в одной ветке (_branchy) —————

def test_code_unbound_one_branch_bind_read_after_flagged(tmp_path):
    """Связал в одной ветке, прочитал после развилки — находка с `bound` = 0 (связывания нет)."""
    [row] = _scan(tmp_path, '''
        def f(c):
            if c:
                x = 1
            print(x)
    ''')
    assert (row['name'], row['read'], row['bound']) == ('x', 5, 0)


def test_code_unbound_both_branches_or_early_exit_are_silent(tmp_path):
    """if/else связывает в обеих ветках, а ветка с `return` сюда не возвращается — молчим."""
    assert _scan(tmp_path, '''
        def f(c):
            if c:
                x = 1
            else:
                x = 2
            print(x)

        def g(c):
            if not c:
                return
            x = 1
            print(x)
    ''') == []


def test_code_unbound_inside_loop_stays_silent(tmp_path):
    """Тело цикла проходится со всеми связываниями сразу (документированный предел)."""
    assert _scan(tmp_path, '''
        def f(items):
            prev = None
            for x in items:
                print(prev)
                prev = x

        def g(items):
            for ok in items:
                if ok:
                    mark = 1
                print(mark)
    ''') == []


def test_code_unbound_while_walrus_and_while_true(tmp_path):
    """Морж в условии `while` действует и после цикла; из `while True` выходят через `break`."""
    assert _scan(tmp_path, '''
        def f(fp):
            while chunk := fp.read(8):
                print(chunk)
            print(chunk)

        def g(fp):
            while True:
                data = fp.read(1)
                break
            print(data)

        def h(c):
            if (m := c):
                pass
            print(m)
    ''') == []


def test_code_unbound_same_condition_binds_and_reads(tmp_path):
    """Связали под `ok`, читают под тем же `ok` — ветка уже отработала, молчим (_under)."""
    assert _scan(tmp_path, '''
        def f(ok, data):
            if ok:
                free = data
            value = free if ok else None
            print(value)
    ''') == []


def test_code_unbound_try_handler_sees_try_binds(tmp_path):
    """В `except` попадают с любого места `try` — связывания `try` обработчику отдаём нарочно."""
    assert _scan(tmp_path, '''
        def f(fp):
            try:
                data = fp.read()
                boom()
            except OSError:
                print(data)
    ''') == []


def test_code_unbound_two_functions_each_judged(tmp_path):
    """Каждая функция суда своя; порядок строк в одной не оправдывает другую."""
    got = _scan(tmp_path, '''
        def a():
            print(q)
            q = 1

        def b():
            print(z)
            z = 2
    ''')
    assert [(row['func'], row['name']) for row in got] == [('a', 'q'), ('b', 'z')]


# ————— обход дерева и CLI —————

def test_code_unbound_broken_file_reported_why(tmp_path):
    """Неразбираемый файл — строка с `why` и номером строки, а не падение прогона."""
    (tmp_path / 'bad.py').write_text('def (:\n', encoding='utf-8')
    [row] = code_unbound(tmp_path)
    assert row['file'].endswith('bad.py')
    assert 'не разбирается' in row['why'] and row['read'] == 1


def test_code_unbound_skips_vendor_dirs_and_skip_override(tmp_path):
    """`migrations` из умолчания не обходим; снятый `skip` возвращает каталог в разбор."""
    (tmp_path / 'migrations').mkdir()
    (tmp_path / 'migrations' / 'x.py').write_text('def f():\n    print(b)\n    b = 2\n',
                                                  encoding='utf-8')
    assert code_unbound(tmp_path) == []
    assert 'migrations' in CODE_UNBOUND_SKIP
    assert _names(code_unbound(tmp_path, skip=())) == ['b']


def test_code_unbound_cli_reports_and_exit_code(tmp_path, monkeypatch, capsys):
    """CLI: находка — печать с именем и счётчиком, код 1; чисто — 0 и без обвинений."""
    _scan(tmp_path, 'def f():\n    print(seed)\n    seed = 1\n')
    monkeypatch.setattr(sys, 'argv', ['code_unbound', str(tmp_path)])
    assert main() == 1
    out = capsys.readouterr().out
    assert 'seed' in out and 'имён до присваивания: 1' in out

    (tmp_path / 'mod.py').write_text('def f():\n    seed = 1\n    print(seed)\n',
                                     encoding='utf-8')
    assert main() == 0


# ————— найденные дефекты инструмента (сознательно красные) —————

@pytest.mark.xfail(strict=True, reason='BUG: дополненное присваивание считается только '
               'связыванием, а `total += 1` ещё и читает имя: первое вхождение `+=` до '
               'любого `=` даёт UnboundLocalError в прогоне, а инструмент молчит')
def test_code_unbound_augmented_first_read_flagged(tmp_path):
    """`total += 1` до первого `total = ...` — то же чтение до связывания, обязан ловиться."""
    assert _names(_scan(tmp_path, '''
        def f(items):
            total += 1
            total = 0
    ''')) == ['total']


@pytest.mark.skipif(sys.version_info < (3, 11), reason='except* — синтаксис 3.11+')
@pytest.mark.xfail(strict=True, reason='BUG: `ast.TryStar` (`except*`) не разобран в _branchy: '
               'чтение переменного имени внутри его собственного обработчика даётся как '
               'чтение до связывания (bound=0) — ложная тревога на рабочем коде')
def test_code_unbound_except_star_binder_not_flagged(tmp_path):
    """`except* OSError as eg:` связывает `eg` для своего тела: читать его там — законно."""
    assert _scan(tmp_path, '''
        def f(fp):
            try:
                pass
            except* OSError as eg:
                print(eg)
    ''') == []


# ————— детали —————

def _scan(tmp_path, code, name='mod.py'):
    """Положить код в файл и прогнать инструмент по нему; вернуть находки."""
    path = tmp_path / name
    path.write_text(textwrap.dedent(code), encoding='utf-8')
    return code_unbound(path)


def _names(found):
    return sorted(row['name'] for row in found if not row.get('why'))
