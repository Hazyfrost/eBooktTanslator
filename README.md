# 电子书翻译台

支持英、法、德等多语言翻译为简体中文，原生支持 EPUB, TXT, Markdown, MOBI和AZW3等格式，可选用Calibre导出MOBI和AZW3，支持pdf2epub转换，支持读取网页生成电子书。支持Windows, Linux, Android. 一般使用方法是导入电子书→进行设置，默认直译，可以改为拟人的译法→选择翻译模板，内置模板不好用你可以先导入中外不同语言版本的电子书学习译法并生成模板，但是你必须写好提示词→开始翻译→ai通篇审阅→人工查看审阅结果，可以接受修改建议，或者手动修改→导出。

icon是用procreate画的。

<img width="2048" height="2048" alt="IMG_6410" src="https://github.com/user-attachments/assets/39e863bc-afbb-49af-9775-735dff8c3aa7" />



## 核心特性与近期更新

- **防审查篡改与翻译完整性校验**（`app/integrity.py`、`app/rules.py`）：内置学术/文献忠实翻译协议并保护前缀缓存；支持 4 类异常分类、流式回滚、400/403/451 零重试、单块前文剥离裸发重试、按 `fallback_models` 单块多模型降级，以及防历史上下文污染与 `policy_blocked.jsonl` 隔离记录。
- **短段动态合并与并发调度**：自动将短段落动态打包合并发送，降低 API 请求次数；并发窗口内实时同步落盘进度、Token 消耗与缓存命中统计；对序数上标（如法语 `1er`）与行内斜体等标记丢失提供安全降级，仅在连续多次真实网络/模型请求失败时触发熔断暂停。
- **多端启动与体验优化**：引入 `summary.json` 项目摘要缓存加速多书冷启动；Android 离线版加固引擎拉起、错误重试与后台恢复；Linux 入口支持 `/api/status` 快速就绪探测。

## 仓库目录结构

```
.
├── app/                 # FastAPI 后端、翻译管线与 Web 前端
├── engines/pdf2epub/    # 内置 pdf2epub 内核（PDF 预处理 / 版面还原 / EPUB 组装）
├── mobile/              # Android 离线版（Chaquopy + WebView）
├── packaging/           # Linux 等平台打包入口与配置
├── scripts/             # 打包、同步与校验脚本
├── assets/              # 应用图标
├── launcher.py          # Windows 托盘启动器源码
├── run.py               # 本地服务统一启动入口
├── start_linux.sh       # Linux 启动脚本
├── Dockerfile
├── requirements.txt
└── pyproject.toml
```

## 安装依赖

需要 Python >= 3.11：

```bash
python -m venv .venv
# Windows:
.venv\Scripts\python.exe -m pip install -r requirements.txt
# Linux / macOS:
.venv/bin/python -m pip install -r requirements.txt
```

### 关于 PDF 识别（OCR）依赖

- **核心依赖已包含内置 `pdf2epub` 内核**：`requirements.txt` 中的 `PyYAML`、`Pillow`、`numpy`、`opencv-python-headless`、`pikepdf` 等轻量 CPU 依赖即可完成 PDF 预处理、版面还原与 EPUB 组装，**无需任何 OCR 模型**。
- **Paddle OCR 为可选组件**：不安装时，「识别 PDF」页面会自动使用**视觉大模型模式**（消耗 Token）；安装后可启用**完全本地、免费、0 Token** 的 PDF OCR（纯 Paddle 模式，无需 MinerU）。
- 安装后重启应用，在「识别 PDF」页点击「刷新自检」即可看到 Paddle 状态（GPU / CPU）。

**CPU 版（通用，无需显卡）：**

```bash
pip install paddlepaddle paddleocr
```

**NVIDIA GPU 版（CUDA 12.6 预编译轮子）：**

```bash
pip install paddlepaddle-gpu -i https://www.paddlepaddle.org.cn/packages/stable/cu126/ && pip install paddleocr
```

> 其他 CUDA 版本请参考 PaddlePaddle 官方安装索引：<https://www.paddlepaddle.org.cn/install/quick>（将上面的 `cu126` 换成对应版本，如 `cu118`、`cu123`）。
> 若使用独立虚拟环境，可通过环境变量 `ET_PDF2EPUB_OCR_PYTHON`（或 `IP2E_OCR__PYTHON`）指向该环境的 Python 解释器。

### Windows 运行：

```powershell
.venv\Scripts\python.exe run.py
```



### Linux 运行：

```bash
./scripts/install_linux.sh
```



或使用 Docker：

```bash
docker build -t ebook-translator .
docker run -p 8765:8765 ebook-translator
```
