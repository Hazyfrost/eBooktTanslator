# Native window host

`EbookTranslatorWindow.exe` 是一个无边框 WinForms + WebView2 宿主，加载
`http://127.0.0.1:8765/`，由页面顶部标题栏提供拖动与最小化/最大化/关闭按钮。

- 编译：`.venv/Scripts/python.exe native_window/build_host.py`
  （需要 `native_window/lib` 中的 WebView2 托管 DLL 与 `WebView2Loader.dll`，
  以及 Windows 自带的 .NET Framework 4.8 csc）。
- 运行时需要 Microsoft Edge WebView2 Runtime（Windows 11 通常已自带）。
- 启动器优先使用本程序；不存在时才回退到 Chrome/Edge 的 `--app` 无边框窗口。
- WebView2 用户数据目录优先 `native_window/data/webview2`，不可写时回退
  `%LOCALAPPDATA%\ebook-translator\webview2`。
- 调试日志：`native_window/host.log`（失败时查看）。
