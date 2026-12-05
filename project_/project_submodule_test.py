"""`project_submodule_test`: команда принадлежит проекту, а не чекауту, откуда её позвали.

Сцена — голый origin и два чекаута одного репозитория, как в жизни: самостоятельный
(там правят линию) и submodule `<проекта>/py_modules` (там указатель). Сети нет:
fetch не зовём, бары приезжают с clone'ом. Проверяется ровно то, чем сломался
05.12.2026: PYTHONPATH на самостоятельный чекаут не должен уносить в него ни
`state`, ни `bump` (`docs/project_submodule.md`, §4).
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import project_.project_submodule as psm


def _git(cwd, *args):
    return subprocess.run(
        ['git', '-C', str(cwd), '-c', 'user.name=t', '-c', 'user.email=t@t',
         '-c', 'commit.gpgsign=false', *args],
        check=True, capture_output=True, text=True).stdout


def _sha(repo):
    return _git(repo, 'rev-parse', 'HEAD').strip()


def _write(way, text):
    way.parent.mkdir(parents=True, exist_ok=True)
    way.write_text(text, encoding='utf-8')


def _scene(tmp_path, submodule_on_branch=False):
    """origin/master = c2; указатель проекта = c1; standalone — на c2 и на ветке master.

    Submodule-чекаут по умолчанию отсоединён на c1 — в состоянии, куда его
    ставит `git submodule update`. С `submodule_on_branch=True` чекаут остаётся
    на ветке master — как если бы в подмодуль зашли руками. Возвращает
    (origin, standalone, project, c1, c2).
    """
    origin = tmp_path / 'origin.git'
    _git(tmp_path, 'init', '-q', '--bare', str(origin))
    seed = tmp_path / 'seed'
    _write(seed / 'a.txt', 'c1\n')
    _git(seed, 'init', '-q', '-b', 'master')
    _git(seed, 'add', '-A')
    _git(seed, 'commit', '-q', '-m', 'c1')
    c1 = _sha(seed)
    _git(seed, 'push', '-q', str(origin), 'master')
    _write(seed / 'a.txt', 'c1\nc2\n')
    _git(seed, 'add', '-A')
    _git(seed, 'commit', '-q', '-m', 'c2')
    c2 = _sha(seed)
    _git(seed, 'push', '-q', str(origin), 'master')

    standalone = tmp_path / 'standalone'
    _git(tmp_path, 'clone', '-q', str(origin), str(standalone))

    project = tmp_path / 'project'
    _write(project / 'main.py', '# project\n')
    _git(project, 'init', '-q', '-b', 'master')
    sub = project / 'py_modules'
    _git(project, 'clone', '-q', str(origin), str(sub))       # clone внутри — это gitlink
    if not submodule_on_branch:
        _git(sub, 'checkout', '-q', '--detach', c1)
    _write(project / '.gitmodules',
           f'[submodule "py_modules"]\n\tpath = py_modules\n\turl = {origin}\n')
    _git(project, 'add', '-A')
    _git(project, 'commit', '-q', '-m', 'указатель')
    return origin, standalone, project, c1, c2


def test_state_targets_project_from_cwd_not_module_checkout(tmp_path, monkeypatch):
    """PYTHONPATH на самостоятельный чекаут, cwd — проект: state отвечает по проекту."""
    _, standalone, project, c1, c2 = _scene(tmp_path)
    monkeypatch.chdir(project)                    # модуль при этом живёт в standalone-чекауте хоста
    s = psm.project_submodule_state(fetch=False)
    assert s['project'] == str(project) and s['layer'] == str(project / 'py_modules')
    assert s['gitlink'] == c1 and s['checkout'] == c1 and s['synced']
    assert s['pushed'] and s['remote'] == 'origin/master' and s['behind'] == 1


def test_bump_moves_project_submodule_not_standalone_checkout(tmp_path, monkeypatch):
    """Тот же случай, но bump: двигается submodule проекта, standalone не тронут."""
    _, standalone, project, c1, c2 = _scene(tmp_path)
    monkeypatch.chdir(project)
    r = psm.project_submodule_bump(line='origin/master')
    assert r['sha'] == c2 and not r['merged']
    assert r['project'] == str(project) and r['layer'] == str(project / 'py_modules')
    assert 'a.txt' in ' '.join(r['files'])
    assert _sha(project / 'py_modules') == c2
    # самостоятельный чекаут не сдвинут и не отсоединён — та самая гарантия:
    assert _sha(standalone) == c2
    assert _git(standalone, 'symbolic-ref', 'HEAD').strip() == 'refs/heads/master'


def test_standalone_checkout_without_project_refused(tmp_path, monkeypatch):
    """Ни cwd, ни модуль не указывают на проект — отказ словами, чекаут цел."""
    outside = tmp_path / 'outside'
    outside.mkdir()
    monkeypatch.chdir(outside)
    here = Path(psm.__file__).resolve().parents[1]     # самостоятельный чекаут слоя
    head = _git(here, 'symbolic-ref', 'HEAD')
    for call in (lambda: psm.project_submodule_state(fetch=False),
                 lambda: psm.project_submodule_bump()):
        try:
            call()
            assert False, 'молча не проходит'
        except ValueError as err:
            assert str(here) in str(err) and '--project' in str(err)
            assert 'самостоятельный' in str(err)
    assert _git(here, 'symbolic-ref', 'HEAD') == head  # ни bump, ни state его не тронули


def test_bump_refuses_to_detach_checkout_on_branch(tmp_path, monkeypatch):
    """Чекаут на ветке — bump отказывает до любого движения; state его читает."""
    _, _, project, _, c2 = _scene(tmp_path, submodule_on_branch=True)
    monkeypatch.chdir(project)
    sub = project / 'py_modules'
    try:
        psm.project_submodule_bump(line='origin/master')
        assert False, 'чекаут с ветки не сходил'
    except ValueError as err:
        assert str(sub) in str(err) and 'master' in str(err)
    assert _sha(sub) == c2
    assert _git(sub, 'symbolic-ref', 'HEAD').strip() == 'refs/heads/master'
    s = psm.project_submodule_state(fetch=False)   # чтение — можно и с ветки
    assert s['gitlink'] == c2 and s['checkout'] == c2


def test_module_inside_submodule_finds_its_project(tmp_path, monkeypatch):
    """cwd вне репозиториев, модуль лежит в submodule-чекауте — проект берётся над ним."""
    _, _, project, c1, _ = _scene(tmp_path)
    outside = tmp_path / 'outside'
    outside.mkdir()
    monkeypatch.chdir(outside)
    monkeypatch.setattr(psm, '__file__',
                        str(project / 'py_modules' / 'project_' / 'project_submodule.py'))
    s = psm.project_submodule_state(fetch=False)
    assert s['project'] == str(project) and s['gitlink'] == c1
    assert s['layer'] == str(project / 'py_modules')


def test_cli_project_flag_and_printed_target(tmp_path):
    """CLI: --project работает из каталога вне проектов; ответ называет проект и чекаут."""
    _, _, project, c1, _ = _scene(tmp_path)
    outside = tmp_path / 'outside'
    outside.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    env['PYTHONPATH'] = str(Path(psm.__file__).resolve().parents[1])
    base = [sys.executable, '-m', 'project_.project_submodule', 'state', '--no-fetch']

    done = subprocess.run([*base, '--project', str(project)], cwd=str(outside),
                          env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out['project'] == str(project) and out['layer'] == str(project / 'py_modules')
    assert out['gitlink'] == c1

    done = subprocess.run(base, cwd=str(outside), env=env, capture_output=True,
                          text=True)
    assert done.returncode != 0 and '--project' in done.stderr
