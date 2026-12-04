# 电子书翻译台 · Android 手机端（远程客户端 v0.1）

这是手机端第一阶段：Android WebView 客户端连接电脑上的完整翻译引擎。
翻译、格式解析、Calibre、术语表、模板和项目数据仍由电脑端执行。

## 已实现

- 无原生标题栏/黑框；右上角小 ⋮ 用于切换服务器和刷新；
- 启动页：填写电脑端地址并记住；
- WebView 加载现有完整界面；
- Android 返回键、刷新、服务器设置；
- 文件选择器（SAF）支持上传书稿；
- 下载监听：译文下载走系统 DownloadManager，保存到“下载”；
- 窄屏响应式布局：单列、横向可滑动页签、隐藏桌面路径输入。

## 使用

### Android 模拟器

电脑启动翻译台（默认 `127.0.0.1:8765`），APK 默认地址是：

    http://10.0.2.2:8765/

`10.0.2.2` 是 Android 模拟器访问宿主机的特殊地址。

### USB 真机（推荐，不暴露局域网）

    adb reverse tcp:8765 tcp:8765

然后手机端填写：

    http://127.0.0.1:8765/

### 局域网真机

电脑端需监听局域网：

    $env:ET_HOST="0.0.0.0"
    .venv\Scripts\python.exe run.py

手机填写 `http://电脑局域网IP:8765/`，并在 Windows 防火墙放行 8765。

**当前 v0.1 没有登录/配对认证，只应在可信局域网使用，不要直接暴露到公网。**
需要跨网络时建议使用 Tailscale/WireGuard，或等待带配对的 v0.2。

## 构建

需要 Android SDK（platform 35、build-tools 35.0.0）和 JDK 17：

    powershell -NoProfile -ExecutionPolicy Bypass -File .\mobile\build_apk.ps1

输出：

    release\ebook-translator-mobile-0.1.0.apk

通过环境变量 ANDROID_SDK_ROOT / JAVA_HOME / GRADLE_HOME 指定 SDK/JDK/Gradle，缺省使用 %USERPROFILE%\AndroidPort 下对应目录。
迁移到其他机器时需要改脚本顶部的 `$Sdk` 和 `$Jdk`。

## 已知限制

- 不是离线 Android 版，电脑端必须运行；
- 无认证，仅可信局域网/USB；
- 没有后台服务、Keystore 或 SAF 数据目录抽象；
- Calibre、PyMuPDF、MOBI/AZW3 仍只在电脑端；
- 正式发布需换 release keystore，并做 Android 兼容性与下载/分享回归。
