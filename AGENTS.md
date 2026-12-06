# Paper Evidence 项目记忆与多智能体交接

## 1. 项目定位与当前状态

- **用途**：**「AI 基础 2.0」** 课程（6 周 · 18 节）的独立实战作品仓库——**Windows 本地论文证据检索工具**。
- **主从关系**：所属课程总控仓库为 `C:\Users\15503\Desktop\opencode\ai-learning`（最高优先级规范见总控 `AGENTS.md`）。
- **最后更新**：`2026-12-06`
- **当前阶段**：**「AI 基础 2.0」6 周进阶线全部通过 ✅（v1.0 Windows 桌面成品 `PaperEvidence.exe` 已打包并在干净环境验收通过）**；核心引擎与桌面端位于 `pdf_store.py`、`retriever.py`、`qa_engine.py`、`pdf_highlight.py`、`gui_app.py`、`build_exe.ps1` 与 12 项离线 `tests/test_core.py`。

---

## 2. 核心能力边界与安全约定

- **业务聚焦**：聚焦论文正文里的**事实、参数、实验条件与具体结论**；大范围文献综述暂缓；复杂表格与扫描页先定位原页后人工核对。
- **语言与引用**：支持中/英文提问，默认中文回答，**英文证据保留原文**；每条引用可精确回溯到「论文名 + PDF 页码 + 原句」，桌面版支持程序内跳页并高亮。
- **隐私与 API 边界**：
  - 完整 PDF 文件与本地索引**始终留在本地**，不上传、不入库；
  - 仅在需要生成回答时，把问题和少量候选证据片段发给用户配置的 DeepSeek API（`DEEPSEEK_API_KEY`，`base_url="https://api.deepseek.com"`，`model="deepseek-chat"`）。
- **Git 隔离铁律**：严禁提交 `*.pdf`、本地索引文件（`data/`、`index/`）、`.env`、`.streamlit/secrets.toml`、打包产物（`dist/`、`build/`）或任何 API Key。

---

## 3. 技术栈与目录结构

- **Python 环境**：`D:\Python312\python.exe`（Python `3.12.10`）
- **PDF 底层库**：`PyMuPDF 2.0`（统一使用 `import pymupdf`，**禁止使用已弃用的 `import fitz`**）
- **当前文件清单**：
  - `AGENTS.md`：本作品级交接记忆
  - `CLAUDE.md`：薄指针（指向 `@AGENTS.md` 及主控课程记忆）
  - `README.md`：项目说明与运行入口
  - `requirements.txt`：项目依赖（`pymupdf>=2.0`、`openai>=1.0`、`pillow>=10.0`、`pytest>=8.0`）
  - `.gitignore`：忽略 PDF、本地索引、缓存、打包产物与密钥文件
  - `papers/`：本地存放测试论文 PDF 的目录（已通过 `.gitkeep` 占位，PDF 本身被忽略）
  - `pdf_store.py`：纯本地数据层（目录遍历、断词清洗、排版块切段、JSON 读写）
  - `retriever.py`：检索层（BM25 倒排检索、收紧版 DeepSeek 关键词改写、同页相邻块补全）
  - `qa_engine.py`：问答与护栏层（HTTP 分级重试、HAII 实验条件对齐与冲突并列、编号白名单校验回填）
  - `pdf_highlight.py`：PDF 定位与渲染层（单页跳转、三级原句高亮回退、仅内存高亮标注渲染为 PNG）
  - `gui_app.py`：Windows 桌面端入口（Tkinter + Pillow 现代浅色学术风、连续滚轮 PDF 阅读、后台线程防卡死、内存级 Key 配置，支持 `--self-test`）
  - `build_exe.ps1`：PyInstaller `--onedir --windowed` 打包脚本（排除重型 ML 库，内置 `certifi` 证书）
  - `tests/test_core.py`：离线 `pytest` 自动化回归测试（12 项核心红线测试，0 API 调用）

---

## 4. 协作与教学原则

- 严格遵守主控 `C:\Users\15503\Desktop\opencode\ai-learning\AGENTS.md` 第 4 节：
  - 核心学习区逻辑由学习者亲手完成，AI 不越界代写；
  - 首次出现的新库、新 API 与关键结构需紧跟逐行精讲，不跳步；
  - 讲解期间不擅自代跑核心学习代码；
  - 保持 **「先有第 1–2 周自己的检索基准，再在第 3 周针对真实瓶颈借鉴已有源码」** 的顺序。
