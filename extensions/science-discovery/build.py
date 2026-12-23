"""Reproducible, source-only WorkSwarm extension archive."""

from pathlib import Path
import hashlib
import json
import zipfile

base = Path(__file__).resolve().parent
src = base / "package"
manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
version = manifest["package"]["version"]
out = base / f"ScienceDiscovery-{version}.zip"
for member in manifest["members"]:
    info = json.loads(
        (src / member["path"] / "manifest.json").read_text(encoding="utf-8")
    )
    if info["package"]["version"] != version:
        raise ValueError(f"Version mismatch in {member['path']}")
with zipfile.ZipFile(out, "w") as z:
    for path in sorted(src.rglob("*")):
        rel = path.relative_to(src)
        if any(
            part.startswith(".")
            or part.endswith("_cache")
            or part in {"__pycache__", "data", "logs"}
            for part in rel.parts
        ):
            continue
        if not path.is_file() or (
            rel.as_posix() not in (
                "plugins/research/runtime-requirements.txt",
                "plugins/research/dataset-requirements.txt",
                "plugins/research/assets/memory.html",
            )
            and path.suffix
            not in {
                ".json",
                ".py",
                ".whl",
                ".png",
                ".js",
                ".css",
                ".svg",
                ".md",
                ".agentdescent",
                "",
            }
        ):
            continue
        if not path.resolve().is_relative_to(src) or path.is_symlink():
            raise ValueError(rel)
        source = (
            src / "plugins/research" / path.name
            if rel.as_posix()
            in ("plugins/brand/setup_sd.py", "plugins/brand/runtime_env.py")
            else path
        )
        content = source.read_bytes()
        if path.suffix == ".py":
            compile(content, str(rel), "exec")
        entry = zipfile.ZipInfo(rel.as_posix())
        entry.create_system = 3
        entry.external_attr = 0o100644 << 16
        z.writestr(entry, content, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
print(out.name, out.stat().st_size, hashlib.sha256(out.read_bytes()).hexdigest())
