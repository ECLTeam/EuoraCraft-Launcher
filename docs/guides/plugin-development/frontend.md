# 插件界面开发

## 选择界面形式

| 形式         | 运行方式                                   | 使用建议                                 |
| ------------ | ------------------------------------------ | ---------------------------------------- |
| 声明式面板   | 宿主按有界节点树渲染，按钮调用自身命令     | 设置、列表、任务和简单工具优先使用       |
| 实例操作     | 宿主在实例概览显示按钮，点击后调用 Worker | 检查或处理当前选中的实例                 |
| 主窗口注入   | HTML/Vue 与主窗口同文档执行                | 仅用于明确需要主界面修改且用户信任的插件 |
| 独立原生窗口 | 当前不提供，打开请求按契约拒绝             | 不要使用；改用声明式面板或主窗口注入     |

统一插件设置由宿主按 `settings.define` 渲染，无需插件为基本配置另造页面。

## 声明式面板

`define_panel(key, title, nodes, description=..., data_callback=..., refresh_seconds=0)` 支持 text、group、button、setting、list、task、heading、divider、metric、badge。设置节点只能引用已定义键，按钮与列表行操作只能调用本插件已登记命令。

```python
self.define_panel("tools", "Tools", (
    {"type": "heading", "level": 2, "text": "Configure and run the task"},
    {"type": "metric", "label": "实例数", "value": "12", "tone": "primary"},
    {"type": "setting", "key": "greeting"},
    {"type": "button", "label": "Run", "command": "run"},
))
```

节点数量与嵌套深度不设上限（2026-11-15 边界开放）。`list` 节点可声明 `row_actions`（至多 3 个行内操作按钮，调用命令时宿主自动附带 `row_key` 参数，要求列表包含 `key` 列）。`refresh_seconds` 大于 0 时宿主定时重拉面板数据（1-3600 秒，0 表示仅手动刷新）。列表与任务数据回调返回 `lists` 和 `tasks`，不返回 DOM、模板或函数。面板任务展示状态与宿主 `TaskView.state` 是不同模型，不能直接把后者原样塞入节点。

参考[声明式面板设计](../../designs/plugin-declarative-panel-design.md)。

## 实例操作

在 Worker 的 `on_load` 中用 `define_command` 注册命令，并设置 `instance_action_label`。
启动器在实例详情的概览中显示按钮。点击后，命令收到当前实例在本次插件运行中的 `instance_ref`。
命令声明一个必填的字符串输入 `instance_ref` 和一个必填的字符串输出 `message`，使用默认的 `exported=False` 和 `is_query=False`。
启动器在按钮下方以纯文本展示 `message`。插件禁用后会移除按钮及其结果。

以[快速上手](quick-start.md)中的 `plugin.json` 为基础，将入口的 `main.py` 替换为以下示例。保存、从目录安装并启用后，打开任意已配置游戏目录中的实例详情，点击「检查实例」查看 Java 要求和加载器。

```python
from ECL.plugins.sdk import Plugin as BasePlugin


class Plugin(BasePlugin):
    def on_load(self) -> None:
        self.define_command(
            "check_instance",
            self.check_instance,
            instance_action_label="检查实例",
            input_fields=({"name": "instance_ref", "type": "string"},),
            output_fields=({"name": "message", "type": "string"},),
        )

    def check_instance(self, instance_ref: str) -> dict[str, str]:
        instance = self.host.call("instances.get", {"instance_ref": instance_ref})
        java = instance["required_java_major"]
        java_label = f"Java {java}" if java is not None else "未知"
        loader = instance["loader"] or "未知"
        return {"message": f"Java 要求：{java_label}\n加载器：{loader}"}
```

`required_java_major` 优先来自实例及其父版本声明，其次从已知的 Minecraft 基础版本推断。无法确认时返回 `null`。

## 主窗口插槽

主窗口注入对所有插件开放，无需申请权限。通过 `define_html_slot(slot_id, html, key=..., context_key=...)` 或 `define_vue_slot(slot_id, component_name, template, script=..., style=..., key=..., context_key=...)` 注册。HTML、Vue 模板/脚本/样式与注入 CSS 均原样透传：宿主不再做 HTML 消毒、`@scope` 样式包裹、内容长度或页面数量限制（2026-11-15 边界开放）；插槽标识与页面路由的结构校验、插件归属标记仍保留，禁用、卸载或运行结束时按 `data-plugin` 清理。

已有插槽包含标题栏、侧栏、内容顶部/底部、实例区域、插件页、设置、任务队列等；是否挂载及其上下文由实际页面决定。稳定 key 用于更新同一内容，不要每次刷新制造随机插槽身份。

```python
self.define_html_slot(
    "plugin-slot-content-bottom", "<div>Plugin status</div>", key="status"
)
```

禁用、卸载和运行结束会清理插件注入的主窗口内容。

同页注入可访问主窗口 DOM 和通用桥，当前尚无完整通用桥隔离。启用即信任：内联事件、`<style>` 和 Vue 脚本按浏览器语义执行，经 `innerHTML` 插入的 `<script>` 标签本身不会自动执行；需要执行代码时使用 Vue 插槽的 `script` 或脚本注入事件。`frontend/src/plugin-sdk` 的主题、DOM、控件、状态、路由和业务封装是主窗口工具，不属于 Worker 或独立窗口的契约接口。详见[注入决策](../../designs/plugin-main-window-injection-decision.md)。

## 独立原生前端（不再提供）

独立窗口隔离已停止支持。`ui.windows.open` 在当前运行时一律返回 `PLUGIN_UI_ISOLATION_UNAVAILABLE`，不创建窗口；`pytaurix` 0.1.0a1 尚未提供顶层导航锁定与消息 URI 拦截，原自维护 wheel 的隔离安装入口已随运行时退役，按契约显式拒绝，也不退回无隔离的窗口实现。

需要自定义界面时使用声明式面板或主窗口插槽。清单 `custom_ui` 声明与窗口消息协议作为目标契约保留在[插件包格式](../../protocols/eclplugin-package-format.md)，待运行时具备等价隔离原语并重新验收后再开放。

## 主题与可访问性

插件应保留清晰的文字和控件对比度、可访问名称、键盘交互与焦点。主窗口扩展沿用现有主题 token，不覆盖用户皮肤、亮暗、透明度或模糊设置。

主题来源可通过 `config.public` 等有界接口读取。不要通过复制整个主窗口配置或共享主窗口 JS 对象实现主题同步。
