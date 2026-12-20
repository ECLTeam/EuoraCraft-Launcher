# ============================================================
# EuoraCraft Launcher
# ECLTeam © 2026 GPL-3.0 License
# https://github.com/ECLTeam/EuoraCraft-Launcher
#
# 文件作用：游戏服务内部共享基类。
#
# 公开接口：
#   - GameServiceError / VersionScanError — 重导出游戏服务领域异常。
#   - ApiClientFactory / DownloaderFactory / CommandBuilder — 共享的 Core 构造及启动回调类型。
#   - SearchFactory / JavaScannerFactory / ModSourceProvider / IsolationPolicyProvider — 扫描与配置提供器类型。
# ============================================================

from __future__ import annotations

import asyncio
import re
from collections import deque
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from subprocess import Popen
from tempfile import gettempdir
from threading import Event, RLock, Thread
from typing import TYPE_CHECKING, Any

from pydantic import JsonValue

from ECL.java import JavaManager, RuntimeLease
from ECL.minecraft.game import (
    ApiUrlConfig,
    BaseApiClient,
    BmclApiUrl,
    Downloader,
    FilesChecker,
    GetGames,
    InstancesManager,
    JavaScanner,
    LaunchConfig,
    LoaderInstaller,
    SearchMinecraft,
    build_minecraft_cmd,
)
from ECL.minecraft.services.account import AccountManager, AuthlibInjector
from ECL.plugins.crash_extensions import CrashAnalysisExtensionRegistry
from ECL.plugins.instance_compat import InstanceCompatibilityRegistry
from ECL.plugins.launch_hooks import LaunchHookRegistry
from ECL.services.operations import OperationManager, OperationOrigin
from ECL.utils import EventBus, GameServiceError, VersionScanError, get_logger  # noqa: F401  # re-export
from ECL.utils.instance_reading import DirectoryIdentity
from ECL.utils.operation_logging import OperationTrace

from .download_sources import PreferredApiClient, alternate_source
from .instance_compat import InstanceCompatibilityReader
from .instance_profiles import InstanceProfileStore
from .mcmod import McmodTranslator
from .mod_sources import ModSourceAware, ModSourceRequestPolicy
from .modpack_preparation import ModpackPreparationService
from .resource_metadata import ResourceMetadataCache
from .resource_search import ResourceSearchService
from .version_stats import VersionStatsStore

if TYPE_CHECKING:
    from .crash.analyzer import CrashAnalyzer
    from .crash.capture import CrashCapture
    from .install_targets import InstallReservation
    from .plugin_games import PluginInstallTarget
    from .schematics import SchematicSession

ApiClientFactory = Callable[[ApiUrlConfig], BaseApiClient]
DownloaderFactory = Callable[..., Downloader]
ModSourceProvider = Callable[[], str]
CommandBuilder = Callable[[LaunchConfig], str]
SearchFactory = Callable[[Path], Any]
JavaScannerFactory = Callable[..., JavaScanner]
IsolationPolicyProvider = Callable[[], str | None]


@dataclass
class _CoreContext:
    api_client: BaseApiClient
    files_checker: FilesChecker
    games: GetGames


@dataclass
class _RunningGame:
    # 保存一次游戏运行在当前启动器会话中的内存态元数据。

    token: str
    version_id: str
    loader: str
    version_type: str
    game_path: Path
    game_directory: Path
    started_at: float
    started_wall_time: float
    java_lease: RuntimeLease | None = None
    instance_id: str | None = None
    pending: bool = True
    exited: bool = False
    exit_code: int | None = None
    stopping: bool = False
    startup_complete: bool = False
    crash_analysis_disabled: bool = False
    output_lines: deque[str] = field(default_factory=lambda: deque(maxlen=500))
    trace: OperationTrace | None = None
    origin: OperationOrigin | None = None
    process: Popen[str] | None = None


class _GameState(ModSourceAware):
    # 保存游戏目录、安装、启动协调器共享的运行状态与资源。

    ecl_json_name = "ecl.json"

    @staticmethod
    def _declared_required_java(documents: tuple[dict[str, JsonValue], ...]) -> int | None:
        """
        按实例声明到父声明的顺序读取第一个有效的 Java 主版本。
        """
        for document in documents:
            java_version = document.get("javaVersion")
            major = java_version.get("majorVersion") if isinstance(java_version, dict) else None
            if isinstance(major, int) and not isinstance(major, bool) and major > 0:
                return major
        return None

    @staticmethod
    def _fallback_required_java(game_version: object) -> int | None:
        """
        版本声明缺少运行时时，按 Minecraft 基础版本推断最低 Java 主版本。
        """
        match = re.match(r"^(\d+)(?:\.(\d+))?(?:\.(\d+))?", str(game_version or "").strip())
        if match is None:
            return None
        version = tuple(int(part or 0) for part in match.groups())
        if version[0] >= 26:
            return 25
        if version[0] != 1:
            return None
        if version >= (1, 20, 5):
            return 21
        if version >= (1, 18, 0):
            return 17
        if version >= (1, 17, 0):
            return 16
        if version >= (1, 7, 10):
            return 8
        return None

    def __init__(
        self,
        accounts: AccountManager,
        *,
        search_factory: SearchFactory = SearchMinecraft,
        instances_manager: InstancesManager | None = None,
        api_client_factory: ApiClientFactory = BaseApiClient,
        downloader_factory: DownloaderFactory = Downloader,
        command_builder: CommandBuilder = build_minecraft_cmd,
        java_scanner_factory: JavaScannerFactory = JavaScanner,
        data_path: Path | str | None = None,
        resource_path: Path | str | None = None,
        curseforge_api_key: str | None = None,
        authlib_injector: AuthlibInjector | None = None,
        enable_version_watcher: bool | None = None,
        version_watch_interval: float = 0.75,
        version_watch_debounce: float = 0.75,
        event_bus: EventBus | None = None,
        isolation_policy_provider: IsolationPolicyProvider | None = None,
        operations: OperationManager | None = None,
        java_manager: JavaManager | None = None,
        mod_source_provider: ModSourceProvider | None = None,
        game_download_source_provider: Callable[[], str] | None = None,
        game_locale_provider: Callable[[], str | None] | None = None,
    ):
        """
        创建游戏服务共用的状态，并接收可替换的 Core 实现。

        :param accounts: 提供当前启动凭据的账户服务
        :param search_factory: Minecraft 本地版本扫描器工厂
        :param instances_manager: 负责启动、跟踪和关闭游戏进程的管理器
        :param api_client_factory: Game API 客户端工厂
        :param downloader_factory: 下载任务工厂
        :param command_builder: 启动命令构建函数
        :param java_scanner_factory: Java 运行时扫描器工厂
        :param data_path: 用于缓存和 Authlib Injector 的数据目录
        :param resource_path: 打包资源或源码资源所在目录，用于定位 MC百科译名数据
        :param curseforge_api_key: CurseForge API Key，用于在线资源搜索
        :param authlib_injector: 可选的外置登录组件管理器
        :param enable_version_watcher: 是否启用本地版本目录监听
        :param version_watch_interval: 目录监听轮询间隔，单位为秒
        :param version_watch_debounce: 版本变化事件的防抖时间，单位为秒
        :param event_bus: 当前应用使用的事件总线
        :param isolation_policy_provider: 读取全局实例隔离策略的延迟提供器
        :param mod_source_provider: 读取当前模组源的延迟提供器；缺省时固定为官方源
        :param game_download_source_provider: 插件游戏操作使用的宿主有效下载源
        :param game_locale_provider: 插件启动沿用的宿主界面语言
        """
        self.logger = get_logger("GameService")
        self.events = event_bus or EventBus()
        self._isolation_policy_provider = isolation_policy_provider
        self._mod_sources = ModSourceRequestPolicy(mod_source_provider or (lambda: "official"), self.logger)
        self._game_download_source_provider = game_download_source_provider or (lambda: "official")
        self._game_locale_provider = game_locale_provider or (lambda: None)
        self.accounts = accounts
        self._search_factory = search_factory
        self.instances = instances_manager or InstancesManager()
        self._api_client_factory = api_client_factory
        self._downloader_factory = downloader_factory
        self._command_builder = command_builder
        self._java_scanner_factory = java_scanner_factory
        self.java_manager: JavaManager | None = java_manager
        self._data_path = (
            Path(data_path).resolve(strict=False)
            if data_path
            else (Path(gettempdir()) / "EuoraCraft-Launcher").resolve(strict=False)
        )
        self._mcmod = McmodTranslator(Path(resource_path) / "resources" / "mcmod_data.json" if resource_path else None)
        self._resource_search: ResourceSearchService = ResourceSearchService()
        self._resource_metadata: ResourceMetadataCache = ResourceMetadataCache()
        self._curseforge_api_key = curseforge_api_key
        self._java_cache_file = self._data_path / "runtime" / "java_cache.json" if data_path else None
        self.authlib_injector = authlib_injector or (AuthlibInjector(data_path) if data_path else None)
        # 按需创建并复用 Java 和 Core 对象，避免每次查询都重新连接网络。
        self._java_runtimes: list[Any] = []
        self._contexts: dict[tuple[str, str], _CoreContext] = {}
        # 下载器和 asyncio 任务必须持有强引用，关闭服务时才能可靠停止或取消。
        self._active_downloads: dict[str, Downloader] = {}
        self._install_tasks: dict[str, asyncio.Task[None]] = {}
        self._install_reservations: dict[tuple[DirectoryIdentity, str], InstallReservation] = {}
        self._plugin_install_targets: dict[tuple[DirectoryIdentity, str], PluginInstallTarget] = {}
        # 已启动进程由 InstancesManager 拥有；这里只保存当前会话的展示与统计元数据。
        self._running_games: dict[str, _RunningGame] = {}
        self._plugin_game_runs: dict[str, _RunningGame] = {}
        self._version_stats = VersionStatsStore()
        self.instance_compatibility = InstanceCompatibilityRegistry()
        self.launch_hooks = LaunchHookRegistry()
        self.crash_extensions = CrashAnalysisExtensionRegistry()
        self._instance_profiles = InstanceProfileStore(
            self._data_path,
            self._version_stats,
            compatibility_reader=InstanceCompatibilityReader(self.instance_compatibility),
            on_changed=self._notify_profile_changed,
        )
        self._owns_operations = operations is None
        self._application_operations = operations or OperationManager(self.events)
        self._modpack_preparations = ModpackPreparationService()
        self._export_output_paths: set[Path] = set()
        self._server_status_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._server_status_lock = RLock()
        self._schematic_sessions: dict[str, SchematicSession] = {}
        from .crash.analyzer import CrashAnalyzer
        from .crash.capture import CrashCapture

        self._crash_analyzer: CrashAnalyzer = CrashAnalyzer(self._data_path, extensions=self.crash_extensions)
        self._crash_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ECL-CrashAnalyzer")
        self._crash_capture: CrashCapture = CrashCapture(self._crash_analyzer, self.events, self._crash_executor)
        self._closing = False
        self._launch_cancel_event: Event | None = None
        self._launch_origin: OperationOrigin | None = None
        self._plugin_launch_loop: asyncio.AbstractEventLoop | None = None
        # 版本目录监听状态由唯一后台线程使用，所有共享容器仍受同一把锁保护。
        self._version_scan_cache: dict[str, list[dict[str, Any]]] = {}
        self._version_watch_paths: dict[str, Path] = {}
        self._version_watch_compatibility_options: dict[str, dict[str, Any]] = {}
        self._version_watch_snapshots: dict[str, tuple[tuple[str, int, int], ...]] = {}
        self._version_watch_pending: dict[str, float] = {}
        self._version_watcher_enabled = (
            data_path is not None if enable_version_watcher is None else enable_version_watcher
        )
        self._version_watch_interval = max(0.1, float(version_watch_interval))
        self._version_watch_debounce = max(0.0, float(version_watch_debounce))
        self._version_watch_stop = Event()
        self._version_watch_thread: Thread | None = None
        self._lock = RLock()
        self.logger.debug(
            "游戏服务状态已创建：Java缓存：%s；版本目录监听：%s",
            ("是" if self._java_cache_file else "否"),
            ("是" if self._version_watcher_enabled else "否"),
        )

    @staticmethod
    def _normalize_source(source: Any) -> str:
        normalized = str(source or "official").strip().casefold()
        if normalized not in {"official", "bmclapi"}:
            raise GameServiceError("未知的下载源", "INVALID_DOWNLOAD_SOURCE")
        return normalized

    @staticmethod
    def _normalize_game_path(value: Any) -> Path:
        if not isinstance(value, (str, Path)) or not str(value).strip():
            raise GameServiceError("未设置 Minecraft 游戏目录", "GAME_PATH_REQUIRED")
        path = Path(str(value).strip()).expanduser()
        if path.name.casefold() == "versions":
            path = path.parent
        return path.resolve(strict=False)

    @staticmethod
    def _normalize_version_name(value: Any, field_name: str = "实例名称") -> str:
        if not isinstance(value, str) or not value.strip():
            raise GameServiceError(f"{field_name}不能为空", "INVALID_VERSION_NAME")
        name = value.strip()
        if name in {".", ".."} or Path(name).name != name or any(character in name for character in ("/", "\\", "\0")):
            raise GameServiceError(f"{field_name}格式无效", "INVALID_VERSION_NAME")
        return name

    @staticmethod
    def _normalize_positive_int(value: Any, default: int, minimum: int, maximum: int, field_name: str) -> int:
        if value in (None, ""):
            return default
        try:
            normalized = int(value)
        except (TypeError, ValueError) as exc:
            raise GameServiceError(f"{field_name}必须是整数", "INVALID_GAME_OPTION") from exc
        if not minimum <= normalized <= maximum:
            raise GameServiceError(
                f"{field_name}必须在 {minimum} 到 {maximum} 之间",
                "INVALID_GAME_OPTION",
            )
        return normalized

    @staticmethod
    def _normalize_string_list(value: Any, field_name: str) -> list[str]:
        if value in (None, ""):
            return []
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            raise GameServiceError(f"{field_name}必须是字符串数组", "INVALID_GAME_OPTION")
        return [item.strip() for item in value if item.strip()]

    # 支持的进程优先级白名单；非法值回退到 normal。
    process_priorities = frozenset({"idle", "below_normal", "normal", "above_normal", "high"})

    @classmethod
    def _normalize_process_priority(cls, value: Any) -> str:
        normalized = str(value or "normal").strip().casefold()
        return normalized if normalized in cls.process_priorities else "normal"

    @staticmethod
    def _api_config(source: str) -> ApiUrlConfig:
        return BmclApiUrl() if source == "bmclapi" else ApiUrlConfig()

    def _context(self, game_path: Any, source: Any = "official") -> _CoreContext:
        """
        复用经实际路径解析的根目录核心，来源与目录身份共同确定缓存。

        创建与查询由服务锁保护；路径解析保留大小写敏感目录的区别，
        不以 Windows 常规大小写行为推断其他目录相同。
        """
        path = self._normalize_game_path(game_path)
        normalized_source = self._normalize_source(source)
        key = (str(path), normalized_source)
        with self._lock:
            existing = self._contexts.get(key)
            if existing is not None:
                self.logger.debug("复用游戏核心；下载源：%s", "BMCLAPI" if normalized_source == "bmclapi" else "官方")
                return existing

            preferred_client = self._api_client_factory(self._api_config(normalized_source))
            try:
                alternate_client = self._api_client_factory(self._api_config(alternate_source(normalized_source)))
            except Exception:
                preferred_client.close()
                raise
            api_client = PreferredApiClient(preferred_client, alternate_client, normalized_source, self.logger)
            try:
                files_checker = FilesChecker(api_client)
                loader_installer = LoaderInstaller(
                    files_checker,
                    self.instances,
                    path,
                    log_callback=lambda message: self.logger.info("%s", message),
                )
                context = _CoreContext(
                    api_client=api_client,
                    files_checker=files_checker,
                    games=GetGames(files_checker, loader_installer, path),
                )
            except Exception:
                api_client.close()
                raise
            self._contexts[key] = context
            self.logger.debug("创建游戏核心；下载源：%s", "BMCLAPI" if normalized_source == "bmclapi" else "官方")
            return context

    def _query_context(self, source: Any = "official") -> _CoreContext:
        # GetGames 的查询方法仍要求 game_path；查询阶段使用一个不会写入的占位路径。
        return self._context(Path.cwd() / ".minecraft", source)

    def _fallback_download_entries(
        self,
        game_path: Path,
        version_name: str,
        source: str,
        failed_entries: set[tuple[str, str]],
        local_failed_paths: set[str] | None = None,
    ) -> list[tuple[str, str]]:
        """
        为失败文件查找备用源地址，仅返回目标路径匹配且 URL 不同的条目。

        用备用 Core 检查器重新生成地址，而不是对任意第三方 URL 做字符串替换。
        备用目录不可用时保留原始失败结果，由调用方报告错误。
        """
        eligible_entries = {
            (url, file_path) for url, file_path in failed_entries if file_path not in (local_failed_paths or set())
        }
        if not eligible_entries:
            return []
        alternate = alternate_source(source)
        try:
            candidates = self._context(game_path, alternate).files_checker.check_files(game_path, version_name)
        except Exception as exc:
            self.logger.warning("无法从 %s 获取失败文件的备用地址: %s", alternate, exc)
            return []
        url_by_path = {Path(file_path).resolve(strict=False): url for url, file_path in candidates}
        fallback_entries = [
            (url_by_path[Path(file_path).resolve(strict=False)], file_path)
            for original_url, file_path in eligible_entries
            if Path(file_path).resolve(strict=False) in url_by_path
            and url_by_path[Path(file_path).resolve(strict=False)] != original_url
        ]
        if fallback_entries:
            self.logger.warning("%s 下载失败，尝试从 %s 补全 %d 个文件", source, alternate, len(fallback_entries))
        return fallback_entries

    @staticmethod
    def _run_downloader_blocking(downloader: Downloader, loop: asyncio.AbstractEventLoop | None) -> None:
        """
        在调用线程内同步等待一次下载器运行完成。

        :param downloader: 待运行的下载器
        :param loop: 传入现有事件循环时，在该循环中执行下载任务（下载器内部
            状态与测试替身可能绑定在主循环上）；否则在当前线程新建事件循环执行。
        """
        if loop is not None and not loop.is_closed():
            asyncio.run_coroutine_threadsafe(downloader.run(), loop).result()
        else:
            asyncio.run(downloader.run())

    @staticmethod
    def _watch_downloader_cancel(cancel_event: Event, finished: Event, downloader: Downloader) -> None:
        """
        轮询等待取消或完成，取消时立刻停止下载器使阻塞中的下载尽快退出。

        供没有任务取消机制的同步工作线程使用；``finished`` 置位后线程必然退出。
        """
        while not finished.wait(timeout=0.2):
            if cancel_event.is_set():
                downloader.stop()
                return

    def authlib_login_config(self) -> dict[str, bool]:
        """
        检查 authlib-injector 是否可用；不可用时前端应禁用外置登录。
        """
        available = False
        if self.authlib_injector is not None:
            try:
                self.authlib_injector.ensure()
                available = True
            except Exception:
                self.logger.warning("authlib-injector 不可用，外置登录将被禁用")
        return {"available": available}

    def begin_shutdown(self) -> None:
        """
        拒绝新的启动请求，并向仍在准备的用户启动发送取消信号。

        桌面退出时先调用此方法，再等待启动任务收尾。已移交的游戏继续运行，
        插件启动的撤销和清理由插件任务执行方负责。
        """
        with self._lock:
            if self._closing:
                return
            self._closing = True
            if self._launch_cancel_event is None or self._launch_origin is not None:
                return
            self._launch_cancel_event.set()
            downloader = self._active_downloads.get("__launch__")
        if downloader is not None:
            try:
                downloader.stop()
            except RuntimeError:
                self.logger.exception("退出时停止游戏启动下载失败")

    def close(self) -> None:
        """
        取消后台任务并释放服务资源，保留已启动的游戏实例。
        """
        self.begin_shutdown()
        self._version_watch_stop.set()
        self._crash_capture.close()
        self._modpack_preparations.close()
        self._resource_search.close()
        self._resource_metadata.close()
        with self._lock:
            running_tokens = [token for token, run in self._running_games.items() if not run.pending]
        for token in running_tokens:
            self._finalize_instance_run(token, action="launcher_closed")
        with self._lock:
            downloads = list(self._active_downloads.values())
            install_tasks = list(self._install_tasks.values())
            contexts = list(self._contexts.values())
            version_watch_thread = self._version_watch_thread
            self._version_watch_thread = None
            self._version_scan_cache.clear()
            self._version_watch_paths.clear()
            self._version_watch_compatibility_options.clear()
            self._version_watch_snapshots.clear()
            self._version_watch_pending.clear()
            self._active_downloads.clear()
            self._install_tasks.clear()
            self._contexts.clear()
            self._schematic_sessions.clear()
        self.logger.debug(
            "正在关闭游戏服务：下载任务数：%d；安装任务数：%d；核心实例数：%d",
            len(downloads),
            len(install_tasks),
            len(contexts),
        )
        if version_watch_thread is not None and version_watch_thread.is_alive():
            version_watch_thread.join(timeout=self._version_watch_interval + 0.5)
        for downloader in downloads:
            try:
                downloader.stop()
            except Exception:
                self.logger.exception("停止下载任务失败")
        for task in install_tasks:
            if task.done():
                continue
            loop = task.get_loop()
            if loop.is_running():
                loop.call_soon_threadsafe(task.cancel)
            else:
                task.cancel()
        for context in contexts:
            try:
                context.api_client.close()
            except Exception:
                self.logger.exception("关闭游戏 API 客户端失败")
        self._crash_executor.shutdown(wait=True, cancel_futures=True)
        if self._owns_operations:
            self._application_operations.close()
        self._close_instance_profiles()
        self._crash_analyzer.close()
        if self.authlib_injector is not None:
            self.authlib_injector.close()
        self.logger.debug("游戏服务已关闭")
