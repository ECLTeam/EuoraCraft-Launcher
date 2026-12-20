# ============================================================
# EuoraCraft Launcher
# ECLTeam © 2026 GPL-3.0 License
# https://github.com/ECLTeam/EuoraCraft-Launcher
#
# 文件作用：启动本地 Vite 与桌面宿主，并管理本次联调的子进程。
#
# 公开接口：
#   - main() -> int
# ============================================================

from __future__ import annotations

import argparse
import json
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

_startup_timeout_seconds = 60.0
_shutdown_timeout_seconds = 5.0
_poll_interval_seconds = 0.1


class _DevelopmentLaunchError(RuntimeError):
    pass


def _start_process(command: list[str], working_directory: Path, *, pipe_input: bool = False) -> subprocess.Popen[bytes]:
    """
    创建独立的子进程组，让终端中断先由联调入口处理。

    Windows 上可以单独向桌面组发送退出信号，POSIX 上也不会由终端将同一次中断广播给子进程。
    """
    is_windows = sys.platform == "win32"
    return subprocess.Popen(
        command,
        cwd=working_directory,
        stdin=subprocess.PIPE if pipe_input else None,
        creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if is_windows else 0,
        start_new_session=not is_windows,
    )


def _wait_for_frontend(frontend: subprocess.Popen[bytes], ready_path: Path) -> int:
    """
    等待 Vite 原子发布实际监听端口。

    启动失败、超时和无效端口均由调用方处理，桌面宿主要在确认端口后才能启动。
    """
    deadline = time.monotonic() + _startup_timeout_seconds
    while time.monotonic() < deadline:
        exit_code = frontend.poll()
        if exit_code is not None:
            raise _DevelopmentLaunchError(f"前端尚未就绪便已退出（退出码 {exit_code}）")
        try:
            port = json.loads(ready_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            time.sleep(_poll_interval_seconds)
            continue
        except (ValueError, OSError) as error:
            raise _DevelopmentLaunchError("无法读取 Vite 的实际监听端口") from error
        if type(port) is not int or not 1 <= port <= 65535:
            raise _DevelopmentLaunchError("Vite 返回了无效的监听端口")
        return port
    raise _DevelopmentLaunchError(f"等待 Vite 启动超时（{_startup_timeout_seconds:g} 秒）")


def _stop_desktop(desktop: subprocess.Popen[bytes]) -> None:
    """
    向本次启动的桌面进程请求退出，并在限时等待后结束仍在运行的进程。

    Windows 控制台可向新进程组发送中断；支持无共享控制台时直接终止该子进程。
    """
    if desktop.poll() is not None:
        return
    try:
        desktop.send_signal(signal.CTRL_BREAK_EVENT if sys.platform == "win32" else signal.SIGINT)
    except OSError:
        desktop.terminate()
    try:
        desktop.wait(timeout=_shutdown_timeout_seconds)
    except subprocess.TimeoutExpired:
        desktop.kill()
        desktop.wait(timeout=_shutdown_timeout_seconds)


def _run_development(root_path: Path, data_path: Path, node_path: str) -> int:
    """
    等待前端就绪，启动桌面，并在返回前回收进程和本次运行的临时文件。

    前端的标准输入管道由本函数持有，关闭管道会通知 Vite 停止监听。
    """
    frontend_path = root_path / "frontend"
    with tempfile.TemporaryDirectory(prefix="ecl-dev-") as runtime_directory:
        ready_path = Path(runtime_directory) / "port.json"
        frontend = _start_process(
            [node_path, str(root_path / "tools" / "dev-vite.mjs"), str(ready_path)], frontend_path, pipe_input=True
        )
        assert frontend.stdin is not None
        try:
            port = _wait_for_frontend(frontend, ready_path)
            frontend_url = f"http://127.0.0.1:{port}/"
            print(f"正在打开桌面开发窗口，前端地址为 {frontend_url}", flush=True)
            desktop = _start_process(
                [
                    sys.executable,
                    str(root_path / "main.py"),
                    "--frontend-dist",
                    frontend_url,
                    "--data-dir",
                    str(data_path),
                ],
                root_path,
            )
            try:
                while True:
                    try:
                        return desktop.wait(timeout=_poll_interval_seconds)
                    except subprocess.TimeoutExpired:
                        exit_code = frontend.poll()
                        if exit_code is not None:
                            raise _DevelopmentLaunchError(f"Vite 意外退出（退出码 {exit_code}）") from None
            finally:
                _stop_desktop(desktop)
        finally:
            frontend.stdin.close()
            try:
                frontend.wait(timeout=_shutdown_timeout_seconds)
            except subprocess.TimeoutExpired:
                frontend.kill()
                frontend.wait(timeout=_shutdown_timeout_seconds)


def main() -> int:
    """
    解析本地开发参数，用当前 Python 环境运行桌面联调。

    开发数据目录由桌面入口创建并跨次保留，退出时只回收本次启动的子进程及临时文件。

    :return: 桌面退出码，或启动失败、中断对应的开发命令退出码
    """
    root_path = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description="启动 EuoraCraft Launcher 桌面联调")
    parser.add_argument(
        "--data-dir", type=Path, default=root_path / ".ecl-dev", help="开发实例数据目录，默认为 .ecl-dev/"
    )
    options = parser.parse_args()

    try:
        node_path = shutil.which("node")
        if node_path is None:
            raise _DevelopmentLaunchError("未找到 Node.js，请安装仓库要求的 Node.js 版本后重试")
        if not (root_path / "frontend" / "package.json").is_file():
            raise _DevelopmentLaunchError("前端子模块尚未初始化，请运行 git submodule update --init --recursive")
        if not (root_path / "frontend" / "node_modules" / "vite" / "package.json").is_file():
            raise _DevelopmentLaunchError("缺少前端依赖，请在 frontend/ 执行 pnpm install --frozen-lockfile")
        return _run_development(root_path, options.data_dir.expanduser().resolve(), node_path)
    except KeyboardInterrupt:
        return 130
    except (_DevelopmentLaunchError, OSError, subprocess.TimeoutExpired) as error:
        print(f"桌面联调失败：{error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
