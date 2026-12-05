"""Тесты `adb_rec`: порядок ffmpeg-ключей, разбор записей на кадры, сетка и пара — без ffmpeg и adb.

Ни `ffmpeg`, ни `adb` не запускаются: `subprocess` в модуле подменён (ffmpeg пишет
настоящие PNG в `tmp_path`, ffprobe отвечает напечатанной длительностью), `shutil.which`
и `tempfile.mkdtemp` тоже подставные, `adb_file_pull` кладёт файл локально. Проверяется
то, что иначе проверил бы только глаз: точный `-ss` после `-i`, имена кадров со временем,
геометрия листа и решение «запись оборвалась» по паре «сколько прожил + сколько записал».
"""
import shutil as real_shutil
import subprocess as real_subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

import adb_.adb_rec as rec_mod
from adb_.adb_rec import (ADB_REC_LIMIT, ADB_REC_START_DELAY, adb_rec_compare, adb_rec_frames,
                          adb_rec_record, adb_rec_sheet)

FRAME_SIZE = (540, 960)
CELL_W, CELL_H = 270, 480
GAP = 8


# ————— разбор mp4 на кадры —————

def test_adb_rec_frames_seeks_after_input_for_exact_frames(monkeypatch, tmp_path):
    """`-ss` стоит после `-i`: у screenrecord ключевые кадры раз в секунду, быстрый
    поиск до `-i` притянул бы кадр к соседу, и «момент тапа» приехал бы не тот."""
    mp4 = _fake_video(tmp_path)
    sub = _fake_sub(monkeypatch)
    paths = adb_rec_frames(str(mp4), str(tmp_path / 'f'), times=[0.5, '1.25'])
    assert [Path(p).name for p in paths] == ['f0.50.png', 'f1.25.png']
    for cmd, mark in zip(sub.ffmpeg_cmds, ('0.500', '1.250')):
        assert cmd[:5] == ['/usr/bin/ffmpeg', '-loglevel', 'error', '-i', str(mp4)]
        assert cmd[5:7] == ['-ss', mark] and '-frames:v' in cmd


def test_adb_rec_frames_by_fps_names_them_in_order(monkeypatch, tmp_path):
    """Частота вместо моментов — шаблон `f-%04d.png`, список отсортирован по времени."""
    mp4 = _fake_video(tmp_path)
    sub = _fake_sub(monkeypatch, frames=3)
    paths = adb_rec_frames(str(mp4), str(tmp_path / 'f'), fps=2)
    assert [Path(p).name for p in paths] == ['f-0001.png', 'f-0002.png', 'f-0003.png']
    assert sub.ffmpeg_cmds[0][5:7] == ['-vf', 'fps=2']


def test_adb_rec_frames_without_times_or_fps_refuses(monkeypatch, tmp_path):
    """Ни моментов, ни частоты — отказ, а не молча пустой каталог кадров."""
    mp4 = _fake_video(tmp_path)
    _fake_sub(monkeypatch)
    with pytest.raises(ValueError, match='times'):
        adb_rec_frames(str(mp4), str(tmp_path / 'f'))


def test_adb_rec_frames_missing_video_named(monkeypatch, tmp_path):
    """Файла записи нет — `FileNotFoundError` с путём, ffmpeg не дёргается."""
    sub = _fake_sub(monkeypatch)
    with pytest.raises(FileNotFoundError, match='nope.mp4'):
        adb_rec_frames(str(tmp_path / 'nope.mp4'), str(tmp_path / 'f'), times=[1.0])
    assert sub.ffmpeg_cmds == []


def test_adb_rec_frames_broken_container_passes_ffmpeg_reason(monkeypatch, tmp_path):
    """Битый контейнер — в ошибке хвост stderr от ffmpeg, а не «что-то пошло не так»."""
    mp4 = _fake_video(tmp_path)
    _fake_sub(monkeypatch, ok=False, err='Invalid data found when processing input')
    with pytest.raises(RuntimeError, match='Invalid data'):
        adb_rec_frames(str(mp4), str(tmp_path / 'f'), times=[1.0])


def test_adb_rec_frames_without_ffmpeg_names_the_system_package(monkeypatch, tmp_path):
    """ffmpeg — системный пакет: отсутствие названо ошибкой, а не тихим пустым списком."""
    mp4 = _fake_video(tmp_path)
    _fake_sub(monkeypatch)
    _fake_which(monkeypatch, ffmpeg=None)
    with pytest.raises(FileNotFoundError, match='ffmpeg не найден'):
        adb_rec_frames(str(mp4), str(tmp_path / 'f'), times=[1.0])


# ————— длительность —————

@pytest.mark.parametrize('answer, expected', [
    ('9.750000\n', 9.75),
    ('N/A\n8.5\n', 8.5),          # moov без общей длительности — число ищется дальше
])
def test_adb_ffprobe_duration_takes_the_first_number(answer, expected, monkeypatch):
    """Эмулятор пишет контейнер без общей длительности — длительность берётся из потока."""
    _fake_sub(monkeypatch, duration=answer)
    assert rec_mod._ffprobe_duration('a.mp4') == expected


def test_adb_ffprobe_duration_without_numbers_says_so(monkeypatch):
    """Ни одного числа — `RuntimeError` о файле, а не `ValueError` из парсинга."""
    _fake_sub(monkeypatch, duration='N/A\n')
    with pytest.raises(RuntimeError, match='не назвал длительность'):
        rec_mod._ffprobe_duration('a.mp4')


# ————— запись экрана —————

def test_adb_rec_record_acts_after_the_first_frame(monkeypatch, tmp_path):
    """Тап в ту же секунду, что и старт, попадает в тишину до первой рамки — отсюда выдержка."""
    out = tmp_path / 'rec.mp4'
    journal = _record(monkeypatch, tmp_path, seconds=10)[0]
    adb_rec_record(out=str(out), during='input tap 540 2200', seconds=10, serial='S1')
    assert [e for e in journal if e[0] == 'adb'] == \
        [('adb', 'input tap 540 2200', ADB_REC_START_DELAY)]


def test_adb_rec_record_pulls_only_after_the_recorder_exits(monkeypatch, tmp_path):
    """mp4 дописывается по завершении процесса: `pull` раньше срока — битый контейнер."""
    out = tmp_path / 'rec.mp4'
    journal = _record(monkeypatch, tmp_path, seconds=4, lived=4.0)[0]
    assert adb_rec_record(out=str(out), seconds=4) == \
        {'file': str(out), 'bytes': 2048, 'seconds': 4, 'recorded': 9.75}
    assert [event[0] for event in journal] == ['popen', 'wait', 'pull', 'rm']


def test_adb_rec_record_removes_the_recording_of_failed_attempt(monkeypatch, tmp_path):
    """Файл на устройстве удаляется и при успехе, и при отказе: /sdcard не засоряется сериями."""
    out = tmp_path / 'rec.mp4'
    journal = _record(monkeypatch, tmp_path, seconds=10, lived=0.2, duration='0.2\n')[0]
    with pytest.raises(RuntimeError, match='screenrecord прожил'):
        adb_rec_record(out=str(out), seconds=10)
    assert journal[-1][0] == 'rm' and journal[-1][1].startswith('/sdcard/adb_rec-')


def test_adb_rec_record_trims_length_to_device_ceiling(monkeypatch, tmp_path):
    """Больше `ADB_REC_LIMIT` устройство не пишет — потолок называется в аргументах."""
    out = tmp_path / 'rec.mp4'
    journal = _record(monkeypatch, tmp_path, seconds=ADB_REC_LIMIT, lived=170)[0]
    result = adb_rec_record(out=str(out), seconds=10_000)
    assert '--time-limit' in journal[0][1] and '180' in journal[0][1]
    assert result['seconds'] == ADB_REC_LIMIT
    assert adb_rec_record(out=str(out), seconds=0)['seconds'] == 1


def test_adb_rec_record_cut_short_names_the_fallback(monkeypatch, tmp_path):
    """HyperOS после переподключения USB обрывает запись молча — нужен фолбек кадрами."""
    out = tmp_path / 'rec.mp4'
    _record(monkeypatch, tmp_path, seconds=10, lived=0.0, duration='0.3\n')
    with pytest.raises(RuntimeError, match='adb_burst') as err:
        adb_rec_record(out=str(out), seconds=10)
    assert 'прожил 1.0 с из 10 с' in str(err.value) and 'записал 0.3 с' in str(err.value)


def test_adb_rec_record_static_screen_short_file_is_not_a_cut(monkeypatch, tmp_path):
    """Статичный экран даёт короткую длительность при живой записи — решение по паре признаков."""
    out = tmp_path / 'rec.mp4'
    _record(monkeypatch, tmp_path, seconds=10, lived=6.0, duration='0.7\n')
    assert adb_rec_record(out=str(out), seconds=10)['recorded'] == 0.7


def test_adb_rec_record_hanged_recorder_points_at_the_limit(monkeypatch, tmp_path):
    """Экран не перестал писаться за срок с запасом — процесс гасится, вина названа."""
    out = tmp_path / 'rec.mp4'
    procs = _record(monkeypatch, tmp_path, seconds=10, hang=True)[2]
    with pytest.raises(RuntimeError, match='не перестал писаться за 20 с'):
        adb_rec_record(out=str(out), seconds=10)
    assert procs[0].killed is True


def test_adb_rec_record_without_ffprobe_reports_file_without_length(monkeypatch, tmp_path):
    """Без ffprobe длина недоступна — это `None`, но саму запись оно не отменяет."""
    out = tmp_path / 'rec.mp4'
    _record(monkeypatch, tmp_path, seconds=5, ffprobe=False)
    assert adb_rec_record(out=str(out), seconds=5)['recorded'] is None


# ————— обзорная сетка —————

def test_adb_rec_sheet_lays_cells_and_pads_the_last_row(monkeypatch, tmp_path):
    """Неполный ряд доклеивается чёрным: ffmpeg-овский `tile` хвост записи терял молча."""
    mp4 = _fake_video(tmp_path)
    _fake_sheet(monkeypatch, tmp_path, frames=6, duration='12.0\n')
    out = tmp_path / 'sheet.png'
    assert adb_rec_sheet(str(mp4), out=str(out), fps=2, cols=5) == str(out)
    sheet = Image.open(out)
    assert sheet.size == (CELL_W * 5 + GAP * 6, (CELL_H + GAP) * 2 + GAP)
    assert sheet.getpixel((8 + 100, 8 + CELL_H + GAP + 400)) == (120, 60, 200)
    assert sheet.getpixel((8 + 4 * (CELL_W + GAP) + 100, 8 + CELL_H + GAP + 400)) == (0, 0, 0)


def test_adb_rec_sheet_thins_fps_to_stay_readable(monkeypatch, tmp_path):
    """Рядов больше потолка — частота режется самой сеткой: лист обязан обозреваться."""
    mp4 = _fake_video(tmp_path)
    sub = _fake_sheet(monkeypatch, tmp_path, frames=4, duration='200.0\n')
    adb_rec_sheet(str(mp4), out=str(tmp_path / 's.png'), fps=2, cols=5)
    assert sub.ffmpeg_cmds[0][5:7] == ['-vf', 'fps=1,scale=270:-1:flags=lanczos']


def test_adb_rec_sheet_without_frames_says_so(monkeypatch, tmp_path):
    """ffmpeg не вытащил ни одного кадра — это ошибка, а не пустой png."""
    mp4 = _fake_video(tmp_path)
    _fake_sheet(monkeypatch, tmp_path, frames=0)
    with pytest.raises(RuntimeError, match='не вытащил кадров'):
        adb_rec_sheet(str(mp4), out=str(tmp_path / 's.png'))


# ————— парная сверка —————

def test_adb_rec_compare_pairs_rows_by_time(monkeypatch, tmp_path):
    """Строка — момент, колонки — записи: оригинал и клон читаются на одних временах."""
    mp4_a, mp4_b = _fake_video(tmp_path, 'a.mp4'), _fake_video(tmp_path, 'b.mp4')
    _fake_sub(monkeypatch)
    out = tmp_path / 'cmp.png'
    assert adb_rec_compare(str(mp4_a), str(mp4_b), [0.5, 1.5], out=str(out)) == str(out)
    assert Image.open(out).size == (CELL_W * 2 + GAP * 3, (CELL_H + GAP) * 2 + GAP)


def test_adb_rec_compare_without_times_refuses(monkeypatch, tmp_path):
    """Общего таймлайна нет — сравнивать нечего, сравнивать не будут."""
    mp4_a, mp4_b = _fake_video(tmp_path, 'a.mp4'), _fake_video(tmp_path, 'b.mp4')
    _fake_sub(monkeypatch)
    with pytest.raises(ValueError, match='times'):
        adb_rec_compare(str(mp4_a), str(mp4_b), [])


def test_adb_rec_compare_names_the_missing_recording(monkeypatch, tmp_path):
    """Одной из записей нет — в ошибке путь именно отсутствующей, а не обеих подряд."""
    mp4_a = _fake_video(tmp_path, 'a.mp4')
    _fake_sub(monkeypatch)
    with pytest.raises(FileNotFoundError, match='b.mp4'):
        adb_rec_compare(str(mp4_a), str(tmp_path / 'b.mp4'), [1.0])


# ————— подставные —————


class _Done:
    """Ответ `subprocess.run`: код возврата и то, что ffmpeg/ffprobe напечатали бы."""

    def __init__(self, returncode=0, stdout='', stderr=''):
        self.returncode, self.stdout, self.stderr = returncode, stdout, stderr


class _Clock:
    """Часы теста: `sleep` передвигает стрелку, `time` и `monotonic` её показывают."""

    def __init__(self):
        self.now = 1_000.0

    def monotonic(self):
        return self.now

    def time(self):
        return int(self.now)

    def sleep(self, seconds):
        self.now += seconds


class _Proc:
    """`adb shell screenrecord`: живёт `lived` секунд либо не завершается вовсе."""

    def __init__(self, clock, args, journal, lived=0.0, hang=False):
        self.clock, self.args, self.journal = clock, args, journal
        self.lived, self.hang, self.killed = lived, hang, False

    def wait(self, timeout=0):
        if self.hang and not self.killed:
            # завис: первый `wait` таймаутится, после `kill` процесс завершается
            raise real_subprocess.TimeoutExpired(cmd=self.args, timeout=timeout)
        self.journal.append(('wait',))
        self.clock.sleep(self.lived)

    def poll(self):
        return None if self.hang else 0

    def kill(self):
        self.killed = True


class _Sub:
    """`subprocess` модуля adb_rec для разбора готового mp4: ffmpeg пишет кадры в `tmp_path`."""

    def __init__(self, frames=1, duration='9.75\n', ok=True, err=''):
        self.ffmpeg_cmds = []
        self.frames, self.duration, self.ok, self.err = frames, duration, ok, err

    def run(self, cmd, **kwargs):
        if str(cmd[0]).endswith('ffprobe'):
            return _Done(0, self.duration, '')
        self.ffmpeg_cmds.append(cmd)
        if not self.ok:
            return _Done(1, '', self.err)
        _write_frames(cmd[-1], self.frames)
        return _Done(0, '', '')


def _fake_sub(monkeypatch, **kwargs) -> _Sub:
    sub = _Sub(**kwargs)
    monkeypatch.setattr(rec_mod, 'subprocess', SimpleNamespace(
        run=sub.run, Popen=None, DEVNULL=None, TimeoutExpired=real_subprocess.TimeoutExpired))
    _fake_which(monkeypatch)
    return sub


def _fake_which(monkeypatch, ffmpeg='/usr/bin/ffmpeg', ffprobe='/usr/bin/ffprobe'):
    """Наличие ffmpeg/ffprobe в PATH — настраиваемое: отсутствие тоже сценарий."""
    table = {'ffmpeg': ffmpeg, 'ffprobe': ffprobe}
    monkeypatch.setattr(rec_mod, 'shutil', SimpleNamespace(
        which=lambda name: table.get(name), rmtree=real_shutil.rmtree))


def _fake_video(tmp_path, name='a.mp4') -> Path:
    mp4 = tmp_path / name
    mp4.write_bytes(b'\x00\x00\x00\x18ftypmp42')
    return mp4


def _write_frames(target, frames=1):
    """Выход ffmpeg: один PNG либо ряд `f-%04d.png` — как в настоящих вызовах модуля."""
    if '%04d' in target:
        for i in range(1, frames + 1):
            _write_frame(target % i)
    else:
        _write_frame(target)


def _write_frame(path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Image.new('RGB', FRAME_SIZE, (120, 60, 200)).save(path)


def _fake_sheet(monkeypatch, tmp_path, frames=1, duration='12.0\n') -> _Sub:
    """Сетка: ffmpeg пишет `frames` кадров во временный каталог, ffprobe зовёт длительность."""
    sub = _Sub(frames=frames, duration=duration)
    monkeypatch.setattr(rec_mod, 'subprocess', SimpleNamespace(
        run=sub.run, Popen=None, DEVNULL=None, TimeoutExpired=real_subprocess.TimeoutExpired))
    _fake_which(monkeypatch)

    def mkdtemp(prefix='', **kwargs):
        path = tmp_path / (prefix.strip('-') or 'tmp')
        path.mkdir(parents=True, exist_ok=True)
        return str(path)

    monkeypatch.setattr(rec_mod, 'tempfile', SimpleNamespace(mkdtemp=mkdtemp))
    return sub


def _record(monkeypatch, tmp_path, seconds=10, lived=9.5, hang=False, ffprobe=True,
            duration='9.75\n') -> tuple:
    """Запись без adb: часы, процесс на `lived` секунд, `adb_file_pull` и журнал событий."""
    clock = _Clock()
    journal: list = []
    procs: list = []
    monkeypatch.setattr(rec_mod, 'time', clock)

    def popen(args, **kwargs):
        proc = _Proc(clock, args, journal, lived=lived, hang=hang)
        procs.append(proc)
        journal.append(('popen', args))
        return proc

    def probe(cmd, **kwargs):
        return _Done(0, duration if ffprobe else '', '')

    monkeypatch.setattr(rec_mod, 'subprocess', SimpleNamespace(
        run=probe, Popen=popen, DEVNULL=None, TimeoutExpired=real_subprocess.TimeoutExpired))
    _fake_which(monkeypatch, ffprobe='/usr/bin/ffprobe' if ffprobe else None)

    def pull(remote, local_dir, **kwargs):
        journal.append(('pull', remote))
        landed = Path(local_dir) / Path(remote).name
        landed.write_bytes(b'x' * 2048)
        return str(landed)

    monkeypatch.setattr(rec_mod, 'adb_file_pull', pull)

    def adb(*args, serial='', **kwargs):
        if args[:3] == ('shell', 'rm', '-f'):
            journal.append(('rm', args[3]))
        else:
            journal.append(('adb', args[1], clock.now - 1_000.0))
        return ''

    monkeypatch.setattr(rec_mod, 'adb_run', adb)
    return journal, clock, procs
