"""Тесты сборки базы трейнера — офлайн: `subprocess` подменён, фермы, ssh и сети нет.

Проверяются решения, а не вызовы подделок: «контейнер пуст — инструмент стоит НА
ХОСТЕ», подстановка путей и зеркала в текст конвертера, порядок прогонов (залить
скрипт → собрать → стереть), разметка имён VAE в тексте конвертера и то, что сбой
фермы не глотается.
"""
import re
import subprocess
import sys
from pathlib import Path

import pytest

import comfyui_.trainer.comfyui_trainer_base as base_mod
from comfyui_.trainer.comfyui_trainer_base import (COMFYUI_TRAINER_BASE_REPO,
                                                   comfyui_trainer_base,
                                                   comfyui_trainer_wrap)

REPO = Path(__file__).resolve().parents[2]


# ————— обёртка команды фермы —————

def test_wrap_puts_command_into_named_container():
    """Контейнер назван — команда идёт через `docker exec`, без `-i` на пустом вводе."""
    assert comfyui_trainer_wrap('comfyui', 'nvidia-smi') == 'docker exec comfyui nvidia-smi'


def test_wrap_stdin_needs_the_interactive_flag():
    """Скрипт скармливают по stdin: без `-i` docker закрывает ввод, и `bash -s` пустой."""
    assert comfyui_trainer_wrap('comfyui', 'bash -s', stdin=True) == 'docker exec -i comfyui bash -s'


@pytest.mark.parametrize('container', ['', '   ', None])
def test_wrap_without_container_runs_command_on_host(container):
    """Пустой контейнер — инструмент на хосте: `docker` в команду не попадает вообще.

    ⚠ Прежний вариант давал `docker exec -i  bash -s`: docker ругался на пустой
    аргумент, и это выглядело как «ферма недоступна».
    """
    cmd = comfyui_trainer_wrap(container, 'bash -s', stdin=True)
    assert cmd == 'bash -s'
    assert 'docker' not in cmd


# ————— сборка папки базы —————

def _farm(monkeypatch, *, stdout='готово: /f/base', fails=None):
    """Подмена `subprocess.run`: команды в список, `fails` — подстрока команды-ловушки.

    Ловушка бросает `CalledProcessError`, как настоящий `check=True`: провал фермы
    видно по факту, а не по тому, что подделка договорилась молчать.
    """
    calls = []

    def fake(cmd, **kw):
        calls.append({'cmd': cmd, 'input': kw.get('input'), 'check': kw.get('check', False)})
        if fails and fails in ' '.join(cmd):
            raise subprocess.CalledProcessError(255, cmd, b'', b'Connection closed by remote host')
        return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr='')

    monkeypatch.setattr(base_mod.subprocess, 'run', fake)
    return calls


def _base(**over):
    kw = dict(src='/f/flux1-dev.safetensors', dst='/f/flux1-diffusers',
              farm_ssh='user@farm', farm_container='comfyui')
    kw.update(over)
    return comfyui_trainer_base(**kw)


def test_script_carries_src_dst_and_mirror(monkeypatch):
    """Скрипт улетает на ферму без заглушек: пути и зеркало вписаны в текст."""
    calls = _farm(monkeypatch)
    _base(repo='https://mirror.example/FLUX.1-dev-diffusers/resolve/main')
    script = calls[0]['input'].decode()
    assert "SRC = '/f/flux1-dev.safetensors'" in script
    assert "DST = Path('/f/flux1-diffusers')" in script
    assert "REPO = 'https://mirror.example/FLUX.1-dev-diffusers/resolve/main'" in script
    for stub in ('__SRC__', '__DST__', '__REPO__'):
        assert stub not in script, stub


def test_default_mirror_is_ungated_repo(monkeypatch):
    """Без своего `repo` — зеркало по умолчанию: gated-репозиторий даёт 401 на конфигах."""
    calls = _farm(monkeypatch)
    _base()
    assert f"REPO = '{COMFYUI_TRAINER_BASE_REPO}'" in calls[0]['input'].decode()
    assert COMFYUI_TRAINER_BASE_REPO.startswith('https://huggingface.co/')


def test_script_uploads_through_interactive_exec(monkeypatch):
    """Заливка скрипта — `bash -c "cat > …"` с `-i`: без stdin-флага файл вышел бы пустым."""
    calls = _farm(monkeypatch)
    _base()
    assert calls[0]['cmd'] == ['ssh', 'user@farm',
                              'docker exec -i comfyui bash -c "cat > /tmp/comfyui_trainer_base.py"']


def test_ssh_address_is_split_into_flags(monkeypatch):
    """Адрес несёт флаги: `-i ключ -o …` уходят отдельными аргументами, а не одним куском."""
    calls = _farm(monkeypatch)
    _base(farm_ssh='-i /keys/farm -o StrictHostKeyChecking=no root@10.0.0.9')
    assert calls[0]['cmd'][:5] == ['ssh', '-i', '/keys/farm',
                                  '-o', 'StrictHostKeyChecking=no']
    assert calls[0]['cmd'][5] == 'root@10.0.0.9'


def test_converter_is_wiped_after_the_run(monkeypatch):
    """Ферма — не склад: после сборки скрипт стёрт, а вызывающему вернут каталог базы."""
    calls = _farm(monkeypatch)
    assert _base() == '/f/flux1-diffusers'
    assert 'rm -f /tmp/comfyui_trainer_base.py' in calls[-1]['cmd'][-1]
    assert 'docker exec comfyui rm -f' in calls[-1]['cmd'][-1]
    assert 'aitk/bin/python /tmp/comfyui_trainer_base.py' in calls[1]['cmd'][-1]


def test_every_farm_run_is_checked(monkeypatch):
    """Все прогоны с `check=True`: иначе провалившийся конверт молча вернул бы путь базы."""
    calls = _farm(monkeypatch)
    _base()
    assert calls and all(c['check'] is True for c in calls)


def test_farm_failure_is_not_swallowed(monkeypatch):
    """SSH оборвался на прогоне — наружу идёт `CalledProcessError` со словом фермы."""
    _farm(monkeypatch, fails='aitk/bin/python')
    with pytest.raises(subprocess.CalledProcessError) as err:
        _base()
    assert err.value.returncode == 255


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason='BUG: прогоны конвертера в comfyui_trainer_base идут через '
                          '`docker exec {farm_container}` напрямую, минуя '
                          'comfyui_trainer_wrap: при пустом контейнере (инструмент на '
                          'хосте — см. докстринг wrap) получается `docker exec  python …`')
def test_host_mode_runs_converter_on_the_host(monkeypatch):
    """Пустой контейнер — конвертер и уборка без docker, той же командой, что и заливка."""
    calls = _farm(monkeypatch)
    _base(farm_container='')
    assert calls[0]['cmd'][-1] == 'bash -c "cat > /tmp/comfyui_trainer_base.py"'
    for c in calls[1:]:
        assert 'docker exec' not in c['cmd'][-1], c['cmd'][-1]


# ————— размечка имён в тексте конвертера —————

def _converter_func(name: str):
    """Функция из текста конвертера, поднятая без torch: `subs` зависит только от `re`.

    Разметка имён — единственное решение конвертера, проверяемое офлайн (остальное
    требует torch, diffusers и 17 ГиБ весов), и вынуть её можно, ничего не подделывая.
    """
    lines = base_mod.COMFYUI_TRAINER_BASE_SCRIPT.splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith(f'def {name}(')), None)
    if start is None:
        pytest.fail(f'в тексте конвертера нет функции {name}: разметку имён перенесли?')
    body = [lines[start]]
    for line in lines[start + 1:]:
        if line.strip() and not line.startswith((' ', '\t')):
            break
        body.append(line)
    ns: dict = {'re': re}
    exec('\n'.join(body), ns)
    return ns[name]


@pytest.fixture(scope='module')
def subs():
    return _converter_func('subs')


@pytest.mark.parametrize('comfy, diffusers', [
    ('encoder.down.2.block.0.conv1', 'encoder.down_blocks.2.resnets.0.conv1'),
    ('encoder.down.1.downsample.conv', 'encoder.down_blocks.1.downsamplers.0.conv'),
    ('decoder.up.2.block.1.nin_shortcut', 'decoder.up_blocks.1.resnets.1.conv_shortcut'),
    ('decoder.up.0.upsample.conv', 'decoder.up_blocks.3.upsamplers.0.conv'),
    ('decoder.mid.block_2.norm1', 'decoder.mid_block.resnets.1.norm1'),
    ('decoder.mid.attn_1.q', 'decoder.mid_block.attentions.0.to_q'),
    ('decoder.mid.attn_1.proj_out', 'decoder.mid_block.attentions.0.to_out.0'),
    ('decoder.norm_out.conv', 'decoder.conv_norm_out.conv'),
    ('quant_conv.weight', 'quant_conv.weight'),
])
def test_converter_maps_comfy_vae_names_to_diffusers(subs, comfy, diffusers):
    """Имена VAE из монолита — в раскладку diffusers: номера `up` разворачиваются, `block_2` → `resnets.1`.

    Ошибка здесь молча калечит базу: веса лягут не в те слои, а трейнер получит
    «не покрыто N» или, хуже, соберётся и будет учить мусор.
    """
    assert subs(comfy) == diffusers


# ————— CLI —————

def test_cli_help_names_farm_options():
    """Дым: `--help` CLI не трогает ферму и перечисляет обязательные параметры фермы."""
    proc = subprocess.run([sys.executable, '-m', 'comfyui_.trainer.comfyui_trainer_base', '--help'],
                          cwd=REPO, env={'PYTHONPATH': str(REPO)}, capture_output=True,
                          text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert '--farm-ssh' in proc.stdout and '--farm-container' in proc.stdout
    assert '--repo' in proc.stdout
