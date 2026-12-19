# ============================================================
# EuoraCraft Launcher
# ECLTeam © 2026 GPL-3.0 License
# https://github.com/ECLTeam/EuoraCraft-Launcher
#
# 文件作用：Tauri 宿主适配器：封装宿主侧回调与窗口环境访问。
#
# 公开接口：
#   - class Adapter — PyTauri 前端适配器，负责注册 IPC 命令并启动 Tauri 应用。
#       - run() -> None — 启动 Tauri 前端。
# ============================================================

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from typing import Any

from anyio.from_thread import start_blocking_portal
from pydantic import JsonValue, TypeAdapter
from pytaurix import AppHandle, Commands, Manager, RunEvent, RunEventType, builder_factory, context_factory
from pytaurix.plugins.dialog import init as dialog_init
from pytaurix.plugins.window_state import init as window_state_init

from ECL.api import FrontendApi
from ECL.api.registry import command_handlers
from ECL.application import ApplicationContext
from ECL.utils import get_logger
from ECL.watchdog.host import WatchdogSession, heartbeat_interval_seconds

from .frontend_events import subscribe_all_frontend_events


class Adapter:
    """
    PyTauri 前端适配器，负责注册 IPC 命令并启动 Tauri 应用。

    桥接后端事件总线与前端通道，将后端状态变更持久转发到 Tauri 前端。
    """

    # 类级默认：允许测试经 object.__new__ 构造实例时按“未开启远程调试”处理。
    webview_debug_port: int | None = None  # --webview-debug-port 指定的调试端口，None 表示未开启
    _debug_profile_override_active: bool = False
    _start_minimized: bool = False
    _debug_profile_original: str | None = None
    window_surfaces = frozenset({"solid", "translucent"})

    def __init__(self, context: ApplicationContext, watchdog: WatchdogSession | None = None) -> None:
        launcher = context.state
        self.context = context
        self.watchdog = watchdog  # 看门狗会话；None 表示本次运行未启用
        self.logger = get_logger("Adapter")
        self.commands = Commands()
        self.events = context.events
        self.resource_path: Path = launcher.resource_path  # 前端等只读资源目录
        self.config: dict[str, Any] = launcher.config  # 配置
        self._active_window_chrome = "custom"
        self.launcher_version: str = launcher.launcher_version  # 启动器版本
        self.frontend_api_instance = FrontendApi(context)
        options = context.state.launch_options
        self.webview_debug_port = options.webview_debug_port if options is not None else None
        self._start_minimized = options.start_minimized if options is not None else False

    def run(self) -> None:
        """
        启动 Tauri 前端。
        """
        self.logger.info("正在初始化前端界面")
        self._register_commands()
        self._register_events()
        tauri_config = self._build_config()
        self.context.state.active_window_chrome = self._active_window_chrome
        with start_blocking_portal("asyncio") as portal:  # 允许异步方法
            heartbeat_future = None
            if self.watchdog is not None:
                # 心跳必须由事件循环侧发出：循环停转时协程随之冻结，心跳停止后看门狗才会触发。
                heartbeat_future = portal.start_task_soon(self._heartbeat_loop)
            portal.call(self.context.game.bind_plugin_launch_loop)
            self.logger.debug("正在创建 Tauri 窗口")
            context = context_factory(self.resource_path, tauri_config=tauri_config)
            self.logger.debug("Tauri 窗口已创建")
            self.logger.debug("正在构建 Tauri 应用")
            try:
                app = builder_factory().build(
                    context=context,
                    invoke_handler=self.commands.generate_handler(portal),
                    plugins=[
                        dialog_init(),
                        # 窗口几何跨会话记忆由原生插件在创建与关闭时机自动恢复和落盘，
                        # 仅记忆尺寸、位置与最大化状态；需要构建期启用 plugin-window-state。
                        window_state_init(flags=("size", "position", "maximized")),
                    ],
                    protocols=[
                        self.frontend_api_instance.image_protocol.protocol(),
                        self.frontend_api_instance.media_protocol.protocol(),
                    ],
                    setup=self._setup_plugin_windows,
                )
            except BaseException:
                self._restore_debug_profile()
                raise
            self.logger.info("前端界面初始化完成")
            self.logger.info("Tauri 主循环已启动，正在等待前端就绪")
            self._startup_focus_attempted = False
            try:
                app.run_return(self._handle_run_event)
            finally:
                self.context.game.begin_shutdown()
                self._restore_debug_profile()
                if heartbeat_future is not None:
                    # portal 正常退出路径不取消残余任务，心跳协程必须在这里主动结束，
                    # 否则退出会卡在等待永不结束的常驻协程上。
                    heartbeat_future.cancel()
        self.logger.info("前端已退出")

    def _handle_run_event(self, app_handle: AppHandle, event: RunEventType) -> None:
        """
        通知游戏服务开始退出，再由原有异步执行方完成取消和进程清理。

        :param app_handle: 当前桌面应用句柄
        :param event: 原生应用事件，只有实际退出时才取消待启动任务
        """
        if isinstance(event, RunEvent.Exit):
            self.context.game.begin_shutdown()
            return
        self._focus_main_window_on_ready(app_handle, event)

    async def _heartbeat_loop(self) -> None:
        """
        在 portal 事件循环上持续上报存活信号，直到前端退出时被主动取消。
        """
        try:
            while True:
                self.watchdog.notify_alive()
                await asyncio.sleep(heartbeat_interval_seconds)
        except asyncio.CancelledError:
            return

    def _setup_plugin_windows(self, app_handle: AppHandle) -> None:
        """
        把真实原生宿主绑定到应用既有的第三方运行服务。
        """
        worker_service = self.context.plugins.worker_service
        if worker_service is not None:
            worker_service.bind_window_app(app_handle)

    def _restore_debug_profile(self) -> None:
        """
        主窗口创建后恢复临时环境，失败退出时也不覆盖后续窗口的独立目录。
        """
        if not self._debug_profile_override_active:
            return
        if self._debug_profile_original is None:
            os.environ.pop("WEBVIEW2_USER_DATA_FOLDER", None)
        else:
            os.environ["WEBVIEW2_USER_DATA_FOLDER"] = self._debug_profile_original
        self._debug_profile_override_active = False

    def _focus_main_window_on_ready(self, app_handle: AppHandle, event: RunEventType) -> None:
        """
        在宿主首次就绪时请求主窗口焦点。

        只尝试一次，避免后续事件或前端刷新抢走用户已经切换到其他程序的焦点。
        系统可能拒绝前台激活；失败时记录原因，但不阻断启动器运行。

        :param app_handle: 当前 Tauri 应用句柄
        :param event: 宿主主循环事件
        """
        if self._startup_focus_attempted or not isinstance(event, RunEvent.Ready):
            return
        self._startup_focus_attempted = True
        self._restore_debug_profile()
        try:
            main_window = Manager.get_webview_window(app_handle, "main")
            if main_window is None:
                self.logger.warning("启动时未找到主窗口，无法请求焦点")
                return
            if self._start_minimized:
                main_window.minimize()
            else:
                main_window.set_focus()
        except (OSError, RuntimeError):
            self.logger.exception("启动时请求主窗口焦点失败")

    def _build_config(self) -> dict[str, Any]:
        """
        根据启动配置生成主窗口参数，并记录本次运行的有效窗口模式。

        系统边缘模式仅在 Windows 生效；其他平台按纯自绘创建窗口，避免改变
        原有的插件窗口及跨平台外观。命令行要求开启 WebView2 远程调试时，
        额外为主窗口写入浏览器标志，其余字段与发布运行保持一致。

        :return: 传给 Tauri 的应用配置
        """
        tauri_config = self.config.get("tauri", {})
        ui_config = self.config.get("ui")
        theme_config = ui_config.get("theme") if isinstance(ui_config, dict) else None
        preferred_chrome = theme_config.get("window_chrome") if isinstance(theme_config, dict) else None
        preferred_surface = theme_config.get("window_surface") if isinstance(theme_config, dict) else None
        window_surface = preferred_surface if preferred_surface in self.window_surfaces else "solid"
        if window_surface != "solid":
            # 透明表面要求自绘边缘：系统边缘会带来不透明底色，使 CSS 半透明失效。
            self._active_window_chrome = "custom"
        elif preferred_chrome == "native":
            self._active_window_chrome = "native"
        elif preferred_chrome == "system_shadow" and sys.platform == "win32":
            self._active_window_chrome = "system_shadow"
        else:
            self._active_window_chrome = "custom"
        is_native_chrome = self._active_window_chrome == "native"
        has_system_edge = self._active_window_chrome in {"system_shadow", "native"}
        window_config: dict[str, Any] = {
            "decorations": is_native_chrome,
            "transparent": not has_system_edge,
            "shadow": has_system_edge,
            "title": tauri_config.get("title", "EuoraCraft Launcher"),
            "width": tauri_config.get("width", 900),
            "height": tauri_config.get("height", 600),
            "minWidth": 960,  # 真神奇，这玩意会在启用窗口边缘阴影的情况下多出几个px
            "minHeight": 600,
            "visible": True,
            "focus": not self._start_minimized,
        }
        self._apply_webview_debug_options(window_config)
        return {
            "version": self.launcher_version,
            "build": {"frontendDist": tauri_config.get("frontenddist", "frontend/dist")},
            "app": {"windows": [window_config]},
        }

    def _apply_webview_debug_options(self, window_config: dict[str, Any]) -> None:
        """
        按 --webview-debug-port 为主窗口开启 WebView2 远程调试。

        浏览器标志只能经窗口配置下发：提升权限的宿主应用会忽略
        ``WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS`` 环境变量，而代码设置的标志
        不受此限制。未指定端口时不修改窗口配置，保证发布运行与既有行为一致。

        WebView2 的浏览器进程按用户数据目录复用：同一目录已有实例占用时，
        新进程会附着到旧浏览器并忽略本次标志，端口因此不会监听。调试运行
        固定使用独立目录，让标志真正生效，不影响正常运行的会话数据。

        :param window_config: 待提交给 Tauri 的主窗口配置
        """
        if self.webview_debug_port is None:
            return
        window_config["additionalBrowserArgs"] = f"--remote-debugging-port={self.webview_debug_port}"
        data_path = getattr(getattr(self, "context", None), "state", None)
        data_path = getattr(data_path, "data_path", None)
        if data_path is not None:
            if not self._debug_profile_override_active:
                self._debug_profile_original = os.environ.get("WEBVIEW2_USER_DATA_FOLDER")
            os.environ["WEBVIEW2_USER_DATA_FOLDER"] = str(data_path / "webview-debug")
            self._debug_profile_override_active = True
        self.logger.warning("已开启 WebView2 远程调试：端口：%s；仅供开发期调试使用", self.webview_debug_port)

    def _register_commands(self) -> None:
        # 将后端命令处理器注册为 Tauri 的 IPC 命令。
        api = self.frontend_api_instance
        logger = getattr(self, "logger", get_logger("Adapter"))
        handlers = command_handlers(api)
        for name, handler in handlers.items():
            self.commands.command(name)(handler)
        logger.debug("IPC 命令注册完成：数量：%d", len(handlers))

    def _register_events(self) -> None:
        # 复用共享事件桥完成「后端事件 → 前端事件」的纯转换，仅保留含副作用的订阅。
        api = self.frontend_api_instance
        bus = self.events
        logger = getattr(self, "logger", get_logger("Adapter"))
        logger.debug("正在注册后端到前端的事件转发")

        subscribe_all_frontend_events(
            bus,
            api.emit_to_frontend,
            config_snapshot=lambda: TypeAdapter(dict[str, JsonValue]).validate_python(api._get_effective_config()),
        )

        # 严重错误需要保留待确认的内存副本，供前端轮询补录；窗口侧副作用只在这些订阅里处理。
        bus.subscribe("launcher:error", api.emit_error_to_frontend)
        bus.subscribe(
            "accounts:microsoft_login_status",
            lambda data: api.focus_window() if data.get("focus") else None,
        )
        # 单实例互斥：后续启动进程发来的置前请求经事件总线转为主窗口激活。
        bus.subscribe(
            "launcher:focus_request",
            lambda _payload: api.focus_window(),
        )
        bus.subscribe(
            "plugin:disabled",
            lambda plugin: api.close_plugin_windows(plugin.name),
        )
        bus.subscribe(
            "plugin:unloaded",
            lambda name: api.close_plugin_windows(name),
        )
        logger.debug("后端到前端的事件转发注册完成")
