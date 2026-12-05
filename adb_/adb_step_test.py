"""Тесты шага целиком: цель, действие, сравнение до/после, отчёт — офлайн, устройство подставное.

Подменены только функции, говорящие с adb (`adb_ui_nodes`, `adb_state_*`, `adb_input_*`, снимок);
сравнение (`adb_state_diff`) и выдача отчёта — настоящие, чтобы решения «шелохнулся ли
экран» и формулировки проверялись на живой логике, а не на моках.
"""
import pytest

import adb_.adb_step as step
from adb_.adb_state import adb_state_diff, adb_state_diff_text


def _node(text='', desc='', id_='x', bounds=(0, 0, 20, 20), tap=(10, 10)):
    """Элемент вида `adb_ui_nodes` — только те поля, что нужны поиску и нажатию."""
    return {'text': text, 'desc': desc, 'id': id_, 'bounds': bounds, 'tap': tap}


def _state(labels, settled=True, map_='M'):
    """Замер экрана вида `adb_state_read`: отпечаток — склейка надписей, как у живого."""
    return {'package': 'com.app', 'activity': 'Main', 'map': map_, 'settled': settled,
            'labels': list(labels), 'fingerprint': '~'.join(labels)}


def _wire(monkeypatch, nodes=(), before=None, after=None, capture=None):
    """Подставить всю устройствую подножку; вернуть журнал вызовов."""
    rec = {'tap': [], 'scroll': [], 'key': [], 'text': [], 'save': [], 'shot': []}
    monkeypatch.setattr(step, 'adb_ui_nodes', lambda serial='': list(nodes))
    monkeypatch.setattr(step, 'adb_state_read', lambda serial='', nodes=None: before)
    monkeypatch.setattr(step, 'adb_state_last', lambda serial='': before)
    monkeypatch.setattr(step, 'adb_state_settle', lambda serial='': after)
    monkeypatch.setattr(step, 'adb_state_save', lambda state, serial='': rec['save'].append(state))

    def shot(path, serial=''):
        rec['shot'].append(path)
        if isinstance(capture, Exception):
            raise capture
        return capture or path

    monkeypatch.setattr(step, 'adb_capture_save', shot)
    monkeypatch.setattr(step, 'adb_input_tap', lambda x, y, serial='': rec['tap'].append((x, y)))
    monkeypatch.setattr(step, 'adb_input_scroll', lambda d, serial='': rec['scroll'].append(d))
    monkeypatch.setattr(step, 'adb_input_key', lambda n, serial='': rec['key'].append(n))
    monkeypatch.setattr(step, 'adb_input_text', lambda v, serial='': rec['text'].append(v))
    return rec


# ————— цель нажатия —————

def test_point_parse_accepts_coordinate_forms():
    """Координата принимается кортежем, списком и строкой (пробел или запятая)."""
    for target in ((540, 1200), [540, 1200], '540 1200', '540,1200', ('540', '1200')):
        assert step._point_parse(target) == (540, 1200), target


def test_point_parse_rejects_labels_and_garbage():
    """Всё, что не ровно два числа, — надпись, а не координата; молча нажать «Меню» в (0,0) нельзя."""
    for target in ('Меню', '540', 'a b', '540 1200 9', '5.5 9', 12345, ''):
        assert step._point_parse(target) == (), target


def test_tap_by_label_resolves_point_and_reports_appearance(monkeypatch):
    """Надпись найдена в дампе — жмём её точку нажатия; новые надписи видны в сравнении."""
    nodes = [_node(text='Menu', bounds=(500, 900, 580, 980), tap=(540, 940))]
    rec = _wire(monkeypatch, nodes=nodes, before=_state(['Home']), after=_state(['Home', 'Menu']))
    done = step.adb_step_tap('Menu')
    assert rec['tap'] == [(540, 940)]
    assert done['action'] == 'нажатие «Menu» → [540,940]'
    assert done['diff']['appeared'] == ['Menu'] and done['diff']['same'] is False
    assert rec['save'] == [done['after']]                   # замер сохранён для следующего шага


def test_tap_by_coordinate_names_no_label(monkeypatch):
    """Координата без надписи — жмём как названо, в действии только точка."""
    rec = _wire(monkeypatch, before=_state([]), after=_state([]))
    done = step.adb_step_tap('540 1200')
    assert rec['tap'] == [(540, 1200)]
    assert done['action'] == 'нажатие [540,1200]'


def test_tap_missing_label_raises_with_screen_map(monkeypatch):
    """Промах предсказан до нажатия: цель не найдена — ошибка с картой того, что есть."""
    rec = _wire(monkeypatch, before=_state(['Home'], map_='на экране: Home'))
    with pytest.raises(RuntimeError) as err:
        step.adb_step_tap('Нет такой кнопки')
    assert 'на экране нет' in str(err.value) and 'на экране: Home' in str(err.value)
    assert rec['tap'] == []                                 # на пустое место не тыкаем


def test_tap_missing_label_empty_screen_says_so(monkeypatch):
    """И Map пуст — в ошибке так и сказано, гадать про чёрный экран незачем."""
    _wire(monkeypatch, before=_state([], map_=''))
    with pytest.raises(RuntimeError, match='ни надписей, ни целей'):
        step.adb_step_tap('Меню')


# ————— действия —————

def test_tap_by_label_exact_rejects_substring(monkeypatch):
    """exact=True: часть надписи не цель — шаг не делается, тот же RuntimeError с картой."""
    nodes = [_node(text='Отправить сообщение', tap=(900, 300))]
    rec = _wire(monkeypatch, nodes=nodes, before=_state(['x']))
    with pytest.raises(RuntimeError):
        step.adb_step_tap('отправить', exact=True)
    assert rec['tap'] == []


def test_scroll_action_names_direction(monkeypatch):
    """Прокрутка: направление в действии и в вызове ввода."""
    rec = _wire(monkeypatch, before=_state(['a']), after=_state(['b']))
    done = step.adb_step_scroll('up')
    assert rec['scroll'] == ['up']
    assert done['action'] == 'прокрутка up'


def test_key_action_upper_cases_name(monkeypatch):
    """Клавиша: имя в отчёте с большой, в adb — как передано."""
    rec = _wire(monkeypatch, before=_state(['a']), after=_state(['b']))
    done = step.adb_step_key('back')
    assert rec['key'] == ['back']
    assert done['action'] == 'клавиша BACK'


def test_text_action_quotes_value(monkeypatch):
    """Ввод: напечатанное видно в описании шага — куда ушёл текст, когда экран молчит."""
    rec = _wire(monkeypatch, before=_state(['a']), after=_state(['a']))
    done = step.adb_step_text('hello')
    assert rec['text'] == ['hello']
    assert done['action'] == 'ввод «hello»'
    assert 'ввод «hello»' in step.adb_step_report(done)


def test_look_compares_with_last_saved_state(monkeypatch):
    """Замер без действия сравнивает с последним сохранённым: тот же экран — явный `same`."""
    same = _state(['Home'])
    rec = _wire(monkeypatch, before=same, after=same)
    done = step.adb_step_look()
    assert done['action'] == 'замер'
    assert done['diff']['same'] is True
    assert rec['save'] == [same]


# ————— снимок в отчёте —————

def test_shot_saved_path_goes_into_report(monkeypatch):
    """Снимок просили — путь в отчёте; не просили — съёмка не трогается вовсе."""
    rec = _wire(monkeypatch, before=_state(['a']), after=_state(['b']), capture='SHOT.png')
    done = step.adb_step_tap('7 8', shot='КUDA')
    assert done['shot'] == 'SHOT.png' and done['note'] == ''
    assert 'снимок: SHOT.png' in step.adb_step_report(done)
    assert rec['shot'] == ['КUDA']

    rec2 = _wire(monkeypatch, before=_state(['a']), after=_state(['b']))
    assert step.adb_step_tap('7 8')['shot'] == '' and rec2['shot'] == []


def test_shot_failure_keeps_step_with_note(monkeypatch):
    """Снимок упал — шаг не теряем: действие и сравнение на месте, причина строкой в отчёте."""
    _wire(monkeypatch, before=_state(['a']), after=_state(['b']),
          capture=RuntimeError('нет ai_vision'))
    done = step.adb_step_tap('7 8', shot='X')
    assert done['shot'] == '' and 'нет ai_vision' in done['note']
    report = step.adb_step_report(done)
    assert 'снимок не сделан: нет ai_vision' in report and 'нажатие [7,8]' in report


# ————— отчёт словами —————

def test_report_first_step_says_nothing_to_compare(monkeypatch):
    """Первый шаг: прошлого замера нет — пустое сравнение обязано быть названо, не проглочено."""
    done = {'action': 'замер', 'before': {}, 'after': {'settled': False, 'map': ''},
            'diff': adb_state_diff({}, {}), 'shot': '', 'note': ''}
    lines = step.adb_step_report(done).splitlines()
    assert lines[0] == 'замер'
    assert 'экран не замер' in lines[1]                     # снято на ходу
    assert 'сравнивать не с чем' in lines[2]
    assert lines[3] == 'на экране нет ни надписей, ни целей'


def test_report_same_screen_states_miss_or_settle():
    """Экран не шелохнулся — та же строка про промах: неотличимый успех самый опасный."""
    state = _state(['Home'])
    done = {'action': 'нажатие «Кнопка» → [1,2]', 'before': state,
            'after': dict(state), 'diff': adb_state_diff(state, state), 'shot': '', 'note': ''}
    assert adb_state_diff(done['before'], done['after'])['same'] is True
    assert 'экран не изменился' in step.adb_step_report(done)


def test_report_lists_changes_shot_note_and_map():
    """Полный отчёт: что появилось, снимок, примечание — и последней строкой карта экрана."""
    before, after = _state(['A']), _state(['A', 'B'])
    done = {'action': 'клавиша BACK', 'before': before, 'after': dict(after, map='КАРТА'),
            'diff': adb_state_diff(before, after), 'shot': 's.png', 'note': 'пометка'}
    text = step.adb_step_report(done)
    assert 'появилось: B' in text and 'снимок: s.png' in text and 'пометка' in text
    assert text.splitlines()[-1] == 'КАРТА'
    assert adb_state_diff_text(adb_state_diff(before, after)) in text
