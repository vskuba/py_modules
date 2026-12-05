"""Тесты `dictionary_spell_check_ru`: подпись опечатки — офлайн, без системного словаря.

Движок подделан в единственной точке, где его спрашивают (`_ask`): проба-пара, разбор
вывода `-a`, четыре условия отбора и порядок выдачи проходят на настоящей логике и
настоящем мини-корпусе в `tmp_path`. `aspell`/`hunspell` не зовутся вовсе — проверка
стоит заставой перед коммитом и обязана вести себя как тишина там, где словаря нет.
"""
import subprocess
import sys
from collections import Counter
from pathlib import Path

import dictionary_.dictionary_spell_check_ru as spell
from dictionary_.dictionary_spell_check_ru import (
    dictionary_spell_check_ru, dictionary_spell_check_ru_ready, main)


# ————— слово и расстояние —————

def test_word_split_takes_only_cyrillic():
    """Регистр латиницы и смешанные слова прозе не отдают: в выборку только кириллица."""
    words = spell.DICTIONARY_SPELL_CHECK_RU_WORD.findall(
        'workflow кавычки INSERT uid Ёлка ёлка-раз two')
    assert words == ['кавычки', 'Ёлка', 'ёлка', 'раз']


def test_distance_counts_single_edits():
    """Замена, вставка и удаление буквы — по одной правке; равные слова — ноль."""
    assert spell._distance('кавышки', 'кавычки') == 1
    assert spell._distance('оригинал', 'оригнал') == 1      # пропуск буквы
    assert spell._distance('abc', 'abc') == 0
    assert spell._distance('abc', 'abcd') == 1             # вставка
    assert spell._distance('abcd', 'abc') == 1             # удаление


def test_distance_far_pair_shortcuts_to_nine():
    """Разница длин больше трёх — девятка, полная матрица ради далёкой пары не считается."""
    assert spell._distance('abc', 'abcdefg') == 9
    assert spell._distance('', 'abcd') == 9
    assert spell._distance('abc', 'abcdef') == 3           # ровно три — ещё считаем


# ————— «то же слово в другой форме» —————

def test_same_stem_tail_only_pairs_are_forms():
    """Расходятся только хвостом — это падежная форма термина, не опечатка."""
    for word, like in (('габарити', 'габарит'), ('сервисам', 'сервиса'),
                       ('рестарты', 'рестарт'), ('ширинам', 'ширина')):
        assert spell._same_stem(word, like), (word, like)


def test_same_stem_inner_break_is_typo():
    """Буква сломана внутри — общим префиксом это не прикроешь: «кавышки» не «кавычки»."""
    for word, like in (('кавышки', 'кавычки'), ('обьект', 'объект'),
                       ('оригнал', 'оригинал'), ('заголошки', 'заголовки'),
                       ('лотерея', 'лотарея')):
        assert not spell._same_stem(word, like), (word, like)


# ————— выбор замены —————

def test_like_picks_near_hint_present_in_corpus():
    """Одна буква до частого слова корпуса — это замена, и она называется."""
    assert spell._like('кавышки', ['кавычки'], Counter({'кавычки': 74}), 1) == 'кавычки'


def test_like_drops_absent_far_hyphenated_and_split_hints():
    """Замена обязана жить в корпусе, стоять близко и быть словом, а не разбиением."""
    assert spell._like('докстринг', ['декстрин'], Counter(), 1) == ''       # в корпусе нет
    assert spell._like('непустоте', ['не пустоте'], Counter({'не пустоте': 5}), 1) == ''
    assert spell._like('похорошему', ['по-хорошему'], Counter({'по-хорошему': 5}), 1) == ''
    assert spell._like('файлик', ['файл'], Counter({'файл': 4}), 1) == ''   # две буквы — далеко


def test_like_drops_wordform_of_same_term():
    """Подсказка — тот же термин в другом падеже: находки нет, словарь подсказывает форму."""
    assert spell._like('габарити', ['габарит'], Counter({'габарит': 9}), 1) == ''


def test_like_prefers_nearer_then_frequent():
    """Сперва близость, только при равной близости — частотность в корпусе."""
    assert spell._like('лотерея', ['лотаре', 'лотарея'],
                       Counter({'лотаре': 50, 'лотарея': 3}), 2) == 'лотарея'
    # равная близость — берём то, что чаще живёт в корпусе:
    assert spell._like('лотерея', ['лотарея', 'лотврея'],
                       Counter({'лотарея': 5, 'лотврея': 50}), 1) == 'лотврея'


# ————— разговор с движком —————

def test_ask_builds_pipe_input_and_reads_stdout(monkeypatch):
    """Вход — строка `!` и слова построчно; выход — stdout при коде 0."""
    seen = {}

    def fake_run(command, input=None, **kwargs):
        seen.update(command=command, input=input, kwargs=kwargs)
        return subprocess.CompletedProcess(command, 0, stdout='@x\n& foo 1 1: bar\n', stderr='')

    monkeypatch.setattr(spell.subprocess, 'run', fake_run)
    said = spell._ask(('aspell', '-a'), ('кавышки', 'файлик'))

    assert seen['input'] == '!\nкавышки\nфайлик\n'
    assert seen['kwargs']['encoding'] == 'utf-8' and seen['kwargs']['capture_output'] is True
    assert said and said.startswith('@x')


def test_ask_silent_on_failure_and_absent_engine(monkeypatch):
    """Движок умер, не найден или вернул ненулевой код — `None`, а не исключение."""
    def run_absent(*a, **kw):
        raise FileNotFoundError('aspell')

    monkeypatch.setattr(spell.subprocess, 'run', run_absent)
    assert spell._ask(('aspell',), ('слово',)) is None

    monkeypatch.setattr(spell.subprocess, 'run',
                        lambda *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired('a', 1)))
    assert spell._ask(('aspell',), ('слово',)) is None

    monkeypatch.setattr(spell.subprocess, 'run',
                        lambda *a, **kw: subprocess.CompletedProcess(a[0], 2, stdout='x', stderr='boom'))
    assert spell._ask(('aspell',), ('слово',)) is None


# ————— проба: жив ли русский словарь —————

def test_ready_takes_first_engine_that_flags_only_corrupted(monkeypatch):
    """`aspell` с русским словарём: испорченное слово знает незнакомым, настоящее молчит."""
    def fake_ask(command, words, timeout=60):
        if command[0] == 'aspell':
            return f'# {spell.DICTIONARY_SPELL_CHECK_RU_PROBE_BAD} 1 1\n'
        return None

    monkeypatch.setattr(spell, '_ask', fake_ask)
    assert dictionary_spell_check_ru_ready() == 'aspell'


def test_ready_skips_engine_that_passes_cyrillic_or_flags_both(monkeypatch):
    """Чужой словарь кириллицу пропускает, «-flag-all» знает и испорченное — обоим нет."""
    def fake_ask(command, words, timeout=60):
        if command[0] == 'aspell':
            return ''                                    # молчит и на хорошем, и на битом
        return f'# {spell.DICTIONARY_SPELL_CHECK_RU_PROBE_GOOD} 1 1\n' \
               f'# {spell.DICTIONARY_SPELL_CHECK_RU_PROBE_BAD} 1 1\n'

    monkeypatch.setattr(spell, '_ask', fake_ask)
    assert dictionary_spell_check_ru_ready() == ''


def test_ready_falls_to_hunspell_when_aspell_dead(monkeypatch):
    """`aspell` без русского словаря мёртв — берём `hunspell`, если пробу прошёл он."""
    def fake_ask(command, words, timeout=60):
        if command[0] == 'aspell':
            return None
        return f'# {spell.DICTIONARY_SPELL_CHECK_RU_PROBE_BAD} 1 1\n'

    monkeypatch.setattr(spell, '_ask', fake_ask)
    assert dictionary_spell_check_ru_ready() == 'hunspell'


# ————— разбор вывода `-a` и прозы —————

def test_unknown_parses_pipe_lines(monkeypatch):
    """Строку `&` читаем в {слово: замены} (нижним регистром); `#`, `@`, `?` — мимо."""
    monkeypatch.setattr(spell, 'dictionary_spell_check_ru_ready', lambda: 'aspell')

    def fake_ask(command, words, timeout=60):
        assert command[0] == 'aspell'
        return ('@(#) Aspell 0.60.8\n'
                '& Кавышки 1 74: Кавычки, кавычек\n'
                '# дурень 1 1\n'
                '& сервисам 1 2: сервиса,\tсервису\n'
                '? f 0 0\n')

    monkeypatch.setattr(spell, '_ask', fake_ask)
    assert spell._unknown({'кавышки', 'дурень', 'сервисам'}) == \
        {'кавышки': ['кавычки', 'кавычек'], 'сервисам': ['сервиса', 'сервису']}


def test_unknown_without_working_engine_is_empty(monkeypatch):
    """Словаря нет — пустой ответ без вызова движка; движок умер — тоже пусто."""
    monkeypatch.setattr(spell, 'dictionary_spell_check_ru_ready', lambda: '')
    monkeypatch.setattr(spell, '_ask',
                        lambda *a, **kw: (_ for _ in ()).throw(AssertionError('спрашивать некого')))
    assert spell._unknown({'кавышки'}) == {}

    monkeypatch.setattr(spell, 'dictionary_spell_check_ru_ready', lambda: 'aspell')
    monkeypatch.setattr(spell, '_ask', lambda *a, **kw: None)
    assert spell._unknown({'кавышки'}) == {}


def test_lines_parses_prose_rows(monkeypatch):
    """Строки `tool_typo_prose` разбираются обратно; мусор без адреса и номера — мимо."""
    monkeypatch.setattr(spell, 'tool_typo_prose', lambda root: (
        'a.py:3\tтекст\nb.md:10\tдругое\nмусор без таба\na.py:икс\tне номер'))
    assert spell._lines(Path('/x')) == [('a.py', 3, 'текст'), ('b.md', 10, 'другое')]


def test_allow_reads_words_skips_comments_and_absence(tmp_path):
    """.spell-allow: слова нижним регистром, пустяки и комментарии — мимо; нет файла — пусто."""
    (tmp_path / spell.DICTIONARY_SPELL_CHECK_RU_ALLOW).write_text(
        'Кронджоб\n\n# свои термины\n  воркфлоу  \n', encoding='utf-8')
    assert spell._allow(tmp_path) == {'кронджоб', 'воркфлоу'}
    assert spell._allow(tmp_path / 'nope') == set()


# ————— целиком: подпись опечатки на мини-корпусе —————

CORPUS = """про кавычки в разметке
кавычки и ещё кавычки повсюду
этот случай — кавышки, тут опечатка
габарит прописан: габарит и габарит
габарити — тут падеж спорный
докстринг и есть докстринг
файл файл файл файл
файлик короткий
кам короткое слово
терминов терминов терминов в перечне
кронджоб тут термин
"""


def test_typo_detected_and_others_filtered(tmp_path, monkeypatch):
    """Находка — четыре условия сразу: редкое слово от шести букв и подсказка в одну букву."""
    root = _repo(tmp_path, allow='# свои термины\nкронджоб\n')
    asked = []
    unknown = {'кавышки': ['кавычки'], 'габарити': ['габарит'],
               'докстринг': ['декстрин'], 'файлик': ['файл'], 'кронджоб': ['кронджейб']}
    monkeypatch.setattr(spell, '_ask', _engine(unknown, asked))

    rows = dictionary_spell_check_ru(root)

    [row] = rows
    assert row['word'] == 'кавышки' and row['count'] == 1
    assert row['like'] == 'кавычки' and row['like_count'] == 3
    assert len(row['places']) == 1 and row['places'][0].startswith('pkg/mod.py:')
    # форма термина («габарити»), термин вне корпуса («докстринг») — отброшены после словаря;
    # короткое, частое и разрешённое — до него:
    assert 'кам' not in asked and 'кронджоб' not in asked
    assert 'терминов' not in asked and 'кавычки' not in asked
    assert 'кавышки' in asked and 'габарити' in asked


def test_root_defaults_to_current_dir(tmp_path, monkeypatch):
    """Без `root` спрашивают текущий каталог, а не корень общего слоя."""
    root = _repo(tmp_path)
    monkeypatch.setattr(spell, '_ask', _engine({'кавышки': ['кавычки']}))
    monkeypatch.chdir(root)

    assert [row['word'] for row in dictionary_spell_check_ru()] == ['кавышки']


def test_no_dictionary_is_silence_not_crash(tmp_path, monkeypatch):
    """Ни одного живого движка — пустой список, а не исключение: застава не держит."""
    monkeypatch.setattr(spell, '_ask', lambda command, words, timeout=60: None)
    assert dictionary_spell_check_ru(tmp_path / 'nope') == []


def test_wider_near_admits_farther_replacement(tmp_path, monkeypatch):
    """`near=2` зовёт и дальние подсказки; по умолчанию их нет, порядок — по частоте замены."""
    root = _repo(tmp_path)
    monkeypatch.setattr(spell, '_ask',
                        _engine({'кавышки': ['кавычки'], 'файлик': ['файл']}))

    assert [row['word'] for row in dictionary_spell_check_ru(root)] == ['кавышки']
    assert [row['word'] for row in dictionary_spell_check_ru(root, near=2)] == \
        ['файлик', 'кавышки']            # «файл» ×4 в корпусе — частотнее «кавычки» ×3


def test_rare_zero_clamped_to_one(tmp_path, monkeypatch):
    """`rare=0` не выключает проверку: порог зажат в единицу, двукратное слово не спрашивается."""
    root = _repo(tmp_path)
    asked = []
    unknown = {'кавышки': ['кавычки'], 'докстринг': ['декстрин', 'докстрин']}
    monkeypatch.setattr(spell, '_ask', _engine(unknown, asked))

    rows = dictionary_spell_check_ru(root, rare=0)

    assert [row['word'] for row in rows] == ['кавышки']
    assert 'докстринг' not in asked      # дважды в корпусе — выше сжатого порога


def test_places_capped_at_three(tmp_path, monkeypatch):
    """Адресов показываем не больше трёх — опечатка живёт в одном месте, не в списке."""
    lines = ('лотерея и лотерея\nлотерея снова тут\nтут снова лотерея и снова\n'
             'лотарея дважды и лотарея')
    root = _repo(tmp_path, lines)
    monkeypatch.setattr(spell, '_ask', _engine({'лотерея': ['лотарея'], 'лотарея': []}))

    [row] = dictionary_spell_check_ru(root, rare=4)

    assert row['word'] == 'лотерея' and row['count'] == 4
    assert row['like'] == 'лотарея' and row['like_count'] == 2
    assert len(row['places']) == 3


# ————— CLI —————

def test_cli_no_dictionary_skips_with_hint(monkeypatch, capsys):
    """Словаря нет — пояснение с командой установки и код 0: хук не должен падать."""
    monkeypatch.setattr(spell, 'dictionary_spell_check_ru_ready', lambda: '')
    monkeypatch.setattr(sys, 'argv', ['dictionary_spell_check_ru', '--root', '/unused'])

    assert main() == 0
    assert 'aspell-ru' in capsys.readouterr().out


def test_cli_clean_reports_engine_and_zero(monkeypatch, capsys):
    """Чисто — строка с именем словаря и код 0, молчания быть не должно."""
    monkeypatch.setattr(spell, 'dictionary_spell_check_ru_ready', lambda: 'aspell')
    monkeypatch.setattr(spell, 'dictionary_spell_check_ru', lambda *a, **kw: [])
    monkeypatch.setattr(sys, 'argv', ['dictionary_spell_check_ru'])

    assert main() == 0
    out = capsys.readouterr().out
    assert 'находок нет' in out and 'aspell' in out


def test_cli_prints_findings_returns_count(monkeypatch, capsys):
    """Находки — заголовок со счётом, пары «слово → замена» и адреса; код — число находок."""
    rows = [{'word': 'кавышки', 'count': 1, 'like': 'кавычки', 'like_count': 74,
             'places': ['pkg/mod.py:7', 'pkg/mod.py:31']}]
    monkeypatch.setattr(spell, 'dictionary_spell_check_ru_ready', lambda: 'aspell')
    monkeypatch.setattr(spell, 'dictionary_spell_check_ru', lambda *a, **kw: rows)
    monkeypatch.setattr(sys, 'argv', ['dictionary_spell_check_ru'])

    assert main() == 1
    out = capsys.readouterr().out
    assert 'ПОХОЖЕ НА ОПЕЧАТКУ — 1' in out and '«кавышки»' in out and 'pkg/mod.py:31' in out


def test_cli_exit_code_capped_at_125(monkeypatch):
    """Код возврата — потолок 125: хук читает код, а коды возврата меньше 256."""
    rows = [{'word': 'слово', 'count': 1, 'like': 'слова', 'like_count': 2, 'places': []}
            for _ in range(200)]
    monkeypatch.setattr(spell, 'dictionary_spell_check_ru_ready', lambda: 'aspell')
    monkeypatch.setattr(spell, 'dictionary_spell_check_ru', lambda *a, **kw: rows)
    monkeypatch.setattr(sys, 'argv', ['dictionary_spell_check_ru'])

    assert main() == 125


# ————— подставные —————

def _engine(unknown, asked=None):
    """Словарь-подделка: `unknown` — {слово: [замены]}, прочие слова он «знает».

    Отвечает так же, как живой русский движок в режиме `-a`: пробу-пару помечает
    («испорченное не знаю», настоящее не вспоминает), про corpus-слово молчит,
    если знает его.
    """
    def ask(command, words, timeout=60):
        words = list(words)
        if asked is not None:
            asked.extend(words)
        if spell.DICTIONARY_SPELL_CHECK_RU_PROBE_GOOD in words:
            return f'# {spell.DICTIONARY_SPELL_CHECK_RU_PROBE_BAD} 1 1\n'

        out = []
        for word in words:
            if word not in unknown:
                continue
            hints = ', '.join(unknown[word])
            out.append(f'& {word} 1 {len(unknown[word])}: {hints}\n' if unknown[word]
                       else f'# {word} 1 1\n')
        return ''.join(out)

    return ask


def _repo(tmp_path, lines=None, allow=''):
    """Мини-репозиторий: проза в комментариях `pkg/mod.py` и опциональный `.spell-allow`."""
    root = tmp_path / 'repo'
    (root / 'pkg').mkdir(parents=True)
    body = '\n'.join(f'# {row}' for row in (CORPUS if lines is None else lines).splitlines()
                     if row)
    (root / 'pkg' / 'mod.py').write_text(f'"""Модуль."""\n{body}\n', encoding='utf-8')
    if allow:
        (root / spell.DICTIONARY_SPELL_CHECK_RU_ALLOW).write_text(allow, encoding='utf-8')
    return root
