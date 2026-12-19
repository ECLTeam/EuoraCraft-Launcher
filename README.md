<div align="center">

<img src="./resources/img/logo.ico" width="320" alt="EuoraCraft Launcher Logo" />

**简体中文** · [繁體中文](./README.zh-TW.md) · [English](./README.en-US.md) · [日本語](./README.ja-JP.md) · [Русский](./README.ru-RU.md) · [Deutsch](./README.de-DE.md)

**一个使用 Python 编写的现代化 Minecraft 第三方启动器，支持插件拓展功能，构建出自己的启动器吧**

*Modern Minecraft third-party launcher written in Python, with plugin extensibility, build your own launcher.*

[![Release](https://img.shields.io/github/v/release/ECLTeam/EuoraCraft-Launcher?style=flat-square&logo=github&label=Release&color=40c9c0)](https://github.com/ECLTeam/EuoraCraft-Launcher/releases)
[![Stars](https://img.shields.io/github/stars/ECLTeam/EuoraCraft-Launcher?style=flat-square&logo=github&label=Stars&color=f0b429)](https://github.com/ECLTeam/EuoraCraft-Launcher/stargazers)
[![License](https://img.shields.io/badge/License-GPL--3.0-3fb950?style=flat-square)](./LICENSE)
[![Platform](https://img.shields.io/badge/%E5%B9%B3%E5%8F%B0-Windows%20%7C%20Linux%20%7C%20macOS-64748b?style=flat-square)](https://github.com/ECLTeam/EuoraCraft-Launcher/releases)

<br>

[![官网](https://img.shields.io/badge/%E5%AE%98%E7%BD%91-euora.cn-f0b429?style=for-the-badge)](https://www.euora.cn)
[![文档](https://img.shields.io/badge/%E6%96%87%E6%A1%A3%E7%AB%99-docs.euora.cn-40c9c0?style=for-the-badge)](https://docs.euora.cn)
[![下载](https://img.shields.io/badge/%E4%B8%8B%E8%BD%BD-GitHub%20Releases-3b82c4?style=for-the-badge)](https://github.com/ECLTeam/EuoraCraft-Launcher/releases)
[![反馈](https://img.shields.io/badge/%E5%8F%8D%E9%A6%88-GitHub%20Issues-8b949e?style=for-the-badge)](https://github.com/ECLTeam/EuoraCraft-Launcher/issues)

</div>

> **免责声明**：本启动器是独立的第三方社区工具，与 Mojang Studios、Microsoft 及其关联公司没有任何关联，也未获得它们的授权或认可。Minecraft 是 Mojang Synergies AB 的注册商标。
>
> 下载、安装或使用本软件，即表示您已阅读并同意[用户协议](https://docs.euora.cn/guide/user-agreement/)。

---

## 介绍

**EuoraCraft Launcher** 是一款 Minecraft 第三方启动器，帮助你安装和启动游戏、管理不同版本与整合包。初次接触 Minecraft，也可以从下方的「快速开始」入手。

---

## 功能特性

- **管理游戏**：集中查看和启动不同版本的游戏与整合包。
- **添加账户**：支持微软账户、离线账户和第三方登录服务（如 LittleSkin）。
- **安装整合包与模组**：在线查找和安装整合包，管理游戏模组（Mod）等资源。
- **个性外观**：多套内置主题（经典、Folia、Absolutely、Catppuccin）、明暗模式与自定义背景。
- **插件扩展**：按需要添加插件，丰富启动器功能。
- **崩溃分析**：游戏出错时，帮助查找可能的原因。

---

## 快速开始

1. 打开[下载页面](https://github.com/ECLTeam/EuoraCraft-Launcher/releases)，选择适合自己电脑系统的版本（**Windows / Linux / macOS**）。
2. 安装并打开 EuoraCraft Launcher，按界面提示添加账户。
3. 安装想玩的游戏版本或整合包，完成后启动游戏。

> 首次使用、常见问题与各功能的详细说明，请参阅[文档站](https://docs.euora.cn)。

## 遇到问题或有建议？

可以先查看[使用文档与常见问题](https://docs.euora.cn)，也可以[反馈问题或提出建议](https://github.com/ECLTeam/EuoraCraft-Launcher/issues/new/choose)。反馈时请说明遇到了什么、之前做了哪些操作，并按需要附上截图；提交前记得遮住密码等个人信息。

---

## 合作项目

- [Qomicex.Tauri（QML）](https://github.com/Qomicex-Public/Qomicex.Tauri/) — 由 QML 社区维护的 Tauri 第三方 Minecraft 启动器项目。

---

## 参与贡献

欢迎帮助完善翻译、文档或代码，具体方式见[贡献指南](CONTRIBUTING.md)。开发相关说明见[项目文档](docs/README.md)。

### 从源码运行

需要 uv、Node.js 22 与 pnpm 10。uv 默认使用 Python 3.12，项目最低支持 3.11。 [安装 uv](https://docs.astral.sh/uv/getting-started/installation/)

```bash
git clone --recurse-submodules https://github.com/ECLTeam/EuoraCraft-Launcher.git
cd EuoraCraft-Launcher
uv sync --locked --extra dev
cd frontend && pnpm install && pnpm build && cd ..
uv run --locked --extra dev python main.py
```

`frontend` 与 `ECL/minecraft/game` 是子模块，内部改动提交到各自仓库，主仓库只更新子模块指针。环境要求、提交流程与检查范围见[贡献指南](CONTRIBUTING.md)。

## 贡献者们

感谢所有为 EuoraCraft Launcher 做出贡献的开发者和社区支持者！

<a href="https://github.com/ECLTeam/EuoraCraft-Launcher/graphs/contributors">
  <img src="https://contrib.rocks/image?repo=ECLTeam/EuoraCraft-Launcher" />
</a>

---

## 致谢

- [PyTaruiX](https://github.com/ECLTeam/PyTaruiX)、[Naive UI](https://github.com/tusen-ai/naive-ui) — 为启动器提供支持
- 所有贡献者和社区支持者

---

## 许可证

本项目基于 [GNU General Public License v3.0](./LICENSE) 开源。

<div align="center">

**EuoraCraft Launcher** · ECLTeam

Copyright © 2026 ECLTeam

</div>
