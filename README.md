# Paper Evidence · Windows 本地论文证据检索工具

「AI 基础 2.0」课程（6 周 · 18 节）的独立实战作品：立足本地 PDF 论文正文，实现可追溯到「论文名 + PDF 页码 + 原句」的检索、受证据约束中文问答，以及程序内连续滚动阅读与黄色原句高亮。

## 核心能力与安全边界

- **纯本地存储**：论文 PDF、解析段落索引（`data/chunks.json`）与问答日志（`data/qa_logs.jsonl`）全部留在本地，绝不上传完整 PDF。
- **受证据约束问答**：仅将用户问题与少量 BM25 候选证据片段发给 DeepSeek API（`base_url="https://api.deepseek.com"`，`model="deepseek-chat"`），强制编号白名单校验与本地原文回填。
- **API Key 不落盘**：优先读取环境变量 `DEEPSEEK_API_KEY`，也可在桌面端右上角「设置 API Key」弹窗临时输入（**仅保存在本次运行内存中，关闭即销毁，绝不写入硬盘**）。
- **程序内 PDF 阅读器**：支持 Word 式鼠标滚轮连续上下翻页、论文下拉搜索切换、页码跳转与缩放，以及「整句 → 连续短词组 → 仅跳页」三级原句黄色高亮。

## 环境要求与源码运行

- Python：`D:\Python312\python.exe`（3.12.10）
- 依赖列表：`requirements.txt`（`pymupdf>=2.0`、`openai>=1.0`、`pillow>=10.0`、`pytest>=8.0`）

启动桌面端（源码模式）：

```powershell
D:\Python312\python.exe D:\ai-learning\paper-evidence\gui_app.py
```

运行纯离线回归测试（12 项红线测试，0 API 调用）：

```powershell
D:\Python312\python.exe -m pytest -c D:\ai-learning\paper-evidence\pyproject.toml D:\ai-learning\paper-evidence\tests\test_core.py -v
```

## 打包为独立 Windows 桌面应用（`.exe`）

执行打包脚本（自动排除 `torch` / `onnxruntime` / `pymupdf.layout` 等重型无关库，并收集 `certifi` HTTPS 证书）：

```powershell
powershell -ExecutionPolicy Bypass -File D:\ai-learning\paper-evidence\build_exe.ps1
```

生成产物位于 `D:\ai-learning\paper-evidence\dist\PaperEvidence\PaperEvidence.exe`。可直接双击或命令行启动，无需安装 Python。

## 排障速查表（第 6 周放权四分法）

| 问题类别 | 典型现象 | 排查方向 |
|---|---|---|
| **环境问题** | 启动报缺 DLL / HTTPS 证书错误 / 找不到模块 | 检查是否完整复制了 `dist\PaperEvidence\` 整个目录，或重新执行 `build_exe.ps1` |
| **PDF 解析问题** | 导入提示 `0 篇可用正文` 或某篇被隔离跳过 | 确认是否为纯扫描件 PDF（无内置文字层）或损坏加密文件 |
| **检索问题** | 原文里有该内容，但系统回答「证据不足」 | 观察回答区「关键词」，确认是否被改写丢了专有名词，或论文未导入当前文件夹 |
| **API 问题** | 点击提问后报错 `AuthenticationError` / 超时 | 检查系统环境变量 `DEEPSEEK_API_KEY` 或右上角临时 Key 是否有效、网络能否连通 `api.deepseek.com` |
