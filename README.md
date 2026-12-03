# RSIWatch 简洁版

RSIWatch 是 Windows 桌面行情工具，提供自选管理、透明置顶行情浮窗和 RSI(6) 提醒。

## Windows 下载

[下载 RSIWatch 简洁版（Windows 64 位）](https://github.com/ChunLinH/RSI/releases/download/rsiwatch-compact-2026-12-03/RSIWatch-compact-2026-12-03-win64.zip)

解压到单独文件夹，双击 `RSIWatch.exe`。程序已内置运行库，无需安装 Python。首次运行会生成 `config/settings.ini`。

## 使用

- 主窗口可以按名称或代码添加标的、移除自选，以及勾选「全部自选 RSI(6) 提醒」。
- 最小化主窗口后可查看透明浮窗。通过托盘菜单的「浮窗设置」统一选择列表字段、3 分钟涨速、T+0 筛选和底部市场统计。
- 单击浮窗中的标的可打开分时图和 K 线。展开右侧详情时在报价下方查看所属行业和联动题材。
- 双击托盘图标恢复主窗口。通过托盘的「退出程序」可以结束程序。

自选和界面设置保存在 `%LOCALAPPDATA%\RSIWatch`，已有的 EXE 同目录 `RSIWatchData` 也会继续使用。两个版本在同一 Windows 账户下运行时可能使用同一份自选及设置，建议分别运行。

## 微信提醒

微信通知默认关闭。启用 WxPusher 时，退出程序，编辑 EXE 同目录的 `config/settings.ini`，在 `[notifications]` 中设置 `provider = wxpusher`、`notification_enabled = true`，并在 `wxpusher_spt` 填入自己的 SPT。

重新启动后，可以从托盘菜单选择「测试通知」。需要自动提醒时勾选「全部自选 RSI(6) 提醒」。也可将 `provider` 设为 `serverchan` 并填写自己的 `serverchan_sendkey`，使用 Server酱推送。

## 源码运行和打包

需要 Windows 和 Python 3.12 或更高版本。

```powershell
py -3 -m pip install -r requirements.txt
py -3 -m pip install -e .
py -3 -m rsi_monitor
```

运行 `py -3 -m pytest` 执行测试。退出此目录的 RSIWatch 后，运行 `.\build_windows_app.ps1` 生成独立 EXE。
