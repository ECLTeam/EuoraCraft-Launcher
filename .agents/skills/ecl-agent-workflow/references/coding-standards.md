# 代码入口速查

先查目标功能的现有实现、直接调用方和测试，再决定在哪里修改。下表列的是常用入口，编码规范见根 [AGENTS.md](../../../../AGENTS.md) 和 [前端目录规则](../../../../frontend/AGENTS.md)。

## 主仓库后端

| 需要处理的事项 | 先看这里 |
| --- | --- |
| 原子写入和目录删除 | [ECL/utils/files.py](../../../../ECL/utils/files.py) |
| 游戏下载代理、幂等 GET 重试 | [ECL/utils/network.py](../../../../ECL/utils/network.py) |
| 通用日志和领域异常 | [ECL/utils/logging.py](../../../../ECL/utils/logging.py)、[ECL/utils/errors.py](../../../../ECL/utils/errors.py) |
| JSON 配置读写 | [ECL/utils/config.py](../../../../ECL/utils/config.py) 的 `ConfigStore` |
| 进程内事件订阅与分发 | [ECL/utils/event_bus.py](../../../../ECL/utils/event_bus.py) 的 `EventBus` |
| 运行时应用、资源和数据目录 | [ECL/utils/app_paths.py](../../../../ECL/utils/app_paths.py) 的 `get_runtime_info()` |
| 服务装配 | [ECL/application.py](../../../../ECL/application.py) 的 `ApplicationContext` |
| IPC 请求和命令注册 | [ECL/api/models.py](../../../../ECL/api/models.py)、所属模块的请求模型及 [ECL/api/registry.py](../../../../ECL/api/registry.py) |

判断后端归属时先读[主规范第 3.7 节](../../../../AGENTS.md#37-后端分层边界)，区分内核、Minecraft 领域和 IPC 边界。

## 前端子模块

| 需要处理的事项 | 先看这里 |
| --- | --- |
| 按钮、输入框、卡片、图标等公共控件 | [frontend/src/components/ui/index.ts](../../../../frontend/src/components/ui/index.ts)，业务调用通过 `@/components/ui` 导入 |
| 页面和分区布局 | [ECL 设计规范](../../../../frontend/docs/ECL_DESIGN_SYSTEM.md)、[SectionLayout.vue](../../../../frontend/src/components/layout/SectionLayout.vue) |
| 公共页面样式和主题变量 | [common.css](../../../../frontend/src/styles/common.css)、[tokens.css](../../../../frontend/src/styles/tokens.css) |
| 功能 API 与共享 IPC 类型 | 所属 [feature](../../../../frontend/src/features/) 的 `api/`、[frontend/src/types/api.ts](../../../../frontend/src/types/api.ts) |
| 响应式状态与共享工具 | 先看所属 feature，再看 [frontend/src/composables/](../../../../frontend/src/composables/) 和 [frontend/src/utils/](../../../../frontend/src/utils/) |
| 国际化入口和语言文件 | [frontend/src/i18n/index.ts](../../../../frontend/src/i18n/index.ts)、[frontend/src/i18n/locales/](../../../../frontend/src/i18n/locales/) |
