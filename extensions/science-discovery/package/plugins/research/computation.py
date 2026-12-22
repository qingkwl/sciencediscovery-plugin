"""Short, explicitly approved numerical programs. No implicit host execution."""

import ast, os, signal, subprocess, tempfile, time
from pathlib import Path
from . import programs, artifacts

MODULES = {
    "math",
    "statistics",
    "itertools",
    "functools",
    "collections",
    "decimal",
    "fractions",
    "random",
    "json",
    "cmath",
    "operator",
    "bisect",
    "heapq",
    "numbers",
    "string",
}
BLOCKED = {
    "eval",
    "exec",
    "compile",
    "open",
    "input",
    "vars",
    "locals",
    "globals",
    "setattr",
    "getattr",
    "delattr",
    "breakpoint",
    "help",
    "exit",
    "quit",
    "memoryview",
    "type",
    "super",
    "object",
    "classmethod",
    "staticmethod",
    "property",
    "dir",
    "format_map",
    "attrgetter",
    "methodcaller",
    "load",
    "dump",
    "write",
    "read",
}


def check(code):
    if (
        not isinstance(code, str)
        or not code.strip()
        or len(code.encode()) > artifacts.MAX_CODE
    ):
        raise ValueError("代码需在 12 KB 内。")
    try:
        root = ast.parse(code)
    except (SyntaxError, ValueError, RecursionError):
        raise ValueError("代码语法不完整，请让模型修正后再试。") from None
    for n in ast.walk(root):
        if isinstance(n, ast.Import):
            modules = [a.name for a in n.names]
        elif isinstance(n, ast.ImportFrom):
            modules = [n.module]
            if n.level or any(x.name.startswith("_") or x.name == "*" for x in n.names):
                raise ValueError("请使用明确的标准库导入。")
        else:
            modules = []
        if any(m not in MODULES for m in modules):
            raise ValueError(
                "快速计算仅支持数值、统计等标准库。其他依赖请使用项目实验。"
            )
        if isinstance(n, (ast.ClassDef, ast.Global, ast.Nonlocal)):
            raise ValueError("请使用普通函数和局部变量。")
        key = (
            n.id
            if isinstance(n, ast.Name)
            else n.attr
            if isinstance(n, ast.Attribute)
            else ""
        )
        if key in BLOCKED or key.startswith("_") and key != "_":
            raise ValueError(
                "快速计算不支持系统调用、文件读写或动态执行。请用 print 输出结果。"
            )


PRELUDE = """import resource
for k,limit in [(resource.RLIMIT_CPU,6),(resource.RLIMIT_FSIZE,65536),(resource.RLIMIT_NOFILE,32),(resource.RLIMIT_CORE,0)]:
    resource.setrlimit(k,(limit,limit))
import sys
if sys.platform=='linux':
    resource.setrlimit(resource.RLIMIT_AS,(384*1024**2,384*1024**2))
del resource,sys
"""


def _run_confined(argv, env, path, timeout=8):
    """Run one confined calculation, owning its process group (H20).

    The original keeps no background process alive past its execution
    (executor.ts:1785-1814). A ``subprocess.run(timeout=...)`` only kills the
    process it started — a candidate that spawned ``sleep 30`` first leaves
    that child alive past the timeout, and past a clean exit too. So this
    leads its own session (``start_new_session``), reaps on timeout *and*
    after a normal exit, and kills the whole group in a ``finally`` block on
    every path. Output text is decoded utf-8/replace like before.
    """
    start = time.monotonic()
    proc = None
    timed_out = False
    try:
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            proc = subprocess.Popen(
                argv,
                cwd=path,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=err,
                start_new_session=True,
            )
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
            out.seek(0)
            err.seek(0)
            body = out.read(65536).decode("utf-8", "replace")
            diagnostic = (
                err.read(4096).decode("utf-8", "replace").replace(str(path), ".")
            )
    finally:
        _kill_process_group(proc)
    if timed_out:
        raise ValueError(f"超过 {int(timeout)} 秒限时，已中止。") from None
    return proc.returncode, body, diagnostic, round(time.monotonic() - start, 3)


def _kill_process_group(proc):
    """Kill the whole process group of a Popen, if it is still around."""
    if proc is None:
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (AttributeError, ProcessLookupError, PermissionError, OSError):
        # The group leader already exited and was reaped, or the platform
        # has no process groups (Windows uses taskkill-style tree walks
        # elsewhere); nothing left to clean.
        pass
    try:
        proc.wait(timeout=5)
    except (subprocess.TimeoutExpired, OSError):
        pass


def run(code):
    from .sciencediscovery_evolve.vendor.puct.sandbox import sandbox_command, writable_roots

    check(code)
    cap = programs.capability()
    with tempfile.TemporaryDirectory(prefix="sd-calculation-") as root:
        path = Path(root).resolve()
        (path / "calculation.py").write_text(PRELUDE + code, encoding="utf-8")
        argv, env = sandbox_command(
            path, ["-S", "-B", "calculation.py"], capability=cap, timeout=8
        )
        env = {
            k: v
            for k, v in env.items()
            if k
            in (
                "PATH",
                "TMPDIR",
                "OPENBLAS_NUM_THREADS",
                "OMP_NUM_THREADS",
                "MKL_NUM_THREADS",
            )
        }
        # The bwrap profile already binds /usr, the interpreter's roots and
        # --unshare-all (pid/ipc/uts included), so nothing is rewritten here.
        returncode, body, diagnostic, elapsed = _run_confined(
            argv, env, path, timeout=8,
        )
        if returncode:
            detail = (
                diagnostic.strip().splitlines()[-1][:220]
                if diagnostic.strip()
                else "进程退出 " + str(returncode)
            )
            raise ValueError("运行失败 · " + detail)
        result = dict(
            stdout=body[:2400],
            truncated=len(body) > 2400,
            elapsed=elapsed,
            backend=cap.backend,
            writableRoots=writable_roots(cap, path),
        )
        if file := artifacts.pdb(body):
            result["file"] = file
        return result
