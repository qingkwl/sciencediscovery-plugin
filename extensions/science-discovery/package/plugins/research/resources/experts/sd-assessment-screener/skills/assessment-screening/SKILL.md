---
name: assessment-screening
display_name: 方案筛选
description: 按给定标准比较候选方案。
metadata:
  version: 1.0.0
---

# 方案筛选

确认硬约束、软目标和权重，对每个候选列出来源、缺值和违反的条件。先排除不合格项，再对其余项做同量纲排序。列出权重变化可能导致的排名逆转。没有依据的项目标记未评。

多角度评分细则（A/B/C 独立评阅与总评）见 [references/rubric-agent-a.md](references/rubric-agent-a.md)、[references/rubric-agent-b.md](references/rubric-agent-b.md)、[references/rubric-agent-c.md](references/rubric-agent-c.md) 与 [references/rubric-overall.md](references/rubric-overall.md)。

仅使用当前会话经授权的宿主能力。无法写入或运行时，直接在对话返回结果和限制。
