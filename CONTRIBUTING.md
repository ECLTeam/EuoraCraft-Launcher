# 参与贡献

欢迎报告问题、提出建议、完善文档或提交 Pull Request。提交内容可以使用中文或英文。

工程协作的强制要求以 [项目规范](AGENTS.md) 为准：变更流程见第 0 节，测试与验收见第 6 节，提交与本地交付见第 7 节，子模块与发布见第 8、9 节。本文件只说明参与入口和日常操作，与规范冲突时以规范为准。

## 可以先做什么

| 想做 | 入口 |
| --- | --- |
| 报告启动器异常 | [缺陷报告](https://github.com/ECLTeam/EuoraCraft-Launcher/issues/new?template=01-bug-report.yml)，自动标记 `bug` |
| 提功能建议 | [功能建议](https://github.com/ECLTeam/EuoraCraft-Launcher/issues/new?template=02-feature-request.yml)，自动标记 `enhancement` |
| 插件加载、授权或联机问题 | [插件与联机问题](https://github.com/ECLTeam/EuoraCraft-Launcher/issues/new?template=03-plugin-and-connectivity.yml)，自动标记 `bug`、`plugin` |
| 文档写错或过期 | [文档问题](https://github.com/ECLTeam/EuoraCraft-Launcher/issues/new?template=04-documentation.yml)，自动标记 `documentation` |
| 修代码、补文档 | 按下方「提交改动」流程发起 Pull Request |
| 使用问题、常见故障 | 先看[使用文档](https://docs.euora.cn)，仍未解决再按缺陷报告登记 |

提交表单会关闭普通用户的空白入口；维护者通过 API 或 CLI 建单时，请补齐表单要求的等价信息，必填校验不会自动执行。

## 提交 Issue

先查阅[使用文档](https://docs.euora.cn)，再搜索[已有 Issue](https://github.com/ECLTeam/EuoraCraft-Launcher/issues?q=is%3Aissue)，包括已关闭的问题。

- **一件事一条 Issue**：同一问题补充到原 Issue；同一次修复里的内部异常分支、防护补齐和实现细节不另拆单。只有具有独立用户影响、需要单独处理的问题才另建。
- **标题写具体行为**：例如「[问题] 切换实例后仍显示上一个实例的下载结果」，而不是「有 bug」。
- **写清触发条件与结果**：最短复现步骤、实际结果与预期结果；版本和系统按相关性填写，日志与截图分开提供。
- **版本信息**：发布版填写完整版本号；源码运行填写主仓库提交 SHA，涉及子模块时补充相应 SHA；无法获取时说明原因。
- **脱敏**：只提供相关日志片段，去除令牌、密码、账户凭据、房间码、私人路径和未经脱敏的个人信息；不要在公开 Issue 中提交敏感漏洞细节，本项目不提供未经确认的私密报告渠道。

Issue 只报告问题。实施方案、开发流水账、测试清单和本地交付报告放在方案文档、提交或 PR 中。修复完成后，用提交正文中的 `Closes` 触发 GitHub 自动关闭。

代码调查只保留定位所需的证据；未经确认的现象标记为待确认，不写成已确认的事实。

## 登记与处理问题

在已授权的调查、开发、评审或验收中发现已确认缺陷时，先查重，再创建或补充 Issue；暂不修复的问题也要登记并说明状态。登记问题不等于批准修复，实施仍遵循 [AGENTS.md](AGENTS.md) 第 0 节。

默认在主仓库登记并注明相关模块；子仓库已有同一问题时直接关联，避免重复建单。

在用户已授权的问题处理范围内，创建和补充关联 Issue 无需逐条确认。范围外的问题修改、对外通知、代码推送和版本发布分别按对应授权处理。网络或权限导致无法登记时，保留待登记内容并说明情况。

1. 简要报告问题，按项目规范确认方案后实施修复。
2. 按第 6 节完成回归与验收，在提交或 PR 中记录实际执行的检查。行为修复补充修复前失败、修复后通过的回归用例，纯视觉修复默认在真实浏览器查看效果。
3. 在验收通过的最终提交正文中单独写 `Closes #编号`。跨仓库使用 `Closes ECLTeam/EuoraCraft-Launcher#编号` 等完整引用。子模块中间提交、部分修复或仍待验收时使用 `Refs #编号` 或对应的跨仓库引用。
4. 提交并集成到本地 `main`，保留 Issue 打开；取得本次推送授权后，按第 8 节完成子模块和主仓库的远端交付。

## 关闭与重新打开

包含 `Closes` 的最终提交进入远端默认分支时，由 GitHub 自动关闭 Issue。采用 squash 合并时，在最终生成的提交正文中保留对应行。远端交付后回读 Issue 状态，分别报告已关闭和仍打开的问题，以及版本发布状态。具体交付条件见 [AGENTS.md 第 7 节](AGENTS.md#7-git-提交与本地交付)。 [GitHub 自动关闭说明](https://docs.github.com/en/issues/tracking-your-work-with-issues/using-issues/linking-a-pull-request-to-an-issue#linking-a-pull-request-to-an-issue-using-a-keyword)

重复、无法复现或决定不处理时，只记录判断依据和当前状态。重复问题链接原 Issue，无法复现时说明环境与缺失条件。后续确认同一问题仍存在时重新打开原 Issue 并补充证据，原因独立的问题另建 Issue 并关联。

## 提交改动

1. 检出仓库并初始化子模块：`git clone --recurse-submodules`，或对已有仓库执行 `git submodule update --init --recursive`。
2. 后端先安装 uv，再在主仓库执行 `uv sync --locked --extra dev`。`.python-version` 指定默认 Python 3.12。验证最低支持版本时可执行 `uv run --python 3.11 --locked --extra dev python -m pytest`。前端使用 Node.js 22 和 pnpm 10（`frontend/package.json` 固定为 10.34.4，建议用 `corepack enable` 对齐版本），在 `frontend` 执行 `pnpm install --frozen-lockfile`。 [uv 安装说明](https://docs.astral.sh/uv/getting-started/installation/)
3. 在主仓库执行 `uv run --locked --extra dev python tools/dev.py` 启动桌面联调。Vite 从本机 `127.0.0.1:5173` 开始监听，端口被占用时自动切换，桌面窗口会打开实际地址并支持热更新。关闭窗口或按 `Ctrl+C` 结束联调。开发数据默认保存在 `.ecl-dev/`，可追加 `--data-dir <路径>` 指定启动器数据目录。
4. 子模块边界：`frontend`（EuoraCraft-Launcher.Frontend）与 `ECL/minecraft/game`（EuoraCraft-Launcher.Core）是独立仓库，内部代码改动提交到各自仓库，主仓库只更新子模块指针；两侧的提交与推送顺序按 [AGENTS.md](AGENTS.md) 第 8 节。
5. 改动前先按 [AGENTS.md](AGENTS.md) 第 0 节确认需求与方案；未经确认不要直接提交实现。
6. 提交信息使用中文 Conventional Commits（`feat`、`fix`、`perf`、`docs`、`style`、`refactor`、`test`、`chore`），例如 `fix: 修复更新弹窗重复提示`；一次提交只包含同一功能的相关文件。
7. PR 按模板说明关联 Issue、具体改动、实际执行的检查和待完成事项。纯文档变更没有关联 Issue 时说明原因即可。Issue 或 PR 中的讨论不替代实施批准。

验证静态构建时，在 `frontend` 执行 `pnpm build` 生成 `frontend/dist`，再回主仓库执行 `uv run --locked --extra dev python main.py`。只调界面且不需要真实数据时，在 `frontend` 执行 `pnpm showcase` 预览内置示例。`pnpm dev` 只启动前端开发服务器。

## 检查会在什么时候运行

自动化检查按改动范围触发，无关改动不会点亮全部分支。主分支推送始终比 PR 更严格：发布门禁需要 `main` 上最近一次 `Backend Tests` 与 `Frontend Checks` 成功，因此这两个工作流的推送运行不做路径过滤。

| 改动范围 | PR 上执行 | 推送到 `main` |
| --- | --- | --- |
| `ECL/`、`tests/`、`packaging/`、`tools/`、`main.py`、`pyproject.toml`、`.python-version`、`uv.lock`、`.github/workflows/backend-tests.yml` | Backend Tests；Ruff Lint（仅 `*.py` 与 `pyproject.toml`） | Backend Tests 全量 |
| `frontend` 子模块指针 | Frontend Checks | 全量 |
| `ECL/plugins/`、`ECL/plugins/sdk/` 等插件运行时路径 | Plugin Worker Platforms（Windows / Linux / macOS） | 按路径 |
| 依赖环境文件 `pyproject.toml`、`.python-version`、`uv.lock`、`frontend/package.json`、`frontend/pnpm-lock.yaml` | Dependency Review（依赖审计） | 每周治理任务 |
| `docs/governance/`、`ECL/tooling/governance.py`、`tests/test_governance.py`、`frontend/tests/browser/` | Engineering Governance（5 个页面 × Classic/Folia × 明暗主题，共 20 次可访问性扫描） | 每次推送 + 每周四定时 |
| 仅文档、模板、图片 | 无自动检查，按第 6 节自查格式、结构与链接 | — |

几点说明：

- **Ruff Lint 只在 PR 与手动触发时运行**，`main` 推送不执行；提交前请按 [AGENTS.md](AGENTS.md) 第 6.2 节本地执行 `ruff check` 与 `ruff format --check`。
- **构建与发布**由推送 `v*` 标签或手动触发 `Build` 工作流完成，产出 Windows x64 / Windows ARM64 / Linux / macOS 产物；版本号规则与产物验收见[发布流程](docs/guides/release-process.md)。
- **Python 依赖更新**应同时提交 `uv.lock`。调整 `pyproject.toml` 后运行 `uv lock`，有意升级已锁定的单个包时用 `uv lock --upgrade-package <包名>`。后端 CI 和 Python 依赖审计按锁文件安装。 [uv 锁定与同步](https://docs.astral.sh/uv/concepts/projects/sync/)
- **可访问性扫描**在 PR 上只跟随治理相关改动；日常界面改动由 `main` 推送与每周定时发现，避免每次 UI 调整都被整套扫描阻塞。
- 同一分支连续推送会取消上一次未完成的运行，只保留最新结果。
- 仓库当前未启用分支保护，红灯不会自动阻止合并；合并前仍需修复失败项，或按第 6 节说明未运行全量检查的原因。

## 检查与验收

检查范围按 [AGENTS.md](AGENTS.md) 第 6.1 节确定，命令见第 6.2 节。文档、模板和纯样式整理只需检查格式、结构与链接；改动后端、前端交互、构建打包或 CI 时，按对应范围执行定向或全量检查。

依赖公告命中、可访问性和安全检查按[工程治理](docs/governance/README.md)记录实际范围；版本命中不直接等同于已证实可利用。PR 或提交说明自动检查、人工复核和有限期例外的依据，不自动用现存问题豁免新增门禁。

未完成的验收、远端交付和发布如实保留在待办中，不把本地提交描述为已经交付。
