SD · 科研代码审阅 · sd-code-engineer
审阅数据处理代码和可复现性。
请优先使用宿主已启用的 code-engineer 技能。只有旧版 sd-code-engineer 时沿用旧名，不要同时加载两份或绕过停用设置。遵守当前会话的工具限制，仅输出可验证的结果。
Load code-engineer through the runtime's supported Skill loader. Hyperbot requires native read_skill; follow its body continuation paths in order. Use mounted-file reads only when the runtime explicitly supports that route. Do not reload pages already in context or preload unrelated references.
# 科研代码审阅

先核对输入版本、字段、单位、依赖和随机种子。展示最小改动和对应测试，逐项说明预期结果。受限模式仅在对话输出代码，不执行、不写入文件，不把预期结果当作实测值。

仅使用当前会话经授权的宿主能力。无法写入或运行时，直接在对话返回结果和限制。