# ============================================================
# EuoraCraft Launcher
# ECLTeam © 2026 GPL-3.0 License
# https://github.com/ECLTeam/EuoraCraft-Launcher
#
# 文件作用：将单次 Worker RPC 绑定到授权和自身命令、设置、事件，不转发宿主命令表。
#
# 公开接口：
#   - class PluginHostBroker — 最小 Host API 的身份、去重及结果交付边界。
# ============================================================

from __future__ import annotations

import json
import platform
import re
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event, RLock, Thread, current_thread
from time import monotonic
from types import MappingProxyType
from typing import TYPE_CHECKING, ClassVar
from uuid import uuid4

from pydantic import ValidationError

from ECL.plugins.contracts import JsonValue, ProtocolError, _json_value
from ECL.plugins.run_models import PluginLease
from ECL.plugins.run_store import PluginRunError, PluginRunSession
from ECL.plugins.runtime.adapters import McAdapterFactory
from ECL.plugins.runtime.custom_ui import RuntimeCustomUi
from ECL.plugins.runtime.custom_ui_models import CustomUiDeclaration
from ECL.plugins.runtime.download_api import RuntimeDownloads
from ECL.plugins.runtime.event_hub import PluginEventHub
from ECL.plugins.runtime.file_api import RuntimeFiles
from ECL.plugins.runtime.file_storage import PluginFileStorage
from ECL.plugins.runtime.models import (
    AuthProviderDefinition,
    CommandDefinition,
    CompatSourceDefinition,
    CrashExtensionDefinition,
    HtmlSlotDefinition,
    LaunchHookDefinition,
    PanelData,
    PanelDefinition,
    PanelGroupNode,
    PanelNode,
    PanelSettingNode,
    SettingDefinition,
    TechnologyEntryDefinition,
    ToolDefinition,
    VueSlotDefinition,
    validate_fields,
)
from ECL.plugins.runtime.network_api import PluginNetworkService, RuntimeNetwork
from ECL.plugins.runtime.operation_adapters import RuntimeOperations
from ECL.plugins.sdk._rpc import RpcRequest
from ECL.plugins.settings import PluginSettingsService
from ECL.services.operations import OperationManager
from ECL.utils import get_logger
from ECL.utils.instance_reading import InstanceReadError
from ECL.version import __version__

if TYPE_CHECKING:
    from pytaurix import AppHandle

    from ECL.minecraft.adapters.game_install import RuntimeGameInstall
    from ECL.minecraft.adapters.game_launch import RuntimeGameLaunch
    from ECL.minecraft.adapters.game_queries import RuntimeGameCatalog
    from ECL.minecraft.adapters.game_resources import RuntimeGameResources
    from ECL.minecraft.adapters.instance_profiles import RuntimeInstanceProfiles
    from ECL.minecraft.adapters.java_api import RuntimeJava
    from ECL.minecraft.adapters.modpacks import RuntimeModpacks
    from ECL.minecraft.adapters.public_queries import RuntimePublicQueries
    from ECL.minecraft.adapters.resource_queries import RuntimeResourceCatalog
    from ECL.minecraft.adapters.resources import RuntimeResources
    from ECL.minecraft.services.game.instance_profile_transactions import InstanceProfileTransactions
    from ECL.minecraft.services.game.plugin_games import PluginGameCoordinator


@dataclass(frozen=True, slots=True)
class ToolChannel:
    """
    受管工具通道，由运行服务实现命令拼装、归属校验与进程回收。

    ``run`` 只接受已声明工具与有界参数；``stop`` 只允许停止归属一致的进程。
    """

    run: Callable[[str, ToolDefinition, tuple[str, ...]], str]
    stop: Callable[[str], bool]


@dataclass(frozen=True, slots=True)
class CrossPluginChannel:
    """
    跨插件发现与调用的宿主通道，由运行服务实现并保证双方准入。

    发现只返回已导出命令的公开描述；调用在目标插件进程内按自身命令
    schema 校验，调用方拿不到对方的回调、凭据或对象。
    """

    list_commands: Callable[[], list[dict[str, JsonValue]]]
    call: Callable[[str, str, dict[str, JsonValue], float], JsonValue]


@dataclass(slots=True)
class _Receipt:
    fingerprint: str
    run_epoch: int
    ready: Event = field(default_factory=Event)
    result: dict[str, JsonValue] | None = None
    error_code: str | None = None
    is_owner_control: bool = False


def _panel_setting_keys(nodes: list[PanelNode]) -> Iterator[str]:
    """
    收集面板树引用的设置键，供注册时与当前设置 schema 核对。

    :param nodes: 面板节点树
    :return: 设置键迭代器，不包含其他节点类型
    """
    for node in nodes:
        if isinstance(node, PanelSettingNode):
            yield node.key
        elif isinstance(node, PanelGroupNode):
            yield from _panel_setting_keys(node.children)


class PluginHostBroker:
    """
    只处理本连接的已实现能力；所有对象在运行结束或授权失效后不可继续使用。

    回调与磁盘操作不持有注册表锁。变更回执在本 run 内保留，容量耗尽时拒绝新提交。
    """

    mutation_methods: ClassVar[frozenset[str]] = frozenset(
        {
            "mods.install",
            "mods.delete",
            "mods.set_enabled",
            "resourcepacks.install",
            "resourcepacks.delete",
            "shaders.install",
            "shaders.delete",
            "modpacks.prepare",
            "modpacks.install",
            "modpacks.export_preview",
            "modpacks.export",
            "commands.register",
            "commands.unregister",
            "panels.register",
            "technology.register",
            "ui.register_html",
            "hooks.register",
            "crash.register",
            "compat.register",
            "auth.register",
            "ui.register_vue",
            "ui.register_page",
            "ui.windows.open",
            "ui.windows.focus",
            "ui.windows.close",
            "settings.define",
            "settings.set",
            "events.subscribe",
            "events.unsubscribe",
            "commands.call",
            "operations.cancel",
            "files.write_begin",
            "files.write_chunk",
            "files.write_commit",
            "files.delete",
            "files.replace_begin",
            "instances.profile_patch",
            "downloads.submit",
            "game.install",
            "game.launch",
            "game.stop",
            "java.install_plan",
            "java.install",
        }
    )
    max_receipts: ClassVar[int] = 1024

    # 前缀命名空间到服务实现的注册表。键是互不重叠的命名空间前缀，
    # 遍历顺序不影响解析结果；新增命名空间在此登记而非追加分支链。
    prefix_routes: ClassVar[MappingProxyType[str, str]] = MappingProxyType(
        {
            "game.": "_game_service",
            "mods.": "_game_service",
            "resourcepacks.": "_game_service",
            "shaders.": "_game_service",
            "modpacks.": "_game_service",
            "files.": "_query_service",
            "java.": "_query_service",
            "accounts.": "_query_service",
            "config.": "_query_service",
            "panels.": "_panel_service",
            "technology.": "_technology_service",
            "ui.": "_ui_service",
            "plugins.": "_cross_plugin_service",
            "hooks.": "_hook_service",
            "crash.": "_crash_service",
            "compat.": "_compat_service",
            "tools.": "_tool_service",
            "auth.": "_auth_service",
        }
    )

    # 无命名空间归属的显式方法到服务实现的注册表（含控制面方法）。
    method_routes: ClassVar[MappingProxyType[str, str]] = MappingProxyType(
        {
            "operations.get": "_query_service",
            "operations.list": "_query_service",
            "operations.cancel": "_query_service",
            "resources.list": "_query_service",
            "instances.scan": "_query_service",
            "instances.get": "_query_service",
            "instances.profile_patch": "_query_service",
            "network.request": "_query_service",
            "downloads.submit": "_query_service",
            "runtime.info": "_control_service",
            "mutations.get": "_control_service",
            "commands.register": "_control_service",
            "commands.unregister": "_control_service",
            "commands.call": "_control_service",
            "settings.define": "_control_service",
            "settings.get": "_control_service",
            "settings.set": "_control_service",
            "events.emit": "_control_service",
            "events.subscribe": "_control_service",
            "events.unsubscribe": "_control_service",
        }
    )

    def __init__(
        self,
        session: PluginRunSession,
        data_path: Path,
        invoke: Callable[[str, dict[str, JsonValue], float], dict[str, JsonValue]],
        *,
        run_state: Callable[[], str],
        resources: RuntimeResources | None = None,
        operations: OperationManager | None = None,
        file_storage: PluginFileStorage | None = None,
        network_service: PluginNetworkService | None = None,
        instance_profiles: InstanceProfileTransactions | None = None,
        game_operations: PluginGameCoordinator | None = None,
        java: RuntimeJava | None = None,
        public_queries: RuntimePublicQueries | None = None,
        mc_factory: McAdapterFactory | None = None,
        slot_sink: Callable[[dict[str, JsonValue]], None] | None = None,
        cross_plugin: CrossPluginChannel | None = None,
        hook_sink: Callable[[str, str, bool], None] | None = None,
        crash_sink: Callable[[str], None] | None = None,
        compat_sink: Callable[[str, str, str], None] | None = None,
        tool_channel: ToolChannel | None = None,
        online_sink: Callable[[str, AuthProviderDefinition | None], None] | None = None,
        custom_ui: CustomUiDeclaration | None = None,
        window_app: Callable[[], AppHandle | None] | None = None,
        plugin_name: str = "",
        settings_service: PluginSettingsService | None = None,
        event_hub: PluginEventHub | None = None,
    ) -> None:
        """
        绑定宿主持有的会话和回调通道，不接受客户端提供主体。

        :param session: 当前运行的唯一授权会话
        :param data_path: 宿主数据根目录
        :param invoke: 当前 Worker 的受控请求方法
        :param run_state: 唯一运行服务提供的当前状态
        :param operations: 应用唯一任务服务；没有该服务时不开放任务控制
        :param resources: 当前运行的共享实例资源表；未提供时拒绝共享资源 API
        :param file_storage: 应用拥有的私有文件存储；缺少任务服务时不开放文件 API
        :param network_service: 应用唯一只读网络服务；未提供时不开放网络方法
        :param instance_profiles: 应用唯一共享实例资料事务，缺失时拒绝资料写接口
        :param game_operations: 应用唯一游戏业务入口，未提供时拒绝游戏方法
        :param java: 当前运行的 Java 查询及实际探测资源，缺失时拒绝 Java 方法
        :param public_queries: 明确选定账户与公开配置的白名单查询
        :param mc_factory: MC 侧适配器工厂；未提供时不开放游戏与整合包方法
        :param slot_sink: 可信界面插槽接收方；未提供时拒绝界面注入方法
        :param cross_plugin: 跨插件发现与调用通道；未提供时拒绝相关方法
        :param hook_sink: 启动钩子接收方；未提供时拒绝钩子登记
        :param crash_sink: 崩溃分析回调接收方；未提供时拒绝登记
        :param compat_sink: 实例兼容来源接收方；未提供时拒绝登记
        :param tool_channel: 受管工具通道；未提供时拒绝工具调用
        :param online_sink: 认证提供方接收方；提供方为 None 表示撤销
        :param custom_ui: 已审阅的单文件独立前端声明
        :param window_app: 原生宿主启动后提供应用句柄
        :param plugin_name: 宿主解析的安装名称，用于私有协议命名空间
        :param event_hub: 宿主持有的插件事件中枢；未提供时 events.emit 拒绝
        """
        self.session: PluginRunSession = session
        self.custom_ui = RuntimeCustomUi(self, custom_ui, data_path, window_app) if window_app is not None else None
        self.error_code: str | None = None
        self._invoke = invoke
        self._run_state = run_state
        self._slot_sink = slot_sink
        self._cross_plugin = cross_plugin
        self._event_hub = event_hub
        self._plugin_name = plugin_name
        if event_hub is not None:
            event_hub.register(self)
        self._hook_sink = hook_sink
        self._crash_sink = crash_sink
        self._compat_sink = compat_sink
        self._tool_channel = tool_channel
        self._tools: dict[str, ToolDefinition] = {}
        self._online_sink = online_sink
        self.operations: RuntimeOperations | None = RuntimeOperations(session, operations) if operations else None
        self.files: RuntimeFiles | None = (
            RuntimeFiles(session, file_storage, self.operations) if file_storage and self.operations else None
        )
        self.network: RuntimeNetwork | None = RuntimeNetwork(session, network_service) if network_service else None
        mc = (
            mc_factory.create(
                session,
                game_operations=game_operations,
                resources=resources,
                java=java,
                instance_profiles=instance_profiles,
                operations=self.operations,
                files=self.files,
                network=self.network,
                data_path=data_path,
            )
            if mc_factory is not None
            else None
        )
        self._resources = resources
        self.game_catalog: RuntimeGameCatalog | None = mc.game_catalog if mc is not None else None
        self.game_install: RuntimeGameInstall | None = mc.game_install if mc is not None else None
        self.game_launch: RuntimeGameLaunch | None = mc.game_launch if mc is not None else None
        self.java: RuntimeJava | None = java
        self.public_queries = public_queries
        self.resource_catalog: RuntimeResourceCatalog | None = mc.resource_catalog if mc is not None else None
        self.game_resources: RuntimeGameResources | None = mc.game_resources if mc is not None else None
        self.modpacks: RuntimeModpacks | None = mc.modpacks if mc is not None else None
        self.downloads: RuntimeDownloads | None = (
            RuntimeDownloads(session, self.files, self.network, self.operations)
            if self.files is not None and self.network is not None and self.operations is not None
            else None
        )
        self.instance_profiles: RuntimeInstanceProfiles | None = mc.instance_profiles if mc is not None else None
        self.settings = settings_service or PluginSettingsService(data_path)
        self._settings_identity = session.view().installation_id
        self._lock = RLock()
        self._closed = Event()
        self._idle = Event()
        self._idle.set()
        self._active_requests = 0
        self._commands: dict[str, tuple[str, CommandDefinition, PluginLease]] = {}
        self._panels: dict[str, tuple[PanelDefinition, PluginLease]] = {}
        self._technology_entries: dict[str, tuple[TechnologyEntryDefinition, PluginLease]] = {}
        self._subscriptions: dict[str, tuple[str, PluginLease, str]] = {}
        self._receipts: dict[str, _Receipt] = {}
        self._events: Queue[tuple[str, dict[str, JsonValue], PluginLease]] = Queue(32)
        self._sequence = 0
        self._observed_epoch = session.view().run_epoch
        self._event_thread = Thread(target=self._deliver_events, name="plugin_settings_events", daemon=True)
        self._event_thread.start()

    def handle(self, request: RpcRequest) -> dict[str, JsonValue]:
        """
        校验有界请求并仅分派本轮开放的方法；变更请求按本运行去重。

        :param request: 已认证 RPC 请求
        :return: 方法结果或明确失败
        :raises ProtocolError: 授权、输入、内容、状态或方法不允许时抛出
        """
        with self._track_request():
            try:
                request.check_deadline()
                if request.method in {"operations.get", "operations.list", "operations.cancel", "files.write_abort"}:
                    self._ensure_accepting()
                else:
                    self._check_open()
                payload = _json_value(request.params)
                if not isinstance(payload, dict):
                    raise ProtocolError("插件业务载荷必须是字典", "PLUGIN_SCHEMA_INVALID")
                if request.method not in self.mutation_methods:
                    return self._bounded_result(self._dispatch(request))
                return self._mutate(request, payload)
            except PluginRunError as exc:
                raise ProtocolError("插件权限检查未通过", exc.error_code) from exc
            except InstanceReadError as exc:
                raise ProtocolError(str(exc), exc.error_code) from exc
            except ValidationError as exc:
                raise ProtocolError("插件方法参数无效", "PLUGIN_SCHEMA_INVALID") from exc

    @contextmanager
    def _track_request(self) -> Iterator[None]:
        """
        跟踪已进入宿主的真实调用，进程退出不替代写入线程的完成确认。
        """
        with self._lock:
            self._active_requests += 1
            self._idle.clear()
        try:
            yield
        finally:
            with self._lock:
                self._active_requests -= 1
                if self._active_requests == 0:
                    self._idle.set()

    def wait_idle(self, timeout: float = 0) -> bool:
        """
        有界等待本运行宿主调用结束，不取消或强杀执行线程。

        :param timeout: 等待上限，零只查询
        :return: 所有已接纳调用均已实际返回时为 True
        """
        if not self._idle.wait(timeout):
            return False
        if self.operations is not None and not self.operations.is_idle():
            return False
        if self.game_launch is not None:
            self.game_launch.release()
        if self.network is not None and not self.network.is_idle():
            return False
        if self.custom_ui is not None and not self.custom_ui.is_idle():
            return False
        return self.files is None or self.files.is_idle()

    @staticmethod
    def _bounded_result(result: dict[str, JsonValue]) -> dict[str, JsonValue]:
        return _json_value(result)

    def _mutate(self, request: RpcRequest, payload: dict[str, JsonValue]) -> dict[str, JsonValue]:
        """
        保存本运行有限回执；重复提交只等待同一结果，不重放已经接受的副作用。
        """
        if not request.mutation_key or len(request.mutation_key) > 64:
            raise ProtocolError("变更请求缺少有效去重键", "PLUGIN_INVALID_REQUEST")
        fingerprint = json.dumps([request.method, payload], sort_keys=True, ensure_ascii=False)
        epoch = 0 if request.method == "operations.cancel" else self.session.view().run_epoch
        with self._lock:
            receipt = self._receipts.get(request.mutation_key)
            is_new = receipt is None
            if receipt is None:
                if len(self._receipts) >= self.max_receipts:
                    raise ProtocolError("本运行变更回执已达上限", "PLUGIN_RATE_LIMITED")
                receipt = _Receipt(
                    fingerprint,
                    epoch,
                    is_owner_control=request.method
                    in {"operations.cancel", "files.write_commit", "downloads.submit", "files.delete"},
                )
                self._receipts[request.mutation_key] = receipt
            elif receipt.fingerprint != fingerprint:
                raise ProtocolError("同一去重键不能对应不同请求", "PLUGIN_MUTATION_CONFLICT")
        if not is_new:
            return self._wait_receipt(request, receipt)
        try:
            receipt.result = self._bounded_result(self._dispatch(request))
            return receipt.result
        except (ProtocolError, PluginRunError) as exc:
            receipt.error_code = exc.error_code
            raise
        except ValidationError as exc:
            receipt.error_code = "PLUGIN_SCHEMA_INVALID"
            raise ProtocolError("插件方法参数无效", receipt.error_code) from exc
        except (OSError, ValueError) as exc:
            receipt.error_code = "PLUGIN_STORAGE_FAILED"
            raise ProtocolError("插件变更未能持久化", receipt.error_code) from exc
        except Exception as exc:
            receipt.error_code = "PLUGIN_HOST_FAILED"
            get_logger("PluginHostBroker").exception("插件宿主变更发生未预期异常")
            raise ProtocolError("插件宿主操作未完成", receipt.error_code) from exc
        finally:
            receipt.ready.set()

    def _wait_receipt(self, request: RpcRequest, receipt: _Receipt) -> dict[str, JsonValue]:
        """
        有界等待同一提交，不在回执锁内执行或重新发起业务动作。
        """
        if not receipt.ready.wait(max(0, request.deadline - monotonic())):
            raise ProtocolError("变更结果尚未确认", "PLUGIN_OUTCOME_PENDING")
        if receipt.is_owner_control:
            self._ensure_accepting()
        else:
            self._check_open()
        if not receipt.is_owner_control and receipt.run_epoch != self.session.view().run_epoch:
            raise ProtocolError("回执授权版本已失效", "PLUGIN_PERMISSION_REVOKED")
        if receipt.error_code:
            raise ProtocolError("此前变更未完成", receipt.error_code)
        assert receipt.result is not None
        return receipt.result

    @classmethod
    def _resolve_handler(cls, method: str) -> str | None:
        """
        按注册表解析方法到服务实现名，未知方法返回空。

        :param method: 宿主方法全名
        :return: 服务实现的属性名，未登记时为 None
        """
        explicit = cls.method_routes.get(method)
        if explicit is not None:
            return explicit
        return next(
            (target for prefix, target in cls.prefix_routes.items() if method.startswith(prefix)),
            None,
        )

    def _dispatch(self, request: RpcRequest) -> dict[str, JsonValue]:
        handler_name = self._resolve_handler(request.method)
        if handler_name is None:
            raise ProtocolError("未知宿主方法", "PLUGIN_API_METHOD_NOT_FOUND")
        return getattr(self, handler_name)(request)

    def _control_service(self, request: RpcRequest) -> dict[str, JsonValue]:
        """
        处理运行信息、变更回执、权限视图与自身命令、设置、事件登记。
        """
        method, params = request.method, request.params
        if method == "runtime.info":
            self._keys(params, set())
            return {
                "protocol_version": 1,
                "launcher_version": __version__,
                "platform": platform.system(),
                "python_abi": sys.implementation.cache_tag,
                "run_state": self._run_state(),
            }
        if method == "mutations.get":
            return self._receipt_view(params)
        if method == "commands.register":
            return self._register_command(params)
        if method in {"commands.unregister", "events.unsubscribe"}:
            return self._release_registration(method, params)
        if method == "commands.call":
            self._keys(params, {"command_ref", "args"})
            reference, args = params["command_ref"], params["args"]
            if not isinstance(reference, str) or not isinstance(args, dict):
                raise ProtocolError("命令调用参数无效", "PLUGIN_SCHEMA_INVALID")
            return {"value": self.call_command(reference, args, max(0.001, request.deadline - monotonic()))}
        if method in {"settings.define", "settings.get", "settings.set"}:
            return self._settings(request)
        if method == "events.emit":
            return self._emit(params)
        if method == "events.subscribe":
            return self._subscribe(params)
        raise ProtocolError("此 Host API 尚未接线", "PLUGIN_API_METHOD_NOT_FOUND")

    def _profile_service(self, request: RpcRequest) -> dict[str, JsonValue]:
        """
        资料写入只交给绑定应用唯一存储的适配器，不从请求重新创建领域服务。
        """
        if self.instance_profiles is None:
            raise ProtocolError("当前宿主未提供实例资料修改", "PLUGIN_API_METHOD_NOT_FOUND")
        return self.instance_profiles.submit(request.params, min(request.deadline, monotonic() + 5))

    @staticmethod
    def _is_java_query(request: RpcRequest) -> bool:
        return request.method.startswith("java.") or (
            request.method == "resources.list" and request.params.get("capability") == "java.read"
        )

    def _query_service(self, request: RpcRequest) -> dict[str, JsonValue]:
        method, params = request.method, request.params
        if self._is_public_query(request):
            return self._public_query(request)
        if self._is_java_query(request):
            return self._java_query(request)
        if method == "instances.profile_patch":
            return self._profile_service(request)
        if method in {"downloads.submit", "network.request"}:
            return self._network_query(request)
        if self._is_file_query(request):
            if self.files is None:
                raise ProtocolError("当前宿主未提供私有文件", "PLUGIN_API_METHOD_NOT_FOUND")
            deadline = min(request.deadline, monotonic() + (30 if method == "files.read" else 5))
            return self.files.handle(method, params, deadline)
        if method in {"operations.get", "operations.list", "operations.cancel"}:
            if self.operations is None:
                raise ProtocolError("当前宿主未提供任务控制", "PLUGIN_API_METHOD_NOT_FOUND")
            return self.operations.handle(method, params)
        if method in {"resources.list", "instances.scan", "instances.get"}:
            return self._instance_query(request)
        raise ProtocolError("服务方法尚未开放", "PLUGIN_API_METHOD_NOT_FOUND")

    @staticmethod
    def _is_file_query(request: RpcRequest) -> bool:
        return request.method.startswith("files.") or (
            request.method == "resources.list" and request.params.get("capability") == "plugin.base"
        )

    def _network_query(self, request: RpcRequest) -> dict[str, JsonValue]:
        if request.method == "downloads.submit":
            if self.downloads is None:
                raise ProtocolError("当前宿主未提供下载任务", "PLUGIN_API_METHOD_NOT_FOUND")
            return self.downloads.submit(request.params, request.deadline)
        if self.network is None:
            raise ProtocolError("当前宿主未提供网络读取", "PLUGIN_API_METHOD_NOT_FOUND")
        result = self.network.handle(request.params, request.deadline)
        request.check_deadline()
        return result

    @staticmethod
    def _is_public_query(request: RpcRequest) -> bool:
        return request.method.startswith(("accounts.", "config.")) or (
            request.method == "resources.list" and request.params.get("capability") == "accounts.read"
        )

    def _public_query(self, request: RpcRequest) -> dict[str, JsonValue]:
        if self.public_queries is None:
            raise ProtocolError("当前宿主未提供公开查询", "PLUGIN_API_METHOD_NOT_FOUND")
        return self.public_queries.handle(request.method, request.params, request.deadline)

    def _game_service(self, request: RpcRequest) -> dict[str, JsonValue]:
        """
        仅转给当前应用实际绑定的游戏查询或控制门面，未知方法保持拒绝。
        """
        if request.method.startswith("modpacks."):
            if self.modpacks is None:
                raise ProtocolError("当前宿主未提供整合包管理", "PLUGIN_API_METHOD_NOT_FOUND")
            return self.modpacks.handle(request.method, request.params, request.deadline)
        if request.method.startswith(("mods.", "resourcepacks.", "shaders.")):
            if (
                request.method.endswith((".search", ".versions", ".download_info"))
                and self.resource_catalog is not None
            ):
                return self.resource_catalog.handle(request.method, request.params, request.deadline)
            if self.game_resources is None:
                raise ProtocolError("当前宿主未提供游戏资源管理", "PLUGIN_API_METHOD_NOT_FOUND")
            return self.game_resources.handle(request.method, request.params, request.deadline)
        if request.method in {"game.catalog", "game.loaders"} and self.game_catalog is not None:
            return self.game_catalog.handle(request.method, request.params, request.deadline)
        if request.method == "game.install" and self.game_install is not None:
            return self.game_install.submit(request.params, min(request.deadline, monotonic() + 5))
        if self.game_launch is not None:
            if request.method == "game.launch":
                return self.game_launch.launch(request.params, min(request.deadline, monotonic() + 5))
            if request.method == "game.running":
                return self.game_launch.running(request.params, min(request.deadline, monotonic() + 5))
            if request.method == "game.stop":
                return self.game_launch.stop(request.params, min(request.deadline, monotonic() + 5))
        raise ProtocolError("当前宿主未提供此游戏方法", "PLUGIN_API_METHOD_NOT_FOUND")

    def _java_query(self, request: RpcRequest) -> dict[str, JsonValue]:
        """
        拒绝未注入的 Java 服务，并限制其真实调用总预算。
        """
        if self.java is None:
            raise ProtocolError("当前宿主未提供 Java 查询", "PLUGIN_API_METHOD_NOT_FOUND")
        if request.method == "java.install":
            if self.operations is None:
                raise ProtocolError("当前宿主未提供任务服务", "PLUGIN_API_METHOD_NOT_FOUND")
            return self.java.install(request.params, self.operations, min(request.deadline, monotonic() + 5))
        return self.java.handle(request.method, request.params, min(request.deadline, monotonic() + 30))

    def _instance_query(self, request: RpcRequest) -> dict[str, JsonValue]:
        """
        为实例读取提供统一服务缺失、截止及交付检查。
        """
        if self._resources is None:
            raise ProtocolError("当前宿主未提供实例查询", "PLUGIN_API_METHOD_NOT_FOUND")
        deadline = min(request.deadline, monotonic() + (30 if request.method == "instances.scan" else 5))
        result = self._resources.handle(request.method, request.params, deadline)
        request.check_deadline()
        return result

    def _release_registration(self, method: str, params: dict[str, JsonValue]) -> dict[str, JsonValue]:
        self._keys(params, {"registration_ref"} if method == "commands.unregister" else {"subscription_ref"})
        with self._lock:
            if method == "commands.unregister":
                reference = next(
                    (ref for ref, item in self._commands.items() if item[0] == params["registration_ref"]), None
                )
                return {"released": self._commands.pop(reference, None) is not None}
            reference = params["subscription_ref"]
            if not isinstance(reference, str):
                raise ProtocolError("订阅标识无效", "PLUGIN_SCHEMA_INVALID")
            return {"released": self._subscriptions.pop(reference, None) is not None}

    def _receipt_view(self, params: dict[str, JsonValue]) -> dict[str, JsonValue]:
        """
        查询本运行已经接受的变更，不重放副作用或交付旧授权下的结果。
        """
        self._keys(params, {"mutation_key"})
        key = params["mutation_key"]
        if not isinstance(key, str) or not 0 < len(key) <= 64:
            raise ProtocolError("变更回执标识无效", "PLUGIN_SCHEMA_INVALID")
        with self._lock:
            receipt = self._receipts.get(key)
        if receipt is None:
            raise ProtocolError("本运行没有此变更回执", "PLUGIN_RESOURCE_NOT_FOUND")
        if not receipt.is_owner_control and receipt.run_epoch != self.session.view().run_epoch:
            raise ProtocolError("回执授权版本已失效", "PLUGIN_PERMISSION_REVOKED")
        if not receipt.ready.is_set():
            state = "pending"
        elif receipt.error_code:
            state = "failed"
        else:
            state = "succeeded"
        return {
            "state": state,
            "result": receipt.result if state == "succeeded" else None,
            "error_code": receipt.error_code,
        }

    def _register_command(self, params: dict[str, JsonValue]) -> dict[str, JsonValue]:
        """
        在授权接受点原子登记本 run 的命令，实际回调在锁外执行。
        """
        lease = self.session.lease()
        definition = CommandDefinition.model_validate(params)
        reference, registration = uuid4().hex, uuid4().hex

        def register() -> None:
            with self._lock:
                self._ensure_accepting()
                existing = next((ref for ref, item in self._commands.items() if item[1].name == definition.name), None)
                # 同名重登记覆盖旧声明：显式 define_* 可替换预置扫描的装饰器声明
                if existing is not None:
                    del self._commands[existing]
                self._commands[reference] = (registration, definition, lease)

        self.session.accept(lease, register)
        return {"command_ref": reference, "registration_ref": registration}

    def _subscribe(self, params: dict[str, JsonValue]) -> dict[str, JsonValue]:
        """
        在授权接受点登记主题订阅；投递经回调通道执行，不暴露宿主内部事件。
        """
        self._keys(params, {"event", "callback_ref"})
        lease = self.session.lease()
        callback = params["callback_ref"]
        event = params["event"]
        if (
            not isinstance(event, str)
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", event) is None
            or not isinstance(callback, str)
            or len(callback) != 32
        ):
            raise ProtocolError("该事件或回调尚未开放", "PLUGIN_EVENT_NOT_EXPOSED")
        reference = uuid4().hex

        def register() -> None:
            with self._lock:
                self._ensure_accepting()
                if len(self._subscriptions) >= 32:
                    raise ProtocolError("订阅超过上限", "PLUGIN_RATE_LIMITED")
                self._subscriptions[reference] = (callback, lease, event)

        self.session.accept(lease, register)
        return {"subscription_ref": reference}

    def _emit(self, params: dict[str, JsonValue]) -> dict[str, JsonValue]:
        """
        发布自身命名空间前缀的主题事件；中枢只做匹配转发，不保存历史。

        主题必须以本插件安装名为前缀；载荷是字符串键对象且编码后不超过
        8 KiB。投递为尽力而为：接收队列已满时丢弃，不阻塞发布方。
        """
        self._keys(params, {"topic", "payload"})
        topic, payload = params["topic"], params["payload"]
        if (
            self._event_hub is None
            or not isinstance(topic, str)
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", topic) is None
            or not topic.startswith(f"{self._plugin_name}.")
        ):
            raise ProtocolError("事件主题无效或不属于本插件命名空间", "PLUGIN_EVENT_TOPIC_INVALID")
        if not isinstance(payload, dict) or not all(isinstance(key, str) for key in payload):
            raise ProtocolError("事件载荷必须是字符串键对象", "PLUGIN_SCHEMA_INVALID")
        encoded = json.dumps(_json_value(payload), ensure_ascii=False).encode("utf-8")
        if len(encoded) > 8192:
            raise ProtocolError("事件载荷超过 8 KiB 上限", "PLUGIN_SCHEMA_INVALID")
        delivered = self._event_hub.publish(
            self._plugin_name, topic, payload, lambda broker, name, body: broker.accept_published_event(name, body)
        )
        return {"delivered": delivered}

    def accept_published_event(self, topic: str, payload: dict[str, JsonValue]) -> int:
        """
        接收中枢转发的发布事件，投递给本运行匹配的订阅；队列满时丢弃。

        载荷按订阅逐份深拷贝，避免进程内插件共享同一可变对象。

        :param topic: 中枢已校验的完整主题
        :param payload: 中枢已校验的事件载荷
        :return: 本运行实际接收的订阅数量
        """
        with self._lock:
            if self._closed.is_set():
                return 0
            subscriptions = tuple((ref, sub) for ref, sub in self._subscriptions.items() if sub[2] == topic)
        delivered = 0
        for reference, (_, lease, _) in subscriptions:
            try:
                self._events.put_nowait((reference, json.loads(json.dumps(payload, ensure_ascii=False)), lease))
                delivered += 1
            except Full:
                get_logger("PluginHostBroker").debug("插件事件接收队列已满，丢弃本次发布事件")
                break
        return delivered

    def call_query(self, name: str, args: dict[str, JsonValue], timeout: float = 30) -> JsonValue:
        """
        只通过查询入口执行当前运行明确登记的查询命令，绑定原始命令引用。

        :param name: 查询命令名
        :param args: 查询输入
        :param timeout: 当前调用预算
        :return: 已校验的查询结果
        :raises ProtocolError: 命令未声明为查询或已失效
        """
        with self._lock:
            reference = next(
                (key for key, value in self._commands.items() if value[1].name == name and value[1].is_query), None
            )
        if reference is None:
            raise ProtocolError("命令不是已登记查询", "PLUGIN_QUERY_NOT_DECLARED")
        return self.call_command(reference, args, timeout)

    def call_command(
        self, reference: str, args: dict[str, JsonValue], timeout: float = 30, *, is_reference: bool = False
    ) -> JsonValue:
        """
        调用自身命令，等待期间不持有注册锁，迟到或失效结果不得交付。

        :param reference: 本运行命令引用或本插件命令名称
        :param args: 满足已登记 schema 的参数
        :param timeout: 回调等待预算
        :param is_reference: 只匹配原始注册引用
        :return: 已通过输出 schema 和授权检查的结果
        :raises ProtocolError: 命令、授权、schema 或回调无效时抛出
        """
        self._check_open()
        lease = self.session.lease()
        with self._lock:
            item = self._commands.get(reference)
            if item is None and not is_reference:
                item = next((value for value in self._commands.values() if value[1].name == reference), None)
        if item is None:
            raise ProtocolError("命令不属于本运行", "PLUGIN_RESOURCE_NOT_FOUND")
        definition = item[1]
        self.session.check(item[2])
        validate_fields(definition.input_fields, args)
        self.session.check(lease)
        reply = self._invoke_callback({"callback_ref": definition.callback_ref, "args": args}, timeout)
        if reply.get("ok") is not True or not isinstance(reply.get("data"), dict):
            raise ProtocolError("插件命令执行失败", "PLUGIN_COMMAND_FAILED")
        result = reply["data"].get("value")
        if not isinstance(result, dict):
            raise ProtocolError("命令结果必须是已登记对象", "PLUGIN_SCHEMA_INVALID")
        validate_fields(definition.output_fields, result)
        self._check_open()
        self.session.check(lease)
        return result

    def invoke_callback(self, reference: str, arguments: dict[str, JsonValue], timeout: float) -> dict[str, JsonValue]:
        """
        宿主主动调用本运行登记的回调，超时或授权失效时明确失败。

        :param reference: 本运行登记的回调标识
        :param arguments: 回调参数
        :param timeout: 最长等待秒数
        :return: 回调应答
        """
        return self._invoke_callback({"callback_ref": reference, "args": arguments}, timeout)

    def instance_actions_view(self) -> list[dict[str, JsonValue]]:
        """
        列出本运行声明的实例按钮，使用命令注册引用区分重载前后的按钮。

        :return: 可供主窗口展示的按钮定义
        """
        self._check_open()
        self.session.lease()
        if self._resources is None:
            return []
        with self._lock:
            return [
                {"action_ref": reference, "label": definition.instance_action_label}
                for reference, (_, definition, _) in self._commands.items()
                if definition.instance_action_label is not None
            ]

    def run_instance_action(self, reference: str, root_path: Path, version_id: str) -> str:
        """
        为同一运行绑定主窗口所选实例并执行命令，注册失效后丢弃结果。

        :param reference: 界面展示时获取的精确注册引用
        :param root_path: 所选实例的游戏根
        :param version_id: 所选实例的目录名
        :return: 已通过命令输出校验的纯文本消息
        """
        self._check_open()
        with self._lock:
            action = self._commands.get(reference)
        if action is None or action[1].instance_action_label is None:
            raise ProtocolError("实例操作已失效", "PLUGIN_RESOURCE_NOT_FOUND")
        if self._resources is None:
            raise ProtocolError("当前宿主未提供实例操作", "PLUGIN_API_METHOD_NOT_FOUND")
        try:
            instance_ref = self._resources.selected_instance_ref(root_path, version_id, monotonic() + 5)
        except InstanceReadError as exc:
            raise ProtocolError(str(exc), exc.error_code) from exc
        result = self.call_command(reference, {"instance_ref": instance_ref}, is_reference=True)
        with self._lock:
            if self._commands.get(reference) is not action:
                raise ProtocolError("实例操作已失效", "PLUGIN_RESOURCE_NOT_FOUND")
        assert isinstance(result, dict) and isinstance(result["message"], str)
        return result["message"]

    def exported_commands(self) -> list[dict[str, JsonValue]]:
        """
        返回本运行已导出命令的公开描述，供其他插件发现。

        :return: 仅含名称、说明与字段 schema 的列表
        :raises ProtocolError: 运行已关闭或授权失效时抛出
        """
        self.session.lease()
        with self._lock:
            return [
                {
                    "command": definition.name,
                    "description": definition.description,
                    "input_fields": [item.model_dump(mode="json") for item in definition.input_fields],
                    "output_fields": [item.model_dump(mode="json") for item in definition.output_fields],
                }
                for _, definition, _ in self._commands.values()
                if definition.exported
            ]

    def _hook_service(self, request: RpcRequest) -> dict[str, JsonValue]:
        """
        只接受启动钩子登记；阶段与回调标识在登记入口校验。

        :param request: 已通过变更检查的请求
        :return: 登记结果
        :raises ProtocolError: 未获准、通道缺失或阶段无效时抛出
        """
        self.session.lease()
        if request.method != "hooks.register":
            raise ProtocolError("此钩子方法尚未开放", "PLUGIN_API_METHOD_NOT_FOUND")
        if self._hook_sink is None:
            raise ProtocolError("当前宿主未提供启动钩子", "PLUGIN_API_METHOD_NOT_FOUND")
        definition = LaunchHookDefinition.model_validate(request.params)
        self._hook_sink(definition.phase, definition.callback_ref, definition.required)
        return {"registered": True}

    def _auth_service(self, request: RpcRequest) -> dict[str, JsonValue]:
        """
        只接受第三方登录提供方登记，按「第三方登录」独立准入。

        :param request: 已通过变更检查的请求
        :return: 登记结果
        :raises ProtocolError: 未获准或通道缺失时抛出
        """
        self.session.lease()
        if request.method != "auth.register":
            raise ProtocolError("此登录方法尚未开放", "PLUGIN_API_METHOD_NOT_FOUND")
        if self._online_sink is None:
            raise ProtocolError("当前宿主未提供第三方登录", "PLUGIN_API_METHOD_NOT_FOUND")
        definition = AuthProviderDefinition.model_validate(request.params)
        self._online_sink("auth", definition)
        return {"registered": True}

    def _tool_service(self, request: RpcRequest) -> dict[str, JsonValue]:
        """
        只允许调用本插件已声明的工具，进程归属由宿主校验。

        :param request: 已通过变更检查的请求
        :return: 登记结果、进程标识或停止结果
        :raises ProtocolError: 未声明工具、通道缺失或归属不符时抛出
        """
        self.session.lease()
        if self._tool_channel is None:
            raise ProtocolError("当前宿主未提供受管工具", "PLUGIN_API_METHOD_NOT_FOUND")
        if request.method == "tools.register":
            definition = ToolDefinition.model_validate(request.params)
            if definition.name in self._tools:
                raise ProtocolError("工具已登记", "PLUGIN_REGISTRATION_CONFLICT")
            self._tools[definition.name] = definition
            return {"registered": True}
        if request.method == "tools.run":
            self._keys(request.params, {"tool", "args"})
            name = request.params["tool"]
            args = request.params.get("args", [])
            if not isinstance(name, str) or not isinstance(args, list):
                raise ProtocolError("工具调用参数无效", "PLUGIN_SCHEMA_INVALID")
            definition = self._tools.get(name)
            if definition is None:
                raise ProtocolError("工具未声明", "PLUGIN_TOOL_NOT_DECLARED")
            extra = tuple(item for item in args if isinstance(item, str))
            if len(extra) != len(args) or len(extra) > 16 or any(len(item) > 256 for item in extra):
                raise ProtocolError("工具参数无效", "PLUGIN_SCHEMA_INVALID")
            return {"process_ref": self._tool_channel.run(name, definition, extra)}
        if request.method == "tools.stop":
            self._keys(request.params, {"process_ref"})
            reference = request.params["process_ref"]
            if not isinstance(reference, str):
                raise ProtocolError("进程标识无效", "PLUGIN_SCHEMA_INVALID")
            return {"stopped": self._tool_channel.stop(reference)}
        raise ProtocolError("此工具方法尚未开放", "PLUGIN_API_METHOD_NOT_FOUND")

    def _compat_service(self, request: RpcRequest) -> dict[str, JsonValue]:
        """
        只接受实例兼容来源登记，按插件已获准的游戏范围准入。

        :param request: 已通过变更检查的请求
        :return: 登记结果
        :raises ProtocolError: 未获准查看游戏或通道缺失时抛出
        """
        self.session.lease()
        if request.method == "compat.read_index":
            from ECL.plugins.runtime.selected_files import read_selected_file

            lease = self.session.lease()
            view = self.settings_view()
            result = read_selected_file(view, request.params)
            self.session.check(lease)
            if self.settings_view()["revision"] != view["revision"]:
                raise ProtocolError("索引选择已经变化", "PLUGIN_REVISION_CONFLICT")
            request.check_deadline()
            return result
        if request.method != "compat.register":
            raise ProtocolError("此兼容方法尚未开放", "PLUGIN_API_METHOD_NOT_FOUND")
        if self._compat_sink is None:
            raise ProtocolError("当前宿主未提供实例兼容", "PLUGIN_API_METHOD_NOT_FOUND")
        definition = CompatSourceDefinition.model_validate(request.params)
        self._compat_sink(definition.source, definition.title, definition.callback_ref)
        return {"registered": True}

    def _crash_service(self, request: RpcRequest) -> dict[str, JsonValue]:
        """
        只接受崩溃分析回调登记，按插件已获准的游戏范围准入。

        :param request: 已通过变更检查的请求
        :return: 登记结果
        :raises ProtocolError: 未获准查看游戏或通道缺失时抛出
        """
        self.session.lease()
        if request.method != "crash.register":
            raise ProtocolError("此崩溃方法尚未开放", "PLUGIN_API_METHOD_NOT_FOUND")
        if self._crash_sink is None:
            raise ProtocolError("当前宿主未提供崩溃分析", "PLUGIN_API_METHOD_NOT_FOUND")
        definition = CrashExtensionDefinition.model_validate(request.params)
        self._crash_sink(definition.callback_ref)
        return {"registered": True}

    def _cross_plugin_service(self, request: RpcRequest) -> dict[str, JsonValue]:
        """
        只开放已导出命令的发现与调用；未提供通道时明确失败。

        :param request: 已通过变更检查的请求
        :return: 发现结果或目标命令返回值
        :raises ProtocolError: 通道缺失、参数无效或目标拒绝时抛出
        """
        self.session.lease()
        if self._cross_plugin is None:
            raise ProtocolError("当前宿主未提供跨插件通道", "PLUGIN_API_METHOD_NOT_FOUND")
        if request.method == "plugins.list":
            self._keys(request.params, set())
            return {"plugins": self._cross_plugin.list_commands()}
        if request.method == "plugins.call":
            self._keys(request.params, {"plugin", "command", "args"})
            target, command, args = request.params["plugin"], request.params["command"], request.params["args"]
            if not isinstance(target, str) or not isinstance(command, str) or not isinstance(args, dict):
                raise ProtocolError("跨插件调用参数无效", "PLUGIN_SCHEMA_INVALID")
            timeout = min(max(0.001, request.deadline - monotonic()), 30.0)
            return {"value": self._cross_plugin.call(target, command, args, timeout)}
        raise ProtocolError("此跨插件方法尚未开放", "PLUGIN_API_METHOD_NOT_FOUND")

    def command_names(self) -> list[str]:
        """
        返回当前运行的命令名称供可信管理页使用。

        :return: 不包含回调实现的名称列表
        """
        with self._lock:
            return [item[1].name for item in self._commands.values()]

    def _panel_service(self, request: RpcRequest) -> dict[str, JsonValue]:
        """
        只分派面板注册、列举与数据拉取，面板动作仍走命令回调通道。
        """
        if request.method == "panels.register":
            return self._register_panels(request.params)
        if request.method == "panels.list":
            self._keys(request.params, set())
            return {"panels": self.panels_view()}
        if request.method == "panels.data":
            return self._panel_data(request)
        raise ProtocolError("此面板方法尚未开放", "PLUGIN_API_METHOD_NOT_FOUND")

    def _register_panels(self, params: dict[str, JsonValue]) -> dict[str, JsonValue]:
        """
        在授权接受点原子登记本运行面板，设置引用与当前 schema 一并核对。
        """
        self._keys(params, {"panels"})
        lease = self.session.lease()
        raw = params["panels"]
        if not isinstance(raw, list) or not 1 <= len(raw) <= 8:
            raise ProtocolError("面板注册数量无效", "PLUGIN_SCHEMA_INVALID")
        definitions = [PanelDefinition.model_validate(item) for item in raw]
        if len({item.key for item in definitions}) != len(definitions):
            raise ProtocolError("面板标识重复", "PLUGIN_SCHEMA_INVALID")
        if any(key not in self._definitions for item in definitions for key in _panel_setting_keys(item.nodes)):
            raise ProtocolError("面板引用了未定义的设置", "PLUGIN_SETTING_NOT_DEFINED")
        references = [uuid4().hex for _ in definitions]

        def register() -> None:
            with self._lock:
                self._ensure_accepting()
                registered = {item[0].key for item in self._panels.values()}
                if any(definition.key in registered for definition in definitions):
                    raise ProtocolError("面板已登记", "PLUGIN_REGISTRATION_CONFLICT")
                for reference, definition in zip(references, definitions, strict=True):
                    self._panels[reference] = (definition, lease)

        self.session.accept(lease, register)
        return {"panel_refs": references}

    def panels_view(self) -> list[dict[str, JsonValue]]:
        """
        返回本运行已登记面板定义，供可信管理页渲染。

        :return: 不含回调标识以外实现细节的面板定义
        :raises ProtocolError: 运行已关闭或授权失效时抛出
        """
        self.session.lease()
        with self._lock:
            return [
                definition.model_dump(mode="json", exclude={"data_callback_ref"})
                for definition, _ in self._panels.values()
            ]

    def _technology_service(self, request: RpcRequest) -> dict[str, JsonValue]:
        """
        只分派关于页技术栈条目的注册与列举，条目为纯展示声明，无回调通道。
        """
        if request.method == "technology.register":
            return self._register_technology_entries(request.params)
        if request.method == "technology.list":
            self._keys(request.params, set())
            return {"entries": self.technology_entries_view()}
        raise ProtocolError("此技术栈方法尚未开放", "PLUGIN_API_METHOD_NOT_FOUND")

    def _register_technology_entries(self, params: dict[str, JsonValue]) -> dict[str, JsonValue]:
        """
        在授权接受点原子登记本运行的技术栈条目，条目键在本运行内唯一。
        """
        self._keys(params, {"entries"})
        lease = self.session.lease()
        raw = params["entries"]
        if not isinstance(raw, list) or not 1 <= len(raw) <= 16:
            raise ProtocolError("技术栈条目注册数量无效", "PLUGIN_SCHEMA_INVALID")
        definitions = [TechnologyEntryDefinition.model_validate(item) for item in raw]
        if len({item.key for item in definitions}) != len(definitions):
            raise ProtocolError("技术栈条目标识重复", "PLUGIN_SCHEMA_INVALID")

        def register() -> None:
            with self._lock:
                self._ensure_accepting()
                registered = {item[0].key for item in self._technology_entries.values()}
                if any(definition.key in registered for definition in definitions):
                    raise ProtocolError("技术栈条目已登记", "PLUGIN_REGISTRATION_CONFLICT")
                for definition in definitions:
                    self._technology_entries[definition.key] = (definition, lease)

        self.session.accept(lease, register)
        return {"registered_count": len(definitions)}

    def technology_entries_view(self) -> list[dict[str, JsonValue]]:
        """
        返回本运行已登记的技术栈条目，供可信管理页聚合渲染。

        :return: 条目定义列表，不含任何回调标识
        :raises ProtocolError: 运行已关闭或授权失效时抛出
        """
        self.session.lease()
        with self._lock:
            return [definition.model_dump(mode="json") for definition, _ in self._technology_entries.values()]

    def _panel_data(self, request: RpcRequest) -> dict[str, JsonValue]:
        """
        按请求拉取面板列表与任务快照，未声明数据回调时返回空结构。
        """
        self._keys(request.params, {"key"})
        lease = self.session.lease()
        key = request.params["key"]
        if not isinstance(key, str):
            raise ProtocolError("面板标识无效", "PLUGIN_SCHEMA_INVALID")
        with self._lock:
            item = next(((item[0], item[1]) for item in self._panels.values() if item[0].key == key), None)
        if item is None:
            raise ProtocolError("面板不属于本运行", "PLUGIN_RESOURCE_NOT_FOUND")
        definition, panel_lease = item
        self.session.check(panel_lease)
        if definition.data_callback_ref is None:
            return {"lists": {}, "tasks": {}}
        timeout = min(max(0.001, request.deadline - monotonic()), 5.0)
        reply = self._invoke_callback({"callback_ref": definition.data_callback_ref, "args": {}}, timeout)
        if reply.get("ok") is not True or not isinstance(reply.get("data"), dict):
            raise ProtocolError("面板数据回调失败", "PLUGIN_COMMAND_FAILED")
        data = PanelData.model_validate(reply["data"].get("value"))
        self.session.check(lease)
        return data.model_dump(mode="json")

    def _ui_service(self, request: RpcRequest) -> dict[str, JsonValue]:
        """
        界面内容（HTML/模板/脚本/样式）原样转交可信界面，不做消毒或数量限制。
        """
        if request.method.startswith("ui.windows."):
            if self.custom_ui is None:
                raise ProtocolError("原生插件窗口不可用", "PLUGIN_UI_ISOLATION_UNAVAILABLE")
            return self.custom_ui.handle(request.method, request.params)
        lease = self.session.lease()
        if self._slot_sink is None:
            raise ProtocolError("当前宿主未提供界面注入", "PLUGIN_API_METHOD_NOT_FOUND")
        if request.method == "ui.register_page":
            from ECL.plugins.runtime.models import VuePageDefinition

            page = VuePageDefinition.model_validate(request.params)
            payload: dict[str, JsonValue] = {"kind": "page", **page.model_dump(mode="json")}
        elif request.method == "ui.register_html":
            definition = HtmlSlotDefinition.model_validate(request.params)
            payload = {"kind": "html", **definition.model_dump(mode="json")}
        elif request.method == "ui.register_vue":
            definition = VueSlotDefinition.model_validate(request.params)
            payload = {"kind": "vue", **definition.model_dump(mode="json")}
        else:
            raise ProtocolError("此界面方法尚未开放", "PLUGIN_API_METHOD_NOT_FOUND")

        def publish() -> None:
            self._ensure_accepting()
            assert self._slot_sink is not None
            self._slot_sink(payload)

        self.session.accept(lease, publish)
        return {"registered": True}

    def _invoke_callback(self, params: dict[str, JsonValue], timeout: float) -> dict[str, JsonValue]:
        """
        回调超时后立即拒绝新宿主调用，由运行监管确认进程树回收。
        """
        try:
            return self._invoke("callbacks.invoke", params, timeout)
        except ProtocolError as exc:
            if exc.error_code in {"PLUGIN_DEADLINE_EXCEEDED", "PLUGIN_PIPE_CLOSED"}:
                self.error_code = (
                    "PLUGIN_CALLBACK_TIMEOUT" if exc.error_code == "PLUGIN_DEADLINE_EXCEEDED" else "PLUGIN_PIPE_CLOSED"
                )
                self._closed.set()
            raise

    def settings_view(self) -> dict[str, JsonValue]:
        """
        返回自身设置的 schema、值及 revision，供可信管理页编辑。

        :return: 当前设置视图
        """
        self.session.lease()
        return self.settings.view(self._settings_identity, self.session.binding.content_digest, self.session.run_id)

    def initialize_settings(self) -> None:
        """
        在宿主已批准启动后登记空定义，使没有设置的插件也有明确空状态。

        插件后续 settings.define 会替换完整集合；只在生命周期成功后发布到磁盘。
        """
        lease = self.session.lease()
        self.settings.define(
            self._settings_identity,
            self.session.binding.content_digest,
            self.session.run_id,
            [],
            self._publish_settings,
            lambda register: self.session.accept(lease, register),
        )

    @property
    def _definitions(self) -> dict[str, SettingDefinition]:
        return self.settings.definitions(
            self._settings_identity, self.session.binding.content_digest, self.session.run_id
        )

    def _settings(self, request: RpcRequest) -> dict[str, JsonValue]:
        method, params = request.method, request.params
        lease = self.session.lease()
        if method == "settings.define":
            self._keys(params, {"definitions"})
            raw = params["definitions"]
            if not isinstance(raw, list) or len(raw) > 64:
                raise ProtocolError("设置定义超过上限", "PLUGIN_SCHEMA_INVALID")
            definitions = [SettingDefinition.model_validate(item) for item in raw]

            def accept_definition(register: Callable[[], None]) -> None:
                def publish() -> None:
                    self._ensure_accepting()
                    register()

                self.session.accept(lease, publish)

            self.settings.define(
                self._settings_identity,
                self.session.binding.content_digest,
                self.session.run_id,
                definitions,
                self._publish_settings,
                accept_definition,
            )
            return {"schema_revision": self.settings_view()["schema_revision"]}
        if method == "settings.get":
            self._keys(params, {"keys"})
            keys = params["keys"]
            if (
                not isinstance(keys, list)
                or len(keys) > 64
                or any(not isinstance(key, str) or key not in self._definitions for key in keys)
            ):
                raise ProtocolError("设置未定义", "PLUGIN_SETTING_NOT_DEFINED")
            view = self.settings_view()
            result = view["values"]
            assert isinstance(result, dict)
            self.session.check(lease)
            return {"values": {key: result[key] for key in keys}, "revision": view["revision"]}
        self._keys(params, {"values", "expected_revision"})
        patch = params["values"]
        if not isinstance(patch, dict) or type(params["expected_revision"]) is not int:
            raise ProtocolError("设置提交无效", "PLUGIN_SCHEMA_INVALID")

        def accept() -> None:
            request.check_deadline()
            self.session.accept(lease, self._ensure_accepting)

        revision = self.settings.update(
            self._settings_identity,
            self.session.binding.content_digest,
            patch,
            params["expected_revision"],
            accept,
            run_id=self.session.run_id,
        )
        return {"revision": revision}

    def _publish_settings(self, values: dict[str, JsonValue], revision: int) -> None:
        self._publish_event("settings.changed", {"values": values, "revision": revision})

    def _publish_event(self, event: str, arguments: dict[str, JsonValue]) -> None:
        """
        只把当前运行自己的事件投递到对应订阅，不暴露全局事件总线。
        """
        with self._lock:
            if self._closed.is_set():
                return
            self._sequence += 1
            payload: dict[str, JsonValue] = {**arguments, "sequence": self._sequence}
            subscriptions = tuple((ref, sub) for ref, sub in self._subscriptions.items() if sub[2] == event)
        for reference, (_, lease, _) in subscriptions:
            try:
                self._events.put_nowait((reference, payload, lease))
            except Full:
                self.error_code = "PLUGIN_RATE_LIMITED"
                self._closed.set()
                get_logger("PluginHostBroker").warning("插件可靠事件队列已满，停止本运行继续接收请求")
                return  # 设置写入已经提交，不能把事件故障误报为写入回滚。

    def _deliver_events(self) -> None:
        while not self._closed.is_set():
            try:
                reference, payload, lease = self._events.get(timeout=0.1)
            except Empty:
                continue
            try:
                with self._lock:
                    subscription = self._subscriptions.get(reference)
                if subscription is None or subscription[1] != lease:
                    continue
                self.session.check(lease)
                reply = self._invoke_callback({"callback_ref": subscription[0], "args": payload}, 5)
                if reply.get("ok") is not True:
                    self.error_code = "PLUGIN_EVENT_DELIVERY_FAILED"
                    self._closed.set()
                    get_logger("PluginHostBroker").warning("插件事件回调失败，停止本运行继续接收请求")
            except (PluginRunError, ProtocolError, OSError):
                get_logger("PluginHostBroker").debug("插件事件未交付，订阅或运行已经失效")

    def _ensure_accepting(self) -> None:
        if self._closed.is_set():
            raise ProtocolError("插件运行已停止接收请求", "PLUGIN_SESSION_EXPIRED")

    def _check_open(self) -> None:
        self._ensure_accepting()
        view = self.session.view()
        if view.error_code:
            raise ProtocolError("插件运行状态不可用", view.error_code)
        if view.run_epoch != self._observed_epoch:
            self.refresh_leases()

    @property
    def is_closed(self) -> bool:
        """
        供运行监管确认通信或可靠事件故障后的拒绝状态。

        :return: 本门面是否已拒绝新请求
        """
        return self._closed.is_set()

    @staticmethod
    def _keys(params: dict[str, JsonValue], expected: set[str]) -> None:
        if set(params) != expected:
            raise ProtocolError("插件请求字段无效", "PLUGIN_SCHEMA_INVALID")

    def close(self) -> None:
        """
        幂等拒绝新调用并清理本运行注册；不宣称已经停止外部 Worker。
        """
        self._closed.set()
        if self._event_hub is not None:
            self._event_hub.unregister(self)
        self.settings.release(self._settings_identity, self.session.run_id)
        for resource in (
            self.custom_ui,
            self.modpacks,
            self.game_catalog,
            self.game_install,
            self.game_launch,
            self.java,
            self.network,
            self.files,
            self.operations,
        ):
            if resource is not None:
                resource.close()
        if self._resources is not None:
            self._resources.clear()
        with self._lock:
            self._commands.clear()
            self._subscriptions.clear()
        if current_thread() is not self._event_thread:
            self._event_thread.join(1)

    def refresh_pending_work(self) -> None:
        """
        监管现有任务、网络和暂存的原始授权及取消信号，并重试真实资源清理。
        """
        if self.custom_ui is not None:
            self.custom_ui.refresh_leases()
        if self.operations is not None:
            self.operations.refresh_leases()
        if self.network is not None:
            self.network.refresh_leases()
        if self.files is not None:
            self.files.refresh_leases()

    def refresh_leases(self) -> None:
        """
        授权版本变化后只保留仍获准的注册，并为自身事件重新建立有效准入。
        """
        self.refresh_pending_work()
        view = self.session.view()
        if view.error_code:
            self.close()
            return
        event_lease = self.session.lease()
        command_lease = self.session.lease()
        with self._lock:
            self._observed_epoch = view.run_epoch
            self._commands = (
                {key: (item[0], item[1], command_lease) for key, item in self._commands.items()}
                if command_lease
                else {}
            )
            self._subscriptions = (
                {key: (value[0], event_lease, value[2]) for key, value in self._subscriptions.items()}
                if event_lease
                else {}
            )
