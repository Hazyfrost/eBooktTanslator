# 电子书翻译台

支持英、法、德等多语言翻译为简体中文，原生支持 EPUB, TXT, Markdown, MOBI和AZW3等格式，可选用Calibre导出MOBI和AZW3，支持pdf2epub转换，支持读取网页生成电子书。支持Windows, Linux, Android. 一般使用方法是导入电子书→进行设置，默认直译，可以改为拟人的译法→选择翻译模板，内置模板不好用你可以先导入中外不同语言版本的电子书学习译法并生成模板，但是你必须写好提示词→开始翻译→ai通篇审阅→人工查看审阅结果，可以接受修改建议，或者手动修改→导出。

icon是用procreate画的。

<img width="2048" height="2048" alt="IMG_6410" src="https://github.com/user-attachments/assets/39e863bc-afbb-49af-9775-735dff8c3aa7" />



## 仓库目录结构

```
.
├── app/                 # 后端与前端
├── native_window/       # Windows 原生窗口宿主
├── mobile/              # Android 轻客户端
├── mobile-offline/      # Android 离线版(Chaquopy)
├── packaging/           # 打包配置
├── scripts/             # 脚本与校验
├── assets/              # 图标
├── docs/                # 文档
├── build_release.ps1
├── build_exe.py
├── launcher.py
├── run.py
├── run_native.py
├── start_linux.sh
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
└── pyproject.toml
```

## 依赖安装

需要 Python >= 3.11：

```bash
pip install -r requirements.txt
```

Windows直接运行：

```powershell
python run_native.py
```

或打包（含 zip 包）：

```powershell
.\build_release.ps1 -Target windows -PackageZip
```

Linux直接运行：

```bash
./start_linux.sh
```

或使用 Docker：

```bash
docker compose up
```

Android打包（全部 ABI）：

```powershell
.\build_release.ps1 -Target android -Abi all
```

打包前需通过环境变量指定 SDK / JDK / Gradle：

- `ANDROID_SDK_ROOT`
- `JAVA_HOME`
- `GRADLE_HOME`
