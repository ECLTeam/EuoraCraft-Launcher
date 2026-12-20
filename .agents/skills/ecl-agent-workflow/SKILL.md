---
name: ecl-agent-workflow
description: Guide Agent work in EuoraCraft Launcher across the main repository and its submodules. Use to find the applicable project rules, inspect existing implementations, plan changes, verify results, and deliver locally.
---

# EuoraCraft Launcher Agent 工作流

以根 [AGENTS.md](../../../AGENTS.md) 为主仓库规范入口。开始前确认工作区状态、变更归属和适用的目录规范。涉及子模块时，阅读对应子仓库的规范，按主仓库规则完成集成验收。

1. **调研。** 从用户可见入口追到实际实现、直接调用方和相关测试。按[代码入口速查](references/coding-standards.md)查找现有服务、IPC、控件和工具，优先在已有职责内完成改动。
2. **确认方案。** 按[主规范第 0 节](../../../AGENTS.md#0-需求确认与变更工作流)处理需求确认、方案选择和实施批准。[实施方案提纲](references/workflow-detailed.md)可用于整理影响与验收。已确认问题的登记和跟踪同样按第 0 节执行。
3. **实施。** 让改动覆盖已确认的调用链，优先复用现有接口和组件。按下表读取涉及领域的规则。
4. **验证。** 按[主规范第 6 节](../../../AGENTS.md#6-测试与验收)确定定向或全量范围、运行对应检查，并按需完成真实界面与子模块集成验收。记录实际检查、结果及未覆盖范围。
5. **本地交付。** 按[主规范第 7 节](../../../AGENTS.md#7-git-提交与本地交付)完成同一功能的提交和本地 `main` 集成，保护工作区已有改动。规范和文档整理使用独立的 `docs` 提交。远端推送需要当前变更的明确授权，子模块指针与发布分别按主规范第 8、9 节处理。

| 改动范围 | 阅读入口 |
| --- | --- |
| 主仓库 Python 后端 | 根 `AGENTS.md` 第 1、2、3、5 节及 [后端维护技能](../maintain-ecl-backend/SKILL.md) |
| 前端界面 | [前端目录规则](../../../frontend/AGENTS.md) → [ECL 设计规范](../../../frontend/docs/ECL_DESIGN_SYSTEM.md) → [前端样式维护技能](../maintain-ecl-frontend/SKILL.md) |
| Core 子模块 | [Core README](../../../ECL/minecraft/game/README.md)和 [Ruff 配置](../../../ECL/minecraft/game/ruff.toml)，以及根 `AGENTS.md` 第 6 至 8 节 |

需要长期保留架构决策时，可使用 [ADR 模板](references/decision-log-template.md)。
