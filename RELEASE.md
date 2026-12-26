适用于 Windows x64 的非官方科大云盘下载工具。支持选择资料库、文件夹和单个文件，核对差异，批量处理冲突，以及按需启用云端到本地的自动同步。

1. 下载下方 Assets 中的 **ustc-pan-downloader-windows-x64.zip**，完整解压并保留 `_internal` 目录。无需另装 Python。
2. 在科大云盘官方 Windows 客户端登录自己的账号并启用自动登录。
3. 打开 **科大云盘下载工具.exe**，阅读首次连接提示，选择一个小文件预览下载。

可用 PowerShell 的 `Get-FileHash .\ustc-pan-downloader-windows-x64.zip -Algorithm SHA256` 与 `SHA256SUMS.txt` 比对。压缩包未作代码签名。

工具不会上传本地文件。自动同步默认关闭，启用后保留本地修改和云端已删除的副本。加密资料库请使用官方客户端。
