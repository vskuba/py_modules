"""Тесты `ssh_x`: что уходит в argv ssh. Сеть не трогается — `subprocess.run` подменён."""
import subprocess

from ssh_ import ssh_x as mod


def test_forwardings_are_cleared(monkeypatch):
    """Алиас с `LocalForward` при занятом порте не выполнял скрипт вовсе."""
    seen = {}

    def _run(argv, **kwargs):
        seen['argv'] = argv

        return subprocess.CompletedProcess(argv, 0, 'ok\n', '')

    monkeypatch.setattr(mod.subprocess, 'run', _run)

    got = mod.ssh_x('-p 2222 prod', 'echo ok')

    assert got['code'] == 0
    assert seen['argv'][:3] == ['ssh', '-o', 'ClearAllForwardings=yes']
    assert seen['argv'][3:6] == ['-p', '2222', 'prod']
