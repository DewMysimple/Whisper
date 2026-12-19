"""Windows-only interactive signal test, scoped to a private hidden console."""

import argparse
import ctypes
import os
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def ctrl_c():
    # Only broadcast in our own hidden console. Never signal the caller's group.
    kernel = ctypes.windll.kernel32
    pids = (ctypes.c_ulong * 16)()
    count = kernel.GetConsoleProcessList(pids, len(pids))
    import psutil
    allowed = {os.getpid(), *(p.pid for p in psutil.Process().children(recursive=True))}
    assert 0 < count <= len(pids) and set(pids[:count]) <= allowed, (pids[:count], allowed)
    assert kernel.GenerateConsoleCtrlEvent(0, 0)


def run_child(exe):
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    command = [exe] if exe else [sys._base_executable, "-m", "whisper_subtitle"]
    with tempfile.TemporaryDirectory(prefix="watch 验收 ") as directory:
        cwd = Path(directory).resolve()
        source = cwd / "待转录"
        source.mkdir()
        target = source / "转录结果"
        env = {**os.environ, "LOCALAPPDATA": str(cwd)}
        if not exe:
            env["__PYVENV_LAUNCHER__"] = sys.executable
            env["WHISPER_SUBTITLE_MODEL_DIR"] = str(ROOT / "models/huggingface")
        args = [*command, "watch", source, "-o", target, "--format", "md,srt",
                "--preserve-tree", "--skip-existing", "--preset", "cn2",
                "--stable-seconds", "1", "--interval", ".2"]
        path = source / "第一 课.wav"
        data = (ROOT / "tests/fixtures/chinese_short.wav").read_bytes()
        for iteration in range(2):
            proc = subprocess.Popen(args, env=env, cwd=cwd, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, encoding="utf8")
            try:
                if not iteration:
                    for offset in range(0, len(data), 32000):
                        with path.open("ab") as stream:
                            stream.write(data[offset:offset + 32000])
                        time.sleep(.3)
                        assert not target.exists()
                    deadline = time.monotonic() + 120
                    while not (target / "第一 课.srt").is_file() and time.monotonic() < deadline:
                        if proc.poll() is not None:
                            raise RuntimeError(proc.stderr.read())
                        time.sleep(.2)
                    assert (target / "第一 课.md").is_file()
                    (target / "loop.wav").write_bytes(data)
                    stamp = (target / "第一 课.md").stat().st_mtime_ns
                time.sleep(3)
                assert proc.poll() is None
                ctrl_c()
                stdout, stderr = proc.communicate(timeout=20)
                assert proc.returncode == 130, (proc.returncode, stderr[-500:])
                assert stdout.count('"status": "success"') == 1 - iteration
                assert stamp == (target / "第一 课.md").stat().st_mtime_ns
                print("watch", iteration, "Ctrl+C", proc.returncode, flush=True)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
        with sqlite3.connect(cwd / "WhisperSubtitle/automation.sqlite3") as db:
            assert db.execute("SELECT count(*) FROM jobs").fetchone() == (1,)
            assert db.execute("SELECT count(*) FROM claims").fetchone() == (0,)
        db.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--exe", type=Path)
    parser.add_argument("--private-console", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.private_console:
        run_child(args.exe.resolve() if args.exe else None)
        return
    startup = subprocess.STARTUPINFO()
    startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    startup.wShowWindow = subprocess.SW_HIDE
    child = subprocess.run([sys._base_executable, __file__, *sys.argv[1:], "--private-console"],
                           capture_output=True, creationflags=subprocess.CREATE_NEW_CONSOLE,
                           startupinfo=startup, timeout=180, env={**os.environ, "PYTHONUTF8": "1", "__PYVENV_LAUNCHER__": sys.executable})
    print(child.stdout.decode("utf8"))
    if child.returncode:
        raise RuntimeError(child.stderr.decode("utf8", errors="replace"))


if __name__ == "__main__":
    main()
