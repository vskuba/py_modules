"""Тесты вердикта о трейнере — офлайн: `subprocess` подменён, ssh и grep не живые.

Вердикт — арифметика из трёх чисел фермы: патч энкодеров 2/2, непропатченных
мест 0, симлинков базы 2/2. Проверка обязана называть, ЧТО слетело, — иначе
ночная сборка молча выдаёт generic-лицо. Отдельным тестом — баг: модуль зовёт
`comfyui_trainer_wrap`, не импортируя его.
"""
import subprocess
import sys
from pathlib import Path

import pytest

import comfyui_.trainer.comfyui_trainer_toolkit as tkl
from comfyui_.trainer.comfyui_trainer_base import comfyui_trainer_wrap

REPO = Path(__file__).resolve().parents[2]
WHOLE = '2 0 2'


def _ssh(monkeypatch, out=WHOLE, raises=None):
    """Подмена `subprocess.run`: ответ grep'ов наружу, вызовы — списком.

    `raises` бросает на каждом прогоне, как `check=True` на оборванном ssh.
    """
    calls = []

    def fake(cmd, **kw):
        calls.append({'cmd': cmd, 'input': kw.get('input', ''), 'timeout': kw.get('timeout'),
                      'check': kw.get('check', False)})
        if raises:
            raise raises
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr='')

    monkeypatch.setattr(tkl.subprocess, 'run', fake)
    return calls


def _check(monkeypatch, out=WHOLE, container='comfyui', raises=None):
    """Вердикт с подставленной фермой.

    Имя `comfyui_trainer_wrap` вмазано в модуль: сам модуль его не импортирует,
    см. `test_check_runs_on_its_own_imports`.
    """
    monkeypatch.setattr(tkl, 'comfyui_trainer_wrap', comfyui_trainer_wrap, raising=False)
    calls = _ssh(monkeypatch, out, raises=raises)
    return tkl.comfyui_trainer_toolkit_check(toolkit='/opt/aitk', base='/opt/base',
                                            farm_ssh='u@farm', farm_container=container), calls


# ————— вердикт —————

def test_verdict_ok_when_everything_intact(monkeypatch):
    """Всё на месте — вердикт «цел» и ни слова про беду: по нему решают, гнать ли трейн."""
    verdict, _ = _check(monkeypatch, WHOLE)
    assert verdict == 'трейнер цел: патч энкодеров 2/2, симлинки базы 2/2'
    assert 'слетело' not in verdict


def test_verdict_names_lost_encoder_patch_count(monkeypatch):
    """Патча нет (0/2) — вердикт числу и маркеру: без него модель строится из конфига-дефолта."""
    verdict, _ = _check(monkeypatch, '0 0 2')
    assert verdict.startswith('слетело: ')
    assert 'патч энкодеров' in verdict and '0/2' in verdict
    assert tkl.COMFYUI_TRAINER_TOOLKIT_PATCH_MARKER in verdict


def test_verdict_names_unpatched_sites(monkeypatch):
    """Непропатченные места (3) — назвать число: там from_pretrained без `config=`."""
    verdict, _ = _check(monkeypatch, '2 3 2')
    assert 'слетело' in verdict and 'непропатченных мест' in verdict and ' 3 ' in verdict
    assert tkl.COMFYUI_TRAINER_TOOLKIT_UNPATCHED in verdict


def test_verdict_names_missing_base_symlinks(monkeypatch):
    """Симлинка базы нет (1/2) — загрузчик его требует, и вердикт это говорит."""
    verdict, _ = _check(monkeypatch, '2 0 1')
    assert 'слетело' in verdict and 'симлинков' in verdict and '1/2' in verdict


def test_verdict_lists_every_broken_part(monkeypatch):
    """Слетело всё сразу — в вердикте все три беды, а не первая: чинят за один заход."""
    verdict, _ = _check(monkeypatch, '1 1 0')
    assert verdict.startswith('слетело: ')
    parts = verdict.removeprefix('слетело: ').split('; ')
    assert len(parts) == 3
    assert [p for p in parts if 'патч' in p] and [p for p in parts if 'непропатченных' in p]
    assert [p for p in parts if 'симлинков' in p]


# ————— как устроен запрос —————

def test_probe_greps_toolkit_file_and_base_links(monkeypatch):
    """Один ssh с grep'ами по файлу трейнера и по обоим энкодерам базы; флаг `-i` при вводе."""
    _, calls = _check(monkeypatch)
    assert calls[0]['cmd'] == ['ssh', 'u@farm', 'docker exec -i comfyui bash -s']
    probe = calls[0]['input']
    assert probe.count('/opt/aitk/toolkit/stable_diffusion_model.py') == 2   # оба grep'а
    assert 'for d in text_encoder text_encoder_2' in probe                    # оба энкодера
    assert '/opt/base/$d/model.safetensors' in probe
    assert tkl.COMFYUI_TRAINER_TOOLKIT_PATCH_MARKER in probe
    assert probe.count(tkl.COMFYUI_TRAINER_TOOLKIT_UNPATCHED) == 1


def test_probe_bounded_by_its_own_timeout(monkeypatch):
    """Повисший ssh к спящей ферме не держит вызывающего до TCP-таймаута ядра."""
    _, calls = _check(monkeypatch)
    assert calls[0]['timeout'] == tkl.COMFYUI_TRAINER_TOOLKIT_TIMEOUT == 120.0
    assert calls[0]['check'] is True


def test_probe_without_container_greps_on_the_host(monkeypatch):
    """Контейнер пуст — grep'ы на хосте, без `docker exec` (иначе пустой аргумент и шум)."""
    _, calls = _check(monkeypatch, container='')
    assert calls[0]['cmd'] == ['ssh', 'u@farm', 'bash -s']


def test_farm_failure_is_not_swallowed(monkeypatch):
    """SSH оборвался — наружу `CalledProcessError`, а не вердикт «цело» на пустом выводе."""
    with pytest.raises(subprocess.CalledProcessError):
        _check(monkeypatch, raises=subprocess.CalledProcessError(255, ['ssh']))


def test_cli_help_names_farm_options():
    """Дым: `--help` CLI не трогает ферму и перечисляет параметры."""
    proc = subprocess.run([sys.executable, '-m', 'comfyui_.trainer.comfyui_trainer_toolkit',
                           '--help'], cwd=REPO, env={'PYTHONPATH': str(REPO)},
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    assert '--farm-ssh' in proc.stdout and '--farm-container' in proc.stdout
    assert '--toolkit' in proc.stdout and '--base' in proc.stdout


@pytest.mark.xfail(strict=True, raises=NameError,
                   reason='BUG: comfyui_trainer_toolkit_check зовёт comfyui_trainer_wrap '
                          '(строка сборки ssh argv), но в модуле импортирован только '
                          'subprocess — любой вызов кончается NameError')
def test_check_runs_on_its_own_imports(monkeypatch):
    """Модуль обязан работать сам по себе: без подстановки имени извне вердикт не получить."""
    _ssh(monkeypatch, WHOLE)
    assert tkl.comfyui_trainer_toolkit_check(toolkit='/opt/aitk', base='/opt/base',
                                             farm_ssh='u@farm',
                                             farm_container='comfyui') == 'трейнер цел: патч энкодеров 2/2, симлинки базы 2/2'
