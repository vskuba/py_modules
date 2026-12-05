"""Тесты `css_check`: поломка разбора названа по месту, целый файл не тронут (офлайн, CSS в tmp_path).

Проверяем разбор как таковой: один проход по строкам, комментариям и скобкам. Файлы
пишутся только в `tmp_path`, сети/подпроцессов нет; CLI прогоняется `runpy`-ом на тех же
файлах. Отдельным блоком — грабли из `docs/css_check.md`: порядок сил (комментарий >
строка > скобки) и намеренно прощаема незакрытая строка.
"""
import runpy
import sys

import pytest

from css_.css_check import CSS_CHECK_CHUNK, css_check, css_check_tree


def _css(tmp_path, name: str, text: str):
    """`.css` в tmp_path; переносы пишются как есть (`newline=''` — иначе CRLF сдохнет)."""
    path = tmp_path / name
    path.write_text(text, encoding='utf-8', newline='')
    return path


# ————— целый файл: проверку обязан молчать —————

def test_whole_file_is_intact_and_rules_counted(tmp_path):
    """Целый CSS: `intact`, пустые `what`/`where`/`chunk`, посчитанные правила."""
    path = _css(tmp_path, 'a.css', '.a { color: red; }\n\n.b { top: 0; }\n')

    assert css_check(path) == {'intact': True, 'what': '', 'where': '', 'chunk': '',
                               'rules': 2}


def test_path_accepts_str_as_well_as_path_object(tmp_path):
    """Путь строкой и тот же путь `Path`-ом — один и тот же ответ (обёртка `Path` внутри)."""
    path = _css(tmp_path, 'b.css', '.a { color: red; } }')

    assert css_check(str(path)) == css_check(path)
    assert css_check(str(path))['where'] == f'{path}:1'


def test_empty_file_is_intact_with_zero_rules(tmp_path):
    """Пустой файл — целых: пустота не поломка разбора, и врать про неё не надо."""
    assert css_check(_css(tmp_path, 'e.css', ''))['intact'] is True
    assert css_check(_css(tmp_path, 'e.css', ''))['rules'] == 0


def test_braces_inside_comments_and_strings_do_not_spook(tmp_path):
    """`}` в комментарии и в строке — не скобки: файл цел, правило одно."""
    text = '.a { /* закрываю } здесь */ content: "}"; color: red; }\n'

    answer = css_check(_css(tmp_path, 'ok.css', text))
    assert answer['intact'] is True and answer['rules'] == 1


# ————— комментарий —————

def test_unclosed_comment_is_named_with_line_and_chunk(tmp_path):
    """Незакрытый `/*` съедает хвост: названа поломка, строка и строка исходника."""
    path = _css(tmp_path, 'c.css', '.a { color: red; }\n/* note\n.b { top: 0; }\n')

    answer = css_check(path)
    assert answer['intact'] is False
    assert answer['what'].startswith('комментарий не закрыт')
    assert answer['where'] == f'{path}:2'
    assert answer['chunk'] == '/* note'


def test_multiline_and_empty_comments_are_valid(tmp_path):
    """Многострочный комментарий и пустой `/**/` — норм; вложенность комментариев не мнится."""
    text = '/* а\n   б\n*/\n.a { /**/ color: red; }\n'

    assert css_check(_css(tmp_path, 'm.css', text))['intact'] is True


def test_comment_that_looks_nested_ends_at_first_close(tmp_path):
    """Комментарии не вложены: `/* /* */` закрыт, хвост после него — код."""
    closed = css_check(_css(tmp_path, 'n1.css', '.a { /* /* */ color: red; }\n'))
    assert closed['intact'] is True and closed['rules'] == 1

    # а тот же приём в строке ниже — уже открытый комментарий: он и находится
    over = css_check(_css(tmp_path, 'n2.css', '.a { /* /*\n color: red; }\n'))
    assert over['what'].startswith('комментарий не закрыт')


def test_stray_close_is_reported_and_located(tmp_path):
    """Лишний `*/` — хвост комментария читается кодом; найдено место, где он стоит."""
    path = _css(tmp_path, 's.css', '.a { color: red; } /* note */ */\n')

    answer = css_check(path)
    assert answer['intact'] is False
    assert answer['what'].startswith('«*/» без начала')
    assert answer['where'] == f'{path}:1'


def test_measured_case_comment_ran_over_its_line(tmp_path):
    """Случай из `docs/css_check.md`: второй `*/` в тексте комментария — вот он, на 2-й строке."""
    path = _css(tmp_path, 'grid.css',
                '/* правка в нём меняет все панели экосистемы. */\n'
                '   ⚠ Потолка ширины нет: сетка городов добирает колонки по месту. */\n'
                '.data-page { width: 100%; padding: 24px 20px; }\n')

    answer = css_check(path)
    assert answer['intact'] is False and answer['what'].startswith('«*/» без начала')
    assert answer['where'] == f'{path}:2'
    assert answer['chunk'].startswith('⚠')
    # ⚠ `rules` — счёт открывающих скобок, а не того, что выжил у браузера.
    assert answer['rules'] == 1


# ————— строки и комментарии одним проходом (docs §4) —————

def test_comment_marker_inside_string_is_not_a_comment(tmp_path):
    """`content: "/*"` — валидная строка: комментарий не открывается, файл цел."""
    answer = css_check(_css(tmp_path, 'q1.css', '.a { content: "/*"; color: red; }\n'))
    assert answer['intact'] is True and answer['rules'] == 1


def test_quote_inside_comment_is_not_a_string(tmp_path):
    """`/* "незакрытая */` — валидный комментарий: кавычка внутри строкой не считается."""
    answer = css_check(_css(tmp_path, 'q2.css', '.a { /* "незакрытая */ color: red; }\n'))
    assert answer['intact'] is True and answer['rules'] == 1


def test_brace_inside_string_does_not_open_or_close_a_block(tmp_path):
    """Строка сильнее скобок: `content: "}"` блок не закрывает, `content: "{"` не открывает."""
    close = css_check(_css(tmp_path, 'q3.css', '.a { content: "}"; color: red; }\n'))
    assert close['intact'] is True and close['rules'] == 1

    opening = css_check(_css(tmp_path, 'q4.css', '.a { content: "{"; color: red; }\n'))
    assert opening['intact'] is True and opening['rules'] == 1


def test_escaped_quote_does_not_end_the_string(tmp_path):
    """Экранированная кавычка строку не закрывает: `"}"` внутри строки остаётся текстом."""
    answer = css_check(_css(tmp_path, 'q5.css', '.a { content: "\\"}"; color: red; }\n'))
    assert answer['intact'] is True and answer['rules'] == 1


def test_quoted_url_with_comment_marker_is_valid(tmp_path):
    """`url("http://x/*y")` — строка: маркер комментария внутри неё комментарием не является."""
    assert css_check(_css(tmp_path, 'q6.css',
                         '.a { background: url("http://x/*y"); color: red; }\n'))['intact'] is True


@pytest.mark.xfail(strict=True, reason='BUG: маркеры комментария внутри НЕкавычного url() '
                                       'читаются как код: по CSS Syntax (consume a url token) '
                                       'url-token глотает всё до `)`, и `/*` там комментарием '
                                       'не является — браузер не теряет ни одного правила')
def test_unquoted_url_with_star_slash_is_still_valid(tmp_path):
    """`url(http://x/*y)` — валидный url-token; проверка на нём молчать не должна (см. reason)."""
    assert css_check(_css(tmp_path, 'u.css',
                         '.a { background: url(http://x/*y); color: red; }\n'))['intact'] is True


# ————— намеренно прощаема: незакрытая строка (docs §5) —————

def test_unclosed_string_is_not_a_file_breakage(tmp_path):
    """Забытая кавычка стоит одного правила, не всего хвоста: файл остаётся целым."""
    answer = css_check(_css(tmp_path, 'u1.css', '.a { content: "abc\n}\n.b { top: 0; }\n'))
    assert answer['intact'] is True and answer['rules'] == 2


def test_unclosed_string_does_not_swallow_next_line(tmp_path):
    """Строка обрывается на переносе: следующая строка разбирается как код — лишняя `}` видна."""
    answer = css_check(_css(tmp_path, 'u2.css', '.a { content: "abc\n}\n}\n'))
    assert answer['intact'] is False and answer['what'].startswith('лишняя «}»')


# ————— скобки —————

def test_extra_closing_brace_is_located(tmp_path):
    """Лишняя `}` — блок закрыт дважды; названы строка и сама строка исходника."""
    path = _css(tmp_path, 'x1.css', '.a { color: red; }\n\n.b { top: 0; }\n\n.x { y } }\n')

    answer = css_check(path)
    assert answer['intact'] is False and answer['what'].startswith('лишняя «}»')
    assert answer['where'] == f'{path}:5' and answer['chunk'] == '.x { y } }'


def test_unclosed_brace_points_at_the_still_open_one(tmp_path):
    """Незакрытая `{`: названо число и место самой внешней из открытых, а не конца файла."""
    path = _css(tmp_path, 'x2.css', '.a {\n\n.b {\ncolor: red;\n')

    answer = css_check(path)
    assert answer['intact'] is False
    assert answer['what'].startswith('«{» не закрыта (2 шт.)')
    assert answer['where'] == f'{path}:1' and answer['chunk'] == '.a {'


def test_balanced_nested_at_rule_is_intact(tmp_path):
    """`@media` с вложенным правилом — целая конструкция; правил два (счёт по `{`)."""
    answer = css_check(_css(tmp_path, 'x3.css',
                            '@media (min-width: 700px) {\n  .a { color: red }\n}\n'))
    assert answer['intact'] is True and answer['rules'] == 2


def test_unclosed_brace_after_balanced_block_is_found(tmp_path):
    """Всё закрыто, кроме последней скобки: глубина считается по фактическим блокам."""
    answer = css_check(_css(tmp_path, 'x4.css', '.a { color: red; }\n.b { top: 0;\n'))
    assert answer['intact'] is False and answer['what'].startswith('«{» не закрыта (1 шт.)')


# ————— where/chunk: как именно названо место —————

def test_windows_line_endings_count_lines_right(tmp_path):
    """CRLF: переносы сворачиваются при чтении, но номер строки остаётся верным."""
    path = tmp_path / 'crlf.css'
    path.write_bytes('.a { color: red; }\r\n\r\n.b { top: 0; }\r\n\r\n.x { y } }\r\n'.encode())

    answer = css_check(path)
    assert answer['where'] == f'{path}:5'
    assert answer['chunk'] == '.x { y } }'          # \r в хвосте строки срезан


def test_chunk_of_minified_file_is_cut_to_limit(tmp_path):
    """Минифицированный файл: вся простыня лежит одной строкой — в вывод берётся её начало."""
    line = '.a{' + 'b:c;' * 200 + '} }'
    answer = css_check(_css(tmp_path, 'min.css', line))

    assert answer['intact'] is False
    assert answer['chunk'] == line[:CSS_CHECK_CHUNK]
    assert len(answer['chunk']) == CSS_CHECK_CHUNK


def test_undecodable_bytes_do_not_break_the_check(tmp_path):
    """Байты не UTF-8 читаются с заменой: проверка отвечает как обычно, не падая."""
    path = tmp_path / 'bin.css'
    path.write_bytes(b'.a { color: red; } \xff\xfe\n')

    answer = css_check(path)
    assert answer['intact'] is True and answer['rules'] == 1


# ————— обход дерева —————

def test_tree_reports_only_broken_files(tmp_path):
    """Из дерева возвращаются сломанные; целые в ответ не попадают вовсе."""
    good = _css(tmp_path, 'good.css', '.a { color: red; }\n')
    bad = _css(tmp_path, 'bad.css', '.a { color: red; } }\n')

    answers = css_check_tree(tmp_path)

    assert [one['where'] for one in answers] == [f'{bad}:1']
    assert all(not one['intact'] for one in answers)
    assert css_check(good)['intact'] is True


def test_tree_recurses_and_returns_sorted_order(tmp_path):
    """Вложенные каталоги обойдены, порядок ответов — порядок путей (детерминированно)."""
    (tmp_path / 'deep' / 'nested').mkdir(parents=True)
    _css(tmp_path / 'deep' / 'nested', 'z.css', '/* не закрыт\n')
    _css(tmp_path, 'a.css', '.a { color: red; } */\n')

    answers = css_check_tree(tmp_path)

    assert [one['what'].split(' — ')[0] for one in answers] == \
        ['«*/» без начала', 'комментарий не закрыт']
    assert [one['where'].split(':')[-1] for one in answers] == ['1', '1']


def test_tree_pattern_narrows_what_is_checked(tmp_path):
    """`pattern` сужает обход: чужая статика в ответ не лезет, своя — лезет."""
    _css(tmp_path, 'app.css', '.a { color: red; }\n')
    (tmp_path / 'vendor').mkdir()
    _css(tmp_path / 'vendor', 'lib.less', '.v { top: 0; } }\n')

    assert css_check_tree(tmp_path) == []                       # *.css — все целы
    assert len(css_check_tree(tmp_path, pattern='*.less')) == 1


def test_tree_of_whole_tree_is_empty(tmp_path):
    """Дерево целых файлов — пустой список: «всё чисто» обязано быть отличимо от ошибки."""
    _css(tmp_path, 'one.css', '.a { color: red; }\n')
    (tmp_path / 'sub').mkdir()
    _css(tmp_path / 'sub', 'two.css', '@media print { .b { top: 0 } }\n')

    assert css_check_tree(tmp_path) == []


# ————— CLI: python -m css_.css_check —————

def _cli(monkeypatch, capsys, argv):
    """Прогон модуля как обёртка проекта: заново с `run_name='__main__'`, аргументы — свои."""
    sys.modules.pop('css_.css_check', None)
    monkeypatch.setattr(sys, 'argv', ['css_check', *argv])
    runpy.run_module('css_.css_check', run_name='__main__')
    return capsys.readouterr().out


def test_cli_whole_file_names_rule_count(monkeypatch, capsys, tmp_path):
    """Целый файл: «цел» и число правил — по нему судят, не сжёг ли его сборщик."""
    out = _cli(monkeypatch, capsys, [str(_css(tmp_path, 'a.css', '.a { color: red; }\n.b { top: 0; }\n'))])

    assert 'цел' in out and 'правил: 2' in out


def test_cli_broken_file_prints_place_and_line(monkeypatch, capsys, tmp_path):
    """Сломанный файл: в выводе путь со строкой, название поломки и сама строка."""
    path = _css(tmp_path, 'b.css', '.a { color: red; }\n\n.x { y } }\n')

    out = _cli(monkeypatch, capsys, [str(path)])

    assert f'✗ {path}:3' in out and 'лишняя «}»' in out and '.x { y } }' in out


def test_cli_directory_sums_up_broken_files(monkeypatch, capsys, tmp_path):
    """Каталог: перечислены сломанные и названо их число — на нём стоит пайплайн."""
    _css(tmp_path, 'ok.css', '.a { color: red; }\n')
    path = _css(tmp_path, 'no.css', '/* не закрыт\n')

    out = _cli(monkeypatch, capsys, [str(tmp_path)])

    assert f'✗ {path}:1' in out and 'сломано файлов: 1' in out


def test_cli_directory_all_whole_says_so(monkeypatch, capsys, tmp_path):
    """Ни одной поломки в дереве — явное «все CSS целы», а не молчание с нулём строк."""
    _css(tmp_path, 'ok.css', '.a { color: red; }\n')

    assert 'все CSS целы' in _cli(monkeypatch, capsys, [str(tmp_path)])
