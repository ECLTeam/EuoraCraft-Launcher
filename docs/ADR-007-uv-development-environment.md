# ADR-007 用 uv 锁定后端开发依赖

本地开发、Backend Tests 和 Python Dependency Review 共用根目录的 `uv.lock`。项目默认使用 Python 3.12，最低支持 Python 3.11。开发工具仍由 `dev` extra 声明。

GitHub Actions 从锁文件读取 uv 版本。后端测试按锁文件安装开发依赖。Python 审计使用独立解释器，分别从锁文件同步运行依赖和含开发工具的环境，再读取实际安装的依赖清单。

更新 Python 依赖时同步维护 `pyproject.toml` 与 `uv.lock`。新增和调整依赖的操作见 [贡献指南](../CONTRIBUTING.md)。uv 的项目同步行为见 [锁定与同步](https://docs.astral.sh/uv/concepts/projects/sync/)。
