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

"""Runner-layer failure cards for plugin-side failures.

The original RunFailureCard (apps/desktop/src/views/RunFailureCard.tsx) renders
one card per run failure: a title keyed by failure code, one actionable advice
sentence, the raw error collapsed under "technical details", and controls only
when the surface can actually offer them. This module ports that structure for
the failures the plugin's own Runner layer produces (sd_runner.py): the card
covers Runner-layer failures only, never model-layer ones (those stay with the
host, R19-a..g). There is no retry control: the original requires a retry to
re-send the user message through the composer's own send path (send-gate.ts),
and the plugin has no such path.
"""
from datetime import datetime, timezone

from .extension import card, column, muted, row, tag, text

TITLES = {
    "RUNNER_UNAVAILABLE": "隔离环境不可用",
    "RUNNER_BINDING_CHANGED": "绑定已变化",
    "RUNNER_STOPPED": "执行已停止",
    "RUNNER_RESULT_UNKNOWN": "结果未知",
    "RUNNER_NOT_BOUND": "目标不匹配",
    "RUNNER_BINDING_INVALID": "绑定失效",
    "RUNNER_INVALID_CAPABILITY": "能力不符",
}

REASONS = {
    "dependency-unavailable": "隔离环境缺少依赖",
    "connection-or-capability-unavailable": "连不上 Runner 或能力不符",
    "shell-unavailable": "命令执行不可用",
}

ADVICE = {
    "RUNNER_UNAVAILABLE": "命令没有发往隔离环境。换一条命令重试，或重新绑定 Runner 后再试。",
    "RUNNER_BINDING_CHANGED": "会话与 Runner 的绑定在执行中发生了变化。重新绑定 Runner 后再试。",
    "RUNNER_STOPPED": "本次执行已按你的停止要求中止。换一条命令或稍后再试。",
    "RUNNER_RESULT_UNKNOWN": "命令可能已执行但结果没能取回。先核查工作区，再决定是否重发。",
    "RUNNER_NOT_BOUND": "你点名的 Runner 与当前会话绑定的目标不一致。确认 runner 编号后重试。",
    "RUNNER_BINDING_INVALID": "当前会话没有有效的 Runner 绑定。重新绑定后再执行。",
    "RUNNER_INVALID_CAPABILITY": "Runner 报告的能力与本条要求不一致。重启 Runner 或重新绑定。",
}

GENERIC_TITLE = "运行失败"


def title_for(code):
    """Mirror run-failure.ts formatRunFailureTitle: known codes get their own
    heading; unknown codes fall back to the generic title, never a raw token."""
    return TITLES.get(code, GENERIC_TITLE)


def reason_for(reason):
    return REASONS.get(reason, "执行环境不可用")


def advice_for(code, reason=None):
    sentence = ADVICE.get(code)
    if not sentence:
        return "本次运行已停止。建议重试；若再次失败，请展开技术详情排查原因。"
    if code == "RUNNER_UNAVAILABLE" and reason:
        return f"{reason_for(reason)}。{sentence}"
    return sentence


def record(turn, result, runner_id=None):
    """Append one failure record to the turn, mirroring how sd_runner.run
    already keeps runner_stop. The dict returned to the model is unchanged."""
    code = result.get("error") if isinstance(result, dict) else None
    if not code or not str(code).startswith("RUNNER_"):
        return result
    failures = turn.setdefault("runner_failures", [])
    entry = dict(
        code=str(code),
        message=str(result.get("error")) + (
            " " + str(result.get("reason")) if result.get("reason") else ""
        ),
        time=datetime.now(timezone.utc).isoformat(),
    )
    if runner_id:
        entry["runnerId"] = runner_id
    if result.get("reason"):
        entry["reason"] = str(result["reason"])
    failures.append(entry)
    return result


def view(failures):
    """Draw the Runner-layer failure card for the AFTER slot. One card per
    distinct code; repeated occurrences are counted, not duplicated."""
    if not failures:
        return None
    counts = {}
    messages = {}
    for failure in failures:
        code = failure.get("code", "")
        counts[code] = counts.get(code, 0) + 1
        messages.setdefault(code, failure.get("message", ""))
    cards = []
    for code, count in counts.items():
        first = next(f for f in failures if f.get("code") == code)
        reason = first.get("reason")
        times = f" · {count} 次" if count > 1 else ""
        cards.append(
            card(
                row(
                    tag(title_for(code), "error"),
                    muted(f"Runner 层{times}"),
                ),
                text(advice_for(code, reason)),
                column(
                    row(tag("技术详情", "default"), muted("失败码 " + code)),
                    muted(messages.get(code, code)),
                    gap="xs",
                ),
            )
        )
    return column(*cards, gap="sm")
