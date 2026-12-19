# 按需环境配置与双端适配

本技能遵循**「默认本机满血为主 + 别人拿到按需配置 + 云电脑轻量 Fallback」**原则，绝不强迫每个使用者一上来就下载数 GB 重型依赖。

## 一、运行环境四档能力（自动探测，按需开放）

运行 `bash "$SKILL_DIR/scripts/doctor.sh"` 后，脚本会自动探测当前机器并点亮对应档位：

| 档位 | 适用人群与环境 | 包含组件 | 解锁能力 |
| --- | --- | --- | --- |
| **L0 零安装基础层** | 任何带 Python 3.10+ 的机器、**云电脑 Fallback** | **100% Python 标准库**（无需 `pip`、断网可跑） | 环境与文件探查、Excel 文本抽取、纯 Python 词库匹配、SQLite 任务清单与断点续传、语义 QA、独立双语对照表与 HTML 生成 |
| **L1 浏览器排版层** | 本机自带 Chrome 或云电脑自带 Chromium | 系统已有 Chrome / Chromium（零额外装包） | HTML/CSS 美化重排 PDF、双语对照排版、2× 高清宣传图出图（含中文/工程符号/阿拉伯语 RTL） |
| **L2 本机推荐主力层（`--setup core`）** | **默认本机电脑推荐安装**（独立 `uv` 虚拟环境，不污染全局 Python） | `lxml`、`pymupdf`、`pdfplumber`、`pikepdf`、`pypdfium2`、`openpyxl`、`python-docx`、`docxtpl`、`pillow`、`opencv-python-headless`、`rapidocr`、`onnxruntime`、`pyyaml`、`httpx`、`openai` | Word/Excel OOXML 手术级保真回填（护 `DISPIMG` 与命名空间）、PDF 副本试排与字体子集化、本机毫秒级 OCR 精确定位（工程图三件套）、API 并发加速 |
| **L3 本机高阶可选层（`--setup pro`）** | 有复杂多栏 PDF、百页双语手册、扫描合并表或老 `.doc/.xls` 需求时按需安装 | `pdf2zh-next`（BabelDOC，经 `uv tool` 隔离）、`typst`（单文件二进制）、`docling`（经 `uv tool` 隔离）、`libreoffice`（老格式转换与 Office 转图） | 多栏数字 PDF 高保真直翻、百页手册秒级双语编译、复杂扫描合并表深度解析、老格式 `.doc/.xls` 无损升格 |

## 二、他人拿到技能后的按需配置命令

1. **只用基础功能 / 云电脑环境**：无需安装任何依赖，直接运行即可。
2. **安装本机推荐核心环境（独立隔离在 `$HOME/.local/share/industrial-doc-translate/.venv`）**：

```bash
bash "$SKILL_DIR/scripts/doctor.sh" --setup core
```

3. **按需补装高阶可选工具**（可挑单个装，也可一键装齐）：

```bash
# 仅装复杂 PDF 原样直翻（BabelDOC）
uv tool install --python 3.12 pdf2zh-next

# 仅装百页手册秒级双语排版（macOS）
brew install typst

# 仅装复杂扫描 PDF 合并表解析（体积较大，按需）
uv tool install --python 3.12 docling

# 仅装老格式 .doc/.xls 转换（macOS，按需）
brew install --cask libreoffice
```

## 三、云电脑 Fallback 降级与旧缓存防护

- **诚实降级**：当云电脑未预装 `PyMuPDF` / `lxml` / OCR 时，自动关闭对应原位写回与 PDF 抽字入口，改提供：Office 独立双语对照表、HTML/Chromium 美化排版、或导出 SQLite 任务包回本机继续高保真排版（零重复翻译）。**绝不在缺 PDF 抽字库时假装能自动切模式 B。**
- **4 版本戳防旧 VM 缓存冲突**：每次运行打印 `build_version`、`glossary_version`、`template_version`、`manifest_schema_version`；旧版脚本打开高版本 `manifest_schema_version` 的任务数据库时直接拒绝续写，防止写坏已有进度。
- **本机 Pillow 阿拉伯语注意**：若 `doctor.sh` 提示本机 `Pillow` 未编译 `raqm/HarfBuzz`，涉及阿拉伯语 RTL 图文渲染时自动改走 Chrome HTML→PNG 或 Typst，避免字符断开倒序。
