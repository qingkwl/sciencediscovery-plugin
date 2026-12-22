# Copyright (C) 2026-2026 Huawei Technologies Co., Ltd
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""What actually confines a candidate.

Lifted from `examples/era/_era_support.py` (see `__init__.py` for the upstream
commit), with one deliberate change: **the backend is supplied by the caller
rather than probed here.**

Upstream asks `shutil.which("bwrap")` and assumes the answer means it works.
This repository has already paid for the knowledge that it does not: inside a
container, bwrap may need `--disable-userns`, and a fresh procfs mount can be
refused so the profile has to fall back to a bind. That knowledge lives in the
Node-side probe (`packages/sandbox-capability`), which runs once and hands the
result down with the run request. Asking twice, in two languages, is how the two
answers start to disagree.

.. danger:: The AST gate is not the boundary here, and must not be read as one.

   This workload needs pandas, numpy and scikit-learn — a stack that can read
   files and spawn processes — so admitting it admits most of what a gate would
   otherwise stop. What confines a candidate is this file: **Bubblewrap** on
   Linux, **Seatbelt** on macOS, both denying network access and confining
   writes to a scratch directory, with CPU / address-space / file-size / fd /
   process limits applied by the runner inside.

   The Bubblewrap profile binds only the directories an execution needs, the
   way the original Runner does (``executor.ts:1378-1412``): ``/usr`` (with the
   ``/bin``, ``/lib``, ``/lib64`` symlinks), the chosen ``/proc`` shape,
   ``/dev``, two read-only compatibility paths under ``/etc``, the
   interpreter's own prefix and site-packages, the scratch directory, and the
   directory of an absolute program named on the command line (the vendored
   runner). Reads are therefore confined rather than open on the host root;
   writes stay confined to scratch and the network is unshared. Seatbelt keeps
   its allow-default read surface and denies writes and the network.

   Windows has neither backend. There a run may use the **direct** backend
   instead, and that is not a sandbox at all: the candidate runs with the user's
   own file, network and environment access. The control plane only hands it
   down for an installation that opted in *and* a goal that carries the user's
   own confirmation, so the refusal lives there rather than here. What this file
   still does for direct runs is pass a scrubbed environment instead of this
   process's, so the candidate is not handed the sidecar's internal token.

   It is checked against the kernel rather than by reading the profile back —
   see `tests/test_puct_sandbox.py`.
"""

from __future__ import annotations

import math
import os
import shutil
import subprocess
import sys
import sysconfig
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping, Dict, List, Optional, Sequence, Tuple

_SEATBELT_PROFILE = """(version 1)
(allow default)
(deny network*)
(deny file-write*)
(allow file-write-data (literal "/dev/null") (literal "/dev/urandom") (literal "/dev/zero"))
(allow file-write* (subpath {scratch}))
"""


def _seatbelt_string(value: str) -> str:
    """Escape a value embedded in a Seatbelt Scheme string literal.

    Ported from the original ``seatbeltString`` (services/runner/src/
    seatbelt.ts:19-21): backslashes double, double quotes gain a backslash,
    and the whole result is wrapped in double quotes. Nothing else is
    escaped — a newline is legal inside an SBPL string literal, so it stays.
    """
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'

#: Threads are capped at one because ``RLIMIT_CPU`` counts CPU seconds across
#: all of them: an OpenBLAS that helpfully starts eight threads burns a
#: 60-second budget in eight wall-clock seconds, and the candidate is then
#: killed for being fast. Upstream sets no thread policy and has no CPU limit to
#: protect.
_THREAD_ENV = {
    "OMP_NUM_THREADS": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "NUMEXPR_NUM_THREADS": "1",
    "VECLIB_MAXIMUM_THREADS": "1",
    "JOBLIB_MULTIPROCESSING": "0",
    "PYTHONDONTWRITEBYTECODE": "1",
}


class SandboxUnavailable(RuntimeError):
    """Raised instead of running model-written code unconfined."""


#: A deliberately small real probe. Presence of sandbox-exec is insufficient:
#: launch constraints, nested sandboxes, or future macOS changes may still
#: reject profile application. The profile also proves that deny-by-default,
#: process execution, and the system runtime read surface work together.
SEATBELT_PROBE_PROFILE = " ".join([
    "(version 1)",
    "(deny default)",
    "(allow process-exec)",
    "(allow file-read*)",
])
SEATBELT_PATH = "/usr/bin/sandbox-exec"


@dataclass(frozen=True)
class SeatbeltCapability:
    """What the Seatbelt profile probe found."""

    sandbox_usable: bool = False
    reason: str = "sandbox-unusable"
    #: sandbox-exec's failure line, retained for operator diagnostics.
    detail: str = ""


@dataclass(frozen=True)
class SandboxCapability:
    """What the control plane's probe found, handed down with the run.

    ``backend`` is ``"bwrap"``, ``"seatbelt"``, ``"direct"`` or ``None``. The
    two flags are the container-specific corrections this repository learned
    the hard way and that a bare ``which bwrap`` cannot see.

    ``"direct"`` is Windows only. It is not isolation: the candidate runs with
    the sidecar's own interpreter and the user's own file, network and
    environment access. The control plane only sends it for an installation
    that opted in, and it refuses a run whose goal does not carry the user's
    confirmation — so this side can trust the backend it is told, the same way
    it trusts the bwrap path.
    """

    backend: Optional[str] = None
    bwrap_path: str = "bwrap"
    #: Some container runtimes refuse the user namespace unshare.
    disable_userns: bool = False
    #: ``"proc"`` mounts a fresh procfs; ``"bind"`` is the fallback for hosts
    #: that refuse it.
    proc_mode: str = "proc"
    #: How the probe classified this host: ``"supported"`` (hardened sandbox
    #: launched), ``"option-unknown"`` (pre-0.8 bubblewrap), ``"option-rejected"``
    #: (the option is known but /proc/sys is read-only) or ``"sandbox-unusable"``
    #: (not even the baseline launches). Empty when the capability was handed
    #: down by the control plane rather than probed here.
    reason: str = ""
    #: bubblewrap's own failure line for the --disable-userns probe, kept for logs.
    detail: str = ""
    #: True when ``--proc`` was refused and ``proc_mode`` fell back to ``bind``.
    proc_fallback: bool = False
    #: bubblewrap's refusal of ``--proc``, kept for logs. Set only on fallback.
    proc_detail: str = ""

    @property
    def available(self) -> bool:
        return self.backend in ("bwrap", "seatbelt", "direct")


#: Probe budget. Generous: a cold bubblewrap on a loaded host is still fast.
SANDBOX_PROBE_TIMEOUT_S = 15.0
#: Cap on captured probe output (the original's ``maxBuffer: 1024 * 1024``).
SANDBOX_PROBE_OUTPUT_LIMIT = 1024 * 1024


def proc_mount_arguments(proc_mode: str) -> List[str]:
    """How a launch mounts ``/proc`` for the chosen mode.

    ``proc_mode`` keeps the plugin's existing ``"proc"`` spelling for a fresh
    procfs (the original calls it ``"new"``); ``"bind"`` is the weaker fallback.
    """
    return ["--ro-bind", "/proc", "/proc"] if proc_mode == "bind" else ["--proc", "/proc"]


def sandbox_probe_arguments(*, disable_userns: bool, proc_mode: str) -> List[str]:
    """The smallest launch that still exercises what a real execution depends on.

    ``/proc`` is part of it: whether a fresh procfs can be mounted is exactly
    what is being detected, and the ``--disable-userns`` probe runs on whichever
    ``/proc`` shape the product will actually use.
    """
    return [
        "--unshare-all", "--unshare-user", "--die-with-parent",
        *(["--disable-userns"] if disable_userns else []),
        "--ro-bind", "/usr", "/usr",
        "--symlink", "usr/bin", "/bin",
        "--symlink", "usr/lib", "/lib",
        "--symlink", "usr/lib64", "/lib64",
        *proc_mount_arguments(proc_mode),
        "/usr/bin/true",
    ]


def _probe_failure_detail(stderr, exc) -> str:
    """bubblewrap reports every setup failure on stderr; its last line names the cause."""
    if isinstance(stderr, str):
        lines = [line.strip() for line in stderr.splitlines() if line.strip()]
        if lines:
            return lines[-1]
    text = str(exc)
    return text


def _run_probe(bwrap_path: str, *, disable_userns: bool, proc_mode: str,
               timeout: float) -> Tuple[bool, str]:
    """One real probe launch. Returns ``(ok, detail)`` where detail is the stderr
    last line on failure (or the exception text)."""
    try:
        completed = subprocess.run(
            [bwrap_path, *sandbox_probe_arguments(disable_userns=disable_userns, proc_mode=proc_mode)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=timeout, check=False,
        )
        stderr = completed.stderr.decode("utf-8", "replace")[:SANDBOX_PROBE_OUTPUT_LIMIT]
        if completed.returncode == 0:
            return True, ""
        return False, _probe_failure_detail(stderr, f"exit {completed.returncode}")
    except subprocess.TimeoutExpired as exc:
        stderr = exc.stderr.decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return False, _probe_failure_detail(stderr, "timed out")
    except OSError as exc:
        return False, _probe_failure_detail(None, exc)


def _probe_bwrap(bwrap_path: str, timeout: float) -> SandboxCapability:
    """The full three-step bwrap probe (``probeProcMode`` then ``probeSandboxCapability``).

    Settle ``/proc`` before anything else: Docker's default readonlyPaths /
    maskedPaths stop bubblewrap from mounting a fresh procfs. Binding the
    existing ``/proc`` is weaker -- the sandbox then sees the container's
    processes -- so it is only a fallback, and only when it actually launches.
    """
    fresh_ok, fresh_detail = _run_probe(
        bwrap_path, disable_userns=False, proc_mode="proc", timeout=timeout,
    )
    if fresh_ok:
        proc_mode, proc_fallback, proc_detail = "proc", False, ""
    else:
        bound_ok, _ = _run_probe(
            bwrap_path, disable_userns=False, proc_mode="bind", timeout=timeout,
        )
        if not bound_ok:
            # Neither shape works: this host builds no sandbox at all.
            return SandboxCapability(
                backend=None, bwrap_path=bwrap_path, reason="sandbox-unusable",
                detail=fresh_detail, proc_fallback=False, proc_mode="proc",
            )
        proc_mode, proc_fallback, proc_detail = "bind", True, fresh_detail

    hardened_ok, hardened_detail = _run_probe(
        bwrap_path, disable_userns=True, proc_mode=proc_mode, timeout=timeout,
    )
    if hardened_ok:
        return SandboxCapability(
            backend="bwrap", bwrap_path=bwrap_path, disable_userns=True,
            proc_mode=proc_mode, reason="supported", proc_fallback=proc_fallback,
            proc_detail=proc_detail,
        )
    # The baseline already launched on this same /proc shape, so the only new
    # variable is the flag itself: this failure is attributable to it.
    reason = "option-unknown" if "unknown option" in hardened_detail.lower() else "option-rejected"
    return SandboxCapability(
        backend="bwrap", bwrap_path=bwrap_path, disable_userns=False,
        proc_mode=proc_mode, reason=reason, detail=hardened_detail,
        proc_fallback=proc_fallback, proc_detail=proc_detail,
    )


_probe_cache: Dict[Tuple[str, float], SandboxCapability] = {}
_probe_cache_lock = threading.Lock()


def _bwrap_capability(bwrap_path: str, timeout: float = SANDBOX_PROBE_TIMEOUT_S,
                      *, refresh: bool = False) -> SandboxCapability:
    """Probe one bwrap binary once per process and reuse the answer."""
    key = (bwrap_path, timeout)
    if refresh:
        with _probe_cache_lock:
            _probe_cache.pop(key, None)
    with _probe_cache_lock:
        cached = _probe_cache.get(key)
    if cached is not None:
        return cached
    result = _probe_bwrap(bwrap_path, timeout)
    with _probe_cache_lock:
        _probe_cache[key] = result
    return result


def detect_bwrap_capability(bwrap_path: str, timeout: float = SANDBOX_PROBE_TIMEOUT_S,
                            *, refresh: bool = False) -> SandboxCapability:
    """Detect and cache whether this bubblewrap can build a sandbox, and with
    which hardening. ``refresh`` drops the cached answer first."""
    return _bwrap_capability(bwrap_path, timeout, refresh=refresh)


_seatbelt_cache: Dict[Tuple[str, float], SeatbeltCapability] = {}
_seatbelt_cache_lock = threading.Lock()


def _probe_seatbelt(seatbelt_path: str, timeout: float) -> SeatbeltCapability:
    """Run a real Seatbelt profile probe: ``-p <profile> /usr/bin/true``."""
    try:
        completed = subprocess.run(
            [seatbelt_path, "-p", SEATBELT_PROBE_PROFILE, "/usr/bin/true"],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=timeout, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        stderr = exc.stderr.decode("utf-8", "replace") if isinstance(exc.stderr, bytes) else (exc.stderr or "")
        return SeatbeltCapability(sandbox_usable=False, reason="sandbox-unusable",
                                  detail=_probe_failure_detail(stderr, "timed out"))
    except OSError as exc:
        return SeatbeltCapability(sandbox_usable=False, reason="sandbox-unusable",
                                  detail=_probe_failure_detail(None, exc))
    if completed.returncode == 0:
        return SeatbeltCapability(sandbox_usable=True, reason="supported")
    stderr = completed.stderr.decode("utf-8", "replace")[:SANDBOX_PROBE_OUTPUT_LIMIT]
    return SeatbeltCapability(sandbox_usable=False, reason="sandbox-unusable",
                              detail=_probe_failure_detail(stderr, f"exit {completed.returncode}"))


def detect_seatbelt_capability(seatbelt_path: str,
                               timeout: float = SANDBOX_PROBE_TIMEOUT_S,
                               *, refresh: bool = False) -> SeatbeltCapability:
    """Detect and cache whether macOS Seatbelt can apply a real profile."""
    key = (seatbelt_path, timeout)
    if refresh:
        with _seatbelt_cache_lock:
            _seatbelt_cache.pop(key, None)
    with _seatbelt_cache_lock:
        cached = _seatbelt_cache.get(key)
    if cached is not None:
        return cached
    result = _probe_seatbelt(seatbelt_path, timeout)
    with _seatbelt_cache_lock:
        _seatbelt_cache[key] = result
    return result


def reset_capability_cache() -> None:
    """Drop cached probe results so a repaired host is observed again."""
    with _probe_cache_lock:
        _probe_cache.clear()
    with _seatbelt_cache_lock:
        _seatbelt_cache.clear()


def detect_local_capability(refresh: bool = False) -> SandboxCapability:
    """A local fallback for tests and for a sidecar started without a probe.

    Deliberately not used on the run path: the control plane's probe is the
    authority, because it knows about the container corrections.
    """
    if refresh:
        reset_capability_cache()
    bwrap_path = shutil.which("bwrap")
    if bwrap_path:
        cap = _bwrap_capability(bwrap_path)
        if cap.available:
            return cap
    if sys.platform == "darwin" and Path(SEATBELT_PATH).exists():
        seatbelt = detect_seatbelt_capability(SEATBELT_PATH)
        if seatbelt.sandbox_usable:
            return SandboxCapability(backend="seatbelt")
    return SandboxCapability()


def _python_roots() -> List[str]:
    """Directories a candidate's ``import sklearn`` has to be able to read.

    The interpreter here is this process's own — a virtualenv, a conda prefix, a
    Homebrew cellar — and its packages live wherever the installer put them.
    """
    roots = {sys.prefix, sys.base_prefix, str(Path(sys.executable).resolve().parent)}
    for key in ("purelib", "platlib", "stdlib", "platstdlib"):
        path = sysconfig.get_paths().get(key)
        if path:
            roots.add(path)
    return sorted(root for root in roots if root and Path(root).exists())


def _inner_read_binds(inner: Sequence[str], scratch: Path) -> List[str]:
    """Read-only binds for any absolute program path named on the command line.

    The interpreter itself is covered by :func:`_python_roots`; a script or
    runner sitting elsewhere — the vendored ``puct``/``openevolve`` runners
    live beside this package — is not, and was only reachable while the whole
    root was bound. The directory is bound, not the file, because Python also
    imports siblings next to it.
    """
    binds: List[str] = []
    seen = set()
    for argument in inner:
        if not argument or not os.path.isabs(argument):
            continue
        candidate = Path(argument)
        if not candidate.is_file():
            continue
        directory = candidate.resolve().parent
        if directory == scratch or directory in seen:
            continue
        seen.add(directory)
        binds.extend(("--ro-bind", str(directory), str(directory)))
    return binds


#: What a direct-execution candidate inherits from this process's environment.
#:
#: An allowlist, not ``os.environ``. The sidecar holds the control plane's
#: internal token, and a candidate is model-written code; handing it the whole
#: environment would hand it that credential. These entries are what a Python
#: interpreter and the common scientific stack need in order to start and
#: import on Windows, and none of them names a secret.
_DIRECT_ENV_KEYS = (
    "SYSTEMDRIVE", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "OS",
    "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PUBLIC",
    "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "PROCESSOR_IDENTIFIER",
)


def _direct_env(scratch: Path) -> Dict[str, str]:
    """The environment for a run with no sandbox (Windows).

    ``PATH`` is kept because candidates and their evaluators legitimately call
    out to the interpreter and to command-line tools; the thread caps are kept
    because they are still what stops an OpenBLAS import from multiplying the
    CPU a timeout measures. Everything else is either allowlisted above or
    pointed at the scratch directory, so the candidate's temporaries stay with
    the rest of its run.
    """
    env = dict(_THREAD_ENV)
    env["PATH"] = os.environ.get("PATH", "")
    for key in _DIRECT_ENV_KEYS:
        value = os.environ.get(key)
        if value:
            env[key] = value
    # `tempfile` checks TMPDIR first and falls back to TEMP/TMP; all three point
    # at the scratch directory so the three cannot disagree.
    for key in ("TMPDIR", "TEMP", "TMP"):
        env[key] = str(scratch)
    return env


def sandbox_command(
    scratch: Path,
    inner: Sequence[str],
    *,
    capability: SandboxCapability,
    timeout: float,
    extra_env: Optional[Mapping[str, str]] = None,
    dataset: bool = False,
) -> Tuple[List[str], Dict[str, str]]:
    """Wrap ``inner`` (a python argv tail) in this platform's isolation.

    Raises :class:`SandboxUnavailable` when there is no backend. That refusal is
    the point: a candidate is model-written Python that gets executed, and
    running it unconfined because the sandbox is missing would be the wrong way
    to make anything portable. Upstream ships ``Sandbox.run`` as a
    ``NotImplementedError`` reading "Must provide a sandbox for executing
    untrusted code" — this is that.
    """
    if not capability.available:
        raise SandboxUnavailable(
            "no candidate isolation available: install Bubblewrap (bwrap) on Linux, "
            "run on macOS where sandbox-exec ships with the system, or confirm direct "
            "execution for this run on Windows"
        )

    scratch = scratch.resolve()

    if dataset and capability.backend not in ("bwrap", "seatbelt"):
        raise SandboxUnavailable("dataset candidates require filesystem isolation")
    if capability.backend == "direct":
        # Windows only, and only for a goal that carries the user's
        # confirmation — the control plane checks that before a run reaches
        # this point. There is nothing to confine with: the interpreter starts
        # as this process's own user, so the only work left here is to avoid
        # handing the candidate the sidecar's secrets through the environment
        # and to keep its temporaries in the scratch directory with the rest of
        # its files.
        direct_env = _direct_env(scratch)
        if extra_env:
            direct_env.update(extra_env)
        return [sys.executable, "-I", *inner], direct_env

    env = dict(_THREAD_ENV)
    env["TMPDIR"] = str(scratch)
    env["PATH"] = "/usr/bin:/bin"
    # Folded in *before* the per-backend plumbing, because the two backends
    # deliver the environment through different holes and only one of them
    # forgives the caller. Seatbelt inherits the subprocess env, so extras
    # merged into `subprocess.run(env=...)` arrive; bubblewrap runs with
    # `--clearenv` and re-adds exactly what is `--setenv`-ed — extras passed
    # any other way are silently absent. That asymmetry shipped: on Linux the
    # scripted evaluator saw no SCIENCE_AGENT_SHARDS and no result path, so it
    # graded every shard identically (the held-out gate was a re-read of the
    # rollout) and only survived at all via the stdout fallback. Tested on
    # macOS, where none of that reproduces.
    if extra_env:
        env.update(extra_env)

    if capability.backend == "bwrap":
        # The original launch order (executor.ts:1378-1412), with system
        # directories bound one by one instead of the old whole-root
        # `--ro-bind / /`, and three deliberate absences recorded in D1:
        #   * no `--seccomp 3`: this plugin ships no BPF filter (D3 G13/G14);
        #   * no `--tmpfs /tmp`: a tmpfs over /tmp hides host paths staged
        #     there and turns writes under /tmp into a throwaway mount outside
        #     the scratch bind — see the note below;
        #   * no `--new-session`: the original drops it whenever the child
        #     leads its own process group (executor.ts:1898-1899), and every
        #     caller here starts a new session.
        command = [
            _resolve_backend(capability.bwrap_path),
            "--die-with-parent",
            "--unshare-all",
            "--unshare-user",
        ]
        if capability.disable_userns:
            # bubblewrap refuses `--disable-userns` without `--unshare-user`,
            # so only the nested-userns switch is omitted when the probe found
            # it rejected; the user namespace itself stays unshared.
            command.append("--disable-userns")
        command.extend(("--cap-drop", "ALL", "--ro-bind", "/usr", "/usr"))
        command.extend((
            "--symlink", "usr/bin", "/bin",
            "--symlink", "usr/lib", "/lib",
            "--symlink", "usr/lib64", "/lib64",
        ))
        if not dataset:
            # A fresh procfs, or a read-only bind of the existing one when the
            # probe found `--proc` refused (never a writable --bind: the
            # sandbox may read /proc, not remount it). Dataset candidates get
            # no /proc at all, unchanged from 8646be6: `--unshare-all` already
            # unshares the pid namespace, and mounting a procfs would let a
            # candidate enumerate the processes visible to it.
            command.extend(proc_mount_arguments(capability.proc_mode))
        command.append("--dev")
        command.append("/dev")
        # Files a dynamically linked interpreter may look for (the original
        # binds /etc/alternatives the same way). `--ro-bind-try` keeps hosts
        # that lack one from failing the launch. Host passwd/group are NOT
        # bound: the original synthesises a single identity instead of
        # exposing the account database, and this plugin has no getpwuid()
        # consumer (D3 G5).
        for path in ("/etc/ld.so.cache", "/etc/alternatives"):
            command.extend(("--ro-bind-try", path, path))
        # Where this interpreter's imports live (the original's environment
        # binds): the virtualenv, the base prefix, the executable's directory
        # and the site-packages/stdlib directories.
        for root in _python_roots():
            command.extend(("--ro-bind-try", root, root))
        # An absolute program named on the command line (the vendored runner)
        # lives outside scratch and outside the interpreter prefix; the old
        # whole-root bind made it readable, a per-directory profile has to say
        # so explicitly.
        command.extend(_inner_read_binds(inner, scratch))
        command.extend([
            "--bind", str(scratch), str(scratch),
            "--chdir", str(scratch),
            "--clearenv",
        ])
        for name, value in env.items():
            command.extend(("--setenv", name, value))
        command.extend((sys.executable, "-I", *inner))
        return command, env

    profile = scratch / "sandbox.sb"
    # `.resolve()` above matters: `tempfile` hands back `/var/folders/...`,
    # `/var` is a symlink to `/private/var`, and Seatbelt matches the resolved
    # path.
    policy = _SEATBELT_PROFILE.format(scratch=_seatbelt_string(str(scratch)))
    if dataset:
        policy += "(deny file-read-data)\n"
        for root in ["/System", "/usr", "/dev", "/Library/Frameworks", str(scratch), *_python_roots()]:
            policy += f"(allow file-read-data (subpath {_seatbelt_string(root)}))\n"
    profile.write_text(policy, encoding="utf-8")
    command = ["/usr/bin/sandbox-exec", "-f", str(profile), sys.executable, "-I", *inner]
    return command, env if dataset else {**os.environ, **env}


def _resolve_backend(path: str) -> str:
    """The sandbox binary, resolved against *this process's* PATH.

    Not the candidate's. `sandbox_command` hands the child a minimal
    ``PATH=/usr/bin:/bin`` to constrain what a candidate can exec — and
    ``subprocess.run(env=...)`` resolves the executable against that same PATH,
    so a bare ``bwrap`` would be looked up there too. On a host with two
    bubblewraps (a new one in ``/usr/local/bin``, the distro's in ``/usr/bin``)
    the control plane probes one and the candidate is confined by the other.
    That was not hypothetical: the older binary has no ``--clearenv``, and the
    run failed reporting that the *baseline program* would not run.

    Using the candidate's PATH to find the sandbox is a category error. This
    resolves it before the environment is narrowed, and leaves an absolute path
    alone.
    """
    if "/" in path:
        return path
    return shutil.which(path) or path


def writable_roots(capability: "SandboxCapability", scratch: Path) -> List[str]:
    """The host paths a run may actually write, for the result report.

    The original reports ``[workspaceMount ?? chdir, "/tmp"]`` for bwrap
    (executor.ts:1414) because its profile mounts a tmpfs on ``/tmp``. This
    plugin's bwrap profile deliberately binds no /tmp tmpfs (D1 四点五:
    it would hide host paths staged under /tmp), so its writable roots are
    exactly the scratch bind; Seatbelt's profile allows writes only on the
    scratch subpath. A backend without isolation reports nothing.
    """
    if capability.backend in ("bwrap", "seatbelt"):
        return [str(scratch)]
    return []


#: The ordered troubleshooting hint when bubblewrap is installed but cannot
#: build a sandbox on this host, ported from ``SANDBOX_UNUSABLE_HINT``
#: (index.ts:292-306). Three checks in order: container security profile,
#: AppArmor, and only then the kernel switches.
SANDBOX_UNUSABLE_HINT = "\n".join([
    "bubblewrap is installed but cannot create a sandbox on this host.",
    "The Web UI and control API still start; run_python and run_shell will fail.",
    "Check, in this order:",
    "  1. A container security profile is not blocking it. Docker Compose needs",
    "     seccomp, apparmor and systempaths all unconfined.",
    "  2. The host AppArmor configuration. Ubuntu 24.04+ restricts unprivileged",
    "     user namespaces per profile, so a host can allow them without a sysctl.",
    "  3. Only then the kernel switches, which need root and do not persist:",
    "       sysctl kernel.unprivileged_userns_clone             # 1 where the knob exists",
    "       sysctl kernel.apparmor_restrict_unprivileged_userns # read with step 2, not alone",
])


def seatbelt_unusable_message(seatbelt_path: str,
                              capability: "SeatbeltCapability") -> str:
    """Why Seatbelt refused the profile — ported from index.ts:272-281."""
    detail = f": {capability.detail}" if capability.detail else "."
    return (
        f'Seatbelt at "{seatbelt_path}" could not apply the sandbox profile{detail} '
        "The Web UI and control API may start, but run_python and run_shell must remain unavailable; "
        "ScienceAgent never falls back to an unsandboxed process."
    )


def missing_sandbox_message(kind: str, executable: str, cause: str) -> str:
    """The one-step install hint for a missing executable (index.ts:313-331)."""
    if kind in ("bubblewrap", "bwrap"):
        return "\n".join([
            f'bubblewrap is not available: "{executable}" could not be started ({cause}).',
            "Install the bubblewrap package, which provides the bwrap executable: "
            "sudo apt-get install -y bubblewrap (Debian/Ubuntu) "
            "or sudo dnf install -y bubblewrap (Fedora/RHEL/openEuler). Then recheck the Runner.",
        ])
    return "\n".join([
        f'macOS sandbox-exec is not available: "{executable}" could not be started ({cause}).',
        "It ships with macOS and is not installed separately; this usually means "
        "ScienceDiscovery runs inside another sandbox, or SCIENCE_AGENT_SEATBELT_PATH "
        "points elsewhere.",
    ])


def sandbox_unusable_message(bwrap_path: str, capability: "SandboxCapability") -> str:
    """The unusable hint plus bubblewrap's own refusal (index.ts:338-344)."""
    detail = capability.detail or capability.proc_detail
    lead = f': {detail}' if detail else '.'
    return f'bubblewrap at "{bwrap_path}" could not build a sandbox{lead}\n{SANDBOX_UNUSABLE_HINT}'


def proc_fallback_message(bwrap_path: str, capability: "SandboxCapability") -> str:
    """Why /proc was downgraded, worded for an operator (index.ts:351-361)."""
    detail = capability.proc_detail or "the sandbox probe failed with --proc /proc"
    return (
        f'bubblewrap at "{bwrap_path}" cannot mount a fresh /proc here: {detail}. '
        "Falling back to --ro-bind /proc /proc so executions still run. "
        "In this weaker profile the sandbox sees the container's /proc — that is, the "
        "surrounding container's process list — instead of only its own processes. "
        "Docker's default readonlyPaths/maskedPaths cause this; the supported deployment "
        "adds security_opt: systempaths=unconfined, which keeps the stronger fresh-procfs "
        "profile. Do not use privileged to work around it."
    )


def disable_userns_omitted_message(bwrap_path: str, capability: "SandboxCapability") -> str:
    """Why --disable-userns was dropped (index.ts:368-384)."""
    consequence = (
        "Namespace isolation, seccomp and the mount allowlist still apply, "
        "but nested user namespaces inside executions are not blocked."
    )
    if capability.reason == "option-unknown":
        return (
            f'bubblewrap at "{bwrap_path}" does not support --disable-userns '
            "(requires bwrap >= 0.8; Ubuntu 22.04 ships 0.6). "
            f"{consequence} Upgrade bubblewrap for the stronger profile."
        )
    detail = capability.detail or "the sandbox probe failed with the option enabled"
    return (
        f'bubblewrap at "{bwrap_path}" supports --disable-userns but cannot use it here: {detail}. '
        "This is expected under LXC and container runtimes that mount /proc/sys read-only, "
        "because the option works by writing user.max_user_namespaces. "
        f"The option is omitted so executions still run. {consequence}"
    )


def cpu_seconds_for(timeout: float) -> int:
    """The runner's ``--cpu-seconds``. At least 2: a one-second budget is spent
    before an interpreter has finished importing pandas."""
    return max(2, int(math.ceil(timeout)))
