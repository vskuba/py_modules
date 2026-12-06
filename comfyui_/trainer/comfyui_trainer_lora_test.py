"""Тесты драйвера обучения лоры — офлайн: `subprocess` и `_sh` подменены, фермы и GPU нет.

Проверяются решения драйвера, а не вызовы подделок: конфиг ai-toolkit из
параметров, отказ по свободной памяти, «не запускать второго», восстановление
после обрыва запуска, разбор tqdm-прогресса, гибель трейнера до весов и забор
лоры (пустой файл — не лора, ферма не тронута). Часы подставные: пауз по 20–30 с
в тесте нет.
"""
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import comfyui_.trainer.comfyui_trainer_lora as lora_mod
from comfyui_.trainer.comfyui_trainer_lora import (COMFYUI_TRAINER_MEM_MARGIN,
                                                   comfyui_trainer_lora,
                                                   comfyui_trainer_lora_alive,
                                                   comfyui_trainer_lora_progress)

REPO = Path(__file__).resolve().parents[2]
OUT_DIR = '/opt/ComfyUI/output/train'
TOOLKIT = '/opt/ComfyUI/tools/ai-toolkit'
WEIGHTS = f'{OUT_DIR}/nova/nova-000001.safetensors'
_CLOCKS = []


@pytest.fixture(autouse=True)
def stopped_clock(monkeypatch):
    """Часы подставнены ВСЕМ тестам файла: ни один прогон не засыпает на 20–30 с по-настоящему."""
    clock = _Clock()
    _CLOCKS.clear()
    _CLOCKS.append(clock)
    monkeypatch.setattr(lora_mod, 'time', clock)


def _clock():
    """Часы текущего теста (их ставит `stopped_clock`)."""
    return _CLOCKS[0]


# ————— разбор прогресса —————

def test_progress_reads_steps_and_seconds_from_tqdm_line():
    """`1212/1500 [3:03:00<38:10, …]` — шаг 1212 из 1500, прошло 10980 с, осталось 2290 с."""
    got = comfyui_trainer_lora_progress(
        '1212/1500 [3:03:00<38:10,  7.95s/it, lora:0.05, loss:0.01]')
    assert got == {'step': 1212, 'total': 1500, 'passed': 3 * 3600 + 3 * 60, 'left': 2290}


def test_progress_plain_seconds_are_counted_as_seconds():
    """Разделённые двоеточиями минуты — минуты: `left` из `1:30` равен 90 с."""
    got = comfyui_trainer_lora_progress('5/1500 [0:00:05<1:30,  1.20s/it, loss:0.02]')
    assert got['passed'] == 5 and got['left'] == 90


def test_progress_unknown_left_is_none_not_zero():
    """tqdm без оценки остатка (`?`) — None: ноль выглядел бы как «кончится сейчас»."""
    got = comfyui_trainer_lora_progress('5/1500 [0:00:05<?, ?it/s, loss:0.02]')
    assert got['step'] == 5 and got['total'] == 1500 and got['left'] is None


@pytest.mark.parametrize('text', ['', None, 'loading checkpoint', 'шаг 12 из 1500',
                                 '12/1500 3:03:00<38:10'])
def test_progress_without_tqdm_line_is_none(text):
    """Нет строки прогресса (лог пуст, мусор, другой формат) — None, а не полу-словарь."""
    assert comfyui_trainer_lora_progress(text) is None


# ————— жив ли трейнер —————

def test_alive_yes_when_process_listed(monkeypatch):
    farm = _farm(monkeypatch, {'pgrep': 'жив'})
    assert comfyui_trainer_lora_alive('nova', 'u@farm', 'comfyui') is True
    # шаблон с `[r]` — чтобы pgrep не нашёл собственную командную строку
    assert "[r]un.py config/nova.yaml" in farm[0]


def test_alive_no_when_process_absent(monkeypatch):
    _farm(monkeypatch, {'pgrep': 'нет'})
    assert comfyui_trainer_lora_alive('nova', 'u@farm', '') is False


def test_alive_retries_dropped_ssh_instead_of_saying_no(monkeypatch):
    """Сбой ssh — повтор, а не «нет»: иначе вызывающий снёс бы `rm -rf` живое обучение."""
    clock = _clock()
    _farm(monkeypatch, {'pgrep': [_drop(), _drop(), 'жив']})
    assert comfyui_trainer_lora_alive('nova', 'u@farm', 'comfyui', tries=5) is True
    assert clock.slept == [30.0, 30.0]        # пауза между попытками, без живых 30 с


def test_alive_gives_up_with_last_error_not_false(monkeypatch):
    """Все попытки оборвались — наружу исключение: «не знаю» решает вызывающий, не False."""
    _clock()
    _farm(monkeypatch, {'pgrep': [_drop(), _drop(), _drop()]})
    with pytest.raises(subprocess.CalledProcessError):
        comfyui_trainer_lora_alive('nova', 'u@farm', '', tries=3)


# ————— прогон: конфиг, память, старт, опрос, снятие —————

def test_lora_refuses_empty_buckets(monkeypatch, tmp_path):
    """Пустые бакеты — `ValueError` до всякого похода к ферме: учить не на чем."""
    farm, spawns = _farm(monkeypatch, {}), _spawns(monkeypatch, b'')
    with pytest.raises(ValueError, match='buckets пуст'):
        _lora(tmp_path, farm, spawns=spawns, buckets=[])
    assert farm == [] and spawns['cmds'] == []


def test_config_carries_the_call_parameters(monkeypatch, tmp_path):
    """Yaml ai-toolkit собран из аргументов: сеть, шаги, lr, seed, бакеты целыми числами."""
    out = _out(tmp_path)
    spawns = _spawns(monkeypatch, b'lf' * 8)
    farm = _farm(monkeypatch, _ok_answers())
    got = _lora(tmp_path, farm, spawns=spawns, out_dir=out, rank=32, alpha=8, lr=3e-4,
                steps=4000, seed=13, buckets=('512', '768'))
    [proc] = yaml.safe_load(spawns['yml'])['config']['process']
    assert yaml.safe_load(spawns['yml'])['job'] == 'extension'
    assert proc['type'] == 'sd_trainer' and proc['training_folder'] == OUT_DIR
    assert proc['network'] == {'type': 'lora', 'linear': 32, 'linear_alpha': 8}
    assert proc['train']['steps'] == 4000 and proc['train']['lr'] == 3e-4
    assert proc['train']['seed'] == 13 and proc['save']['save_every'] == 4000
    assert proc['datasets'][0]['resolution'] == [512, 768]
    assert all(isinstance(b, int) for b in proc['datasets'][0]['resolution'])
    assert got == f'{out}/nova.safetensors'


def test_config_keeps_encoders_frozen_and_latents_cached(monkeypatch, tmp_path):
    """Энкодеры не учатся, латенты кэшируются на диск, база — flux с явными путями."""
    spawns = _spawns(monkeypatch, b'lf' * 8)
    farm = _farm(monkeypatch, _ok_answers())
    _lora(tmp_path, farm, spawns=spawns, base='/f/flux1-diffusers', vae='/f/ae.safetensors',
          quantize=False)
    [proc] = yaml.safe_load(spawns['yml'])['config']['process']
    assert proc['train']['train_text_encoder'] is False
    assert proc['datasets'][0]['cache_latents_to_disk'] is True
    assert proc['model'] == {'name_or_path': '/f/flux1-diffusers', 'is_flux': True,
                             'quantize': False, 'vae_path': '/f/ae.safetensors'}


def test_config_uploaded_by_name_under_toolkit(monkeypatch, tmp_path):
    """Конфиг — в `{toolkit}/config/{name}.yaml`; адрес фермы разобран по флагам."""
    spawns = _spawns(monkeypatch, b'lf' * 8)
    farm = _farm(monkeypatch, _ok_answers())
    _lora(tmp_path, farm, spawns=spawns, farm_ssh='-i /keys/farm root@10.0.0.9',
          toolkit='/opt/aitk')
    assert spawns['args'][0] == ['ssh', '-i', '/keys/farm', 'root@10.0.0.9',
                                 'docker exec -i comfyui bash -c '
                                 '"cat > /opt/aitk/config/nova.yaml"']


def test_lora_refuses_when_farm_memory_short(monkeypatch, tmp_path):
    """Свободно меньше запаса — отказ до запуска: единая память GB10, OOM всей ферме."""
    spawns = _spawns(monkeypatch, b'')
    farm = _farm(monkeypatch, {'MemAvailable': _gib(COMFYUI_TRAINER_MEM_MARGIN - 2)})
    with pytest.raises(RuntimeError, match='не отправляю'):
        _lora(tmp_path, farm, spawns=spawns)
    # конфиг успел уйти (порядок такой), а ферму спросили ровно один раз и прогон не отправили
    assert len(farm) == 1 and 'MemAvailable' in farm[0]
    assert len(spawns['cmds']) == 1 and 'cat > ' in spawns['cmds'][0]


def test_lora_does_not_start_second_trainer(monkeypatch, tmp_path):
    """Живой трейнер — второй не поднимаем (две копии по ~35 ГиБ уложат ферму)."""
    farm = _farm(monkeypatch, _ok_answers(alive='жив'))
    _lora(tmp_path, farm, spawns=_spawns(monkeypatch, b'lf' * 8))
    assert not any('setsid' in c for c in farm)


def test_lora_recovers_when_launch_dropped_but_trainer_alive(monkeypatch, tmp_path):
    """Обрыв ssh на запуске — ещё не провал: трейнер мог встать, и опрос продолжается."""
    clock = _clock()
    answers = _ok_answers(alive=['нет', 'жив'])   # жив к моменту проверки после обрыва
    answers['setsid'] = subprocess.CalledProcessError(255, ['ssh'])
    farm = _farm(monkeypatch, answers)
    got = _lora(tmp_path, farm, spawns=_spawns(monkeypatch, b'lf' * 8))
    assert clock.slept[0] == 20 and got.endswith('nova.safetensors')


def test_lora_reports_steps_to_callback_and_survives_it(monkeypatch, tmp_path):
    """`on_step` идёт каждым кругом опроса; падение показчика не роняет обучение."""
    _clock()
    answers = _ok_answers(poll=['жив\n1212/1500 [3:03:00<38:10,  7.95s/it, loss:0.01]',
                               f'жив\n{WEIGHTS}'])
    farm = _farm(monkeypatch, answers)
    seen = []

    def on_step(step):
        seen.append(step)
        raise RuntimeError('показчик упал')

    got = _lora(tmp_path, farm, spawns=_spawns(monkeypatch, b'lf' * 8), on_step=on_step)
    assert seen == [{'step': 1212, 'total': 1500, 'passed': 10980, 'left': 2290}]
    assert got.endswith('nova.safetensors')


def test_lora_fails_with_log_when_trainer_died(monkeypatch, tmp_path):
    """Трейнер сдох до весов — RuntimeError со словами лога, папка прогона не тронута."""
    _clock()
    answers = _ok_answers(poll='нет')
    answers['tail'] = 'CUDA out of memory. Tried to allocate 20.00 GiB'
    farm = _farm(monkeypatch, answers)
    with pytest.raises(RuntimeError, match='out of memory'):
        _lora(tmp_path, farm, spawns=_spawns(monkeypatch, b''))
    assert not any('rm -rf' in c for c in farm)


def test_lora_gives_up_while_trainer_alive_at_deadline(monkeypatch, tmp_path):
    """Трейнер жив, но до дедлайна весов нет — `TimeoutError`, а не бесконечный опрос."""
    _clock()
    farm = _farm(monkeypatch, _ok_answers(poll='жив'))
    with pytest.raises(TimeoutError, match='не дошёл до весов'):
        _lora(tmp_path, farm, spawns=_spawns(monkeypatch, b''), timeout=45)
    assert "[r]un.py config/nova.yaml" in farm[-1]   # опрос спрашивает и про живость тоже


def test_lora_takes_the_newest_weights_of_the_folder(monkeypatch, tmp_path):
    """В папке прогона две подборки — забирают последнюю: предыдущая — шаг-сохранение."""
    _clock()
    older, newer = (f'{OUT_DIR}/nova/nova-000001.safetensors',
                    f'{OUT_DIR}/nova/nova-000002.safetensors')
    farm = _farm(monkeypatch, _ok_answers(poll=f'жив\n{older}\n{newer}'))
    spawns = _spawns(monkeypatch, b'lf' * 8)
    assert _lora(tmp_path, farm, spawns=spawns).endswith('nova.safetensors')
    assert [c for c in spawns['cmds'] if ' cat ' in c] == [
        f'ssh u@farm docker exec comfyui cat {newer}']


def test_lora_poll_survives_dropped_ssh_mid_training(monkeypatch, tmp_path):
    """Сбой ssh на круге опроса — круг пропускается, живое обучение не объявляется провалом."""
    _clock()
    answers = _ok_answers()
    answers['ls '] = [_drop(), f'жив\n{WEIGHTS}']
    farm = _farm(monkeypatch, answers)
    got = _lora(tmp_path, farm, spawns=_spawns(monkeypatch, b'lf' * 8))
    assert got.endswith('nova.safetensors')


# ————— снятие лоры —————

def test_pull_takes_weights_and_clears_the_farm_folder(monkeypatch, tmp_path):
    """Непустой забор — файл в проекте под именем персоны, папка прогона стёрта на ферме."""
    farm = _farm(monkeypatch, {'rm -rf': ''})
    spawns = _spawns(monkeypatch, b'safetensors-bytes')
    out = _out(tmp_path)
    got = lora_mod._pull('u@farm', 'comfyui', WEIGHTS, out, 'nova')
    assert got == f'{out}/nova.safetensors'
    assert Path(got).stat().st_size == len(b'safetensors-bytes')
    assert farm[-1] == f'rm -rf {OUT_DIR}/nova'
    # лора идёт через stdout, stderr — в файл: иначе `cat` молча не найдёт весов
    assert 'cat ' in spawns['cmds'][0] and 'docker exec comfyui cat ' in spawns['cmds'][0]


def test_pull_keeps_weights_on_farm_when_file_came_empty(monkeypatch, tmp_path):
    """Пустой забор — провал И уборки нет: ферма остаётся единственным местом, где веса."""
    farm = _farm(monkeypatch, {'rm -rf': ''})
    _spawns(monkeypatch, b'')
    out = _out(tmp_path)
    with pytest.raises(RuntimeError, match='снялась пустой'):
        lora_mod._pull('u@farm', '', WEIGHTS, out, 'nova')
    assert not any('rm -rf' in c for c in farm)
    assert Path(out, 'nova.safetensors').stat().st_size == 0


def test_cli_help_names_farm_options():
    """Дым: `--help` CLI не трогает ферму и перечисляет параметры прогона."""
    proc = subprocess.run([sys.executable, '-m', 'comfyui_.trainer.comfyui_trainer_lora', '--help'],
                          cwd=REPO, env={'PYTHONPATH': str(REPO)}, capture_output=True,
                          text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    assert '--farm-ssh' in proc.stdout and '--dataset' in proc.stdout and '--buckets' in proc.stdout


# ————— подделки —————

class _Clock:
    """Подставное `time`: `sleep` двигает часы, не засыпая; `monotonic` — эти же часы.

    Счётчик в `monotonic` — сторож: круг опроса без паузы морозит часы и крутится
    вечно, а тест обязан падать, а не висеть.
    """

    LIMIT = 10_000

    def __init__(self, start=1000.0):
        self.now = start
        self.slept = []
        self.ticks = 0

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds

    def monotonic(self):
        self.ticks += 1
        if self.ticks > self.LIMIT:
            raise RuntimeError('часы не движутся: в круге опроса пропала пауза')
        return self.now


def _gib(gib):
    """Что возвращает ферма на `grep MemAvailable … | tr -cd 0-9\\n`: кибибайты числом."""
    return f'{int(gib * 2 ** 20)}'


def _drop():
    """Значение-осечка: такой ответ `_sh` бросает, как настоящий оборванный ssh."""
    return subprocess.CalledProcessError(255, ['ssh'], b'', b'Connection timed out')


_MARKERS = ('MemAvailable', 'ls ', 'setsid', 'rm -rf', 'pgrep', 'tail')


def _farm(monkeypatch, answers):
    """Подмена `_sh`: ответ по первому узнавшемуся признаку команды; список значений — по кругам.

    Неузнанная команда — провал теста, а не пустой ответ: иначе новый запрос
    фермы тихо получил бы «ничего» и тест врал бы о поведении драйвера.

    Возвращает список shell-строк, уходивших на ферму: по ним и проверяются решения.
    """
    calls = []
    round_ = {}

    def fake(host, container, sh):
        calls.append(sh)
        for marker in _MARKERS:
            if marker not in sh or marker not in answers:
                continue
            val = answers[marker]
            if isinstance(val, list):
                i = round_.get(marker, 0)
                round_[marker] = i + 1
                val = val[min(i, len(val) - 1)]
            if isinstance(val, Exception):
                raise val
            return val
        raise AssertionError(f'ферме неизвестно что отвечать: {sh!r}')

    monkeypatch.setattr(lora_mod, '_sh', fake)
    return calls


def _ok_answers(alive='нет', poll=None):
    """Ферма, готовая к прогону: памяти с запасом, трейнера нет, веса сняты первым же кругом."""
    return {'MemAvailable': _gib(120), 'pgrep': alive, 'setsid': 'запущено',
            'ls ': poll if poll is not None else f'жив\n{WEIGHTS}', 'rm -rf': '', 'tail': ''}


def _spawns(monkeypatch, weights):
    """Подмена `subprocess.run` модуля: конфиг — в `input`, лора — прямо в файл из `stdout`.

    Как и настоящий `subprocess`, подделка не терпит `capture_output` рядом с
    `stdout`: на этом сочетании забор весов падал всегда.
    """
    seen = {'yml': None, 'cmds': [], 'args': []}

    def fake(cmd, **kw):
        seen['cmds'].append(' '.join(cmd))
        seen['args'].append(cmd)
        if kw.get('input'):
            seen['yml'] = kw['input'].decode()
        if 'stdout' in kw and kw.get('capture_output'):
            raise ValueError('stdout and stderr arguments may not be used with capture_output')
        if 'stdout' in kw:
            kw['stdout'].write(weights)
        return subprocess.CompletedProcess(cmd, 0, stdout=b'', stderr=b'')

    monkeypatch.setattr(lora_mod.subprocess, 'run', fake)
    return seen


def _out(tmp_path):
    out = tmp_path / 'loras'
    out.mkdir(parents=True, exist_ok=True)
    return str(out)


def _lora(tmp_path, farm, *, spawns=None, out_dir=None, **over):
    """Прогон с подставными фермой и часами. `farm` — список вызовов из `_farm`: он же сторож.

    Ферма обязана быть подставленной заранее: без этого `_sh` ушёл бы на настоящий ssh.
    """
    assert isinstance(farm, list), 'ферма обязана быть подставной (_farm)'
    assert spawns is not None, 'subprocess.run обязан быть подставлен (_spawns)'
    kw = dict(name='nova', dataset='/f/frames', base='/f/flux1-diffusers',
              vae='/f/ae.safetensors', rank=16, alpha=16, lr=4e-4, steps=1500,
              seed=7, out=out_dir or _out(tmp_path), farm_ssh='u@farm',
              farm_container='comfyui', toolkit=TOOLKIT, output_dir=OUT_DIR,
              buckets=(512, 768), timeout=600)
    kw.update(over)
    return comfyui_trainer_lora(kw.pop('name'), kw.pop('dataset'), **kw)
