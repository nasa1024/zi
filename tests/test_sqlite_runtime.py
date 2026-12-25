"""运行环境自检：当前解释器的 SQLite 在多线程并发开关连接时不能死锁。

后端的请求线程池、Agent 后台连写和参考书拆解线程都会同时对同一个项目库开关连接。
Miniconda 的 CPython 3.13.12（SQLite 3.51.1）在这种情况下会卡死在
``sqlite3.connect()`` / ``Connection.close()``，整个后端停止响应。这里在子进程里
跑几秒并发开关，卡住就判失败，提示换用 uv 管理的 Python。
"""

from __future__ import annotations

import subprocess
import sys
import textwrap

_PROBE = textwrap.dedent(
    """
    import os, sqlite3, sys, threading, time

    path = os.path.join(sys.argv[1], "probe.db")
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("CREATE TABLE t(x)")
    conn.commit()
    conn.close()
    stop = time.monotonic() + float(sys.argv[2])

    def worker(i):
        while time.monotonic() < stop:
            c = sqlite3.connect(path)
            c.execute("PRAGMA busy_timeout=5000")
            if i % 2:
                c.execute("SELECT count(*) FROM t").fetchone()
            else:
                c.execute("INSERT INTO t VALUES(1)")
            c.commit()
            c.close()

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    print("ok")
    """
)

_PROBE_SECONDS = 3  # 有问题的解释器实测 3 秒内必然卡住
_HANG_TIMEOUT = 30


def test_concurrent_connect_and_close_do_not_deadlock(tmp_path):
    try:
        result = subprocess.run(
            [sys.executable, "-c", _PROBE, str(tmp_path), str(_PROBE_SECONDS)],
            capture_output=True,
            text=True,
            timeout=_HANG_TIMEOUT,
        )
    except subprocess.TimeoutExpired:
        import sqlite3

        raise AssertionError(
            f"当前解释器（Python {sys.version.split()[0]}，SQLite {sqlite3.sqlite_version}）"
            "在多线程并发开关连接时死锁，后端会卡死。请改用 uv 管理的 Python 重建环境："
            "uv python install 3.13 && uv venv --clear --managed-python --python 3.13 "
            "&& uv sync --all-groups"
        ) from None
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"
