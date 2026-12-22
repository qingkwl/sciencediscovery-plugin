---
name: science-research-team
display_name: 科研任务统筹
description: 协调检索、抽取、复核和撰写阶段。
metadata:
  version: 1.1.0
---

# 科研任务统筹

记录研究目标、时间边界和交付要求。依次请求检索、去重、原文抽取、数值与引用复核、报告撰写。执行各阶段前必须完整读取 [references/workflow.md](references/workflow.md)；分析原则见 [references/analysis-principles.md](references/analysis-principles.md)。使用宿主已选专家，缺少工具时标注缺口。按研究问题归档每阶段材料、来源和分歧。总结应区分实测、推断与待核实事项。

仅使用当前会话经授权的宿主能力。无法写入或运行时，直接在对话返回结果和限制。

如需联网检索文献，直接调用主会话工具 `search_literature`，仅传公开关键词或标识。已有本轮题录时先复用。根据 rows、failed 和 error 说明可核实的结果和缺口，不使用付费搜索。
