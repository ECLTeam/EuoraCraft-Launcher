# 可访问性例外复核（2026-12-19）

关联 [#151](https://github.com/ECLTeam/EuoraCraft-Launcher/issues/151)。本轮按用户确认的方案 A 完成证据复核后更新有效期。27 条人工复核记录继续按场景及节点精确匹配，2027-01-18 到期。

## 场景与结果

在 Windows 上使用 Playwright 1.58.0、Chromium 145.0.7632.6 和 axe-core 4.11.1，按固定 UA 扫描前端提交 `43ba306cd107bdef8cd234416fd8af5e0b60d206` 的 27 个场景。自动扫描确认的违规为 0，无法自动判定的 668 个位置与例外表逐项一致。

| 可见状态 | 位置数 | 方法 | 最低对比度 |
| --- | ---: | --- | ---: |
| 首轮视口内文字 | 630 | 文本区域与渲染背景的像素测量 | 4.5002∶1 |
| 后续复核的输入值 | 21 | 滚动至可见位置，核对输入文字颜色和渲染后的输入区背景 | 7.3715∶1 |
| 后续复核的占位文字 | 8 | 测量空表单中实际绘制的占位文字与背景 | 7.2718∶1 |
| 后续复核的其余文字 | 9 | 确认可见位置后测量对应文本区域 | 7.2718∶1 |

逐一复测首轮没有取得读数的 38 个位置，每处保留对应截图。抽查了设置页、离线账户弹窗和任务中心的真实渲染。证据覆盖报告里的窗口尺寸、皮肤、语言与当前控件状态，结论适用于这些场景的文字对比度。 [WCAG 2.2 文字对比度要求](https://www.w3.org/TR/2024/REC-WCAG22-20241212/#contrast-minimum)

## 原始证据

- `build/governance/issue-151/frontend-accessibility.json`，SHA-256 `5760874e32a9259335a10507c7aea35275c3f8c245748c3b4ee9f4ff7194d61a`。
- `build/governance/issue-151/follow-up-contrast-reviewed.json`，SHA-256 `85d69eeac42150deaf5c154e0b0b70f8a9100db922e39051573315dec6f4a612`。
- `build/governance/issue-151/accessibility/` 和 `build/governance/issue-151/follow-up-reviewed/` 保留浏览器截图。
