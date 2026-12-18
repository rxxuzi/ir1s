"""パーサを子プロセスに隔離して動かす。

細工されたファイルでパーサが暴走しても、CPU 時間・メモリ・出力サイズの上限で止まる。
子プロセスは ``python -I`` (環境変数とカレントディレクトリを無視) で起動し、
空の一時ディレクトリを作業場所にする。親の環境変数 (API キーなど) は渡さない。

CPU 時間とメモリの上限は POSIX でだけ効く。Windows では実時間の上限だけになる。
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

from ..config import Limits


class IngestError(RuntimeError):
    """入力ファイルを読めなかった。メッセージはそのまま利用者に見せてよい。"""


def _apply_limits(limits: Limits) -> None:
    """子プロセスの側で、exec の直前に呼ばれる。"""
    import resource

    resource.setrlimit(resource.RLIMIT_CPU, (limits.cpu_seconds, limits.cpu_seconds))
    resource.setrlimit(resource.RLIMIT_AS, (limits.mem_bytes, limits.mem_bytes))
    resource.setrlimit(resource.RLIMIT_FSIZE, (limits.max_output_bytes, limits.max_output_bytes))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def _child_env() -> dict[str, str]:
    env = {"PATH": os.defpath, "LANG": "C.UTF-8"}
    # Windows の DLL は SYSTEMROOT がないと読み込めないものがある
    if "SYSTEMROOT" in os.environ:
        env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
    return env


def run_isolated(module: str, args: list[str], stdout_path: Path, limits: Limits) -> None:
    """``python -I -m <module> <args>`` を制限つきで実行する。

    Args:
        module: 実行するモジュール名。利用者の入力を渡さないこと。
        args: モジュールに渡す引数。
        stdout_path: 子プロセスの標準出力を書くファイル。
        limits: 資源の上限。POSIX 以外では実時間の上限だけが効く。

    Raises:
        IngestError: 時間切れ、または子プロセスが 0 以外で終わったとき。
    """
    # -X utf8: Windows では、ファイルに向けた標準出力が cp932 などになり JSON が壊れる。
    # -I が PYTHONIOENCODING を無視するので、オプションで指定する
    cmd = [sys.executable, "-I", "-X", "utf8", "-m", module, *args]
    preexec = (lambda: _apply_limits(limits)) if os.name == "posix" else None
    with tempfile.TemporaryDirectory(prefix="ir1s-") as workdir, stdout_path.open("wb") as out:
        try:
            proc = subprocess.run(  # noqa: S603 - 引数は自前のモジュール名と検証済みのパスだけ
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.PIPE,
                cwd=workdir,
                env=_child_env(),
                timeout=limits.wall_seconds,
                preexec_fn=preexec,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise IngestError(f"parser stopped after {limits.wall_seconds} s (timeout)") from None
    if proc.returncode != 0:
        tail = proc.stderr.decode("utf-8", "replace").strip().splitlines()[-3:]
        raise IngestError(f"parser failed (exit code {proc.returncode}): {' / '.join(tail)}")
