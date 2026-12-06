"""Тесты `tool_typo`: следы неудачной правки — подмены букв, слипы, повторы, CJK — офлайн.

Каждый тест пишет свой маленький репозиторий в `tmp_path` и зовёт инструмент с этим
корнем: живой репозиторий не сканируется, сеть и соседние дерева не трогаются.
Проверяется механика без словаря — то, что обязано ловиться надёжно: смешение
алфавитов, шум из кода (код, URL, инлайн-литералы) и молчание на чистом тексте.
"""
import sys
import textwrap
from pathlib import Path

import pytest

import tool_.tool_typo as typo
from tool_.tool_typo import tool_typo, tool_typo_cyrillic, tool_typo_prose


# ————— смешение алфавитов —————

def test_swapped_letter_found_in_docstring(tmp_path):
    """`косинуc` с латинской `c` — глазами не видно, без словаря видно точно.

    Адрес докстринга — строка его владельца (`def`), а не строка внутри текста:
    так находка указывает на функцию, а не на произвольный перенос.
    """
    _file(tmp_path, 'a.py', '''
        def f():
            """Ставим косинуc в список."""
    ''')
    found = tool_typo(tmp_path)
    assert [(one['kind'], one['where'], one['line']) for one in found] == [('mixed', 'a.py', 1)]
    assert 'косинуc' in found[0]['word']
    assert found[0]['hint'] == 'подмена буквы или слипшиеся слова'


def test_glued_words_found_in_comment(tmp_path):
    """`вcwd` — кириллица при вставке слиплась с латиницей: один тэк, два алфавита."""
    _file(tmp_path, 'b.py', 'x = 1  # проверить вcwd\n')
    found = tool_typo(tmp_path)
    assert [one['word'] for one in found] == ['вcwd']
    assert found[0]['line'] == 1


def test_jargon_with_russian_ending_ignored(tmp_path):
    """`JOINы`, `switchать` — рабочий жаргон, не правка: примета обязана молчать."""
    _file(tmp_path, 'c.py', '''
        def f():
            """Пишем JOINы, потом switchать."""
    ''')
    assert tool_typo(tmp_path) == []


def test_clean_text_is_silent(tmp_path):
    """Нормальный русский текст с корректной латиницей в коде — ноль находок."""
    _file(tmp_path, 'd.py', '''
        def load(name: str) -> dict:
            """Читаем файл целиком, name — путь к нему."""
            return open(name).read()
    ''')
    assert tool_typo(tmp_path) == []


# ————— повтор слова подряд —————

def test_doubled_word_in_line_found(tmp_path):
    """`логи логи` в строке — след вставки; `where` — путь относительно корня."""
    _file(tmp_path, 'docs/x.md', 'Сначала собрать логи логи за ночь.\n')
    found = tool_typo(tmp_path)
    assert [(one['kind'], one['where'], one['word']) for one in found] == \
        [('doubled', 'docs/x.md', 'логи логи')]


def test_doubled_word_across_adjacent_lines_found(tmp_path):
    """Повтор на стыке соседних строк — тоже след правки (один перевод строка)."""
    _file(tmp_path, 'e.py', '''
        def f():
            """Раньше была сюита
            Сюита теперь главная."""
    ''')
    found = [one for one in tool_typo(tmp_path) if one['kind'] == 'doubled']
    assert len(found) == 1 and found[0]['line'] == 1      # адрес — строка `def`, владельца докстринга


def test_blank_line_between_repeat_is_normal(tmp_path):
    """Заголовок и первое слово абзаца через пустую строку — норма документа, не повтор."""
    _file(tmp_path, 'f.py', '''
        def f():
            """Когда есть сюита.

            Сюита проверяет дальше."""
    ''')
    assert tool_typo(tmp_path) == []


# ————— иероглифика и чужие вставки —————

def test_cjk_insert_found(tmp_path):
    """Канji в кириллической прозе — след вставки из чужого источника."""
    _file(tmp_path, 'g.py', '''
        def f():
            """Форма берёт данные 直 напрямую."""
    ''')
    found = [one for one in tool_typo(tmp_path) if one['kind'] == 'cjk']
    assert len(found) == 1 and '直' in found[0]['word']


def test_code_and_urls_ignored_every_way(tmp_path):
    """Фенс, инлайн-код и URL вычищаются до проверки: в них алфавиты смешаны законно."""
    _file(tmp_path, 'h.py', '''
        def f():
            """Текст без следов.

            ```bash
            echo "вwd склеен"
            ```

            См. `page.goto` и https://example.com/データ — там чужое.
            """
    ''')
    assert tool_typo(tmp_path) == []


def test_py_comment_scanned_but_url_inside_silent(tmp_path):
    """Комментарий — проза: подмена ловится; URL в нём — нет."""
    _file(tmp_path, 'i.py', 'x = 1  # здесь mixed вword\n')
    assert [one['word'] for one in tool_typo(tmp_path)] == ['вword']
    _file(tmp_path, 'j.py', 'y = 1  # см. https://site/данныеデータ — там ссылка\n')
    assert tool_typo(tmp_path)[-1]['kind'] == 'mixed'      # из i.py, j.py — молчит
    assert len(tool_typo(tmp_path)) == 1


# ————— html и js —————

def test_html_script_hidden_lines_kept(tmp_path):
    """JS в `<script>` — код, не проза; строки после блока не съезжают."""
    _file(tmp_path, 'page.html', '''
        <html>
        <script>
        const a = 'данные данные';
        </script>
        <p>&amp;текст текст тут</p>
        </html>
    ''')
    found = tool_typo(tmp_path)
    assert [(one['kind'], one['where'], one['line']) for one in found] == [('doubled', 'page.html', 5)]


def test_html_entity_unescaped_before_check(tmp_path):
    """Сущности разворачиваются: `&lt;` перестаёт быть текстом тега."""
    _file(tmp_path, 'e.html', '<p>Данные данные &lt;b&gt; тут</p>\n')
    found = tool_typo(tmp_path)
    assert [one['kind'] for one in found] == ['doubled']


def test_js_block_comment_scanned(tmp_path):
    """JSDoc — проза: повтор ловится, звёздочка-галочка в слово не входит."""
    _file(tmp_path, 'mod.mjs', '''
        /**
         * Готовим данные данные к отправке
         */
        const x = 1;
    ''')
    found = tool_typo(tmp_path)
    assert [(one['kind'], one['word'], one['line']) for one in found] == [('doubled', 'данные данные', 2)]


def test_js_string_never_becomes_comment(tmp_path):
    """`//` внутри литерала и адрес `https://` — не комментарии: строка молчит."""
    _file(tmp_path, 'a.js', '''
        const url = 'https://host/данные данные путь';  // просто комментарий
        console.log('смотреть // тут текст текст вmixed');
    ''')
    assert tool_typo(tmp_path) == []


def test_js_line_comment_after_balanced_quotes_scanned(tmp_path):
    """Хвост строки за закрытой кавычкой — комментарий: подмена в нём видна."""
    _file(tmp_path, 'b.js', "const x = call('data');  // ставим косинуc\n")
    assert [one['word'] for one in tool_typo(tmp_path)] == ['косинуc']


# ————— обход и проза —————

def test_broken_syntax_file_skipped(tmp_path):
    """Пир синтаксиса пропускается молча, соседний файл проверяется как обычно."""
    _file(tmp_path, 'bad.py', 'def broken(:\n    x = 1  # вword\n')
    _file(tmp_path, 'ok.py', 'y = 1  # вword\n')
    assert [(one['where'], one['line']) for one in tool_typo(tmp_path)] == [('ok.py', 1)]


def test_prose_lines_are_addressed(tmp_path):
    """--prose: `путь:строка\\tтекст`, пустые строки не выводятся."""
    _file(tmp_path, 'docs/a.md', 'Первая строка\n\nТретья строка\n')
    assert tool_typo_prose(tmp_path) == 'docs/a.md:1\tПервая строка\ndocs/a.md:3\tТретья строка'


# ————— режим `--cyrillic` —————

CYRILLIC_FILE = '''
    def полезная_функция(параметр):
        """Пусто."""
        значение = 1
        таблица = {'ключ': 1, 'другой': 2}
        v = таблица['ещё']
        u = таблица.get('ссылка')
        return значение


    class Класс:
        pass
'''


def test_cyrillic_names_and_keys_found(tmp_path):
    """Имена и ключи: каждое на своей строке и со своим объяснением, мусора нет."""
    _file(tmp_path, 'pkg/a.py', CYRILLIC_FILE)
    rows = {(one['word'], one['line']): one['hint'] for one in tool_typo_cyrillic(tmp_path)}
    assert set(rows) == {
        ('полезная_функция', 1), ('параметр', 1), ('значение', 3), ('таблица', 4),
        ('ключ', 4), ('другой', 4), ('ещё', 5), ('ссылка', 6), ('Класс', 10),
    }
    assert rows[('полезная_функция', 1)] == 'имя функции — по правилу только латиницей'
    assert rows[('параметр', 1)] == 'имя параметра — по правилу только латиницей'
    assert rows[('таблица', 4)] == 'имя переменной — по правилу только латиницей'
    assert rows[('ключ', 4)] == 'ключ словаря на кириллице'
    assert rows[('ещё', 5)] == 'ключ словаря на кириллице'
    assert rows[('ссылка', 6)] == 'ключ словаря на кириллице'
    assert rows[('Класс', 10)] == 'имя класса — по правилу только латиницей'


def test_cyrillic_mixed_name_found(tmp_path):
    """Латинское начало не спасает: `test_metadata_строкой` — кириллическое имя."""
    _file(tmp_path, 'b.py', 'def test_metadata_строкой():\n    pass\n')
    found = tool_typo_cyrillic(tmp_path)
    assert [(one['word'], one['hint']) for one in found] == \
        [('test_metadata_строкой', 'имя функции — по правилу только латиницей')]


def test_single_letter_translation_key_ok(tmp_path):
    """`{'а': 'a'}` — ключ-буква словаря переводов, не имя: правило её прощает."""
    _file(tmp_path, 'c.py', "TRANS = {'а': 'a', 'б': 'b', 'ё': 'e'}\n")
    assert tool_typo_cyrillic(tmp_path) == []


def test_key_allow_note_with_reason_suppresses(tmp_path):
    """Ссылка с причиной «ключ чужой» — не находка: владение названо."""
    _file(tmp_path, 'd.py',
         "link = row.get('ссылка')  # cyrillic-key: шаг extract чужого сценария\n"
         "v = row['путь']  # cyrillic-key: протокол на той стороне\n")
    assert tool_typo_cyrillic(tmp_path) == []


def test_key_allow_note_without_reason_still_finds(tmp_path):
    """Пометка без причины — «замолчи», а не владение: находка остаётся, hint называет причину."""
    _file(tmp_path, 'e.py', "link = row.get('путь')  # cyrillic-key:\n")
    found = tool_typo_cyrillic(tmp_path)
    assert [one['word'] for one in found] == ['путь']
    assert 'без причины' in found[0]['hint']


def test_note_above_dict_covers_whole_table(tmp_path):
    """Пометка над открытой скобкой одна — и весь словарь прощен; без неё ключи на своих строках."""
    _file(tmp_path, 'f.py', "# cyrillic-key: схема на той стороне\nTABLE = {\n    'альфа': 1,\n    'бета': 2,\n}\n")
    assert tool_typo_cyrillic(tmp_path) == []
    _file(tmp_path, 'g.py', "TABLE = {\n    'альфа': 1,\n    'бета': 2,\n}\n")
    assert [(one['word'], one['line']) for one in tool_typo_cyrillic(tmp_path)] == \
        [('альфа', 2), ('бета', 3)]          # ключи на своих строках, не на строке словаря


def test_cyrillic_broken_file_skipped(tmp_path):
    """Не разобралось — молча пропустили; соседний файл проверен как обычно."""
    _file(tmp_path, 'bad.py', 'def broken(:\n    ключ = 1\n')
    _file(tmp_path, 'ok.py', 'ключ = 1\n')
    assert [(one['where'], one['word']) for one in tool_typo_cyrillic(tmp_path)] == [('ok.py', 'ключ')]


def test_cyrillic_sorted_by_place_and_line(tmp_path):
    """Выдача стабильна: путь, затем строка — по ней сверяют прогон с прогоном."""
    _file(tmp_path, 'z.py', "x = row['бета']\n")
    _file(tmp_path, 'a.py', "x = row['альфа']\ny = 2  # просто\n")
    rows = tool_typo_cyrillic(tmp_path)
    assert [(one['where'], one['word']) for one in rows] == [('a.py', 'альфа'), ('z.py', 'бета')]


# ————— CLI —————

def test_cli_clean_reports_silence(monkeypatch, capsys):
    """Находок нет — тихая строка с напоминанием про --prose, код 0."""
    monkeypatch.setattr(typo, 'tool_typo', lambda root=None: [])
    monkeypatch.setattr(sys, 'argv', ['tool_typo'])
    assert typo.main() == 0
    assert 'механических следов правки нет' in capsys.readouterr().out


def test_cli_return_is_find_count_capped_at_125(monkeypatch, capsys):
    """Код выхода — число находок, но не больше 125 (exit code байтовый)."""
    rows = [{'kind': 'mixed', 'word': 'x', 'where': 'a.py', 'line': n, 'hint': 'h'}
            for n in range(200)]
    monkeypatch.setattr(typo, 'tool_typo', lambda root=None: rows)
    monkeypatch.setattr(sys, 'argv', ['tool_typo'])
    assert typo.main() == 125
    assert 'СЛИПШИЕСЯ СЛОВА — 200' in capsys.readouterr().out


def test_cli_kind_filter_selects_one_block(monkeypatch, capsys):
    """--kind doubled: печатается только повтор, счетчик — по оставшемуся."""
    rows = [{'kind': 'mixed', 'word': 'вword', 'where': 'a.py', 'line': 1, 'hint': 'h'},
            {'kind': 'doubled', 'word': 'логи логи', 'where': 'a.md', 'line': 2, 'hint': 'h'}]
    monkeypatch.setattr(typo, 'tool_typo', lambda root=None: rows)
    monkeypatch.setattr(sys, 'argv', ['tool_typo', '--kind', 'doubled'])
    assert typo.main() == 1
    out = capsys.readouterr().out
    assert 'СЛОВО ПОВТОРЕНО' in out and 'БУКВЫ ИЗ РАЗНЫХ' not in out


def test_cli_cyrillic_mode_counts_names(monkeypatch, capsys):
    """--cyrillic: заголовок со счетчиком и адрес каждой строки, код — число находок."""
    rows = [{'kind': 'cyrillic', 'word': 'ключ', 'where': 'a.py', 'line': 5,
             'hint': 'ключ словаря на кириллице'}]
    monkeypatch.setattr(typo, 'tool_typo_cyrillic', lambda root=None: rows)
    monkeypatch.setattr(sys, 'argv', ['tool_typo', '--cyrillic'])
    assert typo.main() == 1
    out = capsys.readouterr().out
    assert 'ИМЕНА И КЛЮЧИ НА КИРИЛЛИЦЕ — 1' in out
    assert 'a.py:5' in out and '«ключ»' in out


def test_cli_prose_mode_prints_lines(monkeypatch, capsys):
    """--prose: поток строк `путь:строка\\tтекст` без заголовков, код 0."""
    monkeypatch.setattr(typo, 'tool_typo_prose', lambda root=None: 'a.md:1\tтекст')
    monkeypatch.setattr(sys, 'argv', ['tool_typo', '--prose'])
    assert typo.main() == 0
    assert capsys.readouterr().out == 'a.md:1\tтекст\n'


# ── детали реализации ──

def _file(root: Path, rel: str, text: str) -> None:
    """Файл будущего репозитория в `tmp_path`; отступы дедентятся — корень чистый."""
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text.lstrip('\n')), encoding='utf-8')
