"""Portable, inert workspace evidence in the SD Research Package format."""

from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
import json
import logging
import os
import re
import tarfile


def encode(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()


# Export ceilings shared with the SD reader. Numbers follow the original
# packages/research-package/src/index.ts:30-63 (entry, single-file, records
# metadata and archive byte bounds) so the exporter never writes a package the
# same build would refuse to read back.
MIB = 1024 * 1024
RESEARCH_PACKAGE_MAX_ENTRIES = 100_000
RESEARCH_PACKAGE_MAX_FILE_BYTES = 32 * 1024 * MIB
RESEARCH_PACKAGE_MAX_METADATA_BYTES = 64 * MIB
RESEARCH_PACKAGE_DEFAULT_MAX_BYTES = 5 * 1024 * MIB
# Largest size an 11-digit octal tar field can hold: 8 GiB - 1.
RESEARCH_PACKAGE_MAX_MAX_BYTES = 8 * 1024 * MIB - 1
RESEARCH_PACKAGE_MIN_MAX_BYTES = 64 * MIB
RESEARCH_PACKAGE_MAX_BYTES_ENV = "SCIENCE_AGENT_RESEARCH_PACKAGE_MAX_BYTES"
TAR_BLOCK = 512


def resolve_max_bytes(raw=None):
    """One archive byte cap: default 5 GiB, overridable by the environment in
    [64 MiB, 8 GiB - 1]. A value that cannot be honoured falls back to the
    default instead of raising, because this module is imported inside the host
    extension process (index.ts:133-143 throws at startup; plugin logs only)."""
    value = raw if raw is not None else os.environ.get(RESEARCH_PACKAGE_MAX_BYTES_ENV)
    if value is None or str(value).strip() == "":
        return RESEARCH_PACKAGE_DEFAULT_MAX_BYTES
    text = str(value).strip()
    if not re.fullmatch(r"[0-9]+", text):
        logging.getLogger(__name__).debug("invalid %s: %r", RESEARCH_PACKAGE_MAX_BYTES_ENV, value)
        return RESEARCH_PACKAGE_DEFAULT_MAX_BYTES
    requested = int(text)
    if requested < RESEARCH_PACKAGE_MIN_MAX_BYTES or requested > RESEARCH_PACKAGE_MAX_MAX_BYTES:
        logging.getLogger(__name__).debug("out-of-range %s: %r", RESEARCH_PACKAGE_MAX_BYTES_ENV, value)
        return RESEARCH_PACKAGE_DEFAULT_MAX_BYTES
    return requested


def _mebibytes(n):
    """Rounded up, never truncated: a display that rounds down can print the
    limit as the size it exceeded (index.ts:98)."""
    return f"{(n + MIB - 1) // MIB} MiB"


def _size_label(n):
    """Human label: whole GiB as GiB, otherwise rounded-up MiB."""
    if n % (1024 * MIB) == 0:
        return f"{n // (1024 * MIB)} GiB"
    return _mebibytes(n)


def research_package_too_large_message(max_bytes=None):
    """Over the archive byte cap (index.ts:81-89 RESEARCH_PACKAGE_TOO_LARGE)."""
    limit = RESEARCH_PACKAGE_DEFAULT_MAX_BYTES if max_bytes is None else max_bytes
    return (f"研究包超过归档大小上限 {_size_label(limit)}，"
            "请减少导出的版本或缩小选择范围后重试。")


def research_package_metadata_too_large_message(records_bytes, requested_full_trajectory=False):
    """records.json over the metadata bound. The remedy follows what the caller
    actually asked for: the plugin export has no full-trajectory switch, so the
    neutral sentence is used unless the flag is set explicitly
    (index.ts:101-110; index.test.ts:416-427)."""
    cause = (f"研究包说明 records.json 不能超过 {_mebibytes(RESEARCH_PACKAGE_MAX_METADATA_BYTES)}"
             f"（本次选择将写出 {_mebibytes(records_bytes)}），"
             "因为同一版本的阅读器会整条读取该条目。")
    if requested_full_trajectory:
        return cause + "请关闭完整轨迹后重新导出，或缩小选择范围（更少的版本或更小的导出级别）后重试。"
    return cause + "请缩小选择范围（更少的版本或更小的导出级别）后重试。"


def research_package_entries_too_large_message():
    """Over the entry ceiling (index.ts:495)."""
    return (f"研究包条目数超过上限 {RESEARCH_PACKAGE_MAX_ENTRIES}，"
            "请缩小选择范围后重新导出。")


def research_package_file_too_large_message():
    """One object over the single-file bound (index.ts:463)."""
    return f"研究包中的单个文件不能超过 {_size_label(RESEARCH_PACKAGE_MAX_FILE_BYTES)}。"


def _padded_size(size):
    """One tar block plus the payload, rounded up: the size the archive charges
    (index.ts:247 paddedSize)."""
    return TAR_BLOCK + ((size + TAR_BLOCK - 1) // TAR_BLOCK) * TAR_BLOCK


def _check_limits(files, manifest_bytes, max_bytes):
    """Refuse before any tar header is written (index.ts:478-503).
    Returns nothing; raises ValueError with a user-facing message."""
    entries = len(files) + 1  # manifest.json is written next to files
    if entries > RESEARCH_PACKAGE_MAX_ENTRIES:
        raise ValueError(research_package_entries_too_large_message())
    records_bytes = len(files["records.json"])
    if records_bytes > RESEARCH_PACKAGE_MAX_METADATA_BYTES:
        raise ValueError(research_package_metadata_too_large_message(records_bytes))
    for data in files.values():
        if len(data) > RESEARCH_PACKAGE_MAX_FILE_BYTES:
            raise ValueError(research_package_file_too_large_message())
    total = TAR_BLOCK * 2 + sum(
        _padded_size(size) for size in [len(manifest_bytes), *(len(d) for d in files.values())]
    )
    if total > max_bytes:
        raise ValueError(research_package_too_large_message(max_bytes))


# Restrict exported extensions to passive formats the Desktop and plugin
# readers both understand. Never use a workspace filename as a package path.
FORMATS = {
    "md": ("markdown", "text/markdown"), "py": ("other", "text/x-python"),
    "json": ("json", "application/json"), "csv": ("dataset", "text/csv"),
    "tsv": ("dataset", "text/tab-separated-values"), "txt": ("other", "text/plain"),
    "pdb": ("structure", "chemical/x-pdb"), "cif": ("structure", "chemical/x-cif"),
    "mmcif": ("structure", "chemical/x-mmcif"), "sdf": ("structure", "chemical/x-mdl-sdfile"),
    "mol": ("structure", "chemical/x-mdl-molfile"), "xyz": ("structure", "chemical/x-xyz"),
}

# Export limits mirror upstream packages/research-package (I2): a package
# carries at most 100k entries, records.json is at most 64 MiB of metadata,
# and the archive itself lives between 64 MiB and 8 GiB - 1 (a tar member
# cannot exceed 8 GiB - 1 either, so the same ceiling bounds every member).
RESEARCH_PACKAGE_MAX_ENTRIES = 100_000
RESEARCH_PACKAGE_MAX_METADATA_BYTES = 64 * 1024 * 1024
RESEARCH_PACKAGE_MIN_MAX_BYTES = 64 * 1024 * 1024
RESEARCH_PACKAGE_MAX_MAX_BYTES = 8 * 1024 * 1024 * 1024 - 1
TAR_MAX_ENTRY_BYTES = 8 * 1024 * 1024 * 1024 - 1


class ResearchPackageLimitError(Exception):
    """A package crossed a hard export limit; refuse instead of truncating."""


def suffix(v):
    ext = (v.get("file") or "").rpartition(".")[2].lower()
    return ext if ext in FORMATS and not v.get("cut") else "md"


def _attachment(row, sid, project, title, created, label):
    """Expose an already-included object in the original Desktop catalog."""
    path = row["path"]
    key = sha256(path.encode()).hexdigest()[:20]
    kind, media = FORMATS[path.rsplit(".", 1)[1]]
    item = dict(id="file-" + key, projectId=project, sessionId=sid,
                createdInSessionId=sid, createdInSessionTitle=title,
                createdAt=created, updatedAt=created, origin="server_generated", kind=kind,
                logicalName=path, name=path, title=label, currentVersion=1)
    item["versions"] = [dict(
        id="snapshot-" + key, artifactId=item["id"], version=1,
        sessionId=sid, projectId=project, createdAt=created, sourcePath=path,
        mediaType=media, objectPath=row["objectPath"],
        content=dict(hash=row["checksum"], size=row["size"]),
        inputArtifactVersionIds=[], executionRunIds=[],
    )]
    return item


def _artifacts(versions, rows, sid, project, title):
    """Preserve SD version numbers, including gaps and repeated content."""
    from .lab import receipt_title

    from .report_refs import named_inputs
    groups, known, targets = {}, {}, {}
    for v, row in zip(versions, rows):
        if v.get("cut") or v["sha"] != row["checksum"]:
            continue  # Never present a fragment as the complete artifact.
        number = v["id"]
        job = v.get("judgment") or {}
        # Identical filenames from unrelated experiments are not revisions.
        key = (v["branch"], v["stage"], v.get("file"), job.get("scorecard"))
        # Two unrelated DOI lookups in one branch are not revisions of
        # each other. Keep each receipt independent, even on a repeat lookup.
        receipt = receipt_title(v)
        if receipt:
            key += (number,)
        ext = suffix(v)
        kind, media = FORMATS[ext]
        if key not in groups:
            name = f"research/result-{number:04d}.{ext}"
            groups[key] = dict(
                id=f"result-{number}", projectId=project, sessionId=sid,
                createdInSessionId=sid, createdInSessionTitle=title,
                createdAt=v["time"], origin="server_generated", kind=kind,
                logicalName=name, name=name, title=v.get("file") or (f"v{number} · {receipt}" if receipt else f"研究成果 v{number}"),
                versions=[],
            )
        item = groups[key]
        if v.get("origin") == "llm_declared":
            item["origin"] = "llm_declared"
            root = v.get("artifact_root")
            if type(root) is int and 0 < root <= number and not item["versions"]:
                item["id"] = f"result-{root}"
        item.update(currentVersion=number, updatedAt=v["time"])
        refs = list(v.get("inputs", []))
        if v.get("reviewed"):
            refs.append(v["reviewed"])
        inputs = [known[(x["id"], x["sha"])] for x in refs
                  if (x["id"], x["sha"]) in known]
        version = dict(
            id=f"version-{number}", artifactId=item["id"], version=number,
            sessionId=sid, projectId=project, createdAt=v["time"],
            sourcePath=row["path"], mediaType=media,
            objectPath=row["objectPath"],
            content=dict(hash=row["checksum"], size=row["size"]),
            inputArtifactVersionIds=list(dict.fromkeys(inputs)), executionRunIds=[],
        )
        if (v.get("file_claims") or (v.get("stage") == "report" and not v.get("file"))) and v.get("reference_schema") == 1:
            # The Desktop importer restores artifacts, not graph SourceFile
            # nodes. Point the original alias at our verified text snapshot.
            # Desktop numbers imported revisions per artifact in import order.
            links = []
            for kind, label, ref in named_inputs(v.get("inputs", [])):
                target = targets.get((v["branch"], ref["id"], ref["sha"]))
                if target and ref["id"] < number and (kind != "sourcefile" or target[2]):
                    links.append(dict(kind="artifact", label=label, id=target[0],
                                      version=target[1], sessionId=sid, projectId=project))
            if links:
                version["references"] = links
        parent = job.get("baselineSource")
        if parent:
            # A non-winning candidate is not the published artifact of its run.
            # Only claim ancestry when the published bytes are an exact match.
            ancestor = known.get((parent.get("version"), parent.get("sha")))
            if ancestor and any(x["id"] == ancestor for x in item["versions"]):
                version["baseVersionId"] = ancestor
        elif item["versions"] and not job:
            version["baseVersionId"] = item["versions"][-1]["id"]
        item["versions"].append(version)
        known[number, v["sha"]] = version["id"]
        targets[v["branch"], number, v["sha"]] = (
            item["id"], len(item["versions"]), bool(v.get("file") and v.get("source_mime"))
        )
    # Distinguish same-name results with different scorecards or branches
    # without changing their artifact IDs, ancestry or version numbers.
    items = list(groups.values())
    titles = [item["title"] for item in items]
    for item in items:
        if titles.count(item["title"]) > 1:
            item["title"] += f" · v{item['currentVersion']}"
    return items


def _script_replay(sources, job, bounds, objective):
    """Only add an executable comparison for a verified, distinct winner."""
    from . import programs

    base, selected = sources["baseline.py"], sources["candidate.py"]
    if (not bounds or len(bounds) != 2 or not isinstance(objective, str)
            or not 1 <= len(objective.strip()) <= 900
            or base.strip() == selected.strip() or len(selected.encode()) > 12000
            or len(base.encode()) > 12000):
        return
    original = next((n for n in job["nodes"] if n["index"] == 0), None)
    if (not original or original.get("sha") != sha256(base.encode()).hexdigest()
            or programs.card(dict(job, bounds=bounds), sources["evaluate.py"])["hash"] != job["scorecard"]):
        return
    plan = dict(**programs.import_rules(job), **programs.split_rules(job), mode="custom_script", objective=objective, metric=job["metric"],
                direction=job["direction"], range=bounds, baseline="baseline.py",
                evaluator="evaluate.py", candidates=["candidate.py"], expansions=1, workers=1)
    data = encode(plan)
    if len(data) <= 8192:
        programs.parse_manifest(data.decode())
        sources["replay.json"] = data.decode()


def export_title(state, reproduce=None):
    title = state["branches"][0]["name"]
    if title != "主问题" or not reproduce:
        return title
    meta = reproduce[1]
    method = {"open": "OpenEvolve", "puct": "PUCT"}.get(meta["method"], "Evolve")
    return f"{method} · {meta['metric']} · v{meta['version']} · {meta['runId'][:8]}"


def reproduction(state, v):
    """Return only verified session-generated code. Never read project paths."""
    from . import design, programs

    job = v.get("judgment") or {}
    hashes = job.get("files") or {}
    digest = hashes.get("会话实验草案")
    if not digest or v.get("cut") or "test" not in job:
        return
    draft = (state.get("design") or {}).get("draft")
    if not draft or design.digest(draft) != digest:
        draft = state.get("export_drafts", {}).get(digest)
    if not draft or design.digest(draft) != digest or draft.get("split") != job.get("split"):
        return
    winner = next((x for x in job["nodes"] if x["index"] == job["winner"]), None)
    if not winner or winner["sha"] != v["sha"]:
        return
    sources = {"baseline.py": draft["baseline"], "evaluate.py": draft["evaluator"],
               "candidate.py": v["text"]}
    actual = {name: sha256(body.encode()).hexdigest() for name, body in sources.items()}
    if actual != {**{k: hashes.get(k) for k in ("baseline.py", "evaluate.py")},
                  "candidate.py": v["sha"]}:
        return
    if job["metric"] != draft["metric"] or job["direction"] != draft["direction"]:
        return
    _script_replay(sources, job, draft.get("bounds"), draft["contract"])
    if "replay.json" in sources:
        actual["replay.json"] = sha256(sources["replay.json"].encode()).hexdigest()
    return sources, dict(
        version=v["id"], runId=job["id"], method=job["method"], metric=job["metric"],
        direction=job["direction"], test=job["test"], scorecard=job["scorecard"],
        **programs.split_rules(job), engineEvents=job.get("engineEvents", []),
        searchStatus=job.get("searchStatus"),
        shards=list(programs.script_cases(job, programs.script_slots(job, "test"))),
        sha256=actual, contract=draft["contract"],
    )


def project_action(v):
    """Offer an explicit action only for a complete, identified project result."""
    from . import programs

    job = v.get("judgment") or {}
    hashes = job.get("files") or {}
    name = job.get("sample")
    if (v.get("cut") or v.get("file") != "candidate.py"
            or not (job.get("test") or (job.get("testGate") and job.get("gateCheck")))
            or job.get("method") not in ("puct", "open")
            or not isinstance(name, str) or name not in hashes
            or not re.fullmatch("[0-9a-f]{32}", job.get("id", ""))
            or not isinstance(v.get("text"), str)):
        return None
    try:
        programs.path(name, ".json")
    except programs.ExperimentError:
        return None
    sha = sha256(v["text"].encode()).hexdigest()
    if v.get("sha") != sha or not any(
        n.get("index") == job.get("winner") and n.get("sha") == sha
        for n in job.get("nodes", [])
    ):
        return None
    # A source-only action must never authorize disclosure of CSV data.
    suffix = "suite_" if job.get("testGate") else "data_" if job.get("dataset") else ""
    return f"export_project_{suffix}{v['id']}_{job['id']}"


async def project_reproduction(ops, v, action, experiments=()):
    """Read the selected run's hash-locked inputs after an explicit export."""
    from pathlib import PurePosixPath
    from . import programs

    if not action or action != project_action(v):
        raise programs.ExperimentError("所选成果已变化，请回到成果页重新选择。")
    job = v["judgment"]
    name, hashes = job["sample"], job["files"]

    async def verified(label, key, relative, limit):
        if key not in hashes:
            raise programs.ExperimentError(f"缺少{label}的原始摘要，无法核验。")
        content = await programs.read_file(ops, relative, limit)
        if sha256(content.encode()).hexdigest() != hashes[key]:
            raise programs.ExperimentError(f"{label}已变化。请恢复到实验时的版本后重试。")
        return content

    manifest = await verified("清单", name, name, 8192)
    m, names, _, _ = programs.parse_manifest(manifest)
    if (job["metric"] != m.get("metric", "quality")
            or job["direction"] != m.get("direction", "maximize")):
        raise programs.ExperimentError("评分指标或方向与已保存的实验不一致。")
    is_dataset = m.get("mode") == "dataset_metric"
    is_suite = m.get("mode") == "test_gate"
    if is_dataset != bool(job.get("dataset")) or is_suite != bool(job.get("testGate")):
        raise programs.ExperimentError("清单类型与所选成果不一致。请重新选择成果。")
    parent = PurePosixPath(name).parent
    sources = {"candidate.py": v["text"]}
    sources["baseline.py"] = await verified("基线", names[0], str(parent / names[0]), 12000)
    meta = dict(
        version=v["id"], runId=job["id"], method=job["method"], metric=job["metric"],
        direction=job["direction"], test=job["test"], scorecard=job["scorecard"],
        contract=m["objective"], manifestSha256=hashes[name],
        runtimeVersion=job.get("runtimeVersion"), runtimeChannel=job.get("runtimeChannel"), workers=job.get("workers", 1),
    )

    def restore_seed(field, digest):
        # Never substitute the manifest's base.py for a fork's actual seed.
        source = job["baselineSource"]
        seed = next((n.get("text") for j in experiments if j.get("id") == job["id"]
                     and j.get("version") == v["id"] for n in j.get("nodes", [])
                     if n.get("index") == 0), None)
        if (not seed or sha256(seed.encode()).hexdigest() != source.get("sha")
                or source.get(field) != digest
                or source.get("scorecard") != job["scorecard"]
                or not any(n.get("index") == 0 and n.get("sha") == source["sha"]
                           for n in job["nodes"])):
            raise programs.ExperimentError("原基线代码已不可用或摘要不一致，已停止导出。")
        sources["baseline.py"] = seed
        meta["baselineSource"] = source

    if is_suite:
        from . import gates

        info = gates.settings(m)
        if info != job["testGate"]:
            raise programs.ExperimentError("冻结测试配置与实验不一致，已停止导出。")
        tests = {}
        for i, file in enumerate(info["frozenGlobs"]):
            tests[file] = await verified("测试文件 " + file, file, str(parent / file),
                                         64000 if i == 0 else 12000)
        bundle = json.dumps(tests, ensure_ascii=False)
        if programs.card(dict(job, bounds=[0, 1]), bundle)["hash"] != job["scorecard"]:
            raise programs.ExperimentError("测试套件评分规则与实验不符，已停止导出。")
        if job.get("baselineSource"):
            restore_seed("suiteSha", sha256(bundle.encode()).hexdigest())
        first = next((n for n in job["nodes"] if n["index"] == 0), None)
        best = next((n for n in job["nodes"] if n["index"] == job["winner"]), None)
        if (not first or not best or sha256(sources["baseline.py"].encode()).hexdigest() != first["sha"]
                or not first.get("cases") or not best.get("cases")
                or first["cases"]["ids"] != best["cases"]["ids"]):
            raise programs.ExperimentError("缺少原始基线或完整用例记录，已停止导出。")
        for role, key in (("gate", "gateCheck"), ("test", "test")):
            expected = ([n["cases"][role]["rate"] for n in (first, best)]
                        if role == "gate" or info["caseSplit"]["testGroups"] else None)
            if job.get(key) != expected:
                raise programs.ExperimentError("用例通过率与保存记录不一致，已停止导出。")
        entry = info["entrypointPath"]
        other = "selected.py"
        reserved = {n.casefold() for n in [entry, *tests]}
        while other.casefold() in reserved:
            other = "_" + other
        baseline, winner = sources["baseline.py"], sources["candidate.py"]
        sources = {entry: baseline, **tests}
        meta.update(mode="test_gate", testGate=info, gateCheck=job["gateCheck"],
                    winner=job["winner"], baselineCases=first["cases"], winnerCases=best["cases"])
        if baseline.strip() != winner.strip():
            sources[other] = winner
            replay = dict(mode="test_gate", objective=m["objective"], **info,
                          candidates=[other], expansions=1, workers=1)
            programs.parse_manifest(json.dumps(replay))
            sources["replay.json"] = encode(replay).decode()
            meta["candidateFile"] = other
    elif is_dataset:
        from . import datasets
        csv = await verified("数据集", names[1], str(parent / names[1]), 1_000_000)
        info = datasets.settings(m)
        _, rows, _, split = datasets.table(csv, info)
        info["rows"] = len(rows)
        if (info != job["dataset"] or programs.card(dict(job, bounds=[0, 1]), csv)["hash"]
                != job["scorecard"]):
            raise programs.ExperimentError("分片或评分配置与所选实验不一致，已停止导出。")
        if job.get("baselineSource"):
            restore_seed("datasetSha", hashes[names[1]])
        sources["dataset.csv"] = csv
        sources["split.json"] = encode(split).decode()
        meta.update(mode="dataset_metric", dataset=info, winner=job["winner"])
        # A two-code comparison is only meaningful for a distinct selected candidate.
        if sources["baseline.py"].strip() != v["text"].strip():
            replay = dict(mode="dataset_metric", objective=m["objective"], metric=m["metric"],
                          direction=m["direction"], baseline="baseline.py", datasetPath="dataset.csv",
                          targetColumn=info["targetColumn"], split=info["split"],
                          candidates=["candidate.py"], expansions=1, workers=1)
            programs.parse_manifest(json.dumps(replay))
            sources["replay.json"] = encode(replay).decode()
    else:
        sources["evaluate.py"] = await verified("评估器", names[1], str(parent / names[1]), 64000)
        if job.get("split") != m.get("split"):
            raise programs.ExperimentError("分片配置与已保存的实验不一致。")
        meta.update(**programs.split_rules(job), engineEvents=job.get("engineEvents", []),
                    searchStatus=job.get("searchStatus"))
        meta["shards"] = list(programs.script_cases(job, programs.script_slots(job, "test")))
        _script_replay(sources, job, m.get("range", [0, 1]), m["objective"])
    meta["sha256"] = {k: sha256(value.encode()).hexdigest() for k, value in sources.items()}
    return sources, meta


def reference_lists(history):
    """Keep search hits separate from references deliberately saved as evidence."""
    for version in history:
        snapshot = version.get("literature") or {}
        for role, records in (("retrieved", snapshot.get("rows", [])),
                              ("selected", version.get("citations", []))):
            if not records:
                continue
            prefix = f"v{version['id']:04d}-{role}"
            items = []
            for i, paper in enumerate(records, 1):
                item = dict(id=f"{prefix}-{i}", type="document", title=paper["title"])
                if paper.get("url"):
                    item["URL"] = paper["url"]
                doi = paper.get("doi") or paper.get("identifier") or ""
                if re.fullmatch(r"10\.\d{4,9}/[^\s?#]+", doi):
                    item["DOI"] = doi
                year = str(paper.get("year", ""))
                if re.fullmatch("[1-9][0-9]{3}", year):
                    item["issued"] = {"date-parts": [[int(year)]]}
                authors = [{"literal": x} for x in paper.get("authors", []) if x]
                if authors:
                    item["author"] = authors
                items.append(item)
            action = "检索结果" if role == "retrieved" else "手动收录"
            summary = items[0]["title"] if len(items) == 1 else f"{len(items)} 篇"
            label = f"v{version['id']} {action} · {summary}"
            yield "references/" + prefix + ".csl.json", items, label


def archive(state, token, *, reproduce=None):
    title = export_title(state, reproduce)
    sid = "session-" + token
    project = "project-" + token
    workspace, files = [], {}

    def add(name, data):
        data = data if isinstance(data, bytes) else data.encode()
        addr = sha256(data).hexdigest()
        path = "objects/" + addr
        files[path] = data
        # Desktop compares these records verbatim when forking a read-only
        # import. Only inventory entries use objects/<digest> and sizeBytes.
        workspace.append(
            dict(
                path="research/" + name,
                size=len(data),
                objectPath=addr,
                checksum=addr,
            )
        )

    add("tree.json", encode(dict(active=state["active"], branches=state["branches"])))
    history = []
    for v in state.get("versions", []):
        name = f"version-{v['id']:04d}.{suffix(v)}"
        add(name, v["text"])
        history.append(dict({k: x for k, x in v.items() if k != "text"}, document=name))
    artifacts = _artifacts(state.get("versions", []), workspace[1:], sid, project, title)
    add("history.json", encode(history))
    reference_labels = {}
    for filename, items, label in reference_lists(history):
        add(filename, encode(items))
        reference_labels["research/" + filename] = label
    instructions = ""
    if reproduce:
        sources, metadata = reproduce
        for filename, code in sources.items():
            add("experiment/" + filename, code)
        add("experiment/run.json", encode(metadata))
        instructions = (
            f"\n\n## v{metadata['version']} 复算材料\n\n"
            "research/experiment 下的代码可能来自项目文件或模型。请先审阅，仅在隔离环境运行。"
            "使用相同 Python 环境，分别将 baseline.py 和 candidate.py 作为 candidate.py，"
            "与 evaluate.py 放入不同的干净目录。将 SCIENCE_AGENT_SHARDS 设为 run.json "
            "中 shards 的逗号分隔值，SCIENCE_AGENT_RESULT 设为各自的结果文件路径。"
            "分别运行 python evaluate.py。检查 valid 为 true，并将 metrics 对应指标"
            "与 test 中的基线和候选值比较。未打包执行环境或所有中间候选。"
        )
        if "replay.json" in sources:
            instructions += ("\n\n也可在 WorkSwarm 中将复算文件放入同一目录，"
                             "提交 replay.json 并核对代码和预算。只比较基线和优选，不重新生成候选。")
        if metadata.get("mode") == "test_gate":
            instructions = (
                f"\n\n## v{metadata['version']} 测试复算材料\n\n"
                "research/experiment 内含冻结测试和代码。请先审阅，仅在隔离环境运行。"
                "run.json 中 testGate.entrypointPath 为本次实际基线，gateCheck 为基线与优选的复评通过率。"
                "test 为空时没有留出组。用 SHA-256 计算 UTF-8 的 seed:classname::name，"
                "前四字节按大端无符号整数对总组数取余，依次分配探索、复评和留出组。"
                + ("将该目录放入工作区，在 Evolve 提交 replay.json，按原算法重跑一次项目候选对照。"
                   if "replay.json" in sources else "优选与基线相同，未生成重复比较清单。")
            )
        elif metadata.get("mode") == "dataset_metric":
            instructions = (
                f"\n\n## v{metadata['version']} 数据集复算材料\n\n"
                "research/experiment 下含完整 CSV 及可能由模型生成的代码。请先审阅，仅在隔离环境运行。"
                "按 split.json 的零起始数据行号划分 dataset.csv（跳过表头与空行）。训练表保留目标列，"
                "逐片从测试表移除 run.json 中 dataset.targetColumn 指定的列，调用两份代码的 "
                "train_and_predict(train_path, test_path)。逐片计算 metric，再按角色取算术平均。"
                "用 test 分片均值核对 run.json 的 test 数组，顺序为基线和优选。"
                + ("也可将这些文件放入同一工作区目录，在 Evolve 提交 replay.json，按原算法确认一次项目候选对照。"
                   if "replay.json" in sources else "本次保留了基线，没有不同的优选代码。")
                + "不含其他候选及模型生成过程。"
            )
    # Importing workspace rows alone does not make them visible in the
    # Desktop artifact panel. Keep bytes in the original content store.
    created = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for row in workspace:
        path = row["path"]
        if path in reference_labels:
            label = reference_labels[path]
        elif path.startswith("research/experiment/"):
            label = f"复算 v{metadata['version']} · {path.rsplit('/', 1)[1]}"
        elif path == "research/tree.json" and any(b.get("research") for b in state["branches"]):
            label = "研究树记录 · tree.json"
        elif path == "research/history.json" and any(v.get("judgment") for v in history):
            label = "实验溯源 · history.json"
        else:
            continue
        artifacts.append(_attachment(row, sid, project, title, created, label))
    session = dict(
        session=dict(id=sid, title=title, projectId=project),
        workspace=workspace,
        messages=[],
        workspaceProvenance=[],
        runs=[],
        runEvents=[],
    )
    files["records.json"] = encode(dict(sessions=[session], artifacts=artifacts))
    # I2: refuse rather than truncate — an importer that silently drops rows
    # would hand the reader a package whose manifest no longer matches.
    if len(files) + 1 > RESEARCH_PACKAGE_MAX_ENTRIES:
        raise ResearchPackageLimitError(
            f"研究包条目超过上限（{RESEARCH_PACKAGE_MAX_ENTRIES}）。"
        )
    if len(files["records.json"]) > RESEARCH_PACKAGE_MAX_METADATA_BYTES:
        raise ResearchPackageLimitError(
            f"研究包记录超过元数据上限（{RESEARCH_PACKAGE_MAX_METADATA_BYTES // (1024 * 1024)} MiB）。"
        )
    for data in files.values():
        if len(data) > TAR_MAX_ENTRY_BYTES:
            raise ResearchPackageLimitError("研究包单文件超过 tar 成员上限。")
    omissions = [
        "不含会话原文、外部项目文件、运行环境和完整执行轨迹。截断的版本只包含保存的片段。"
    ]
    if reproduce and "manifestSha256" in reproduce[1]:
        omissions[0] = ("附有所选成果的项目基线、评估器和优选代码。未附加其他项目文件、"
                        "会话原文、运行环境或完整执行轨迹。截断的版本只包含保存的片段。")
    if reproduce and reproduce[1].get("mode") == "test_gate":
        omissions[0] = "含所选版本的测试源码、基线及优选，不含完整会话、运行环境和模型生成过程。"
    elif reproduce and reproduce[1].get("mode") == "dataset_metric":
        omissions[0] = ("附有所选成果的完整数据集、分片、基线与优选代码。未附加其他项目文件、"
                        "会话原文、运行环境或完整执行轨迹。截断的版本只包含保存的片段。")
    files["README.md"] = (
        "# ScienceDiscovery · WorkSwarm\n\nresearch/tree.json 保存研究树、证据与演化记录。"
        "history.json 保存版本来源与完整正文摘要。version-* 按原文件类型保存正文。\n\n"
        "如有文献，research/references/ 按版本分开保存 CSL JSON。retrieved 是检索命中，"
        "selected 是手动收录。作者可能不全，引用前请核对原文。\n\n"
        + omissions[0] + instructions
    ).encode()
    kinds = {"records.json": "records", "README.md": "readme"}
    inventory = [
        dict(
            path=p,
            sizeBytes=len(b),
            checksum=sha256(b).hexdigest(),
            kind=kinds.get(p, "object"),
        )
        for p, b in files.items()
    ]
    buf = BytesIO()
    # I3: deterministic order — same state, same bytes. The inventory and the
    # tar members are sorted by path, so an export is reproducible byte for
    # byte apart from the timestamps the format itself carries.
    ordered = {path: files[path] for path in sorted(files)}
    inventory = sorted(inventory, key=lambda entry: entry["path"])
    manifest = dict(
        format="sciencediscovery-research-package",
        schemaVersion=1,
        packageKind="evidence",
        createdAt=created,
        producer=dict(
            product="ScienceDiscovery",
            version="0.9.244",
            plugin="science.discovery.native",
            pluginVersion="0.9.244",
        ),
        source=dict(projectId=project, sessionIds=[sid], title=title),
        inventory=inventory,
        omissions=omissions,
    )
    manifest_bytes = encode(manifest)
    _check_limits(files, manifest_bytes, resolve_max_bytes())
    with tarfile.open(
        fileobj=buf, mode="w:gz", format=tarfile.USTAR_FORMAT, compresslevel=5
    ) as tar:
        for path, data in {"manifest.json": manifest_bytes, **ordered}.items():
            entry = tarfile.TarInfo(path)
            entry.size = len(data)
            tar.addfile(entry, BytesIO(data))
    return buf.getvalue()
