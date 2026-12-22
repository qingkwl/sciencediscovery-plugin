---
name: skill-creator
display_name: 技能编写
description: 按用户要求起草可复用的技能文档。
metadata:
  version: 1.3.0
---

# 技能编写

确认触发条件、输入、产物、工具权限及禁止行为。输出包含 name 和 description 的 SKILL.md，列出一个正例和一个不应触发的反例。检查无凭据和绝对路径。安装和启停交由宿主。

仅使用当前会话经授权的宿主能力。无法写入或运行时，直接在对话返回结果和限制。
