# Calibre 验收清单（桌面会话）

本清单用于人工验收 Calibre 自动转换；`verify_stage3.py` 只覆盖模拟路径，真实
`ebook-convert` 必须在有桌面会话的本机执行。

## 前置
- [ ] Calibre 已安装（默认 `C:\Program Files\Calibre2`），`ebook-convert.exe` 存在。
- [ ] 工作台「连接与模型」能检测到 Calibre 路径；未安装时转换按钮应为禁用并给出提示。
- [ ] 用一个已导入的 EPUB 项目（不要用唯一真实书稿），确保「导出与报告」可用。

## A. 同格式 EPUB 导出
1. 打开项目 → 试译 2 段 → 导出 EPUB。
2. 期望：`data/projects/<book>/exports/*.epub` 生成；EPUB 校验（`epub_io`）通过；
   用 Calibre 阅读器打开，目录、脚注、正文完整。

## B. Calibre 派生格式
1. 设置目标格式为 MOBI（或 AZW3），保存。
2. 再次导出；等待任务完成。
3. 期望：派生文件与 EPUB 同目录（或状态返回的路径），文件大小 > 0；
   Calibre 能打开，中文不乱码，脚注可跳转。
4. 故意把 Calibre 路径改错 → 导出应给出清晰错误，不删除已生成的 EPUB。

## C. MOBI/AZW3 输入
1. 导入一个 MOBI/AZW3 文件；若启用自动转换，应先得到临时 EPUB 再解析。
2. 期望：书稿章节与注释正常；`input_format` 显示原始格式，`format` 显示 EPUB。
3. 关闭自动转换后再导入 → 应提示需要 Calibre 或改用手动转换，不产生半成品项目。

## D. 记录
- Calibre 版本、`ebook-convert --version` 输出、每种转换耗时、失败时的完整 stderr 前 20 行。
- 结果写入 `translator/memory/<date>.md`，失败项附复现项目名。
