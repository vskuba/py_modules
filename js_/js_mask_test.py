"""Тесты гасителя JS-текста: шум выключен, позиции и переносы остались на месте."""
import textwrap

from js_.js_mask import js_mask_text


def test_strings_and_comments_are_blanked_but_positions_survive():
    """Строка и комментарий гасятся, длина текста та же, остальное читается как было."""
    text = textwrap.dedent('''
        const url = 'https://host/it.skip';   // it.skip('мёртвый', noop);
        const keep = "another .skip( case";
    ''')
    masked, comments = js_mask_text(text)

    assert len(masked) == len(text)
    assert masked.count('\n') == text.count('\n')
    assert '.skip' not in masked and 'https' not in masked
    assert 'const url' in masked and 'const keep' in masked
    assert [one['text'] for one in comments] == ["it.skip('мёртвый', noop);"]


def test_comment_marker_inside_a_string_is_not_a_comment():
    """`//` внутри строки комментарий не начинает: остаток строки остаётся кодом."""
    masked, comments = js_mask_text('const a = "https://x"; const b = 1; // хвост\n')

    assert 'const b = 1' in masked
    assert [one['text'] for one in comments] == ['хвост']


def test_regex_literal_is_blanked_and_division_is_not():
    """Слэш после оператора — литерал регулярки, после значения — деление."""
    masked, _ = js_mask_text('const re = /it\\.skip/; const half = total / 2; // ok\n')

    assert 'it' not in masked.split(';')[0] and 'total / 2' in masked


def test_template_literal_and_block_comment():
    """Шаблонная строка и блок `/* */` гасятся целиком, многострочность сохраняется."""
    text = 'const t = `a\nb .skip( x`;\n/* it.skip(y);\n   и тут */\nconst z = 1;\n'
    masked, comments = js_mask_text(text)

    assert '.skip' not in masked and masked.count('\n') == text.count('\n')
    assert [one['text'] for one in comments] == ['it.skip(y);\n   и тут']
