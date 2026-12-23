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

"""Score one candidate by a Runner shell execution, not by the local sandbox.

The fixed program in the execution template is what runs. The candidate is a
JSON object handed to that program as ``_EVOLVE_CANDIDATE``. Each candidate
gets its own execution id. Success is ``completed`` with ``device`` equal to
``npu``. A job that is still queued, running, or unknown, or that finished
without an NPU result, is invalid and carries no numeric score.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import threading
import time
import urllib.error
import urllib.request
import uuid
from typing import Any, Callable, Mapping, Optional, Tuple
from urllib.parse import quote

from .cancellation import CAUSE_TEXT, mark_cancelled, stop_reason_of
from .vendor.puct.domain import Domain
from .vendor.puct.program import Program

NOT_FINISHED = frozenset({"waiting", "queued", "running", "unknown"})
FAULT_STATUSES = frozenset({"failed", "cancelled", "interrupted"})
SIGNATURE_HEADER = "x-science-execution-signature"
TIMESTAMP_HEADER = "x-science-execution-timestamp"

log = logging.getLogger("sciencediscovery.evolve.npu_job")

#: Runner contract error codes whose code is safe to surface. Any code not in
#: this map, and any remote error text, is untrusted: it is dropped from the
#: raised message and only logged locally (mirrors the upstream allowlist in
#: packages/executor/src/runner-client.ts RUNNER_ERROR_CODE_MESSAGES).
REMOTE_ERROR_MESSAGES: Mapping[str, str] = {
    "EXECUTION_ID_CONFLICT": "the runner already has an execution with this id",
    "EXECUTION_NOT_FOUND": "the runner no longer knows this execution",
    "EXECUTION_UNAVAILABLE": "the runner cannot accept executions right now",
    "EXECUTION_RECOVERY_PENDING": "the runner is recovering its execution ledger",
    "EXECUTION_RESOURCE_QUARANTINED": "the runner quarantined this execution's resources",
    "EXECUTION_LEDGER_UNAVAILABLE": "the runner's execution ledger is unavailable",
    "RUNNER_ALREADY_ACTIVE": "another runner already owns this ledger",
    "RUNNER_SHUTTING_DOWN": "the runner is shutting down",
    "WORKSPACE_COMMIT_FAILED": "the runner could not commit the workspace",
}

#: The fixed local message for any other remote failure. Never carries remote text.
REMOTE_ERROR_GENERIC = "the runner rejected or failed this request"


class NpuJobError(RuntimeError):
    """This search asked for an NPU job and cannot submit one."""


def execution_signature(token: str, timestamp: str, body: str) -> str:
    """The Runner's execution signature: HMAC-SHA256 of timestamp and body hash."""
    body_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
    return hmac.new(token.encode("utf-8"), f"{timestamp}\n{body_hash}".encode("utf-8"), hashlib.sha256).hexdigest()


def _canonical_json(value: Any) -> str:
    """The Runner's canonical JSON for result digests.

    Mirrors upstream ``services/runner/src/execution-manager.ts``
    ``canonicalJson``: object keys sort recursively (integer index keys first
    in numeric order, then the rest in code-unit order); arrays keep order;
    ``JSON.stringify`` semantics for scalars.
    """
    if isinstance(value, dict):

        def sort_key(key: str) -> Tuple[int, int, str]:
            if key.isdigit() and (key == "0" or not key.startswith("0")):
                return (0, int(key), key)
            return (1, 0, key)

        parts = []
        for key in sorted(value.keys(), key=sort_key):
            parts.append(json.dumps(key, ensure_ascii=False) + ":" + _canonical_json(value[key]))
        return "{" + ",".join(parts) + "}"
    if isinstance(value, list):
        return "[" + ",".join(_canonical_json(item) if item is not None else "null" for item in value) + "]"
    return json.dumps(value, ensure_ascii=False)


def _result_digest(value: Any) -> str:
    return "sha256:" + hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _sanitized_remote_error(status: int, payload: Any) -> str:
    """Turn a Runner error response into a fixed local message.

    Only an allowlisted ``code`` survives, mapped to its local message; the
    remote ``error``/``message`` text is never copied into the raised message
    (it is untrusted and logged locally instead).
    """
    code = None
    if isinstance(payload, dict):
        candidate = payload.get("code")
        if isinstance(candidate, str) and candidate in REMOTE_ERROR_MESSAGES:
            code = candidate
    if code is not None:
        return f"the runner rejected this request ({status}, {code})"
    return f"the runner rejected this request ({status})"


def _verify_result_digest(record: Mapping[str, Any]) -> Tuple[bool, str]:
    """Check ``evidence.resultDigest`` before trusting the record's result.

    Mirrors upstream ``managedExecutionTimes``: a completed record that
    carries a result digest is verified against a locally recomputed digest
    of its ``result``; a mismatch means the Runner-owned bytes changed and
    the whole result is discarded. A record without a digest (Runners that
    do not send one) passes unchanged, as upstream.
    """
    evidence = record.get("evidence")
    if not isinstance(evidence, dict):
        return True, ""
    claimed = evidence.get("resultDigest")
    result = record.get("result")
    if not isinstance(claimed, str) or not claimed or result is None:
        return True, ""
    algorithm, _, value = claimed.partition(":")
    if algorithm != "sha256" or not value:
        return False, "unsupported-algorithm"
    if _result_digest(result) != claimed:
        return False, "digest-mismatch"
    return True, ""


def score_for_search(metrics: Mapping[str, Any]) -> float:
    """The number ``search.py`` ranks by.

    A waiting, faulted, or rejected job has no measurement. The unchanged
    aggregator still indexes ``metrics["score"]``, so the sentinel is ``-inf``,
    which is not a stored ``0``. A completed job may legitimately score ``0``.
    """
    value = metrics.get("score")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return float("-inf")
    return float(value)


def with_search_score(metrics: Mapping[str, Any]) -> dict[str, Any]:
    """Copy ``metrics``, filling the search sentinel when no score was measured."""
    copied = dict(metrics)
    if "score" not in copied:
        copied["score"] = float("-inf")
    return copied


def interpret_npu_job(
    job: Mapping[str, Any],
    artifact: Optional[Mapping[str, Any]],
    *,
    metric_key: str,
) -> Tuple[bool, dict[str, Any], str]:
    """Turn a Runner record into a measurement. A missing result is not ``0``."""
    status = str(job.get("status") or job.get("state") or "")
    if status in NOT_FINISHED:
        return False, {"job_status": "waiting"}, "job not finished"
    if status in FAULT_STATUSES:
        return False, {"job_status": "fault"}, f"job {status}"
    if status != "completed":
        return False, {"job_status": "fault"}, "job status unknown"
    if not artifact:
        return False, {"job_status": "fault"}, "artifact missing"
    if artifact.get("device") != "npu":
        return False, {"job_status": "fault"}, "device is not npu"
    value = artifact.get(metric_key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False, {"job_status": "fault"}, f"{metric_key} missing"
    score = float(value)
    return True, {"job_status": "completed", "device": "npu", metric_key: score, "score": score}, ""


def program_with_candidate(fixed: str, candidate: str) -> str:
    """Return the fixed program, with the candidate bound as data.

    The candidate text is not the program. It is parsed as a JSON object and
    assigned to ``_EVOLVE_CANDIDATE`` before the fixed program runs.
    """
    if not fixed.strip():
        raise NpuJobError("the NPU execution has no fixed program")
    try:
        parsed = json.loads(candidate)
    except json.JSONDecodeError as error:
        raise NpuJobError("the candidate is not JSON") from error
    if not isinstance(parsed, dict):
        raise NpuJobError("the candidate is not a JSON object")
    encoded = json.dumps(parsed, separators=(",", ":"), sort_keys=True)
    binding = "_EVOLVE_CANDIDATE = __import__('json').loads(" + repr(encoded) + ")"
    return binding + "\n" + fixed


class RunnerNpuClient:
    """Submit one signed shell execution and wait for its terminal state."""

    def __init__(
        self,
        *,
        url: str,
        token: str,
        execution: Mapping[str, Any],
        session_id: str,
        agent_id: str,
        timeout: float,
        poll_seconds: float = 0.25,
        clock: Callable[[], int] = lambda: time.time_ns() // 1_000_000,
        transport: str = "runner",
    ) -> None:
        self.url = url.rstrip("/")
        self.token = token
        self.execution = dict(execution)
        self.session_id = session_id
        self.agent_id = agent_id
        self.timeout = timeout
        self.transport = transport
        self.poll_seconds = poll_seconds
        self.clock = clock
        fixed = self.execution.get("code")
        if not isinstance(fixed, str) or not fixed.strip():
            raise NpuJobError("the NPU execution has no fixed program")

    def run(
        self,
        code: str,
        should_stop: Optional[Callable[[], bool]] = None,
    ) -> Tuple[dict[str, Any], Optional[dict[str, Any]]]:
        body = dict(self.execution)
        body["code"] = program_with_candidate(str(self.execution.get("code") or ""), code)
        execution_id = f"evolve-{uuid.uuid4().hex}"
        body["executionId"] = execution_id
        raw = json.dumps(body, separators=(",", ":"), sort_keys=True)
        _status, accepted = self._send("POST", "/shell-executions", raw)
        if not isinstance(accepted, dict):
            raise NpuJobError("the runner did not accept the NPU execution")
        deadline = time.monotonic() + self.timeout
        while True:
            if should_stop is not None and should_stop():
                self._send("POST", self._execution_path(execution_id, "cancel"), "")
                return {"status": "cancelled", "execution_id": execution_id}, None
            record = self._send("GET", self._execution_path(execution_id), None)[1]
            if not isinstance(record, dict):
                raise NpuJobError("the runner returned a status that is not an object")
            state = str(record.get("state") or record.get("status") or "")
            if state in NOT_FINISHED:
                if time.monotonic() >= deadline:
                    self._send("POST", self._execution_path(execution_id, "cancel"), "")
                    return {"status": "unknown", "execution_id": execution_id}, None
                time.sleep(self.poll_seconds)
                continue
            if state != "completed":
                return {"status": state or "unknown", "execution_id": execution_id}, None
            result = record.get("result")
            verdict, reason = _verify_result_digest(record)
            if not verdict:
                log.warning(
                    "result digest mismatch for execution %s: %s",
                    execution_id, reason,
                )
                return {"status": "failed", "execution_id": execution_id,
                        "reason": "RESULT_DIGEST_MISMATCH"}, None
            stdout = str((result or {}).get("stdout") or "")
            return {"status": "completed", "execution_id": execution_id}, _artifact(stdout)

    def _execution_path(self, execution_id: str, suffix: str = "") -> str:
        path = f"/shell-executions/{quote(execution_id, safe='')}"
        if suffix:
            path = f"{path}/{suffix}"
        return f"{path}?sessionId={quote(self.session_id, safe='')}&agentId={quote(self.agent_id, safe='')}"

    def _send(self, method: str, path: str, body: Optional[str]) -> Tuple[int, Any]:
        data = None if body is None else body.encode("utf-8")
        request = urllib.request.Request(self.url + path, data=data, method=method)
        if self.transport == "api":
            request.add_header("authorization", f"Bearer {self.token}")
        if body is not None:
            timestamp = str(self.clock())
            request.add_header(TIMESTAMP_HEADER, timestamp)
            request.add_header(SIGNATURE_HEADER, execution_signature(self.token, timestamp, body))
            request.add_header("content-type", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = response.read().decode("utf-8")
                status = response.status
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")
            try:
                payload = json.loads(detail) if detail else None
            except json.JSONDecodeError:
                payload = None
            # The remote error text and any code outside the allowlist are
            # untrusted (upstream runner-client.ts): only an allowlisted code
            # survives in the message, mapped to a fixed local wording; the
            # raw body is logged locally for diagnostics, never raised.
            log.warning("runner %s %s failed with %s: %s",
                        method, path.split("?", 1)[0], error.code, detail[:500])
            raise NpuJobError(
                _sanitized_remote_error(error.code, payload)
            ) from error
        except urllib.error.URLError as error:
            raise NpuJobError(f"runner {method} {path} failed: {error.reason}") from error
        if not payload:
            return status, {}
        loaded = json.loads(payload)
        return status, loaded


def _artifact(stdout: str) -> Optional[dict[str, Any]]:
    text = stdout.strip()
    if not text:
        return None
    try:
        loaded = json.loads(text.splitlines()[-1])
    except json.JSONDecodeError:
        return None
    return loaded if isinstance(loaded, dict) else None


def npu_domain(
    *,
    scorecard: Mapping[str, Any],
    baseline_code: str,
    client: RunnerNpuClient,
    statement: str,
    should_stop: Optional[Callable[[], bool]] = None,
    attempt: Optional[Callable[[str], int]] = None,
) -> Domain:
    """A domain whose score comes back from the Runner."""
    criteria = list(scorecard.get("criteria") or [])
    metric_key = str(criteria[0].get("id") or "score") if criteria else "score"
    seen: dict[tuple[str, int], Tuple[bool, dict[str, Any], str]] = {}
    lock = threading.Lock()

    def evaluate(code: str, shards) -> Tuple[bool, dict[str, Any], str]:
        del shards
        # Shards share one measurement, including a failure. Once the search
        # records that fault, its next attempt must submit a fresh execution.
        # Serialize cache misses so concurrent shard calls cannot use the card
        # more than once for the same attempt.
        with lock:
            key = (code, attempt(code) if attempt else 0)
            cached = seen.get(key)
            if cached is not None:
                valid, metrics, error = cached
                return valid, dict(metrics), error
            try:
                job, artifact = client.run(code, should_stop)
            except NpuJobError as error:
                result = (False, with_search_score({"job_status": "fault"}), str(error))
            else:
                valid, metrics, error = interpret_npu_job(job, artifact, metric_key=metric_key)
                if not valid and str(job.get("status") or "") == "cancelled":
                    # The stop cancelled this execution. It measured nothing, so
                    # it is unevaluated rather than a fault in the candidate.
                    reason = stop_reason_of(should_stop) or CAUSE_TEXT[""]
                    metrics = mark_cancelled(dict(metrics), reason)
                    error = reason
                result = (valid, with_search_score(metrics), error)
            valid, metrics, error = result
            if valid or (attempt is not None and metrics.get("job_status") == "fault"):
                seen[key] = result
            return valid, dict(metrics), error

    def reward(metrics: Mapping[str, Any]) -> float:
        return score_for_search(metrics)

    def prompt(program: Program) -> str:
        return f"{statement}\n{program.code}"

    def task_prompt(shard: int) -> str:
        return f"NPU job does not use shard {shard}"

    return Domain(
        name="npu-job",
        entrypoint="main",
        metric_key=metric_key,
        metric_better="higher",
        initial_program=baseline_code,
        initial_summary="NPU job result; a missing result is not a score",
        evaluate=evaluate,
        reward=reward,
        prompt=prompt,
        task_prompt=task_prompt,
        test_shards=(),
        data_summary={"metric": metric_key},
    )


def npu_client_from_spec(options: Mapping[str, Any], timeout: float) -> RunnerNpuClient:
    """Build the client from ``options['npu']``. Refuse when the runner is absent."""
    npu = options.get("npu")
    if not isinstance(npu, dict):
        raise NpuJobError("this search scores on NPU but was given no runner")
    url = npu.get("url")
    token = npu.get("token")
    execution = npu.get("execution")
    if not isinstance(url, str) or not url or not isinstance(token, str) or not token:
        raise NpuJobError("this search scores on NPU but was given no runner")
    if not isinstance(execution, dict):
        raise NpuJobError("this search scores on NPU but was given no execution template")
    if not isinstance(execution.get("code"), str) or not str(execution.get("code")).strip():
        raise NpuJobError("the NPU execution has no fixed program")
    return RunnerNpuClient(
        url=url,
        token=token,
        execution=execution,
        session_id=str(npu.get("sessionId") or ""),
        agent_id=str(npu.get("agentId") or ""),
        timeout=timeout,
        poll_seconds=float(npu.get("pollSeconds") or 0.25),
        transport=str(npu.get("transport") or "runner"),
    )
