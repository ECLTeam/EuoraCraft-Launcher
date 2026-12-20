# ============================================================
# EuoraCraft Launcher
# ECLTeam © 2026 GPL-3.0 License
# https://github.com/ECLTeam/EuoraCraft-Launcher
#
# 文件作用：插件 SDK 的轻量宿主门面和本地回调注册，不取得宿主 Python 对象。
#
# 公开接口：
#   - class HostApiError — Host API 明确返回的稳定失败类别。
#   - class HostClient — 只通过已绑定 RPC 连接访问宿主服务。
#   - class Plugin — Worker 内的插件基类及生命周期。
#       - define_command — 登记本插件命令。
#       - define_panel — 登记由宿主渲染的声明式面板。
#       - define_html_slot / define_vue_slot — 向主窗口插槽提交界面内容。
#       - list_plugin_commands / call_plugin_command — 发现并调用其他插件导出的命令。
#       - register_launch_hook — 登记启动前后与退出阶段的回调。
#       - register_crash_analyzer — 登记崩溃分析回调。
#       - register_instance_source — 登记实例识别来源。
#       - define_tool / run_tool / stop_tool — 声明并运行受管工具进程。
#       - register_auth_provider — 登记第三方登录提供方。
# ============================================================

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable, Mapping, Sequence
from threading import RLock
from uuid import uuid4

from ECL.plugins.contracts import JsonValue, ProtocolError
from ECL.plugins.sdk._rpc import RpcPeer


def command(
    _func: Callable[..., JsonValue | Awaitable[JsonValue]] | None = None,
    *,
    name: str | None = None,
    description: str = "",
    input_fields: tuple[dict[str, JsonValue], ...] = (),
    output_fields: tuple[dict[str, JsonValue], ...] = (),
    exported: bool = False,
    is_query: bool = False,
) -> Callable[..., JsonValue | Awaitable[JsonValue]]:
    """
    静态标记方法为命令声明，统一基类在 on_load 前的预置阶段批量登记。

    只承载静态声明；需要运行期宿主状态的动态注册仍用 ``define_command``。
    显式调用与装饰器可混用：预置扫描先执行，on_load 内的显式注册可覆盖或补充。

    :param _func: 直接以 ``@command`` 装饰时的目标方法
    :param name: 命令名，缺省使用方法名
    :param description: 命令说明
    :param input_fields: 输入基础字段定义
    :param output_fields: 输出基础字段定义
    :param exported: 是否允许明确授权的其他插件调用
    :param is_query: 是否声明为只读查询命令
    """

    def decorate(
        func: Callable[..., JsonValue | Awaitable[JsonValue]],
    ) -> Callable[..., JsonValue | Awaitable[JsonValue]]:
        func._ecl_command = {
            "name": name,
            "description": description,
            "input_fields": input_fields,
            "output_fields": output_fields,
            "exported": exported,
            "is_query": is_query,
        }
        return func

    return decorate(_func) if _func is not None else decorate


def launch_hook(
    phase: str,
    *,
    required: bool = False,
) -> Callable[
    [Callable[[dict[str, JsonValue]], JsonValue | Awaitable[JsonValue]]],
    Callable[..., JsonValue | Awaitable[JsonValue]],
]:
    """
    静态标记方法为启动钩子声明，预置阶段按既有 hooks.register 通道登记。

    :param phase: prepare / pre_launch / post_launch / exit
    :param required: 前置阶段失败时是否阻止启动
    """

    def decorate(
        func: Callable[..., JsonValue | Awaitable[JsonValue]],
    ) -> Callable[..., JsonValue | Awaitable[JsonValue]]:
        func._ecl_launch_hook = {"phase": phase, "required": required}
        return func

    return decorate


def event(
    topic: str,
) -> Callable[
    [Callable[[dict[str, JsonValue]], JsonValue | Awaitable[JsonValue]]],
    Callable[..., JsonValue | Awaitable[JsonValue]],
]:
    """
    静态标记方法为事件订阅声明，预置阶段经 events.subscribe 登记。

    :param topic: 要订阅的主题
    """

    def decorate(
        func: Callable[..., JsonValue | Awaitable[JsonValue]],
    ) -> Callable[..., JsonValue | Awaitable[JsonValue]]:
        func._ecl_event = {"topic": topic}
        return func

    return decorate


class HostApiError(ProtocolError):
    """
    表示宿主明确拒绝或业务失败，不能将失败解释成空成功。
    """


class HostClient:
    """
    仅通过当前运行连接调用白名单 Host API，不包含配置、账户、事件总线或桌面对象。
    """

    def __init__(self, peer: RpcPeer) -> None:
        """
        绑定受信 Worker 引导创建的连接，插件不得另开宿主连接恢复旧会话。

        :param peer: 绑定当前插件运行身份的 RPC 对端
        """
        self._peer = peer

    def call(
        self,
        method: str,
        params: dict[str, JsonValue] | None = None,
        timeout: float = 5.0,
        *,
        mutation_key: str | None = None,
    ) -> dict[str, JsonValue]:
        """
        调用宿主方法并将明确错误转换为异常，不重试有副作用的提交。

        等待超时不证明宿主没有提交；任务或提交回执须通过相应查询确认。

        :param method: 已定义的 Host API 名称，未实现方法明确失败
        :param params: 有界 JSON 输入，不决定身份、授权或资源所有者
        :param timeout: 等待总预算，不能扩大宿主的方法上限
        :param mutation_key: 本运行内的提交去重键；None 生成新键，不自动重发
        :return: 校验后的宿主结果
        :raises HostApiError: 宿主明确拒绝调用时抛出
        :raises ProtocolError: 超时、断线或协议失败时抛出
        """
        reply = self._peer.call(
            method, params if params is not None else {}, timeout, mutation_key=mutation_key or uuid4().hex
        )
        if reply["ok"] is True:
            result = reply["data"]
            assert isinstance(result, dict)
            return result
        error = reply["error"]
        assert isinstance(error, dict) and isinstance(error["code"], str)
        raise HostApiError("插件宿主调用未获准或未完成", error["code"])

    async def call_async(
        self,
        method: str,
        params: dict[str, JsonValue] | None = None,
        timeout: float = 5.0,
        *,
        mutation_key: str | None = None,
    ) -> dict[str, JsonValue]:
        """
        在后台等待同步 RPC，不阻塞插件自己的异步回调循环。

        协程取消只取消等待方，已经发送的宿主操作仍须查询实际结果。

        :param method: 已定义的 Host API 名称
        :param params: JSON 方法参数
        :param timeout: 调用等待总预算
        :param mutation_key: 本运行内的去重键
        :return: 校验后的宿主结果
        :raises HostApiError: 宿主明确拒绝时抛出
        """
        return await asyncio.to_thread(self.call, method, params, timeout, mutation_key=mutation_key)


class Plugin:
    """
    在独立 Worker 中运行的统一插件基类，不接收旧宿主对象构造参数。

    生命周期可覆写为同步或 async 方法；回调函数只留在本 Worker，跨进程只传标识。
    """

    def __init__(self, host: HostClient) -> None:
        """
        保存当前运行的宿主门面并建立有界本地回调表。

        :param host: 当前运行的 RPC 宿主门面，不是 Launcher 或 PluginManager
        """
        self.host: HostClient = host
        self._callbacks: dict[str, Callable[..., JsonValue | Awaitable[JsonValue]]] = {}
        self._callback_lock = RLock()

    def register_callback(self, callback: Callable[..., JsonValue | Awaitable[JsonValue]]) -> str:
        """
        保留本地回调并返回不携带函数对象的标识。

        :param callback: 本 Worker 内的同步或异步回调
        :return: 可以在 Host API 定义中引用的回调标识
        :raises ProtocolError: 回调无效或超过本运行上限时抛出
        """
        if not callable(callback):
            raise ProtocolError("插件回调必须可以调用", "PLUGIN_SCHEMA_INVALID")
        with self._callback_lock:
            reference = uuid4().hex
            self._callbacks[reference] = callback
            return reference

    def define_command(
        self,
        name: str,
        callback: Callable[..., JsonValue | Awaitable[JsonValue]],
        *,
        description: str = "",
        input_fields: tuple[dict[str, JsonValue], ...] = (),
        output_fields: tuple[dict[str, JsonValue], ...] = (),
        exported: bool = False,
        is_query: bool = False,
        instance_action_label: str | None = None,
    ) -> str:
        """
        向宿主提交命令定义，实际授权与输入输出 schema 由宿主复核。

        等待失败时保留本地回调，避免迟到提交指向已经删除的回调；停止 Worker
        后所有本运行注册由宿主清理，不自动重试提交。

        :param name: 自己命名空间内的命令名
        :param callback: 留在本 Worker 的处理器
        :param description: 命令说明
        :param input_fields: 输入基础字段定义
        :param output_fields: 输出基础字段定义
        :param exported: 是否允许明确授权的其他插件调用
        :param is_query: 是否通过只读查询入口调用
        :param instance_action_label: 在实例概览显示的按钮名称；须使用单个必填字符串输入 instance_ref 和输出 message
        :return: 宿主登记的命令引用
        :raises HostApiError: 未授权、未实现或定义冲突时抛出
        """
        reference = self.register_callback(callback)
        result = self.host.call(
            "commands.register",
            {
                "name": name,
                "description": description,
                "input_fields": list(input_fields),
                "output_fields": list(output_fields),
                "callback_ref": reference,
                "exported": exported,
                "is_query": is_query,
                **({"instance_action_label": instance_action_label} if instance_action_label is not None else {}),
            },
        )
        command_ref = result.get("command_ref")
        if not isinstance(command_ref, str) or not command_ref:
            raise ProtocolError("宿主命令登记结果无效")
        return command_ref

    def define_panel(
        self,
        key: str,
        title: str,
        nodes: tuple[dict[str, JsonValue], ...],
        *,
        description: str = "",
        data_callback: Callable[[], JsonValue | Awaitable[JsonValue]] | None = None,
        refresh_seconds: int = 0,
    ) -> str:
        """
        向宿主提交一个声明式面板，界面由宿主渲染而不是插件注入脚本。

        面板中的设置节点必须在调用前通过 settings.define 定义；按钮只引用
        本插件已登记的命令名。数据回调留在本 Worker，只在宿主拉取时执行。

        :param key: 本插件命名空间内的面板标识
        :param title: 面板标题
        :param nodes: 节点树，节点类型由宿主复核，数量与嵌套深度不设上限
        :param description: 面板说明
        :param data_callback: 可选的列表与任务数据回调，无参且返回 PanelData 结构
        :param refresh_seconds: 宿主定时重拉面板数据的间隔秒数，0 表示仅手动刷新
        :return: 宿主登记的面板引用
        :raises HostApiError: 节点类型非法或标识冲突时抛出
        """
        panel: dict[str, JsonValue] = {
            "key": key,
            "title": title,
            "description": description,
            "nodes": list(nodes),
            "refresh_seconds": refresh_seconds,
        }
        if data_callback is not None:
            panel["data_callback_ref"] = self.register_callback(data_callback)
        result = self.host.call("panels.register", {"panels": [panel]})
        references = result.get("panel_refs")
        if not isinstance(references, list) or not references or not isinstance(references[0], str):
            raise ProtocolError("宿主面板登记结果无效")
        return references[0]

    def define_html_slot(
        self,
        slot_id: str,
        html: str,
        *,
        key: str | None = None,
        context_key: str | None = None,
    ) -> None:
        """
        向主窗口插槽提交一段 HTML 片段。

        内容与主窗口同文档渲染，可读取页面上已显示的数据；插件不得在此
        假设自己仍受 Broker 保护，业务调用仍须走 Host API。

        :param slot_id: 目标插槽标识，形如 plugin-slot-content-bottom
        :param html: 片段内容，上限 60000 字符
        :param key: 同一插槽内的稳定更新键，省略时追加
        :param context_key: 插槽上下文键，省略表示全部上下文
        :raises HostApiError: 内容越界时抛出
        """
        self.host.call(
            "ui.register_html",
            {"slot_id": slot_id, "html": html, "key": key, "context_key": context_key},
        )

    def define_vue_slot(
        self,
        slot_id: str,
        component_name: str,
        template: str,
        *,
        script: str = "",
        style: str = "",
        key: str | None = None,
        context_key: str | None = None,
    ) -> None:
        """
        向主窗口插槽提交一个 Vue 组件，模板与脚本由宿主在渲染期编译执行。

        组件脚本在主窗口运行时执行，等价于获得该窗口的完整能力；只在确实
        需要自有布局与交互时使用，简单界面优先用 define_panel。

        :param slot_id: 目标插槽标识
        :param component_name: 组件名，同一插件内唯一
        :param template: Vue 模板源码，上限 60000 字符
        :param script: 组件脚本，按 module.exports 形式求值
        :param style: 组件样式，作用域由宿主限定
        :param key: 同一插槽内的稳定更新键
        :param context_key: 插槽上下文键
        :raises HostApiError: 未获准界面注入或内容越界时抛出
        """
        self.host.call(
            "ui.register_vue",
            {
                "slot_id": slot_id,
                "component_name": component_name,
                "template": template,
                "script": script,
                "style": style,
                "key": key,
                "context_key": context_key,
            },
        )

    def define_vue_page(
        self,
        path: str,
        title: str,
        component_name: str,
        template: str,
        *,
        script: str = "",
        style: str = "",
        icon: str = "puzzle",
        locales: tuple[str, ...] = (),
        container: str = "top",
        nav: dict[str, str | int] | None = None,
    ) -> None:
        """
        登记当前插件的主窗口页面。

        默认挂在插件命名空间内的顶层路由；container="more" 时挂到宿主
        「更多」页的有界子路由并声明导航入口。页面随当前运行退出撤销，
        不保留跨运行路由与菜单项。

        :param path: 插件内以斜杠开头的相对路由
        :param title: 入口显示名称
        :param component_name: 本插件组件标识
        :param template: Vue 模板
        :param script: 在主窗口执行的组件脚本
        :param style: 页面的局部样式
        :param icon: 入口图标名
        :param locales: 允许显示的语言，空表示不限
        :param container: top 顶层插件路由 / more 宿主「更多」页子路由
        :param nav: 宿主容器导航声明，含 path、label_key、icon 与可选 order
        :raises HostApiError: 未授权或页面声明无效时抛出
        """
        self.host.call(
            "ui.register_page",
            {
                "path": path,
                "title": title,
                "component_name": component_name,
                "template": template,
                "script": script,
                "style": style,
                "icon": icon,
                "locales": list(locales),
                "container": container,
                "nav": nav,
            },
        )

    def register_launch_hook(
        self,
        phase: str,
        callback: Callable[[dict[str, JsonValue]], JsonValue | Awaitable[JsonValue]],
        *,
        required: bool = False,
    ) -> str:
        """
        登记启动钩子，需已获准管理游戏。

        回调只收到版本、加载器与隔离标记三项有界上下文；prepare 阶段可返回
        ``{"jvm_args": [...], "game_args": [...], "env": {...}}`` 追加参数，
        越界整体拒绝。required 只对 prepare 与 pre_launch 生效：失败会阻止
        本次启动，其余阶段失败只记录。

        :param phase: prepare / pre_launch / post_launch / exit
        :param callback: 无副作用地处理上下文的回调
        :param required: 前置阶段失败时是否阻止启动
        :return: 本运行登记的回调标识
        :raises HostApiError: 未获准或阶段无效时抛出
        """
        if phase not in {"prepare", "pre_launch", "post_launch", "exit"}:
            raise ProtocolError("启动钩子阶段无效")
        reference = self.register_callback(callback)
        self.host.call(
            "hooks.register",
            {"phase": phase, "callback_ref": reference, "required": required},
        )
        return reference

    def register_auth_provider(
        self,
        provider_id: str,
        title: str,
        fields: Sequence[Mapping[str, JsonValue]],
        authenticate: Callable[[dict[str, JsonValue]], JsonValue | Awaitable[JsonValue]],
        resolve_credentials: Callable[[dict[str, JsonValue]], JsonValue | Awaitable[JsonValue]],
        description: str = "",
    ) -> None:
        """
        登记第三方登录提供方，需已获准「第三方登录」。

        提供方只处理自己的认证材料：authenticate 收到用户填写的字段，返回
        ``{id, alias, uuid, data?, skinUrl?}``；resolve_credentials 在启动时
        收到自身账户信息及先前保存的 ``data``，返回
        ``{player_name, uuid, user_type, access_token}``。
        宿主按提供方分区保存不透明负载，不记录凭据明文。

        :param provider_id: 提供方稳定标识，小写字母开头
        :param title: 面向用户显示的名称
        :param fields: 动态登录表单字段，最多 6 项
        :param authenticate: 处理用户输入并返回账户信息的回调
        :param resolve_credentials: 启动时解析凭据的回调
        :param description: 可选说明
        :raises HostApiError: 未获准或表单字段无效时抛出
        """
        authenticate_ref = self.register_callback(authenticate)
        resolve_ref = self.register_callback(resolve_credentials)
        self.host.call(
            "auth.register",
            {
                "provider_id": provider_id,
                "title": title,
                "description": description,
                "fields": [
                    {
                        "key": str(item.get("key", "")),
                        "label": str(item.get("label", "")),
                        "type": str(item.get("type", "text")),
                        "required": bool(item.get("required", True)),
                    }
                    for item in fields
                ],
                "authenticate_ref": authenticate_ref,
                "resolve_ref": resolve_ref,
            },
        )

    def define_tool(
        self,
        name: str,
        title: str,
        executable: str,
        args: Sequence[str] = (),
    ) -> None:
        """
        声明一个受管工具，可执行文件必须位于插件包内。

        声明只是登记身份；实际启动由 run_tool 触发，宿主按包内路径复核文件，
        越界或不存在时拒绝执行。

        :param name: 工具标识，小写字母开头
        :param title: 面向用户显示的名称
        :param executable: 相对插件包的可执行文件路径
        :param args: 每次启动都附加的固定参数
        :raises HostApiError: 工具已声明或路径越界时抛出
        """
        self.host.call(
            "tools.register",
            {"name": name, "title": title, "executable": executable, "args": list(args)},
        )

    def run_tool(self, name: str, args: Sequence[str] = ()) -> str:
        """
        启动已声明的受管工具，进程归属为当前插件。

        :param name: 已声明的工具标识
        :param args: 本次追加参数，最多 16 个、每个 256 字符
        :return: 进程标识，可用于 stop_tool 与进程列表
        :raises HostApiError: 未声明、参数越界或文件无效时抛出
        """
        result = self.host.call("tools.run", {"tool": name, "args": list(args)})
        return str(result.get("process_ref", ""))

    def stop_tool(self, process_ref: str) -> bool:
        """
        停止本插件启动的工具进程，不能停止游戏或其他插件的进程。

        :param process_ref: run_tool 返回的进程标识
        :return: 是否已确认停止
        :raises HostApiError: 归属不符时抛出
        """
        result = self.host.call("tools.stop", {"process_ref": process_ref})
        return result.get("stopped") is True

    def register_instance_source(
        self,
        source: str,
        title: str,
        callback: Callable[[dict[str, JsonValue]], JsonValue | Awaitable[JsonValue]],
    ) -> str:
        """
        登记实例识别来源，需已获准查看游戏。

        回调只收到实例引用、相对目录、版本、原版名与主加载器；绝对路径不出
        宿主。未获准的实例不会被投递，插件在该实例上表现为无识别结果。

        :param source: 稳定来源标识，小写字母开头
        :param title: 面向用户显示的来源名称
        :param callback: 处理单个实例上下文的回调
        :return: 本运行登记的回调标识
        :raises HostApiError: 未获准或来源标识无效时抛出
        """
        reference = self.register_callback(callback)
        self.host.call("compat.register", {"source": source, "title": title, "callback_ref": reference})
        return reference

    def register_crash_analyzer(
        self,
        callback: Callable[[dict[str, JsonValue]], JsonValue | Awaitable[JsonValue]],
    ) -> str:
        """
        登记崩溃分析回调，需已获准查看游戏。

        回调只收到报告标识、版本、退出码、已命中分析器、已有原因与截断后的
        进程输出，不含任何路径；返回值只接受追加的 reasons 与 summary。

        :param callback: 处理崩溃上下文的回调
        :return: 本运行登记的回调标识
        :raises HostApiError: 未获准或宿主未提供分析时抛出
        """
        reference = self.register_callback(callback)
        self.host.call("crash.register", {"callback_ref": reference})
        return reference

    def list_plugin_commands(self) -> list[dict[str, JsonValue]]:
        """
        列出其他已启用插件导出的命令，只含公开描述。

        :return: 每项含 plugin、command、description 与字段 schema
        :raises HostApiError: 宿主未提供跨插件通道时抛出
        """
        result = self.host.call("plugins.list", {})
        commands = result.get("plugins")
        if not isinstance(commands, list):
            raise ProtocolError("宿主跨插件发现结果无效")
        return commands

    def call_plugin_command(
        self,
        plugin: str,
        command: str,
        arguments: dict[str, JsonValue] | None = None,
        *,
        timeout: float = 30.0,
    ) -> JsonValue:
        """
        调用其他插件已导出的命令，输入输出由目标插件自身 schema 校验。

        目标未启用、未导出该命令或调用层数超限时明确失败，不返回半份结果。

        :param plugin: 目标安装名称
        :param command: 目标导出的命令名
        :param arguments: 输入参数，缺省为空
        :param timeout: 最长等待秒数
        :return: 目标命令的输出
        :raises HostApiError: 目标拒绝或通道不可用时抛出
        """
        result = self.host.call(
            "plugins.call",
            {"plugin": plugin, "command": command, "args": arguments or {}},
        )
        return result.get("value")

    def emit_event(self, topic: str, payload: dict[str, JsonValue]) -> int:
        """
        发布自身命名空间前缀的主题事件，供其他插件订阅。

        :param topic: 必须以本插件安装名加点号开头的主题
        :param payload: 字符串键对象载荷，编码后不超过 8 KiB
        :return: 实际接收本次事件的订阅数量
        :raises HostApiError: 主题越界、载荷超限或宿主未提供事件中枢时抛出
        """
        result = self.host.call("events.emit", {"topic": topic, "payload": payload})
        delivered = result.get("delivered")
        if type(delivered) is not int:
            raise ProtocolError("宿主事件发布结果无效")
        return delivered

    def subscribe_event(
        self,
        topic: str,
        callback: Callable[[dict[str, JsonValue]], JsonValue | Awaitable[JsonValue]],
    ) -> str:
        """
        订阅任意主题；事件到达时回调收到主题载荷对象。

        :param topic: 要订阅的主题（含 settings.changed）
        :param callback: 留在本 Worker 或本进程的事件回调
        :return: 用于退订的订阅标识
        :raises HostApiError: 主题无效或超过订阅上限时抛出
        """
        reference = self.register_callback(callback)
        result = self.host.call("events.subscribe", {"event": topic, "callback_ref": reference})
        subscription = result.get("subscription_ref")
        if not isinstance(subscription, str) or not subscription:
            raise ProtocolError("宿主事件订阅结果无效")
        return subscription

    def unsubscribe_event(self, subscription_ref: str) -> None:
        """
        退订一个已登记的事件订阅。

        :param subscription_ref: subscribe_event 返回的订阅标识
        :raises HostApiError: 订阅标识无效时抛出
        """
        self.host.call("events.unsubscribe", {"subscription_ref": subscription_ref})

    def _prescan_declarations(self) -> None:
        """
        扫描类与实例上带声明标记的方法，按 MRO 顺序批量刷入既有底层注册。

        预置扫描先于用户 on_load 执行；扫描结果就是显式 define_* 调用，
        不引入独立语义，进程内与子进程通用。同名命令冲突由宿主既有
        登记冲突检查处理。
        """
        marked: list[tuple[str, Callable[..., JsonValue | Awaitable[JsonValue]]]] = []
        seen: set[str] = set()
        for klass in reversed(type(self).__mro__):
            for attr_name, attr in vars(klass).items():
                if attr_name in seen or not callable(attr):
                    continue
                if (
                    getattr(attr, "_ecl_command", None) is not None
                    or getattr(attr, "_ecl_launch_hook", None) is not None
                    or getattr(attr, "_ecl_event", None) is not None
                ):
                    seen.add(attr_name)
                    marked.append((attr_name, attr))
        for attr_name, attr in vars(self).items():
            if attr_name in seen or not callable(attr):
                continue
            if (
                getattr(attr, "_ecl_command", None) is not None
                or getattr(attr, "_ecl_launch_hook", None) is not None
                or getattr(attr, "_ecl_event", None) is not None
            ):
                seen.add(attr_name)
                marked.append((attr_name, attr))
        for attr_name, func in marked:
            bound = func.__get__(self, type(self))
            command_meta = getattr(func, "_ecl_command", None)
            if command_meta is not None:
                self.define_command(
                    command_meta["name"] or attr_name,
                    bound,
                    description=command_meta["description"],
                    input_fields=command_meta["input_fields"],
                    output_fields=command_meta["output_fields"],
                    exported=command_meta["exported"],
                    is_query=command_meta["is_query"],
                )
            hook_meta = getattr(func, "_ecl_launch_hook", None)
            if hook_meta is not None:
                self.register_launch_hook(hook_meta["phase"], bound, required=hook_meta["required"])
            event_meta = getattr(func, "_ecl_event", None)
            if event_meta is not None:
                self.subscribe_event(event_meta["topic"], bound)

    def _invoke_callback(self, reference: str, arguments: dict[str, JsonValue]) -> JsonValue:
        """
        只调用本实例登记的函数，异步结果在回调线程内等待，不阻塞 RPC 接收线程。
        """
        with self._callback_lock:
            callback = self._callbacks.get(reference)
        if callback is None:
            raise ProtocolError("插件回调已经失效", "PLUGIN_CALLBACK_EXPIRED")
        result = callback(**arguments)
        if inspect.isawaitable(result):
            result = asyncio.run(self._await_result(result))
        return result

    @staticmethod
    async def _await_result(result: Awaitable[JsonValue]) -> JsonValue:
        return await result

    def on_load(self) -> None:
        """
        可覆写的加载钩子，默认没有注册或业务副作用。
        """

    def on_enable(self) -> None:
        """
        可覆写的启用钩子，默认不调用宿主服务。
        """

    def on_frontend_ready(self) -> None:
        """
        可覆写的可信前端就绪通知，不获得 DOM、Vue 或宿主 IPC 对象。
        """

    def on_disable(self) -> None:
        """
        可覆写的停止准备钩子，返回不代表全部后台工作已经停止。
        """

    def on_unload(self) -> None:
        """
        可覆写的卸载通知；宿主仍须实际回收 Job 和运行所有资源。
        """
