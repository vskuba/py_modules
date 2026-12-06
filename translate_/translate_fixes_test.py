"""Тесты `translate_fixes`: охрана правки, сведение списков, проверка попаданий, CLI — офлайн.

LanguageTool и сеть не нужны: `text_grammar_apply` подменён там, где merge пробуется на файле,
и копия файла для dry-run живёт в tmp_path. Проверяется решение — годна правка или отброшена и
почему, — и порядок, от которого зависит применение: короткая правка, применённая первой,
делает длинную промахом."""
import json

import pytest

import translate_.translate_fixes as fixes_mod
from translate_.translate_fixes import main, translate_fixes_guard, translate_fixes_merge


# ————— охрана правки —————

def test_guard_accepts_pure_word_form():
    """Словоформа без цифр и латиницы годна; цифра, сохранённая как была, не мешает."""
    assert translate_fixes_guard({'from': 'версія', 'to': 'версії'}) == ''
    assert translate_fixes_guard({'from': 'версія 2.0', 'to': 'версії 2.0'}) == ''
    assert translate_fixes_guard({'from': 'П`ятниця', 'to': 'П’ятниця'}) == ''


def test_guard_rejects_empty_from_or_non_string_to():
    """Пустой или пробельный `from`, `to` не строка — «пустая правка», в файл такая не поедет."""
    for bad in [{'from': '', 'to': 'х'}, {'from': '   ', 'to': 'х'}, {'to': 'х'}, {'from': 'х', 'to': None}]:
        assert translate_fixes_guard(bad) == 'пустая правка', bad


@pytest.mark.xfail(strict=True, reason='BUG: translate_fixes_guard проверяет на пустоту только `from` '
                                       '(плюс не-строку в `to`), а пустую строку в `to` пропускает: '
                                       'правка вида {"from": "Кіев", "to": ""} признаётся годной, и '
                                       '`text_grammar apply` стирает из текста все вхождения `from`')
def test_guard_rejects_empty_replacement_as_text_deletion():
    """`to: ''` (или поле `to` забыли) — это не правка, а удаление: охрана обязана отказать."""
    assert translate_fixes_guard({'from': 'Кіев', 'to': ''}) == 'пустая правка'
    assert translate_fixes_guard({'from': 'Кіев'}) == 'пустая правка'


def test_guard_rejects_fix_that_changes_nothing():
    """`from == to` — правка без смысла: она заняла бы место в списке, заменив ноль знаков."""
    assert translate_fixes_guard({'from': 'Київ', 'to': 'Київ'}) == 'from == to'


def test_guard_protects_numbers_latin_domains_and_ips():
    """Факты не переводятся: версия, IP, домен, латинское слово и почта — отказ."""
    for fix in [{'from': 'версія 2.0', 'to': 'версія 2'},
                {'from': 'IP 10.0.0.1', 'to': 'IP 10.0.0.2'},
                {'from': 'домен.ua', 'to': 'домен.юа'},
                {'from': 'abc-def', 'to': 'абв-гд'},
                {'from': 'email@site.com', 'to': 'пошта@site.com'}]:
        assert translate_fixes_guard(fix) == 'меняет цифры/латиницу', fix


def test_guard_rejects_disproportionate_replacement():
    """Замена длиннее `from` более чем втрое (плюс 20) — модель переписывает, а не чинит."""
    assert translate_fixes_guard({'from': 'а' * 10, 'to': 'б' * 50}) == ''
    assert translate_fixes_guard({'from': 'а' * 10, 'to': 'б' * 51}) == 'замена несоразмерно длиннее'


def test_guard_rejects_from_wider_than_a_fix():
    """`from` длиннее 160 знаков — правку не проверить глазами; граница включительно."""
    assert translate_fixes_guard({'from': 'а' * 160, 'to': 'б' * 160}) == ''
    assert translate_fixes_guard({'from': 'а' * 161, 'to': 'б' * 161}) == 'from длиннее 160 знаков'


# ————— сведение списков —————

def test_merge_orders_longest_from_first():
    """Порядок от длинного `from` к короткому: иначе короткая правка съест часть длинной."""
    good, _ = translate_fixes_merge([[{'from': 'Кіев', 'to': 'Київ'},
                                      {'from': 'Кіев, тел. 12', 'to': 'Київ, тел. 12'}]])
    assert [g['from'] for g in good] == ['Кіев, тел. 12', 'Кіев']


def test_merge_first_wins_conflict_and_names_the_winner():
    """Один `from` с разными `to` — побеждает первый, второй уходит в отчёт с причиной."""
    good, dropped = translate_fixes_merge([[{'from': 'Кіев', 'to': 'Київ'}],
                                           [{'from': 'Кіев', 'to': 'Кіїв'}]])
    assert [g['to'] for g in good] == ['Київ']
    assert dropped == [{'from': 'Кіев', 'to': 'Кіїв', 'reason': 'конфликт: уже → Київ'}]


def test_merge_same_fix_twice_is_deduped_without_noise():
    """Повтор той же правки от двух рук — не конфликт и не отброшенная: в списке она одна."""
    good, dropped = translate_fixes_merge([[{'from': 'очки', 'to': 'окуляри'}]] * 2)
    assert len(good) == 1 and dropped == []


def test_merge_turns_typographic_apostrophe_into_curly():
    """Прямой `'` между кириллическими буквами — в `’`: и текст по-украински, и JS-литерал цел."""
    good, _ = translate_fixes_merge([[{'from': 'П`ятниця', 'to': "П'ятниця"}]])
    assert good == [{'from': 'П`ятниця', 'to': 'П’ятниця'}]


def test_merge_apostrophe_needs_cyrillic_on_both_sides():
    """`’` ставится только между кириллическими буквами: у латинской буквы апостроф остаётся `'`."""
    good, _ = translate_fixes_merge([[{'from': 'web’сайт', 'to': "web'сайт"},
                                      {'from': "abc''def", 'to': "abc'def"}]])
    assert [g['to'] for g in good] == ["web'сайт", "abc'def"]


@pytest.mark.xfail(strict=True, reason='BUG: merge приводит `to` к строке (`f.get("to") or ""`) ДО охраны, '
                                       'и проверка `not isinstance(b, str)` в translate_fixes_guard уже не '
                                       'срабатывает: правка с `to: null` (ответ модели без поля, список, '
                                       'собранный руками) доживает до merged.json как `to: ""` — '
                                       '`text_grammar apply` удалит из текста все вхождения `from`')
def test_merge_drops_fix_that_would_erase_the_word():
    """Правка без замены не должна сводиться к удалению: `to: null` обязан быть отброшен."""
    good, dropped = translate_fixes_merge([[{'from': 'Кіев', 'to': None}, {'from': 'Кіев, місто'}]])
    assert good == []
    assert [d['reason'] for d in dropped] == ['пустая правка', 'пустая правка']


def test_merge_drops_guarded_fixes_with_their_reasons():
    """Охрана работает и на сведении: каждая отброшенная названа причиной, годные целы."""
    good, dropped = translate_fixes_merge([[{'from': 'Кіев', 'to': 'Київ'},
                                           {'from': 'версія 2.0', 'to': 'версія 2'},
                                           {'from': '', 'to': 'х'},
                                           {'from': 'х', 'to': 'х'}]])
    assert [g['from'] for g in good] == ['Кіев']
    assert [(d['from'], d['reason']) for d in dropped] == [
        ('версія 2.0', 'меняет цифры/латиницу'), ('', 'пустая правка'), ('х', 'from == to')]


def test_merge_carries_extra_fields_through():
    """Лишние поля (`why`, `line`) едут дальше — их читает человек перед `text_grammar apply`."""
    [fix] = translate_fixes_merge([[{'from': 'Кіев', 'to': 'Київ', 'why': 'місто', 'line': 12}]])[0]
    assert fix == {'from': 'Кіев', 'to': 'Київ', 'why': 'місто', 'line': 12}


def test_merge_leaves_input_lists_untouched():
    """Сведение не правит вход: словари вызывающего (файл модели) остаются как были."""
    source = [{'from': "П'ятниця", 'to': "П'ятниця"}]
    translate_fixes_merge([source])
    assert source == [{'from': "П'ятниця", 'to': "П'ятниця"}]


# ————— проверка попаданий по файлу —————

def test_merge_without_file_never_opens_the_page(monkeypatch):
    """Без `--file` файл не открывается и правки не пробуются: чистое сведение списков."""
    monkeypatch.setattr(fixes_mod, 'text_grammar_apply', _never_apply)
    good, dropped = translate_fixes_merge([[{'from': 'Кіев', 'to': 'Київ'}]])
    assert len(good) == 1 and dropped == []


def test_merge_with_file_drops_zero_hit_and_records_hits(tmp_path, monkeypatch):
    """С `--file` правка без попаданий отбрасывается, попавшая получает число hits; probe — по копии."""
    page = tmp_path / 'index.html'
    page.write_text('<p>Київ, тел. 12</p>', encoding='utf-8')
    seen = _apply_probe(monkeypatch, tmp_path, hit_when=lambda f: 'тел.' in f['from'])
    good, dropped = translate_fixes_merge([[{'from': 'Кіев, тел. 12', 'to': 'Київ, тел. 12'},
                                           {'from': 'Кіев', 'to': 'Київ'}]], file=str(page))
    assert [(g['from'], g['hits']) for g in good] == [('Кіев, тел. 12', 1)]
    assert dropped == [{'from': 'Кіев', 'to': 'Київ', 'reason': 'нет в тексте'}]
    assert seen['dry'] is True and seen['order'] == ['Кіев, тел. 12', 'Кіев']
    assert seen['path'] != str(page) and seen['text'] == '<p>Київ, тел. 12</p>'
    assert page.read_text(encoding='utf-8') == '<p>Київ, тел. 12</p>', 'исходник трогать нельзя'


def test_merge_with_file_names_fixes_that_miss_whole_list(tmp_path, monkeypatch):
    """Все правки мимо текста — годных нет, каждая названа «нет в тексте», а не молча снята."""
    page = tmp_path / 'page.txt'
    page.write_text('инший текст без змін', encoding='utf-8')
    _apply_probe(monkeypatch, tmp_path, hit_when=lambda f: False)
    good, dropped = translate_fixes_merge([[{'from': 'Кіев', 'to': 'Київ'},
                                           {'from': 'Хмельницьк', 'to': 'Хмельницький'}]], file=str(page))
    assert good == []
    assert [d['reason'] for d in dropped] == ['нет в тексте', 'нет в тексте']


# ————— CLI —————

def test_main_merge_writes_out_and_reports_counts(tmp_path, capsys):
    """CLI `merge a.json b.json --out`: годные в файл, отброшенные в stdout, счётчик внизу."""
    a, b, out = _write_lists(tmp_path, [{'from': 'Кіев', 'to': 'Київ', 'why': 'місто'}],
                             [{'from': 'Кіев', 'to': 'Кіїв'}, {'from': '', 'to': 'х'}],
                             tmp_path / 'merged.json')
    rc = main(['merge', str(a), str(b), '--out', str(out)])
    printed = capsys.readouterr().out
    assert rc == 0
    assert json.loads(out.read_text(encoding='utf-8')) == [{'from': 'Кіев', 'to': 'Київ', 'why': 'місто'}]
    assert 'конфликт: уже → Київ' in printed and 'пустая правка' in printed
    assert 'правок 3 → годных 1, отброшено 2' in printed


def test_main_merge_with_file_keeps_only_hits(tmp_path, monkeypatch, capsys):
    """CLI `--file`: пробы идут по копии файла, в `--out` попадает только нашедшая текст правка."""
    page = tmp_path / 'index.html'
    page.write_text('<p>Київ</p>', encoding='utf-8')
    a, out = _write_lists(tmp_path, [{'from': 'Кієв', 'to': 'Київ'},
                                     {'from': 'Хмельницьк', 'to': 'Хмельницький'}],
                          tmp_path / 'merged.json')
    _apply_probe(monkeypatch, tmp_path, hit_when=lambda f: f['from'] == 'Кієв')
    rc = main(['merge', str(a), '--file', str(page), '--out', str(out)])
    assert rc == 0
    assert json.loads(out.read_text(encoding='utf-8')) == [{'from': 'Кієв', 'to': 'Київ', 'hits': 1}]
    assert 'правок 2 → годных 1, отброшено 1' in capsys.readouterr().out


# ————— подставные —————


def _write_lists(tmp_path, *args):
    """JSON-списки правок во временных файлах; последний аргумент — путь `--out`."""
    out = args[-1]
    paths = []
    for i, fixes in enumerate(args[:-1]):
        path = tmp_path / f'{chr(ord("a") + i)}.json'
        path.write_text(json.dumps(fixes, ensure_ascii=False), encoding='utf-8')
        paths.append(path)
    return (*paths, out)


class _TmpIn:
    """`NamedTemporaryFile`, кладущий файл в tmp_path: тест не пишет в системный /tmp."""

    def __init__(self, directory):
        self.directory = directory

    def NamedTemporaryFile(self, suffix='', **_kwargs):
        return open(self.directory / f'copy{suffix}', 'w')


def _apply_probe(monkeypatch, tmp_path, hit_when):
    """`text_grammar_apply`-подделка: считает hits по `hit_when` и запоминает, куда и с каким порядком её позвали."""
    seen = {}

    def fake_apply(path, fixes, dry_run=False):
        seen.update(path=path, dry=dry_run, order=[f['from'] for f in fixes],
                    text=open(path, encoding='utf-8').read())
        return [{'from': f['from'], 'to': f['to'], 'hits': 1 if hit_when(f) else 0} for f in fixes]

    monkeypatch.setattr(fixes_mod, 'tempfile', _TmpIn(tmp_path))
    monkeypatch.setattr(fixes_mod, 'text_grammar_apply', fake_apply)
    return seen


def _never_apply(path, fixes, dry_run=False):
    raise AssertionError(f'файл открывать нельзя: {path}')
