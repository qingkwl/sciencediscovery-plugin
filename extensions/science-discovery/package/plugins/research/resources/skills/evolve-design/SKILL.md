---
name: evolve-design
display_name: 程序演进实验
description: 在 WorkSwarm 主对话中定义可测目标、试跑基线、确认预算并查看 Evolve 搜索结果。
metadata:
  version: 1.1.0
---

# Evolve 实验设计

所有设计都在当前对话中完成。优先读取科研资料的 experiment，按当前检查点简洁解释建议。宿主生成确认卡片，无需重复卡片、编号、按钮、命令或邀请用户去侧栏输入。回答问题不算确认。不要编造任何评测结果。

1. 说明可量化指标、硬约束、样本来源和基线。对于无损字节压缩，用实际往返和字节数衡量。用户要求用自己的数据时必须先定位实际文件。纯算法编程题允许在评估器中按分片构造可复现的测试输入，并在确认前注明来源和覆盖范围。不得把生成的测试数据冒充用户样本。
2. 解释基线试跑结果和评测分片。使用程序草案时默认探索 6 片、复评 12 片、独立测试 6 片，可在 create_evolve_run 中用 split 传入 rolloutShards、gateShards、testShards、seed 和 shardRows。评估器只使用 SCIENCE_AGENT_SHARDS 给出的分片。零测试分片只能报告复评复算。文本盲评只用于明确的文本目标。
3. 说明算法、扩展次数和用量。文档推荐规模为 16 次扩展、4 个工作器。只有用户明确要求时才按这个规模执行。每次确认只推进当前检查点。确认、调整、停止和新建都由主对话处理。
4. 根据运行记录解释实际结果、限制和留出集表现。右侧仅查看进展、历史、回放和溯源。若未绑定评估器，请说明限制，不要把任意程序任务转为文本评价。

支持 /evolve-design --algorithm puct 或 --algorithm openevolve，生成程序草案时始终需要逐步确认，--no-confirm 不会跳过程序实验审批。运行时只可用宿主授权的能力。禁止直接执行生成的代码。

可直接用一句话描述计算目标，无需预写清单。例如「用 PUCT 优化求和精度，最多跑一轮」。缺少数据时请说明具体缺项。

项目脚本实验可发送「/evolve-design --algorithm puct experiment.json」。如已有研究树，发送「验证节点 2：experiment.json」将实测记录与节点关联。清单声明 objective、baseline、evaluator、metric、direction、range，可选 candidates 列表。未列候选则需要模型生成。必须由用户逐步确认后执行。只有评估脚本按分片划分数据时才可解释为留出评估，验证节点不等于验证了科学结论。

使用原生工具 get_evolve_budget 查询本机预算。用户明确要新建实验时调用 create_evolve_run，传 statement、algorithm、expansions 或项目清单 manifestPath。用 get_evolve_run 核对运行记录，仅按用户要求用 stop_evolve_run 停止指定 runId。已在检查点中的实验不要重复创建。

明确要求设计可独立计算的程序实验且无需额外数据时，调用 create_evolve_run，传 statement、designProgram=true。验证研究树节点要传入 get_idea_research 返回的 nodeNumber，从 1 起。已有实验清单则传 manifestPath 和 nodeNumber。用户核对草案和隔离试跑后再启动。把 measured 中的独立评估与模型评分分开报告，只引用已实际运行的输入范围。缺少外部数据、真值或可行评估方法时说明缺口，不能伪造样本或结果。


## 选择评分方法与交接

- 要求实现函数、修改算法或禁用现成压缩库时，按程序实验处理。先核对当前 runId 和 get_evolve_budget，保留用户指定的算法、扩展次数、并行数及禁用库。不能用固定编解码器选参、文字评分或另行执行的脚本代替程序搜索。
- 已有完整基线与评估器时调用 create_evolve_run，传 mode=custom_script、statement、howScored、expansions、workers 和 algorithm。起点在 startingPointText 和 startingPointPath 中选一个，评估器在 evaluatorSource 和 evaluatorPath 中选一个。文件路径相对工作区。使用规范化的 0–1 指标，默认 score 越大越好。评估器仅读取 SCIENCE_AGENT_SHARDS 指定的分片，捕获候选导入或执行失败，把 valid=false 和原因写入 SCIENCE_AGENT_RESULT 后正常退出。正常结果写 valid=true 和 metrics。提交后等待主对话审批。
- 只有明确以文本质量为目标才传 mode=llm_judge、startingPointText、rubric、workers=1。没有原稿时先起草并让用户看到。用户指定独立评审模型时保留其配置，不要擅自切换。
- 已有草案时不要重复创建。在第 2 步「确认」只打开预算。在第 3 步必须明确授权启动。提交成功后简述状态并结束本轮，不轮询；用户询问进度才调用 get_evolve_run。没有改进时明确保留基线，给出实测值和限制。

程序实验的脚本与评估器细节见 [references/custom-script.md](references/custom-script.md)。
