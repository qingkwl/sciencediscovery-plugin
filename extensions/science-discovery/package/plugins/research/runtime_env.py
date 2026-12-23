"""Standard-library-only MCP environment builder. Never install into WorkSwarm."""

import hashlib
import platform
import re
import threading
import os
from pathlib import Path
import subprocess
import sys
import time
from contextlib import contextmanager

HERE = Path(__file__).resolve().parent.parent / "research"
LOCK = HERE / "runtime-requirements.txt"


DATA_LOCK = HERE / "dataset-requirements.txt"



# The release builder pins the inventory in both members. A missing/corrupt
# archive can never silently turn a self-contained install into a pip install.
BUNDLE = ""

# pip reaches a SOCKS proxy through requests/urllib3, which needs PySocks before
# the first download can start. The wheel ships with the plugin, is verified
# against this digest and is unpacked only into the plugin's own private venv.
SOCKS_WHEEL = HERE / "wheels" / "PySocks-1.7.1-py3-none-any.whl"
SOCKS_SHA256 = "2725bd0a9925919b9b51739eea5f9e2bae91e83288108a9ad338b2e3a4435ee5"
SOCKS_PROXIES = {"HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY"}


def bundled_directory(root):
    return root / "bundles" / BUNDLE


def check_platform(index):
    if index["system"] != platform.system():
        raise RuntimeError("platform")
    if index["system"] == "Darwin":
        if int(platform.mac_ver()[0].split(".")[0] or 0) < 14:
            raise RuntimeError("macos")
    if index["machine"] != platform.machine():
        # WorkSwarm itself might be running under Rosetta on an Apple CPU.
        if not (index["system"] == "Darwin" and index["machine"] == "arm64" and
                subprocess.run(["/usr/sbin/sysctl", "-n", "hw.optional.arm64"],
                               capture_output=True, timeout=5).stdout.strip() == b"1"):
            raise RuntimeError("arch")


def inventory():
    import json
    source = HERE / "offline" / "index.json"
    if source.is_symlink() or not source.is_file() or source.stat().st_size > 65536:
        raise RuntimeError("bundle")
    raw = source.read_bytes()
    if hashlib.sha256(raw).hexdigest() != BUNDLE:
        raise RuntimeError("bundle")
    data = json.loads(raw)
    check_platform(data)
    return data


def unpack(index, target):
    import shutil
    import zipfile
    total = count = 0
    for name, digest in index["layers"].items():
        if not re.fullmatch(r"runtime-[0-9]{2}\.zip", name):
            raise RuntimeError("bundle")
        archive = HERE / "offline" / name
        if archive.is_symlink() or not archive.is_file() or archive.stat().st_size > 32 * 1024**2:
            raise RuntimeError("bundle")
        with archive.open("rb") as stream:
            if hashlib.sha256(stream.read()).hexdigest() != digest:
                raise RuntimeError("bundle")
            stream.seek(0)
            with zipfile.ZipFile(stream) as z:
                for item in z.infolist():
                    parts = item.filename.split("/")
                    total += item.file_size
                    count += 1
                    if (total > 768 * 1024**2 or count > 30000 or
                            (item.external_attr >> 16) != 0o100644 or
                            any(p in ("", ".", "..") or "\\" in p or ":" in p for p in parts)):
                        raise RuntimeError("bundle")
                    path = target.joinpath(*parts)
                    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    with z.open(item) as src, path.open("xb") as out:
                        shutil.copyfileobj(src, out)
                    if item.filename in ("bin/python", "bin/python3.12"):
                        path.chmod(0o700)
    if count != index["files"]:
        raise RuntimeError("bundle")


def prepare_bundle(root):
    import tempfile
    with install_lock(root):
        index = inventory()
        env = bundled_directory(root)
        marker = env / ".verified"
        exe = interpreter(env)
        if any(p.is_symlink() for p in (root, env.parent, env, marker, exe.parent, exe)):
            raise RuntimeError("unsafe_directory")
        if marker.is_file() and marker.read_text() == BUNDLE and works(exe, dataset=True):
            return "bundled"
        env.parent.mkdir(mode=0o700, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=env.parent) as tmp:
            staging = Path(tmp) / "new"
            staging.mkdir(mode=0o700)
            unpack(index, staging)
            if not works(interpreter(staging), dataset=True):
                raise failure("bundle_probe")
            (staging / ".verified").write_text(BUNDLE, encoding="ascii")
            old = Path(tmp) / "old"
            if env.exists():
                env.rename(old)
            try:
                staging.rename(env)
            except OSError:
                if old.exists():
                    old.rename(env)
                raise
        return "bundled"


def directory(root, host, dataset=False):
    key = hashlib.sha256(os.fsencode(host) + LOCK.read_bytes() + (DATA_LOCK.read_bytes() if dataset else b"")).hexdigest()[:16]
    return root / "venvs" / (sys.implementation.cache_tag + "-" + key)


def interpreter(env):
    return env / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


@contextmanager
def install_lock(root):
    root.mkdir(exist_ok=True, parents=True, mode=0o700)
    with (root / ".runtime.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def verify():
    # Probe the exact entry points without starting a transport or sending data.
    import runpy
    from websockets.asyncio.client import connect  # noqa: F401

    for script in ("runtime_server.py", "sources_server.py", "literature/server.py"):
        runpy.run_path(str(HERE / script))
    from research import engines, ideas

    for name in ("puct", "openevolve"):
        engines.load(name)
    ideas.effective_settings(ideas.config({}))


_last = threading.local()


def classify(log):
    # Subprocess output may contain credentials, proxy URLs and local filenames.
    for code, pattern in (
        ("disk", r"no space left|disk quota exceeded"),
        ("permission", r"permission denied|read-only file system"),
        ("certificate", r"certificate_verify_failed|certificate verify failed|sslerror"),
        ("proxy", r"proxyerror|proxy authentication|tunnel connection failed"),
        ("socks", r"missing dependencies for socks|socks proxy|pysocks|socks5?h?://"),
        ("network", r"connection refused|failed to establish|network is unreachable|name resolution|nodename nor servname|temporary failure resolving|connection reset|read timed out|connecttimeout"),
        ("hash", r"do not match the hashes|hash mismatch"),
        ("pip", r"no module named pip|no such option: --python"),
        ("wheel", r"no matching distribution|could not find a version|requires a different python"),
        ("binary", r"wrong architecture|incompatible architecture|symbol not found|cannot open shared object"),
    ):
        if re.search(pattern, log, re.I):
            return code
    return ""


def explain(exc):
    reason = {
        "bundle": "内置环境文件缺失或校验失败，请重新导入完整的离线 ZIP",
        "bundle_probe": "内置 Python 3.12 自检失败，请检查系统安全提示和插件完整性",
        "arch": "安装包与芯片不匹配，请按“关于本机”选择 Apple 芯片版或 Intel 版",
        "macos": "此离线包需要 macOS 14 或更高版本",
        "platform": "此离线包与当前操作系统不匹配",
        "disk": "磁盘空间或配额不足，请清理后重试",
        "permission": "无法写入插件环境，请检查用户目录权限",
        "certificate": "TLS 证书验证失败，请检查证书链或使用离线依赖包",
        "proxy": "代理连接失败，请检查启动 WorkSwarm 时的代理设置",
        "socks": "SOCKS 代理需要 PySocks 支持，请改用 HTTP 代理（如 HTTPS_PROXY=http://127.0.0.1:7890）或使用离线依赖包",
        "network": "无法连接依赖源，请检查网络或使用离线依赖包",
        "hash": "下载文件与锁定的 SHA-256 不符，已停止安装",
        "pip": "无法使用 pip，请使用含 venv 和 ensurepip 的 Python 3.12",
        "wheel": "未找到匹配的锁定二进制包，请检查 Python 版本、架构和依赖源",
        "binary": "二进制依赖加载失败，请检查 Python 架构与系统库",
        "isolation": "专用虚拟环境校验失败",
        "unsafe_directory": "环境目录或标记为符号链接，已停止安装",
        "venv": "无法创建专用环境，请检查 Python 的 venv 支持",
        "wheels": "安装依赖失败，请检查 pip、PyPI 连接或离线包",
        "timeout": "安装或自检超时，请检查网络或使用离线依赖包",
        "probe": "入口或依赖导入失败，请检查插件完整性与 Python 架构",
        "python": "数值包需匹配 Python 版本，建议用 Python 3.12 手动安装",
    }
    code = str(exc)
    if isinstance(exc, PermissionError):
        code = "permission"
    elif isinstance(exc, subprocess.TimeoutExpired):
        code = "timeout"
    elif isinstance(exc, OSError) and exc.errno in (28, 122):
        code = "disk"
    elif code not in reason:
        code = "runtime"
    if BUNDLE:
        return f"{reason.get(code, '内置环境准备失败，请检查插件完整性与目录权限')}（{code} · {platform.machine()}）"
    return f"{reason.get(code, '环境准备失败，请在工具与资源中重新自检')}（{code} · Python {platform.python_version()} · {platform.machine()}）"


def run(cmd, limit=30):
    # No model credentials, Python search paths, pip options or index overrides.
    clean = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {
            "HOME",
            "USERPROFILE",
            "PATH",
            "SYSTEMROOT",
            "WINDIR",
            "TEMP",
            "TMP",
            "TMPDIR",
            "LANG",
            "LC_ALL",
            "HTTPS_PROXY",
            "HTTP_PROXY",
            "ALL_PROXY",
            "NO_PROXY",
            "SSL_CERT_FILE",
        }
    }
    clean["PIP_CONFIG_FILE"] = os.devnull
    _last.reason = ""
    try:
        result = subprocess.run(
            cmd, env=clean, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE, timeout=limit,
        )
    except subprocess.TimeoutExpired:
        _last.reason = "timeout"
        return False
    if result.returncode:
        _last.reason = classify(result.stderr[-32768:].decode(errors="replace"))
        return False
    return True


def failure(stage):
    return RuntimeError(getattr(_last, "reason", "") or stage)


def works(exe, dataset=False):
    return Path(exe).is_file() and run(
        [str(exe), "-I", str(HERE / "runtime_env.py"), "dataset" if dataset else "probe"]
    )


def manual_directory(root):
    digest = hashlib.sha256(LOCK.read_bytes() + DATA_LOCK.read_bytes()).hexdigest()[:16]
    return root / "venvs" / ("manual-" + digest)


def selected_dataset(root):
    if BUNDLE:
        return bundled_directory(root)
    # No executable path is accepted from an experiment or a workspace file.
    manual = manual_directory(root)
    if not (manual.is_symlink() or manual.parent.is_symlink()
            or (manual / ".verified").is_symlink()) and (manual / ".verified").is_file():
        return manual
    return directory(root, sys.executable, True)


def socks_proxies():
    return [
        value for key, value in os.environ.items()
        if key.upper() in SOCKS_PROXIES and value.strip().lower().startswith("socks")
    ]


def site_packages(env):
    if os.name == "nt":
        return env / "Lib" / "site-packages"
    found = sorted(env.glob("lib/python*/site-packages"))
    if len(found) == 1:
        return found[0]
    return env / "lib" / f"python{sys.version_info[0]}.{sys.version_info[1]}" / "site-packages"


def install_socks(env):
    """Place PySocks inside pip's own prefix before pip reaches a SOCKS proxy."""
    import zipfile

    wheel = SOCKS_WHEEL
    if (wheel.is_symlink() or not wheel.is_file() or wheel.stat().st_size > 256 * 1024
            or hashlib.sha256(wheel.read_bytes()).hexdigest() != SOCKS_SHA256):
        raise RuntimeError("socks")
    target = site_packages(env)
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    with zipfile.ZipFile(wheel) as z:
        for item in z.infolist():
            if item.is_dir():
                continue
            parts = item.filename.split("/")
            if (item.filename.endswith(".pth") or ".data/" in item.filename
                    or any(p in ("", ".", "..") or "\\" in p or ":" in p for p in parts)):
                raise RuntimeError("socks")
            path = target.joinpath(*parts)
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            path.write_bytes(z.read(item))


def prepare_dataset(root):
    if BUNDLE:
        prepare_bundle(root)
        return interpreter(bundled_directory(root))
    manual = manual_directory(root)
    if selected_dataset(root) == manual and works(interpreter(manual), dataset=True):
        return interpreter(manual)
    prepare(root, dataset=True)
    return interpreter(directory(root, sys.executable, True))


def prepare(root, host=sys.executable, *, dataset=False, manual=False, wheelhouse=None):
    if BUNDLE:
        return prepare_bundle(root)
    if manual and not dataset:
        raise ValueError("manual installs require dataset=True")
    env = manual_directory(root) if manual else directory(root, host, dataset)
    _last.reason = ""
    def verified(exe):
        return works(exe, dataset=True) if dataset else works(exe)
    exe = interpreter(env)
    marker = env / ".verified"
    with install_lock(root):
        if env.is_symlink() or env.parent.is_symlink() or marker.is_symlink():
            raise RuntimeError("unsafe_directory")
        if marker.is_file() and verified(exe):
            return "private"
        if not dataset and not marker.exists() and works(host):
            return "host"
        if dataset and not (3, 10) <= sys.version_info[:2] <= (3, 13):
            raise RuntimeError("python")
        marker.unlink(missing_ok=True)
        # A partial previous install can be repaired in the same private prefix.
        if not run([host, "-I", "-m", "venv", "--without-pip", str(env)]):
            raise failure("venv")
        if not run(
            [str(exe), "-I", "-c", "import sys; assert sys.prefix != sys.base_prefix"]
        ):
            raise RuntimeError("isolation")
        if wheelhouse is None and socks_proxies() and not run(
            [str(exe), "-I", "-c", "import socks"]
        ):
            install_socks(env)
        if run([str(exe), "-I", "-m", "ensurepip", "--upgrade"], 60):
            pip = [str(exe), "-I", "-m", "pip", "--isolated"]
        else:
            pip = [host, "-I", "-m", "pip", "--isolated", "--python", str(exe)]
        if not run(
            pip
            + [
                "install",
                "--no-input",
                "--disable-pip-version-check",
                *(["--no-index", "--find-links", str(wheelhouse)] if wheelhouse else
                  ["--index-url", "https://pypi.org/simple"]),
                "--only-binary=:all:",
                "--require-hashes",
                "--force-reinstall",
                "--retries",
                "2",
                "--timeout",
                "15",
                "-r",
                str(LOCK),
                *(["-r", str(DATA_LOCK)] if dataset else []),
            ],
            600 if dataset else 180,
        ):
            raise failure("wheels")
        if not verified(exe):
            raise failure("probe")
        marker.write_text(str(int(time.time())), encoding="ascii")
        return "private"


if __name__ == "__main__":
    if sys.argv[1:2] == ["install-dataset"]:
        import argparse
        parser = argparse.ArgumentParser()
        parser.add_argument("--wheelhouse", type=Path)
        args = parser.parse_args(sys.argv[2:])
        if args.wheelhouse and not args.wheelhouse.is_dir():
            parser.error("请指定本机 wheel 文件夹")
        root = Path.home() / ".local" / "share" / "science.discovery.native"
        try:
            prepare(root, dataset=True, manual=True,
                    wheelhouse=args.wheelhouse.resolve() if args.wheelhouse else None)
        except Exception as exc:
            sys.exit(explain(exc))
        print("数值环境已通过自检", interpreter(selected_dataset(root)))
        sys.exit(0)
    verify()
    if sys.argv[1:] == ["dataset"]:
        import numpy, pandas, scipy, sklearn  # noqa: F401
        if BUNDLE:
            from cryptography.hazmat.primitives import hashes
            from scipy.linalg import solve
            from sklearn.linear_model import LinearRegression
            hashes.Hash(hashes.SHA256()).finalize()
            x = pandas.DataFrame({"x": [0., 1., 2.]})
            model = LinearRegression().fit(x, [0., 2., 4.])
            if not numpy.allclose(model.coef_, solve([[1.]], [2.])):
                raise RuntimeError("bundle_probe")
