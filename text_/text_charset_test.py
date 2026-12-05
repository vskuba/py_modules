"""Тесты `text_charset`: судит роль файла, а не любой байт выше 0x7F — офлайн, на tmp_path.

Дерево файлов строится в `tmp_path`, живой репозиторий не сканируется:
проверяются правила из заголовка модуля — какие буквы в каком файле нарушение,
маски (docstring, SQL-литералы, код в markdown), пропуска (вендор, подмодули).
"""
import pytest

from text_.text_charset import text_charset

CJK = '\u6f22'          # обычный иероглиф CJK (U+6F22)


def _write(root, name, text):
    (root / name).parent.mkdir(parents=True, exist_ok=True)
    (root / name).write_text(text, encoding='utf-8')


def _kinds(findings):
    return sorted(f['kind'] for f in findings)


# ————— .py: строки судом, комментарии и докстринги — только иероглифами —————

def test_text_charset_py_flags_cyrillic_string_outside_docstring(tmp_path):
    """Кириллица в `raise` — нарушение; та же кириллица в докстринге — норма."""
    _write(tmp_path, 'm.py', '"""Документ — по-русски, это норма."""\n'
                            "raise ValueError('нет данных')\n")
    hits = text_charset(str(tmp_path))
    assert _kinds(hits) == ['cyrillic-string']
    assert hits[0]['line'] == 2 and 'нет данн' in hits[0]['snippet']


def test_text_charset_py_cyrillic_in_docstring_and_comment_is_norm(tmp_path):
    """Комментарии и docstring — русские: ни одной находки в чистом файле."""
    _write(tmp_path, 'm.py', '"""Документ — как люди."""\n'
                             '# комментарий тоже по-русски\n'
                             "x = 'plain english'\n")
    assert text_charset(str(tmp_path)) == []


def test_text_charset_py_cjk_in_docstring_and_comment_flagged(tmp_path):
    f"""Иероглиф — след и в докстринге, и в комментарии: {CJK} найдена в обоих."""
    _write(tmp_path, 'm.py', f'"""Документ {CJK} приехал."""\n'
                             "x = 'ok'\n"
                             f"# заметка {CJK}\n")
    hits = [h for h in text_charset(str(tmp_path)) if h['kind'] == 'cjk']
    assert sorted(h['line'] for h in hits) == [1, 3]


def test_text_charset_py_letter_class_literal_is_not_a_finding(tmp_path):
    """Строка-класс букв (диапазоны регулярки) — определение, а не текст до глаз."""
    _write(tmp_path, 'm.py', f"RE = '[\u3040-\u30ff{CJK}]'\n")
    assert text_charset(str(tmp_path)) == []


def test_text_charset_py_strings_ascii_false_keeps_only_cjk(tmp_path):
    """Проект с русским текстом: строки не судим, иероглифы — судим."""
    _write(tmp_path, 'm.py', f"x = 'Привет'\ny = 'see {CJK} here'\n")
    assert _kinds(text_charset(str(tmp_path))) == ['cjk', 'cyrillic-string']
    assert _kinds(text_charset(str(tmp_path), strings_ascii=False)) == ['cjk']


def test_text_charset_py_one_finding_per_literal(tmp_path):
    """Находка про строку, а не про букву: две кириллицы в одном литерале — одна запись."""
    _write(tmp_path, 'm.py', "x = 'один и два'\n")
    assert len([h for h in text_charset(str(tmp_path)) if h['kind'] == 'cyrillic-string']) == 1


def test_text_charset_py_syntax_error_silent(tmp_path):
    """Непарсящийся файл судит не этот модуль: молчание, а не крах."""
    _write(tmp_path, 'broken.py', 'def (:\n')
    assert text_charset(str(tmp_path)) == []


# ————— .html и типографика —————

def test_text_charset_html_flags_both_alphabets_by_line(tmp_path):
    """HTML судится целиком: кириллица и иероглиф находятся, строки верные."""
    _write(tmp_path, 'p.html', '<p>plain</p>\n<p>тест</p>\n<p>' + CJK + '</p>\n')
    hits = text_charset(str(tmp_path))
    assert {(h['line'], h['kind']) for h in hits} == {(2, 'cyrillic'), (3, 'cjk')}


def test_text_charset_typography_is_not_a_foreign_alphabet(tmp_path):
    """Тире, лапки, `°`, `×` — не язык: ни одной находки в английской прозе."""
    _write(tmp_path, 'p.html', '<p>Wait — “quoted” ° × done</p>\n')
    assert text_charset(str(tmp_path)) == []


# ————— .sql: синтаксис судится, данные нет —————

def test_text_charset_sql_cyrillic_in_string_or_comment_not_judged(tmp_path):
    """Кириллица в литерале и в комментарии SQL — данные, не чужой синтаксис."""
    _write(tmp_path, 'm.sql', "INSERT INTO t VALUES ('привет');\n-- комментарий\n")
    assert text_charset(str(tmp_path)) == []


def test_text_charset_sql_cyrillic_in_identifier_flagged(tmp_path):
    """Кириллица вне строк и комментариев — это имя таблицы: находка `cyrillic`."""
    _write(tmp_path, 'm.sql', 'INSERT INTO тб VALUES (1);\n')
    hits = text_charset(str(tmp_path))
    assert _kinds(hits) == ['cyrillic'] and hits[0]['line'] == 1


# ————— .md и плоские файлы: только иероглифы —————

def test_text_charset_md_cyrillic_ok_cjk_flagged(tmp_path):
    """Русская проза в markdown — норма; иероглиф в прозе — след вставки."""
    _write(tmp_path, 'r.md', f'Проза по-русски {CJK} нет.\n')
    assert _kinds(text_charset(str(tmp_path))) == ['cjk']


def test_text_charset_md_inline_code_masked(tmp_path):
    """`Код` в обратных кавычках — цитата: иероглиф в нём не нарушение."""
    _write(tmp_path, 'r.md', 'Проза `' + CJK + '` continue.\n')
    assert text_charset(str(tmp_path)) == []


def test_text_charset_flat_files_judge_cjk_only(tmp_path):
    """js/json/yml: кириллицу не судят, иероглиф — находка."""
    _write(tmp_path, 'a.js', 'var x = "тест";\n')
    _write(tmp_path, 'b.json', '{"k": "see ' + CJK + '"}\n')
    hits = text_charset(str(tmp_path))
    js_hits = [h for h in hits if h['file'].name == 'a.js']
    json_hits = [h for h in hits if h['file'].name == 'b.json']
    assert js_hits == [] and _kinds(json_hits) == ['cjk']


# ————— пропуска —————

def test_text_charset_skips_minified_and_binary(tmp_path):
    """Минифицированный вендор и бинарный файл: молча мимо, без краха."""
    _write(tmp_path, 'lib.min.js', 'var a = "' + CJK + '";\n')
    (tmp_path / 'blob.json').write_bytes(b'\xff\xfe\x00\x01')
    assert text_charset(str(tmp_path)) == []


def test_text_charset_skips_submodules_and_node_modules(tmp_path):
    """Подмодуль из `.gitmodules` и `node_modules` — чужой код, свой суд у себя."""
    _write(tmp_path, '.gitmodules', '[submodule "v"]\n\tpath = vendor_things\n')
    _write(tmp_path, 'vendor_things/a.py', 's = "see ' + CJK + ' ok"\n')
    _write(tmp_path, 'node_modules/b.json', '{"x": "' + CJK + '"}\n')
    _write(tmp_path, 'app.py', 's = "see ' + CJK + ' ok"\n')
    hits = text_charset(str(tmp_path))
    assert [h['file'].name for h in hits] == ['app.py']


# ————— найденные баги: колонка и файлы без перевода строки —————

@pytest.mark.xfail(strict=True,
                   reason='BUG: `_raw` пересчитывает колонку по `break_points[line-1]` — на строку '
                          'не туда: у всякой находки в html/sql/md/flat колонка отрицательная')
def test_text_charset_raw_column_points_at_the_letter(tmp_path):
    """Колонка находки в HTML — позиция знака в строке, а не мусор."""
    _write(tmp_path, 'p.html', '<p>plain</p>\n<p>тест</p>\n')
    [hit] = text_charset(str(tmp_path))
    assert hit['line'] == 2 and hit['col'] == 3


@pytest.mark.xfail(strict=True,
                   reason='BUG: файл целиком без перевода строки рубит `_raw` — `break_points` '
                          'пуст, а `break_points[line-1]` берётся безусловно: IndexError')
def test_text_charset_single_line_file_without_newline(tmp_path):
    """Однострочный html без `\n` судится наравне: список находок, не крах."""
    _write(tmp_path, 'one.html', '<p>' + CJK + ' ok</p>')
    assert isinstance(text_charset(str(tmp_path)), list)
