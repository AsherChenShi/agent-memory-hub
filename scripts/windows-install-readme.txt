Agent Memory Hub · Windows 10 / 11

1. 将 ZIP 全部解压到普通文件夹，再双击 Install-Agent-Memory-Hub.bat。
   若 Windows SmartScreen 显示「Windows 已保护你的电脑」，确认文件来自发布者后，
   点「更多信息 → 仍要运行」。

2. 安装需要联网访问 GitHub。脚本会检查 Python 3.10+。
   缺少 Python 时可按提示使用 winget 安装，也可以打开 Python 官网手动安装后重试。
   安装完成后，默认浏览器会自动打开本地治理中心。

3. 以后双击 %USERPROFILE%\.agent-memory-hub\Start-Agent-Memory-Hub-UI.bat。
   命令行入口位于同目录的 bin\agent-memory-cli.cmd 和 bin\agent-memory-mcp.cmd。
