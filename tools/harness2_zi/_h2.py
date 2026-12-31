"""把 vendored Harness²（third_party/harness2）放上 sys.path。

必须在任何 ``import harness2`` 之前导入本模块：harness2.config 在 import 时从 cwd
读取 .env，并以 HARNESS2_RUNS_DIR（默认 <cwd>/runs）作为输出根目录；这里先把输出
根目录固定到已被 gitignore 的 data/harness2/runs，避免写进仓库。

harness2.config 的 load_dotenv 会把 .env 里的 GEMINI_API_KEY、NOVELFORGE_PROVIDER 等
setdefault 进 os.environ，同一进程里后续的 zi 代码（含测试）会因此切到真实 provider。
所以这里先 import 一次 harness2.config，再撤掉它新增的环境变量；config 的模块常量已在
import 时算好，不受影响。需要 .env 的只有 live runner，它在子进程里自己读。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
VENDOR_DIR = REPO_ROOT / "third_party" / "harness2"
DATA_DIR = REPO_ROOT / "data" / "harness2"

os.environ.setdefault("HARNESS2_RUNS_DIR", str(DATA_DIR / "runs"))
if str(VENDOR_DIR) not in sys.path:
    sys.path.insert(0, str(VENDOR_DIR))


def _import_config_keep_environ() -> None:
    if "harness2.config" in sys.modules:
        return
    before = set(os.environ)
    import harness2.config  # noqa: F401  load_dotenv 在这里执行

    for key in set(os.environ) - before:
        os.environ.pop(key, None)


_import_config_keep_environ()
