"""Explicit single-session binding to a trusted, local, isolated ScienceDiscovery Runner.

This file also serves as the operator CLI. No tool accepts an endpoint or token.
Only the server's isolated workspace is used. Never mount the desktop filesystem.
"""
import argparse
import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
import getpass
import hashlib
import hmac
import http.client
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import threading
import time
import uuid


ROOT = Path.home() / ".local/share/science.discovery.native/runner-v1"
WAIT_SECONDS = 120


def path(sid):
    if not isinstance(sid, str) or not re.fullmatch(r"web_[A-Za-z0-9_-]{1,128}", sid):
        return None
    return ROOT / (sid + ".json")


@dataclass(frozen=True)
class Binding:
    session: str
    port: int
    runner: str
    policy: str
    token: str = field(repr=False)

    def __post_init__(self):
        if (not path(self.session) or type(self.port) is not int or not 1024 <= self.port <= 65535
                or self.policy not in ("ask", "fail")
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", self.runner)
                or not re.fullmatch(r"[!-~]{16,512}", self.token)):
            raise ValueError("invalid Runner configuration")


def binding(sid):
    """None means unbound. Invalid bindings never fall back to local execution."""
    if not sid or sid[0] or not (file := path(sid[1])):
        return None
    try:
        if not os.path.lexists(file):
            return None
        if ROOT.is_symlink() or file.is_symlink():
            return False
        with file.open("rb") as f:
            info = os.fstat(f.fileno())
            if (not stat.S_ISREG(info.st_mode) or not hasattr(os, "getuid")
                    or info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_size > 4096):
                return False
            value = Binding(**json.loads(f.read(4097)))
        return value if value.session == sid[1] else False
    except (OSError, ValueError, TypeError):
        return False


def request(b, route, payload=None):
    """No proxies or redirects. Use upstream Runner request signing for execution.

    Managed execution endpoints answer 202 (accepted) or 200 (duplicate
    submission returns the original receipt); both are success statuses and
    the code is returned alongside the payload for the caller to distinguish.
    """
    content = json.dumps(payload, separators=(",", ":")).encode() if payload is not None else None
    headers = {"Authorization": "Bearer " + b.token}
    if content is not None:
        headers["Content-Type"] = "application/json"
    execute = route == "/execute-shell" or route == "/shell-executions"
    if execute:
        timestamp = str(int(time.time() * 1000))
        signed = timestamp + "\n" + hashlib.sha256(content).hexdigest()
        headers["x-science-execution-timestamp"] = timestamp
        headers["x-science-execution-signature"] = hmac.new(b.token.encode(), signed.encode(), "sha256").hexdigest()
    conn = http.client.HTTPConnection("127.0.0.1", b.port, timeout=40 if execute else 5)
    try:
        conn.request("POST" if content is not None else "GET", route, content, headers)
        response = conn.getresponse()
        if response.status not in (200, 202):
            raise ValueError("Runner request failed")
        data = json.loads(response.read(262145))
        if not isinstance(data, dict):
            raise ValueError("invalid Runner response")
        return data, response.status
    finally:
        conn.close()


def capability(b):
    h, _ = request(b, "/health")
    if (h.get("executionAuth") != "bearer+hmac-sha256" or not h.get("runnerVersion")
            or h.get("networkPolicy") != "none" or h.get("sandbox") != "bubblewrap"):
        raise ValueError("unsupported isolation or authentication")
    result, _ = request(b, "/execution-capability", {})
    if result.get("sandbox") != "bubblewrap" or type(result.get("ready")) is not bool:
        raise ValueError("unknown isolation state")
    return result


def path_list(value):
    """A file list as the runner reports it: a list of relative paths. Anything else
    (missing key, wrong type) reads as "nothing reported", never as a crash."""
    return [p for p in value if isinstance(p, str)] if isinstance(value, list) else []


def dispatch(b, command, operation):
    epoch = dict(id=uuid.uuid4().hex, sessionId=b.session, createdAt=datetime.now(timezone.utc).isoformat(),
                 reason="Desktop session tool permission", executeGrantScope="once",
                 environmentRevisionId="default", mounts=[dict(mode="read-write", source="workspace")], secretRefs=[], networkPolicy="none")
    payload = dict(executionId=operation, agentId="desktop", code=command,
                   kernelMode="ephemeral", permissionEpoch=epoch, runnerWorkspaceKey=b.session,
                   workspaceRoot="", executionTimeoutMs=30000, maxOutputBytes=32000)
    try:
        result, _ = request(b, "/execute-shell", payload)
        if (result.get("executionId") != operation or type(result.get("exitCode")) is not int
                or result.get("sandbox") != "bubblewrap" or result.get("networkPolicy") != "none"
                or result.get("kernelMode") != "ephemeral" or not isinstance(result.get("stdout"), str)
                or not isinstance(result.get("stderr"), str)):
            raise ValueError("incomplete execution")
        # The runner diffs a workspace snapshot taken before and after the shell
        # (upstream shell-session-manager.ts:504-509); these two lists are what the
        # turn-files row under the reply is built from.
        return dict(runnerId=b.runner, operationId=operation, success=result["exitCode"] == 0,
                    exitCode=result["exitCode"], stdout=result["stdout"][:32000],
                    stderr=result["stderr"][:32000], sandbox=result["sandbox"],
                    networkPolicy=result["networkPolicy"],
                    createdFiles=path_list(result.get("createdFiles")),
                    modifiedFiles=path_list(result.get("modifiedFiles")))
    except (OSError, ValueError, http.client.HTTPException):
        return dict(error="RUNNER_RESULT_UNKNOWN", operationId=operation, retry=False)


@dataclass
class Block:
    runner: str
    operation: str
    reason: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    cancel: threading.Event = field(default_factory=threading.Event)

    @property
    def action_id(self):
        return f"cancel_runner_{self.id}_{self.operation}"


async def run(host, ops, turn, command, b):
    sid = host.sid(ops)
    from . import runner_failures

    def finish(result):
        # Keep the model-facing dict unchanged; a RUNNER_* failure also leaves
        # a structured record on the turn so the reply view can draw the
        # plugin-side Runner-layer failure card after completion.
        if isinstance(result, dict) and str(result.get("error", "")).startswith("RUNNER_"):
            runner_failures.record(turn, result, getattr(b, "runner", None))
        return result

    def live():
        return host.inflight.get(sid) is turn and not turn.get("exited") and binding(sid) == b

    if not b or not live():
        return finish(dict(error="RUNNER_BINDING_INVALID", executed=False))
    targets = re.findall(r"(?i)\brunner\s+[`'\"]?([A-F0-9]{32})\b", turn.get("user_query", ""))
    if any(target.lower() != b.runner.lower() for target in targets):
        return finish(dict(error="RUNNER_NOT_BOUND", executed=False))
    if turn.get("runner_stop") or sid in host.runner_blocks:
        return finish(dict(error="RUNNER_STOPPED", executed=False, retry=False))
    try:
        status = await asyncio.to_thread(capability, b)
    except (OSError, ValueError, http.client.HTTPException):
        status = dict(ready=False, reason="connection-or-capability-unavailable")
    if not live():
        return finish(dict(error="RUNNER_BINDING_CHANGED", executed=False))
    if not isinstance(status.get("shell"), (dict, type(None))):
        return finish(dict(error="RUNNER_INVALID_CAPABILITY", executed=False))
    operation = uuid.uuid4().hex
    if status["ready"] and (status.get("shell") or {}).get("available") is not False:
        check = await ops.tool.check("bash", {"command": command})
        if not live() or check.decision != "allow":
            return dict(error="host_permission_required" if check.decision == "ask" else "host_denied",
                        executed=False)
        result = await asyncio.to_thread(dispatch, b, command, operation)
        if result.get("error"):
            turn["runner_stop"] = True
        else:
            # Keep what this execution wrote on the turn, so the row under the
            # reply can list it when the turn ends (upstream turn-files.ts
            # reads the same two lists off each execution record).
            turn.setdefault("executions", []).append(
                {key: result[key] for key in ("createdFiles", "modifiedFiles", "success")})
        return finish(result)
    turn["runner_stop"] = True
    reason = status.get("reason")
    if not isinstance(reason, str) or not re.fullmatch("[a-z0-9-]{1,80}", reason):
        reason = "shell-unavailable"
    failed = dict(error="RUNNER_UNAVAILABLE", reason=reason, runnerId=b.runner,
                  executed=False, retry=False)
    if b.policy == "fail":
        return finish(failed)
    block = Block(b.runner, operation, reason)
    if host.runner_blocks.setdefault(sid, block) is not block:
        return finish(failed)
    try:
        await host.render_targets(ops, [("conversation.input.below", "mode")])
        limit = time.monotonic() + WAIT_SECONDS
        while not block.cancel.is_set() and time.monotonic() < limit:
            await asyncio.sleep(.2)
            if host.inflight.get(sid) is not turn or turn.get("exited"):
                return finish(failed)
        action = "cancel" if block.cancel.is_set() else "timeout"
        return finish(dict(failed, recovery=dict(action=action, operationId=operation, decisionId=block.id)))
    finally:
        if host.runner_blocks.get(sid) is block:
            host.runner_blocks.pop(sid)
            await host.render_targets(ops, [("conversation.input.below", "mode")])


def main():
    parser = argparse.ArgumentParser(description="Bind a private desktop session to a loopback SD Runner.")
    parser.add_argument("action", choices=["bind", "status", "unbind"])
    parser.add_argument("session")
    parser.add_argument("--port", type=int)
    parser.add_argument("--policy", choices=["fail", "ask"], default="fail")
    parser.add_argument("--token-stdin", action="store_true")
    args = parser.parse_args()
    file = path(args.session)
    if not file or ROOT.is_symlink() or not hasattr(os, "getuid"):
        parser.error("use a local POSIX desktop web session")
    if args.action == "unbind":
        file.unlink(missing_ok=True)
        return
    if args.action == "bind":
        token = sys.stdin.readline().strip() if args.token_stdin else getpass.getpass("Runner token: ")
        b = Binding(args.session, args.port, uuid.uuid4().hex, args.policy, token)
    else:
        b = binding(("", args.session))
        if not b:
            parser.error("session is not bound or the binding is invalid")
    result = capability(b)
    if args.action == "bind":
        ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", dir=ROOT, delete=False) as f:
            json.dump(vars(b), f)
        try:
            os.replace(f.name, file)
        finally:
            Path(f.name).unlink(missing_ok=True)
    print(json.dumps(dict(runnerId=b.runner, policy=b.policy, connected=True,
                          ready=result["ready"], reason=result.get("reason"))))


if __name__ == "__main__":
    main()
