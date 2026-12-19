---
description: 显示 ainiee-translate 的命令菜单（翻译/模块/提示词/润色等）
disable-model-invocation: true
---
# ainiee-translate 命令菜单

**翻译流程**
- `/ainiee-translate:translate <输入文件> [模块名]` —— 端到端翻译（解析→词汇表→翻译→导出→校验）
- `/ainiee-translate:import-project [list | <缓存|项目ID> <项目目录>]` —— 导入已有项目/AiNiee 缓存继续翻译/润色/导出
- `/ainiee-translate:import-translation <译稿.txt> [项目目录]` —— 导入用户自译稿（按章对齐、worker 原样搬运、机械检查）
- `/ainiee-translate:glossary [--config PATH] [--analysis PATH]` —— 构建并锁定词汇表
- `/ainiee-translate:polish [批大小]` —— 对已译文本跑润色 pass
- `/ainiee-translate:export <输入文件>` —— 导出成品
- `/ainiee-translate:verify` —— 校验空译、人名未保留、术语没按词汇表译
- `/ainiee-translate:audit` —— 机械体检（空译/标记不匹配/半角标点/「」/长度比）
- `/ainiee-translate:scan [模式]` —— 发现词汇表缺口与幻觉错名
- `/ainiee-translate:status` —— 已绑模块、各状态段数、下一步
- `/ainiee-translate:progress` —— 进度面板（全书 + 每个并行组 running/stalled/ready/written）
- `/ainiee-translate:review <起-止段号>` —— 对抗性审核（盲读 + 逐段对读台账 → Reviewer → 闸门 → Challenger；A/B 自动写回、C/D 过目）
- `/ainiee-translate:repair` —— 修复旧解析器遗留的行内标记与粘连词

**模块（不同任务的设置包）**
- `/ainiee-translate:import-profile <profile.json> <模块名>` —— 导入 AiNiee profile 为模块
- `/ainiee-translate:module list|show|create|load …` —— 管理模块
- `/ainiee-translate:switch-prompt [模块名]` —— 切换当前项目使用的模块
- `/ainiee-translate:show-prompt [模块名]` —— 查看模块的提示词与词汇表

**提示词**
- `/ainiee-translate:gen-prompt translate|polish [模块名]` —— 让 agent 帮你起草翻译/润色提示词

> 多数命令需要先设好环境变量 `AINIEE_PY`（装了依赖的 venv python）；`AINIEE_REPO` 可选，仅 Office 回退时需要（PDF 已自带）。详见技能 SKILL.md「前置依赖与安装」。
