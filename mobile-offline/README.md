# 电子书翻译台 · Android 离线版（v0.1）

这是一个**不需要连接电脑**的独立 Android App：Python 翻译引擎、FastAPI 和现有 Web 界面全部运行在手机/平板上。

## 安装包

- 真机（大多数 Android 手机/平板，ARM64）：
  `release/ebook-translator-offline-arm64-0.1.0.apk`
- x86_64 模拟器：
  `release/ebook-translator-offline-x86_64-0.1.0.apk`

APK 使用调试签名，正式发布前需要换 release keystore。

## 使用

1. 安装对应 APK；
2. 首次打开会自动启动本地 Python 服务并进入工作台；
3. 在「连接与模型」里填写 API Key、服务商和模型（翻译仍需要联网调用模型；不需要电脑）；
4. 用「Choose File」从 Android 文件选择器导入书稿；
5. 项目数据保存在 App 私有目录，导出文件可通过系统下载保存。

支持：EPUB、DOCX、HTML、TXT、Markdown。  
不支持：PDF、MOBI、AZW3、Calibre 转换（手机端不打包 PyMuPDF/Calibre）。

## 技术实现

- Chaquopy 16 + Python 3.13；
- FastAPI + uvicorn 运行在 `127.0.0.1:18765`；
- 现有 `app/` 代码复用；pydantic 使用 1.x，并在 Android 入口兼容 `model_dump/model_copy`；
- lxml 使用 Chaquopy 的 Android ARM64/x86_64 wheel；
- WebView 加载本地服务，保留文件选择、下载和移动端布局。

## 构建

需要 JDK 17、Android SDK platform 35、build-tools 35、Gradle 8.9、Python 3.13。

    powershell -NoProfile -ExecutionPolicy Bypass -File .\mobile-offlineuild_apk.ps1 -Abi arm64-v8a
    powershell -NoProfile -ExecutionPolicy Bypass -File .\mobile-offlineuild_apk.ps1 -Abi x86_64

通过环境变量 ANDROID_SDK_ROOT / JAVA_HOME / GRADLE_HOME 指定 SDK/JDK/Gradle，缺省使用 %USERPROFILE%\AndroidPort 下对应目录；
`app/build.gradle` 的 `buildPython` 优先读取环境变量 `PYTHON`，缺省为 `python`。

## 已知限制

- 翻译需要网络 API；完全断网时只能浏览/管理已有项目，不能新译；
- 不做 PDF、MOBI/AZW3、Calibre；
- 翻译服务运行在 Activity 进程内，尚未接入前台 Service；长时间锁屏/切后台可能被系统暂停；
- 仍是 v0.1，正式分发需要 release 签名、后台服务、Keystore 存储密钥和更多真机测试。

## 手机交互

- 初始页为说明 + 概览；左上角三道横线打开侧边栏：工作台、模板、网页书导入、连接与模型。从阅读/准备等任务界面切到模板或连接页再切回工作台，会恢复上次所在的任务界面。
- 工作台是本地项目列表，底部悬浮「导入文件」直接调用系统文件选择；项目左滑显示红色删除。
- 点击项目进入全屏准备界面：顶部横向滑块（翻译要求 / 翻译模板 / 试译），底部「返回文件选择 / 开始翻译」。已有译文或任务已开始时右键自动变为「下一步」，直接进入阅读与校订。
- 开始翻译后跳到阅读与校订：只显示进度和操作按钮，预览按钮直接打开全屏预览。全屏预览中未翻译/英文残留单元标红，顶部有「上一步 / 下一步」跳转。
- 图片页左上「继续校订文本」返回；术语页顶部横向滑块（专业术语 / 人名），左侧悬浮返回按钮。
- 导出页只保留文件名和双语下载；底部「导出 / 分享」，分享使用系统分享面板，不附加额外文字。
- 返回键：修改意见 → 预览设置（直接退出放大）→ 图片/术语/导出回阅读 → 阅读回准备 → 准备回项目 → 项目回初始页 → 退出确认。

## 性能（2026-11-27）

- **打开项目更快**：点项目后只加载项目元数据并立即进入准备界面；正文、报告、术语表、模板、章节、人名、速度、残留检查等在后台补齐。以前这两批数据（9 个接口）会阻塞首屏，在手机上表现为「卡几秒」。
- **Pipeline 缓存**：后端按 `manuscript.json` 的 mtime 缓存已解析的项目对象（最多 2 个），同一项目连续请求不再重复解析。打开项目、切换标签、返回阅读都受益；翻译写入后 mtime 变化会自动失效。
- **暂停 / 取消立即生效**：点暂停会同时中断正在等待的模型请求（关闭该任务的 HTTP 连接），不再等模型把整段回完；图片翻译的取消也一样。已完成的译文仍会保留。

注意：APK 需要重新安装（覆盖安装即可，项目数据保留）。
