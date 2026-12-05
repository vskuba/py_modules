"""Проверки `code_strip`: записи снимаются с хвостами, уцелевшие строки — людям."""
import textwrap

from code_.code_strip import (CODE_STRIP_BLOCK, CODE_STRIP_ENTRY, CODE_STRIP_PART,
                              CODE_STRIP_WORD, code_strip, code_strip_format)

NAME = 'companion_id'


def test_actions_split_lines_by_fate(tmp_path):
    _file(tmp_path, 'a.py', '''
        PAYLOAD = {
            # companion_id holds the agent label
            # used for report rendering
            'companion_id': row.cid,
            'other': row.other,
        }
        value = companion_id + 1
        # companion_id was dropped from config
        RESULT = compute(value)
    ''')
    _file(tmp_path, 'note.md', 'The companion_id option was removed.\n')

    found = code_strip(NAME, tmp_path)

    assert [(one['file'], one['line'], one['action']) for one in found] == [
        ('a.py', 2, CODE_STRIP_BLOCK),        # комментарий над записью — с ней
        ('a.py', 4, CODE_STRIP_ENTRY),        # сама запись
        ('a.py', 7, CODE_STRIP_PART),         # имя — часть уцелевающей строки
        ('a.py', 8, CODE_STRIP_WORD),         # проза, правит человек
        ('note.md', 1, CODE_STRIP_WORD)]      # док — всегда слово


def test_apply_removes_entry_with_block_keeps_the_rest(tmp_path):
    path = _file(tmp_path, 'a.py', '''
        PAYLOAD = {
            # companion_id holds the agent label
            'companion_id': row.cid,
        }
        value = companion_id + 1
    ''')

    code_strip(NAME, tmp_path, apply=True)

    text = path.read_text(encoding='utf-8')
    assert "'companion_id'" not in text
    assert '# companion_id holds' not in text
    assert 'value = companion_id + 1' in text


def test_apply_false_leaves_files_untouched(tmp_path):
    path = _file(tmp_path, 'a.py', "PAYLOAD = {\n    'companion_id': 1,\n}\n")
    before = path.read_bytes()

    found = code_strip(NAME, tmp_path)

    assert [one['action'] for one in found] == [CODE_STRIP_ENTRY]
    assert path.read_bytes() == before


def test_blank_line_breaks_the_block(tmp_path):
    path = _file(tmp_path, 'a.py', '''
        # companion_id note, parked away from its entry

        PAYLOAD = {
            'companion_id': 1,
        }
    ''')

    found = code_strip(NAME, tmp_path, apply=True)

    assert [(one['line'], one['action']) for one in found] == [
        (1, CODE_STRIP_WORD), (4, CODE_STRIP_ENTRY)]
    text = path.read_text(encoding='utf-8')
    assert '# companion_id note' in text        # хвост не примкнут — остался
    assert "'companion_id'" not in text


def test_comment_without_the_name_survives(tmp_path):
    path = _file(tmp_path, 'a.py', '''
        X = {
            # метка для всего блока
            'companion_id': 1,
        }
    ''')

    found = code_strip(NAME, tmp_path, apply=True)

    assert [(one['line'], one['action']) for one in found] == [(3, CODE_STRIP_ENTRY)]
    text = path.read_text(encoding='utf-8')
    assert '# метка для всего блока' in text    # пояснение к соседу не трогали
    assert 'X = {\n' in text


def test_json_key_counts_as_entry(tmp_path):
    _file(tmp_path, 'c.json', '{\n    "companion_id": 1,\n    "other": 2\n}\n')

    found = code_strip(NAME, tmp_path)

    assert [(one['line'], one['action']) for one in found] == [(2, CODE_STRIP_ENTRY)]


def test_format_names_places_or_says_none():
    assert code_strip_format([]) == 'Мест не нашлось вовсе.'

    report = code_strip_format([{'file': 'a.py', 'line': 4,
                                 'action': CODE_STRIP_ENTRY, 'text': "'companion_id': 1,"}])

    assert report.startswith('Мест: 1.')
    assert '── a.py' in report
    assert "'companion_id': 1," in report


# ── детали реализации ──

def _file(root, name: str, code: str):
    path = root / name
    path.write_text(textwrap.dedent(code).lstrip(), encoding='utf-8')
    return path
