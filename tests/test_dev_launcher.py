from __future__ import annotations

import json
import re
import signal
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from tools import dev


@pytest.fixture
def development_root(tmp_path: Path) -> Path:
    (tmp_path / "frontend").mkdir()
    (tmp_path / "tools").mkdir()
    (tmp_path / "main.py").write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        "Path('desktop-args.json').write_text(json.dumps(sys.argv[1:]), encoding='utf-8')\n"
        "sys.exit(7)\n",
        encoding="utf-8",
    )
    return tmp_path


def write_frontend(root_path: Path, source: str) -> None:
    (root_path / "tools" / "dev-vite.mjs").write_text(source, encoding="utf-8")


def test_development_passes_the_actual_port_and_cleans_up_on_desktop_exit(development_root: Path) -> None:
    write_frontend(
        development_root,
        "import sys\n"
        "from pathlib import Path\n"
        "ready_path = Path(sys.argv[1])\n"
        "pending_path = ready_path.with_suffix('.tmp')\n"
        "pending_path.write_text('5174', encoding='utf-8')\n"
        "pending_path.replace(ready_path)\n"
        "sys.stdin.buffer.read()\n"
        "Path('frontend-exited').write_text(str(ready_path.parent), encoding='utf-8')\n",
    )
    data_path = development_root / "开发 数据"

    exit_code = dev._run_development(development_root, data_path, sys.executable)

    assert exit_code == 7
    args_path = development_root / "desktop-args.json"
    assert json.loads(args_path.read_text(encoding="utf-8")) == [
        "--frontend-dist",
        "http://127.0.0.1:5174/",
        "--data-dir",
        str(data_path),
    ]
    exited_path = development_root / "frontend" / "frontend-exited"
    assert not Path(exited_path.read_text(encoding="utf-8")).exists()


@pytest.mark.parametrize(
    ("frontend_source", "failure"),
    [
        ("raise SystemExit(3)\n", "前端尚未就绪便已退出（退出码 3）"),
        ("import sys\nsys.stdin.buffer.read()\n", "等待 Vite 启动超时"),
    ],
)
def test_frontend_startup_failure_leaves_desktop_unstarted(
    development_root: Path, monkeypatch: pytest.MonkeyPatch, frontend_source: str, failure: str
) -> None:
    monkeypatch.setattr(dev, "_startup_timeout_seconds", 1)
    write_frontend(development_root, frontend_source)

    with pytest.raises(dev._DevelopmentLaunchError, match=re.escape(failure)):
        dev._run_development(development_root, development_root / ".ecl-dev", sys.executable)

    assert not (development_root / "desktop-args.json").exists()


def test_frontend_exit_after_startup_stops_the_desktop(development_root: Path) -> None:
    (development_root / "main.py").write_text(
        "import time\nfrom pathlib import Path\nPath('desktop-started').touch()\ntime.sleep(30)\n",
        encoding="utf-8",
    )
    write_frontend(
        development_root,
        "import sys, time\n"
        "from pathlib import Path\n"
        "ready_path = Path(sys.argv[1])\n"
        "pending_path = ready_path.with_suffix('.tmp')\n"
        "pending_path.write_text('5174', encoding='utf-8')\n"
        "pending_path.replace(ready_path)\n"
        "while not Path('../desktop-started').exists():\n"
        "    time.sleep(0.01)\n"
        "sys.exit(4)\n",
    )

    with pytest.raises(dev._DevelopmentLaunchError, match="Vite 意外退出"):
        dev._run_development(development_root, development_root / ".ecl-dev", sys.executable)


def test_wrong_type_of_reported_port_is_rejected(tmp_path: Path) -> None:
    ready_path = tmp_path / "port.json"
    ready_path.write_text("true", encoding="utf-8")
    frontend = Mock()
    frontend.poll.return_value = None

    with pytest.raises(dev._DevelopmentLaunchError, match="无效的监听端口"):
        dev._wait_for_frontend(frontend, ready_path)


def test_interrupt_during_startup_closes_frontend_input(
    development_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_frontend(
        development_root,
        "import sys\nfrom pathlib import Path\nsys.stdin.buffer.read()\nPath('frontend-exited').touch()\n",
    )
    monkeypatch.setattr(dev, "_wait_for_frontend", Mock(side_effect=KeyboardInterrupt))

    with pytest.raises(KeyboardInterrupt):
        dev._run_development(development_root, development_root / ".ecl-dev", sys.executable)

    assert (development_root / "frontend" / "frontend-exited").is_file()
    assert not (development_root / "desktop-args.json").exists()


@pytest.mark.parametrize(("platform", "exit_signal"), [("win32", 1), ("linux", signal.SIGINT)])
def test_desktop_shutdown_is_bounded_on_windows_and_posix(
    monkeypatch: pytest.MonkeyPatch, platform: str, exit_signal: int
) -> None:
    monkeypatch.setattr(dev, "sys", SimpleNamespace(platform=platform))
    if platform == "win32":
        monkeypatch.setattr(dev.signal, "CTRL_BREAK_EVENT", exit_signal, raising=False)
    desktop = Mock()
    desktop.poll.return_value = None
    desktop.wait.side_effect = [subprocess.TimeoutExpired("desktop", 5), 1]

    dev._stop_desktop(desktop)

    desktop.send_signal.assert_called_once_with(exit_signal)
    desktop.kill.assert_called_once_with()
    assert desktop.wait.call_count == 2


@pytest.mark.parametrize(
    ("node_path", "message"), [(None, "未找到 Node.js"), ("node", "pnpm install --frozen-lockfile")]
)
def test_missing_dependencies_explain_how_to_continue(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    node_path: str | None,
    message: str,
) -> None:
    frontend_path = tmp_path / "frontend"
    frontend_path.mkdir()
    (frontend_path / "package.json").touch()
    script_path = tmp_path / "tools" / "dev.py"
    monkeypatch.setattr(dev, "__file__", str(script_path))
    monkeypatch.setattr(dev.sys, "argv", [str(script_path)])
    monkeypatch.setattr(dev.shutil, "which", Mock(return_value=node_path))

    assert dev.main() == 1
    assert message in capsys.readouterr().err
