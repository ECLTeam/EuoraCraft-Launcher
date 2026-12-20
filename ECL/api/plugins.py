# ============================================================
# EuoraCraft Launcher
# ECLTeam © 2026 GPL-3.0 License
# https://github.com/ECLTeam/EuoraCraft-Launcher
#
# 文件作用：处理前端对插件列表、启用状态、设置、路由和插槽的请求。
#
# 公开接口：
#   - class PluginHandlers — 处理插件的启用、禁用、路由、插槽和命令调用请求。
#       - plugin_runtime_info — 查询实际 Worker 和清理状态。
#       - plugin_development_get — 可信主窗口只读查询本次开发会话。
#       - plugin_open_directory — 打开宿主登记的目录安装。
#       - plugin_list(body) -> dict[str, Any] — 获取插件列表。
#       - plugin_info(body) -> dict[str, Any] — 获取插件信息。
#       - plugin_enable(body) -> dict[str, Any] — 启用插件。
#       - plugin_disable(body) -> dict[str, Any] — 禁用插件。
#       - plugin_unload(body) -> dict[str, Any] — 卸载并删除用户插件。
#       - plugin_reload(body) -> dict[str, Any] — 重新加载插件。
#       - plugin_install(body) -> dict[str, Any] — 安装插件。
#       - plugin_package_inspect(body) -> dict[str, Any] — 只读预检本地归档及当前目标依赖。
#       - plugin_directory_inspect(body) -> dict[str, Any] — 只读预检本地插件目录及当前目标依赖。
#       - plugin_get_routes(body) -> dict[str, Any] — 获取插件路由。
#       - plugin_get_slots(body) -> dict[str, Any] — 获取插件插槽。
#       - plugin_get_vue_slots(body) -> dict[str, Any] — 获取插件 Vue 插槽。
#       - plugin_get_vue_components(body) -> dict[str, Any] — 获取插件 Vue 组件。
#       - plugin_call_command(body) -> dict[str, Any] — 调用插件命令。
#       - plugin_panels_get(body) -> dict[str, Any] — 获取插件声明式面板定义。
#       - plugin_panel_data(body) -> dict[str, Any] — 拉取面板列表与任务快照。
#       - plugin_panel_action(body) -> dict[str, Any] — 执行面板按钮指向的命令。
#       - plugin_instance_actions_get(body) -> dict[str, Any] — 查询实例概览的插件按钮。
#       - plugin_instance_action_run(body) -> dict[str, Any] — 执行所选实例的插件操作。
#       - plugin_technology_entries_get(body) -> dict[str, Any] — 聚合已启用插件声明的关于页技术栈条目。
#       - plugin_get_settings(body) -> dict[str, Any] — 获取插件设置。
#       - plugin_update_setting(body) -> dict[str, Any] — 更新插件设置。
#       - plugin_notify_sidebar_state(body) -> dict[str, Any] — 通知插件侧栏的折叠状态。
# ============================================================

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import asdict
from time import monotonic
from typing import Any
from uuid import uuid4

from ECL.api.bridge import WebviewWindow
from ECL.api.contracts import failure
from ECL.api.plugin_models import (
    PluginInstallationQuery,
    PluginInstanceActionRequest,
    PluginSettingsQuery,
    PluginSettingsUpdate,
)
from ECL.plugins.contracts import JsonValue, ProtocolError, _json_value
from ECL.plugins.dependency_lock import PluginDependencyError
from ECL.plugins.manager import PluginActionResult, PluginCommandError
from ECL.plugins.package_archive import PluginPackageError
from ECL.plugins.run_store import PluginRunError
from ECL.plugins.sdk._rpc import RpcRequest
from ECL.utils.operation_logging import current_operation

from .bridge import _FrontendState, _open_folder


class PluginHandlers(_FrontendState):
    """
    处理插件的启用、禁用、路由、插槽和命令调用请求。
    """

    async def plugin_development_get(
        self, body: dict[str, Any], webview_window: WebviewWindow = None
    ) -> dict[str, Any]:
        """
        向可信主窗口返回本次开发会话状态，不接受插件自报身份。

        :param body: 空查询
        :param webview_window: 原生调用窗口
        :return: 开发状态
        """
        try:
            self._require_main_window(webview_window)
            if body:
                raise ProtocolError("开发状态查询参数无效", "PLUGIN_SCHEMA_INVALID")
            return {"success": True, "data": self.plugins.worker_service.development.view()}
        except (PluginRunError, ProtocolError) as exc:
            return failure(str(exc), exc.error_code)

    async def plugin_open_directory(self, body: dict[str, Any], webview_window: WebviewWindow = None) -> dict[str, Any]:
        """
        只打开宿主登记的实际目录安装，不接受客户端磁盘路径。

        :param body: 安装身份
        :param webview_window: 原生调用窗口
        :return: 系统文件管理器请求结果
        """
        try:
            self._require_main_window(webview_window)
            query = PluginInstallationQuery.model_validate(body)
            source = next(
                (
                    item
                    for item in self.plugins.worker_service.directory_sources()
                    if item.installation_id == query.installation_id
                ),
                None,
            )
            if source is None or source.source_path.is_symlink() or not source.source_path.is_dir():
                raise ProtocolError("插件目录不可用", "PLUGIN_RESOURCE_NOT_FOUND")
            await asyncio.to_thread(_open_folder, str(source.source_path))
            return {"success": True}
        except (PluginRunError, ProtocolError) as exc:
            return failure(str(exc), exc.error_code)

    def _require_main_window(self, webview_window: WebviewWindow | None) -> None:
        """
        只接受原生注入且已登记的主窗口，未知入口不能调用受信查询。
        """
        if (
            webview_window is None
            or webview_window.label() != "main"
            or self._window_metadata.get("main", {}).get("windowType") != "main"
        ):
            raise ProtocolError("此入口只接受原生主窗口", "PLUGIN_MANAGEMENT_CALLER_DENIED")

    async def plugin_runtime_info(self, body: dict[str, Any], webview_window: WebviewWindow = None) -> dict[str, Any]:
        """
        查询本安装实际 Worker 状态，只提供给可信主界面。

        :param body: 当前安装身份
        :param webview_window: 原生调用窗口
        :return: 当前运行及清理状态
        """
        try:
            self._require_main_window(webview_window)
            query = PluginInstallationQuery.model_validate(body)
            service = self.plugins.worker_service
            return {
                "success": True,
                "data": await asyncio.to_thread(
                    service.runtime_info, service.name_for_installation(query.installation_id)
                ),
            }
        except (PluginRunError, ProtocolError) as exc:
            return failure(str(exc), exc.error_code)

    async def _run_plugin_lifecycle(self, name: str, action: Callable[[str], PluginActionResult]) -> PluginActionResult:
        """
        安装包操作需要读取和校验磁盘文件，因此放到工作线程中执行。
        """
        return await asyncio.to_thread(action, name)

    async def plugin_list(self, body: dict[str, Any]) -> dict[str, Any]:
        """
        获取插件列表。

        :param body: 前端传入的 IPC 请求参数
        """
        return {"success": True, "data": await asyncio.to_thread(self.plugins.list_plugins)}

    async def plugin_info(self, body: dict[str, Any]) -> dict[str, Any]:
        """
        获取插件信息。

        :param body: 前端传入的 IPC 请求参数
        """
        plugin_name = body.get("plugin_name")
        metadata = self.plugins.get_plugin_metadata(plugin_name)
        if metadata is None:
            return {"success": False, "message": f"插件不存在: {plugin_name}", "errorCode": "PLUGIN_NOT_FOUND"}
        return {"success": True, "data": metadata}

    async def plugin_enable(self, body: dict[str, Any]) -> dict[str, Any]:
        """
        启用插件。

        :param body: 前端传入的 IPC 请求参数
        """
        plugin_name = body.get("plugin_name")
        result = await self._run_plugin_lifecycle(plugin_name, self.plugins.enable)
        if not result.success:
            return failure(result.message or f"启用插件失败: {plugin_name}", "PLUGIN_ENABLE_FAILED")
        return {"success": True}

    async def plugin_disable(self, body: dict[str, Any]) -> dict[str, Any]:
        """
        禁用插件。

        :param body: 前端传入的 IPC 请求参数
        """
        plugin_name = body.get("plugin_name")
        result = await self._run_plugin_lifecycle(plugin_name, self.plugins.disable)
        if not result.success:
            return failure(result.message or f"禁用插件失败: {plugin_name}", "PLUGIN_DISABLE_FAILED")
        return {"success": True}

    async def plugin_unload(self, body: dict[str, Any]) -> dict[str, Any]:
        """
        卸载并删除用户插件。

        :param body: 前端传入的 IPC 请求参数
        """
        plugin_name = body.get("plugin_name")
        result = await self._run_plugin_lifecycle(plugin_name, self.plugins.uninstall)
        if not result.success:
            return failure(result.message or f"卸载插件失败: {plugin_name}", "PLUGIN_UNLOAD_FAILED")
        return {"success": True}

    async def plugin_reload(self, body: dict[str, Any]) -> dict[str, Any]:
        """
        重新加载插件。

        :param body: 前端传入的 IPC 请求参数
        """
        plugin_name = body.get("plugin_name")
        result = await self._run_plugin_lifecycle(plugin_name, self.plugins.reload)
        if not result.success:
            return failure(result.message or f"重载插件失败: {plugin_name}", "PLUGIN_RELOAD_FAILED")
        return {"success": True}

    async def plugin_install(self, body: dict[str, Any]) -> dict[str, Any]:
        """
        安装插件。

        :param body: 前端传入的 IPC 请求参数
        """
        plugin_path = body.get("plugin_path")
        if not isinstance(plugin_path, str) or not plugin_path.strip():
            return self._install_failure("插件路径无效")
        if plugin_path.lower().endswith(".eclplugin"):
            result = await asyncio.to_thread(
                self.plugins.install,
                plugin_path,
                confirm_unverified_source=body.get("confirm_unverified_source") is True,
                allow_network=body.get("allow_network") is True,
            )
        else:
            result = await asyncio.to_thread(
                self.plugins.install, plugin_path, allow_network=body.get("allow_network") is True
            )
        if not result.success:
            return self._install_failure(result.message or "安装插件失败")
        return {"success": True, "data": {"status": result.status, "message": result.message}}

    def _install_failure(self, reason: str) -> dict[str, Any]:
        """
        记录安装失败的具体原因，并返回统一错误码。

        统一错误码便于前端识别，但不足以定位问题，所以具体原因必须写入日志。
        日志权由当前操作领取，避免 IPC 边界再补一条只含错误码的记录。

        :param reason: 安装流程给出的失败说明
        :return: 带统一错误码的失败响应
        """
        error_code = "PLUGIN_INSTALL_FAILED"
        trace = current_operation()
        if trace is None:
            self.logger.warning("安装插件失败：%s；错误码：%s", reason, error_code)
        elif trace.claim_failure(error_code):
            trace.log(self.logger, f"安装插件失败：{reason}；错误码：{error_code}", logging.WARNING)
        return failure(reason, error_code)

    async def plugin_package_inspect(self, body: dict[str, Any]) -> dict[str, Any]:
        """
        在用户确认安装前校验归档并返回当前目标的来源与依赖摘要。

        :param body: 包含本地 `.eclplugin` 路径的 IPC 请求
        :return: 可供确认界面展示的预检信息
        """
        plugin_path = body.get("plugin_path")
        if not isinstance(plugin_path, str) or not plugin_path.strip():
            return failure("插件包路径无效", "PLUGIN_PACKAGE_INSPECT_FAILED")
        try:
            preflight = await asyncio.to_thread(self.plugins.inspect_package, plugin_path)
        except (OSError, PluginPackageError, PluginDependencyError) as exc:
            return failure(str(exc), "PLUGIN_PACKAGE_INSPECT_FAILED")
        return {"success": True, "data": asdict(preflight)}

    async def plugin_directory_inspect(self, body: dict[str, Any]) -> dict[str, Any]:
        """
        在用户确认安装前校验插件目录并返回来源与当前目标的依赖摘要。

        :param body: 包含本地插件目录路径的 IPC 请求
        :return: 可供确认界面展示的预检信息
        """
        plugin_path = body.get("plugin_path")
        if not isinstance(plugin_path, str) or not plugin_path.strip():
            return failure("插件目录路径无效", "PLUGIN_DIRECTORY_INSPECT_FAILED")
        try:
            preflight = await asyncio.to_thread(self.plugins.inspect_directory, plugin_path)
        except (OSError, PluginDependencyError) as exc:
            return failure(str(exc), "PLUGIN_DIRECTORY_INSPECT_FAILED")
        return {"success": True, "data": asdict(preflight)}

    async def plugin_get_routes(self, body: dict[str, Any]) -> dict[str, Any]:
        """
        获取插件路由。

        :param body: 前端传入的 IPC 请求参数
        """
        return {"success": True, "data": self.plugins.get_routes()}

    async def plugin_get_slots(self, body: dict[str, Any]) -> dict[str, Any]:
        """
        获取插件插槽。

        :param body: 前端传入的 IPC 请求参数
        """
        return {"success": True, "data": self.plugins.get_slots()}

    async def plugin_get_vue_slots(self, body: dict[str, Any]) -> dict[str, Any]:
        """
        获取插件 Vue 插槽。

        :param body: 前端传入的 IPC 请求参数
        """
        return {"success": True, "data": self.plugins.get_vue_slots()}

    async def plugin_get_vue_components(self, body: dict[str, Any]) -> dict[str, Any]:
        """
        获取插件 Vue 组件。

        :param body: 前端传入的 IPC 请求参数
        """
        return {"success": True, "data": self.plugins.get_vue_components()}

    async def plugin_call_command(self, body: dict[str, Any]) -> dict[str, Any]:
        """
        调用插件命令。

        :param body: 前端传入的 IPC 请求参数
        """
        command = body.get("command")
        try:
            result = await asyncio.to_thread(self.plugins.call_command, command, body.get("params", {}))
        except PluginCommandError as exc:
            return {"success": False, "message": str(exc), "errorCode": "PLUGIN_COMMAND_FAILED"}
        return {"success": True, "data": result}

    async def plugin_query_command(self, body: dict[str, Any]) -> dict[str, Any]:
        """
        查询已登记为只读的 Worker 命令，成功不生成普通操作结果日志。

        :param body: 插件命令与有界输入
        :return: 已校验查询结果或明确失败
        """
        try:
            result = await asyncio.to_thread(self.plugins.query_command, body.get("command"), body.get("params", {}))
        except PluginCommandError:
            return {"success": False, "message": "插件查询未完成", "errorCode": "PLUGIN_QUERY_FAILED"}
        return {"success": True, "data": result}

    async def plugin_panels_get(self, body: dict[str, Any]) -> dict[str, Any]:
        """
        获取插件声明式面板定义，供可信管理页渲染。

        :param body: 前端传入的 IPC 请求参数
        """
        service = self.plugins.worker_service
        if service is None:
            return failure("插件运行服务不可用", "PLUGIN_RUNTIME_UNAVAILABLE")
        try:
            panels = await asyncio.to_thread(service.broker(body.get("plugin_name")).panels_view)
        except (PluginRunError, ProtocolError) as exc:
            return failure(str(exc), exc.error_code)
        return {"success": True, "data": {"panels": panels}}

    async def plugin_panel_data(self, body: dict[str, Any]) -> dict[str, Any]:
        """
        拉取面板列表与任务快照，失败时不返回半份数据。

        :param body: 前端传入的 IPC 请求参数
        """
        service = self.plugins.worker_service
        if service is None:
            return failure("插件运行服务不可用", "PLUGIN_RUNTIME_UNAVAILABLE")
        try:
            data = await asyncio.to_thread(
                service.broker(body.get("plugin_name")).handle,
                RpcRequest(
                    "panels.data",
                    {"key": body.get("key")},
                    monotonic() + 5,
                    uuid4().hex,
                ),
            )
        except (PluginRunError, ProtocolError) as exc:
            return failure(str(exc), exc.error_code)
        return {"success": True, "data": data}

    async def plugin_panel_action(self, body: dict[str, Any]) -> dict[str, Any]:
        """
        执行面板按钮指向的本插件命令，结果仍由命令输出 schema 校验。

        :param body: 前端传入的 IPC 请求参数
        """
        service = self.plugins.worker_service
        command = body.get("command")
        args = body.get("args", {})
        if service is None:
            return failure("插件运行服务不可用", "PLUGIN_RUNTIME_UNAVAILABLE")
        if not isinstance(command, str) or not isinstance(args, dict):
            return failure("面板动作参数无效", "PLUGIN_SCHEMA_INVALID")
        try:
            result = await asyncio.to_thread(service.broker(body.get("plugin_name")).call_command, command, args, 30.0)
        except (PluginRunError, ProtocolError) as exc:
            return failure(str(exc), exc.error_code)
        return {"success": True, "data": result}

    async def plugin_technology_entries_get(self, body: dict[str, Any]) -> dict[str, Any]:
        """
        聚合所有已启用插件声明的关于页技术栈条目，按插件分组返回。

        :param body: 前端传入的 IPC 请求参数
        """
        service = self.plugins.worker_service
        if service is None:
            return failure("插件运行服务不可用", "PLUGIN_RUNTIME_UNAVAILABLE")
        groups = await asyncio.to_thread(self._collect_technology_entries, service)
        return {"success": True, "data": {"entries": groups}}

    async def plugin_instance_actions_get(
        self, body: dict[str, Any], webview_window: WebviewWindow = None
    ) -> dict[str, Any]:
        """
        为主窗口收集各已启用 Worker 的实例按钮。

        :param body: 空查询
        :param webview_window: 原生调用窗口
        :return: 当前可用按钮
        """
        try:
            self._require_main_window(webview_window)
            if body:
                raise ProtocolError("实例操作查询参数无效", "PLUGIN_SCHEMA_INVALID")
        except ProtocolError as exc:
            return failure(str(exc), exc.error_code)
        return {"success": True, "data": {"actions": await asyncio.to_thread(self._collect_instance_actions)}}

    def _collect_instance_actions(self) -> list[dict[str, JsonValue]]:
        service = self.plugins.worker_service
        if service is None:
            return []
        actions: list[dict[str, JsonValue]] = []
        for plugin in self.plugins.list_plugins():
            if plugin.get("status") != "enabled":
                continue
            name = plugin["name"]
            try:
                registered = service.broker(name).instance_actions_view()
            except (PluginRunError, ProtocolError):
                continue
            actions.extend({"plugin_name": name, **action} for action in registered)
        return actions

    async def plugin_instance_action_run(
        self, body: dict[str, Any], webview_window: WebviewWindow = None
    ) -> dict[str, Any]:
        """
        让主窗口执行当前实例的插件操作，并返回文本结果。

        :param body: 插件、注册引用及当前实例
        :param webview_window: 原生调用窗口
        :return: 已校验消息或明确失败
        """
        try:
            self._require_main_window(webview_window)
            request = PluginInstanceActionRequest.model_validate(body)
            service = self.plugins.worker_service
            if service is None:
                return failure("插件运行服务不可用", "PLUGIN_RUNTIME_UNAVAILABLE")
            message = await asyncio.to_thread(
                lambda: service.broker(request.plugin_name).run_instance_action(
                    request.action_ref, request.game_path, request.version_id
                )
            )
        except (PluginRunError, ProtocolError) as exc:
            return failure(str(exc), exc.error_code)
        return {"success": True, "data": {"message": message}}

    def _collect_technology_entries(self, service: Any) -> list[dict[str, Any]]:
        """
        遍历已启用插件并收集各自的技术栈条目。

        单个插件未运行或会话失效时跳过该插件而非中断聚合；插件禁用后
        条目随会话失效自动不再出现，此处不再区分具体失败原因。

        :param service: 插件运行服务
        :return: 按插件分组的条目列表
        """
        groups: list[dict[str, Any]] = []
        for entry in self.plugins.list_plugins():
            if entry.get("status") != "enabled":
                continue
            try:
                entries = service.broker(entry["name"]).technology_entries_view()
            except (PluginRunError, ProtocolError):
                continue
            groups.append({"plugin_name": entry["name"], "entries": entries})
        return groups

    async def plugin_get_settings(self, body: dict[str, Any], webview_window: WebviewWindow = None) -> dict[str, Any]:
        """
        获取插件设置。

        :param body: 前端传入的 IPC 请求参数
        """
        try:
            query = PluginSettingsQuery.model_validate(body)
            self._require_main_window(webview_window)
            return {"success": True, "data": await asyncio.to_thread(self.plugins.get_settings, query.plugin_name)}
        except (PluginRunError, ProtocolError) as exc:
            return failure(str(exc), exc.error_code)

    async def plugin_update_setting(self, body: dict[str, Any], webview_window: WebviewWindow = None) -> dict[str, Any]:
        """
        更新插件设置。

        :param body: 前端传入的 IPC 请求参数
        """
        service = self.plugins.worker_service
        if service is None:
            return failure("插件运行服务尚未就绪", "PLUGIN_HOST_CLOSED")
        try:
            self._require_main_window(webview_window)
            request = PluginSettingsUpdate.model_validate(body)
            result = await asyncio.to_thread(
                service.update_settings,
                request.plugin_name,
                request.content_digest,
                request.schema_revision,
                request.expected_revision,
                {request.key: _json_value(request.value)},
            )
            return {"success": True, "data": result}
        except (PluginRunError, ProtocolError) as exc:
            return failure(str(exc), exc.error_code)

    async def plugin_notify_sidebar_state(self, body: dict[str, Any]) -> dict[str, Any]:
        """
        通知插件侧栏的折叠状态。

        :param body: 前端传入的 IPC 请求参数
        """
        collapsed = body.get("collapsed")
        if not isinstance(collapsed, bool):
            return failure("侧栏状态必须是布尔值", "INVALID_SIDEBAR_STATE")
        self.plugins.set_sidebar_state(collapsed)
        return {"success": True}
