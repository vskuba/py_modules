"""Тесты tests_guard: сторож видит код, но не объяснения — без сети.

Тут сплошное AST и регулярки, живых файлов репозитория не читаем: образцы — либо
функции этого файла (на них inspect работает), либо файлы в tmp_path.
"""
import pytest

import tests_.tests_guard as guard


# ————— код без объяснений —————


def test_code_keeps_literals_and_drops_docstring_and_comments():
    """Буквы кода и строк остаются; то, что написано про код, — исчезает."""
    out = guard.tests_guard_code(_sample_worker)

    assert 'поясняется' not in out          # доктринг
    assert 'подписан' not in out            # комментарий
    assert 'helper()' in out                # строковая литерала — часть кода
    assert '_called_for_real' in out        # тело на месте


def test_code_strips_docstrings_at_every_level(tmp_path):
    """Модуль, класс, метод: пустой документированный корпус вычищается на любой глубине."""
    path = tmp_path / 'sample.py'
    path.write_text(
        '"""Пояснение назначения на уровне модуля."""\n'
        '\n'
        '\n'
        'class C:\n'
        '    """Пояснение устройства класса."""\n'
        '\n'
        '    def m(self):\n'
        '        """Пояснение контракта метода."""\n'
        '        return MARKER_VALUE\n',
        encoding='utf-8',
    )

    out = guard.tests_guard_code(path)

    assert 'Пояснение' not in out
    assert 'MARKER_VALUE' in out


def test_code_target_can_be_whole_module():
    """Модуль целиком — тоже цель: доктринг модуля снят, код на месте."""
    out = guard.tests_guard_code(guard)

    assert 'Сторож приёма' not in out
    assert 'def tests_guard_text' in out


def test_code_raises_when_path_missing(tmp_path):
    with pytest.raises(ValueError, match='файла нет'):
        guard.tests_guard_code(tmp_path / 'nope' / 'gone.py')


def test_code_raises_when_source_unreadable():
    """У встроенной функции исходника нет — честный ValueError, а не traceback inspect."""
    with pytest.raises(ValueError, match='не читается'):
        guard.tests_guard_code(len)


# ————— вызовы —————


def test_calls_sees_only_real_calls():
    """Упомянутое в комментарии, строке или доктринге — не вызов; считается только обход AST."""
    assert guard.tests_guard_calls(_sample_worker) == {'_called_for_real'}


def test_calls_includes_attribute_paths(tmp_path):
    """Точечные цепочки — отдельное имя вызова: obj.bar это obj.bar, не bar."""
    path = tmp_path / 'calls.py'
    path.write_text(
        'import os\n'
        '\n'
        'foo()\n'
        'obj.bar()\n'
        'os.path.join("a", "b")\n'
        'mention_without_call\n',
        encoding='utf-8',
    )

    assert guard.tests_guard_calls(path) == {'foo', 'obj.bar', 'os.path.join'}


def test_declared_but_not_called_is_invisible_to_calls(tmp_path):
    """тестовый случай из доктринга: имя объявлено рядом и в тексте есть, а в вызовах его нет."""
    path = tmp_path / 'subscribe.py'
    path.write_text(
        'def _telegram_notify_login():\n'
        '    return None\n'
        '\n'
        '\n'
        'def subscribe():\n'
        '    # подписка на _telegram_notify_login убрана, пояснение здесь\n'
        '    return None\n',
        encoding='utf-8',
    )

    code = guard.tests_guard_code(path)
    calls = guard.tests_guard_calls(path)

    assert '_telegram_notify_login' in code      # честно: объявление рядом есть
    assert '_telegram_notify_login' not in calls  # правильно: в вызовах его нет


# ————— аргументы вызова —————


def test_kwargs_captures_call_style_across_two_calls(tmp_path):
    """mail=True и initiative=build(...) из разных вызовов одного имени — один ответ."""
    path = tmp_path / 'notify.py'
    path.write_text(
        'send(1, 2)          # позиционные аргументы не аргументы вызова\n'
        'send(mail=True)\n'
        'send(initiative=build("x"))\n'
        'send(**splat)       # kw.arg=None — не именованный аргумент\n',
        encoding='utf-8',
    )

    # текст значения — через ast.unparse, он нормализует кавычки литерала
    assert guard.tests_guard_kwargs(path) == {'send': {'mail': 'True', 'initiative': "build('x')"}}


def test_kwargs_narrows_by_call_name(tmp_path):
    """call='send' — только send; имени нет — пустой ответ, не ошибка."""
    path = tmp_path / 'notify2.py'
    path.write_text('send(mail=True)\nother(flag=False)\n', encoding='utf-8')

    assert guard.tests_guard_kwargs(path, 'send') == {'send': {'mail': 'True'}}
    assert guard.tests_guard_kwargs(path, 'absent') == {}


# ————— не-python текст —————


def test_text_drops_sql_and_shell_comments():
    """`--` и `#` с начала строки — комментарии SQL и shell; их в стороже нет."""
    out = guard.tests_guard_text('SELECT id\n-- пояснение\n# хеш-комментарий\nFROM t\n')

    assert 'пояснение' not in out
    assert 'хеш-комментарий' not in out
    assert 'SELECT id' in out and 'FROM t' in out


def test_text_drops_block_and_html_comments():
    """/* */ из CSS и <!-- --> из разметки свернуты в пробел, код вокруг цел."""
    out = guard.tests_guard_text('a /* why */ b <!-- hidden --> c')

    assert 'why' not in out and 'hidden' not in out
    assert 'a' in out and 'b' in out and 'c' in out


def test_text_keeps_hash_inside_line():
    """# посреди строки — css-цвет или якорь разметки, не комментарий: остаётся."""
    out = guard.tests_guard_text('color: #fff;\nurl = "page#anchor"\n')

    assert '#fff' in out and '#anchor' in out


def test_text_double_slash_respects_protocol_and_division():
    """`//` комментарий, но не https:// и не a//b: сторож смотрит, что стоит перед слэшами."""
    out = guard.tests_guard_text('url = "https://example.com"\nx = b // comment\ny = a//b\n')

    assert 'comment' not in out
    assert 'https://example.com' in out
    assert 'a//b' in out


# ————— найденные расхождения —————


@pytest.mark.xfail(strict=True, reason='BUG: доктринг обещает ValueError и на «не разбирается», '
                                       'а из tests_guard_code наружу уходит SyntaxError')
def test_code_raises_value_error_on_unparsable_source(tmp_path):
    path = tmp_path / 'broken.py'
    path.write_text('def (:\n', encoding='utf-8')

    with pytest.raises(ValueError):
        guard.tests_guard_code(path)


@pytest.mark.xfail(strict=True, reason='BUG: доктринг обещает снимать `--` (ограничение «с начала '
                                       'строки» в доктринге наложено только на `#`), а регулярка вычищает `--` лишь с начала строки')
def test_text_drops_sql_comment_inside_line():
    out = guard.tests_guard_text('SELECT id FROM t -- пояснение к запросу')

    assert 'пояснение' not in out


# ————— образцы целей —————


def _called_for_real():
    return None


def _sample_worker():
    """Здесь поясняется, что _declared_but_dead больше не вызывается."""
    # _declared_but_dead не подписан — см. историю
    'разыменовать "helper()" — это просто строка'
    return _called_for_real()
