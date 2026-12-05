"""Проверки `code_impact`: слои и порядок, границы слова, разбор по функциям."""
import textwrap

from code_.code_impact import code_impact, code_impact_functions


def test_layers_in_fixed_order_within_file_and_line(tmp_path):
    (tmp_path / 'src').mkdir()
    _file(tmp_path / 'src', 'mod.py', "photo_batch = 1\nsend_photo_batch(2)\nphoto_batch_run()\n")
    (tmp_path / 'web').mkdir()
    _file(tmp_path / 'web', 'page.html', '<b>photo_batch</b>\n')
    _file(tmp_path / 'web', 'app.js', 'const x = photo_batch;\n')
    (tmp_path / 'tests').mkdir()
    _file(tmp_path / 'tests', 'test_a.py', 'def test_x():\n    return photo_batch\n')
    (tmp_path / 'docs').mkdir()
    _file(tmp_path / 'docs', 'readme.md', 'photo_batch is here.\n')

    hits = code_impact('photo_batch', tmp_path)

    # границы слова: send_photo_batch и photo_batch_run — другие имена.
    assert [one['layer'] for one in hits] == ['код', 'разметка', 'разметка', 'тесты', 'док']
    assert [one['text'] for one in hits if one['layer'] == 'код'] == ['photo_batch = 1']


def test_paths_relative_comment_lines_counted_and_text_clean(tmp_path):
    _file(tmp_path, 'mod.py', "value = photo_batch\n\n# про photo_batch словом\n")
    _file(tmp_path, 'long.py', 'x = photo_batch + ' + '1 + ' * 40 + '1\n')

    hits = code_impact('photo_batch', tmp_path)

    assert [(one['file'], one['line']) for one in hits] == [('long.py', 1), ('mod.py', 1),
                                                           ('mod.py', 3)]
    assert hits[1]['text'] == 'value = photo_batch'      # строка снята в нитку
    assert hits[2]['text'].startswith('# про photo_batch')  # комментарий — тоже место
    assert len(hits[0]['text']) == 160                      # длинная строка обрезана


def test_undecodable_file_silent_and_empty_root_empty(tmp_path):
    (tmp_path / 'bin.py').write_bytes(b'\xff\xfe\x00name_q\x80')

    assert code_impact('name_q', tmp_path) == []
    assert code_impact('name_q', tmp_path / 'nowhere') == []


def test_functions_skips_module_level_and_repeats_nested(tmp_path):
    _file(tmp_path, 'f.py', """
        CONST = 'name_x'


        def solo():
            return 1


        def outer():
            def inner():
                return name_x
            return inner
    """)
    (tmp_path / 'broken.py').write_text('def (:\n', encoding='utf-8')

    found = code_impact_functions('name_x', tmp_path)

    # тело вложенной функции входит и в неё, и во внешнюю — обе на месте.
    assert [(one['file'], one['func'], one['line']) for one in found] == [
        ('f.py', 'outer', 8), ('f.py', 'inner', 9)]


def test_functions_looks_only_at_python(tmp_path):
    _file(tmp_path, 'web.js', 'function go() {\n    return name_x;\n}\n')

    assert code_impact_functions('name_x', tmp_path) == []


# ── детали реализации ──

def _file(root, name: str, code: str) -> None:
    (root / name).write_text(textwrap.dedent(code).lstrip(), encoding='utf-8')
