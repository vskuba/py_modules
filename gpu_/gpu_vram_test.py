"""Тесты `gpu_vram`: разбор CSV от nvidia-smi, фильтр плат, транспорт — офлайн.

Видеокарт и фермы здесь нет: `subprocess.run` и `ssh_x` подставные. Проверяется
настоящая логика — нарезка полей из CSV (имя модели с запятой не должно размазывать
числа), фильтр по номеру платы, коды «нет драйвера» и «таймаут», JSON-выдача CLI.
"""
import json
import runpy
import subprocess
import sys
from types import SimpleNamespace

import pytest

import gpu_.gpu_vram as gpu_vram
import ssh_.ssh_x as ssh_x_module
from gpu_.gpu_vram import gpu_vram_procs, gpu_vram_stat

STAT_TWO_GPUS = (
    '0, 24576, 100, 24476, 0, NVIDIA GeForce RTX 4090\n'
    '1, 95852, 812, 95040, 33, NVIDIA GH200 480GB, HBM3e\n'
)

PROCS_ROWS = (
    '12345, 12000, python\n'
    '7, 64, /usr/bin/python3, batch worker\n'
)


# ————— платы: команда и разбор —————

def test_stat_query_is_full_nvidia_smi_command(monkeypatch):
    """Команда собирается из константы: поля, csv без единиц, потолок доезжает до run."""
    runner = _Run()
    _local(monkeypatch, runner)
    gpu_vram_stat()
    argv, kwargs = runner.calls[0]
    assert argv == ['nvidia-smi', '--query-gpu=' + gpu_vram.GPU_VRAM_QUERY,
                    '--format=csv,noheader,nounits']
    assert kwargs['timeout'] == gpu_vram.GPU_VRAM_TIMEOUT
    assert kwargs['capture_output'] is True and kwargs['text'] is True


def test_stat_parses_every_field_of_every_board(monkeypatch):
    """Две платы — шесть полей каждая; сырые `code`/`output`/`error` остаются в ответе."""
    _local(monkeypatch, _Run(out=STAT_TWO_GPUS))
    out = gpu_vram_stat()
    assert out['code'] == 0 and out['error'] == ''
    assert out['gpus'] == [
        {'index': 0, 'total_mib': 24576, 'used_mib': 100, 'free_mib': 24476,
         'util': 0, 'name': 'NVIDIA GeForce RTX 4090'},
        {'index': 1, 'total_mib': 95852, 'used_mib': 812, 'free_mib': 95040,
         'util': 33, 'name': 'NVIDIA GH200 480GB, HBM3e'},
    ]


def test_stat_model_name_with_comma_does_not_shift_numbers(monkeypatch):
    """Имя модели — последнее поле именно поэтому: запятая внутри него не сдвигает числа."""
    _local(monkeypatch, _Run(out='1, 95852, 812, 95040, 33, NVIDIA GH200 480GB, HBM3e\n'))
    [board] = gpu_vram_stat()['gpus']
    assert board['total_mib'] == 95852 and board['util'] == 33
    assert board['name'] == 'NVIDIA GH200 480GB, HBM3e'


def test_stat_filter_keeps_only_requested_board(monkeypatch):
    """`gpu=1` — в ответе только плата с index 1, остальные вырезаны."""
    _local(monkeypatch, _Run(out=STAT_TWO_GPUS))
    boards = gpu_vram_stat(1)['gpus']
    assert [b['index'] for b in boards] == [1]


def test_stat_filter_without_match_gives_empty_list(monkeypatch):
    """Платы N нет — пустой список при живом запросе, а не выдуманный ноль."""
    _local(monkeypatch, _Run(out=STAT_TWO_GPUS))
    out = gpu_vram_stat(7)
    assert out['code'] == 0 and out['gpus'] == []


def test_stat_skips_lines_that_are_not_records(monkeypatch):
    """Пустые строки и человеческий текст драйвер вместо строк плат — мимо, валидная — в деле."""
    _local(monkeypatch, _Run(out='\nNo devices were found\n0, 100, 200\n0, 1, 2, 3, 4, OK GPU\n'))
    boards = gpu_vram_stat()['gpus']
    assert [b['index'] for b in boards] == [0]


def test_stat_silent_counters_become_zero_not_crash(monkeypatch):
    """Молчание драйвера (`[N/A]`, GB10) — нули в числах, имя читается целиком."""
    _local(monkeypatch,
           _Run(out='0, [N/A], 0, 0, [Not Supported], NVIDIA GB10 (Granite River) DRAM\n'))
    [board] = gpu_vram_stat()['gpus']
    assert board['total_mib'] == 0 and board['util'] == 0
    assert board['name'] == 'NVIDIA GB10 (Granite River) DRAM'


# ————— держатели памяти —————

def test_procs_query_and_parsing(monkeypatch):
    """`--query-compute-apps` со своими полями; pid и MiB — числа, имя держит запятые."""
    runner = _Run(out=PROCS_ROWS)
    _local(monkeypatch, runner)
    out = gpu_vram_procs()
    argv, _ = runner.calls[0]
    assert argv == ['nvidia-smi', '--query-compute-apps=' + gpu_vram.GPU_PROCS_QUERY,
                    '--format=csv,noheader,nounits']
    assert out['procs'] == [
        {'pid': 12345, 'used_mib': 12000, 'name': 'python'},
        {'pid': 7, 'used_mib': 64, 'name': '/usr/bin/python3, batch worker'},
    ]


def test_procs_skips_junk_lines(monkeypatch):
    """Строка-сообщение вместо списка процессов — не запись, в `procs` не лезет."""
    _local(monkeypatch, _Run(out='No running processes found\n\n42, 8, x\n'))
    assert gpu_vram_procs()['procs'] == [{'pid': 42, 'used_mib': 8, 'name': 'x'}]


# ————— ошибки транспорта —————

def test_stat_without_driver_returns_minus_one(monkeypatch):
    """Нет `nvidia-smi` — `code` = -1 и понятное слово, а не исключение наружу."""
    _local(monkeypatch, _Run(raises=FileNotFoundError('nvidia-smi')))
    out = gpu_vram_stat()
    assert out['code'] == -1 and 'nvidia-smi' in out['error']
    assert out['gpus'] == []


def test_stat_timeout_returns_minus_one_with_limit(monkeypatch):
    """Потолок истёк — `code` = -1, в `error` назван сам лимит."""
    _local(monkeypatch, _Run(raises=subprocess.TimeoutExpired('nvidia-smi', 7)))
    out = gpu_vram_stat(timeout=7)
    assert out['code'] == -1 and out['gpus'] == []
    assert '7' in out['error']


def test_stat_nonzero_rc_and_stderr_pass_through(monkeypatch):
    """Драйвер ответил не нулём — код и stderr видны вызывающему как есть."""
    _local(monkeypatch, _Run(rc=1, err='GPU is lost'))
    out = gpu_vram_stat()
    assert out['code'] == 1 and out['error'] == 'GPU is lost' and out['gpus'] == []


def test_procs_without_driver_returns_minus_one(monkeypatch):
    """Процессы без драйвера — тот же контракт: -1 и пусто, без исключения."""
    _local(monkeypatch, _Run(raises=FileNotFoundError('nvidia-smi')))
    out = gpu_vram_procs()
    assert out['code'] == -1 and out['procs'] == []


# ————— поход на ферму —————

def test_stat_with_host_goes_through_ssh_x_not_local(monkeypatch):
    """`host` задан — команда уезжает целиком в `ssh_x`, локального subprocess нет."""
    calls = _ssh({'code': 0, 'output': STAT_TWO_GPUS, 'error': ''}, monkeypatch)
    _local(monkeypatch, _Run(raises=AssertionError('с host ход через ssh_x, не subprocess')))
    out = gpu_vram_stat(host='user@farm', timeout=12)
    target, script, kwargs = calls[0]
    assert target == 'user@farm'
    assert script == ('nvidia-smi --query-gpu=' + gpu_vram.GPU_VRAM_QUERY +
                      ' --format=csv,noheader,nounits')
    assert kwargs['timeout'] == 12
    assert [b['index'] for b in out['gpus']] == [0, 1]


def test_procs_host_answer_is_parsed_like_local(monkeypatch):
    """Ответ с фермы разбирается теми же правилами, что и локальный."""
    _ssh({'code': 0, 'output': PROCS_ROWS, 'error': ''}, monkeypatch)
    _local(monkeypatch, _Run(raises=AssertionError('с host ход через ssh_x, не subprocess')))
    out = gpu_vram_procs(host='user@farm')
    assert out['code'] == 0 and len(out['procs']) == 2


# ————— CLI —————

def test_cli_prints_json_and_exits_zero(monkeypatch, capsys):
    """CLI без флагов: JSON с полем `gpus`, код возврата 0; `--gpu` режет выборку."""
    code = _cli(monkeypatch, _Run(out=STAT_TWO_GPUS), ['gpu_vram', '--gpu', '1'])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload['code'] == 0
    assert [b['index'] for b in payload['gpus']] == [1]


def test_cli_procs_flag_queries_holders(monkeypatch, capsys):
    """`--procs` — запрос про процессы, в JSON поле `procs`, а не `gpus`."""
    code = _cli(monkeypatch, _Run(out=PROCS_ROWS), ['gpu_vram', '--procs'])
    assert code == 0
    payload = json.loads(capsys.readouterr().out)
    assert [p['pid'] for p in payload['procs']] == [12345, 7]
    assert 'gpus' not in payload


def test_cli_driver_error_exits_one(monkeypatch, capsys):
    """Драйвер молчит — JSON с `code` = -1 всё равно напечатан, выход с единицей."""
    code = _cli(monkeypatch, _Run(raises=FileNotFoundError('nvidia-smi')), ['gpu_vram'])
    assert code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload['code'] == -1 and payload['gpus'] == []


# ————— подставные —————

def _cli(monkeypatch, runner, argv):
    """CLI как есть: модуль исполняется заново, subprocess подставной, argv заготовлен."""
    monkeypatch.setattr(subprocess, 'run', runner)
    monkeypatch.delitem(sys.modules, 'gpu_.gpu_vram', raising=False)
    monkeypatch.setattr(sys, 'argv', argv)
    with pytest.raises(SystemExit) as exc:
        runpy.run_module('gpu_.gpu_vram', run_name='__main__')
    return exc.value.code


class _Run:
    """Подставной `subprocess.run`: помнит argv с kwargs, отдаёт заготовленный результат."""

    def __init__(self, out='', rc=0, err='', raises=None):
        self.calls = []
        self._out, self._rc, self._err, self._raises = out, rc, err, raises

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        if self._raises is not None:
            raise self._raises
        return SimpleNamespace(returncode=self._rc, stdout=self._out, stderr=self._err)


def _local(monkeypatch, runner):
    """Субпроцесс модуля — через подделку, stdlib `subprocess` не трогаем."""
    monkeypatch.setattr(gpu_vram, 'subprocess',
                        SimpleNamespace(run=runner, TimeoutExpired=subprocess.TimeoutExpired))


def _ssh(result, monkeypatch):
    """Подставной `ssh_x`: помнит вызовы, отдаёт копию `result`."""
    calls = []

    def fake(target, script, **kwargs):
        calls.append((target, script, kwargs))
        return dict(result)

    monkeypatch.setattr(ssh_x_module, 'ssh_x', fake)
    return calls
