# ============================================================
# EuoraCraft Launcher
# ECLTeam © 2026 GPL-3.0 License
# https://github.com/ECLTeam/EuoraCraft-Launcher
#
# 文件作用：校验可信主界面发起的插件安装与运行查询请求，不从 body 决定调用身份。
#
# 公开接口：
#   - class PluginInstallationQuery — 按宿主安装标识定位插件。
#   - class PluginSettingsQuery / PluginSettingsUpdate — 内容与定义版本绑定的配置管理请求。
#   - class PluginInstanceActionRequest — 绑定所选实例与运行时操作注册。
# ============================================================

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, StrictInt
from pydantic import JsonValue as PydanticJsonValue


class PluginInstallationQuery(BaseModel):
    """
    通过宿主安装标识定位对象，不接受名称或客户端自报主体替代。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)
    installation_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class PluginSettingsQuery(BaseModel):
    """
    校验可信管理页选择的插件名称，不授予该插件跨安装访问能力。
    """

    model_config = ConfigDict(extra="forbid", frozen=True)
    plugin_name: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")


class PluginSettingsUpdate(PluginSettingsQuery):
    """
    绑定用户看到的内容、定义和配置版本，拒绝迟到页面覆盖新定义。
    """

    content_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    schema_revision: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_revision: StrictInt = Field(ge=0)
    key: str = Field(pattern=r"^[A-Za-z_][A-Za-z0-9_.-]{0,63}$")
    value: PydanticJsonValue


class PluginInstanceActionRequest(PluginSettingsQuery):
    """
    将操作注册引用与可信主窗口传入的游戏根及实例目录名绑定。
    """

    action_ref: str = Field(pattern=r"^[0-9a-f]{32}$")
    game_path: Path
    version_id: str = Field(min_length=1, max_length=255)
