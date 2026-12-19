# 按需环境配置与双端适配

本技能遵循**「默认本机满血为主 + 别人拿到按需配置 + 云电脑轻量 Fallback」**原则，绝不强迫每个使用者一上来就下载数 GB 重型依赖。官方支持 **中文（`zh`）、英文（`en`）、德语（`de`）、西班牙语（`es`）、俄语（`ru`）5 语种（全 LTR）**。

## 一、统一解释器入口（消除多版本 Python 找不到依赖）

本机存在系统 Python 与独立 `.venv` 并存时，所有脚本统一经 `doctor.sh run` 调用：

```bash
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/probe.py" <输入文件> --out work/probe.json
```

`doctor.sh` 自动按顺序查找 `${VENV_DIR}/bin/python`（macOS / Linux）→ `${VENV_DIR}/Scripts/python.exe`（Windows）→ `python3` → `python`，本机命中满血环境、云电脑无缝回退系统 Python 零安装底座。

## 二、运行环境四档能力（自动探测，按需开放）

运行 `bash "$SKILL_DIR/scripts/doctor.sh"` 后，脚本自动探测当前机器并点亮对应档位（`pymupdf` 严格按实际 `import pymupdf` 探测，Chrome 同时覆盖 macOS / Linux / Windows 常规路径）：

| 档位 | 适用人群与环境 | 包含组件 | 解锁能力 |
| --- | --- | --- | --- |
| **L0 零安装基础层** | 任何带 Python 3.10+ 的机器、**云电脑 Fallback** | **100% Python 标准库**（`python3 -I -S` 断网可跑） | 环境与文件探查、Excel/Word 文本抽取、图片 `--ocr json` 建单、5 包 250 词库与快照冻结、SQLite 清单/断点恢复、并发 API 执行器、语义 QA、BabelDOC 词表导出与 HTML 对照生成 |
| **L1 浏览器排版层** | 本机自带 Chrome 或云电脑自带 Chromium | 系统已有 Chrome / Chromium（零额外装包） | `render_beautify.py --engine chrome` 5 语种精排 PDF/2× PNG、宣传图 2× 重排、双语图例渲染 |
| **L2 本机推荐主力层（`--setup core`）** | **默认本机电脑推荐安装**（独立 `uv` 虚拟环境，不污染全局 Python） | `lxml`、`pymupdf`、`pdfplumber`、`pikepdf`、`pypdfium2`、`openpyxl`、`python-docx`、`docxtpl`、`pillow`、`opencv-python-headless`、`rapidocr`、`onnxruntime`、`pyyaml`、`httpx`、`openai` | Word/Excel 手术级保真回填（护 `DISPIMG`/`richData`/`mc:Ignorable`/`w:sdt`）与独立 `.xlsx` 对照表、PDF 风险抽样/邻行防误擦试排/字体子集化、本机 RapidOCR 工程图三件套与无损 PNG/RGBA 原位替字 |
| **L3 本机高阶可选层（`--setup pro`）** | 有复杂多栏 PDF、百页双语手册、扫描合并表或老 `.doc/.xls` / Office 转 PDF 需求时按需安装 | `pdf2zh-next`（BabelDOC）、`typst`、`docling`、`libreoffice` | 多栏数字 PDF 高保真直翻、百页手册 Typst 秒级双语编译（缺 `typst` 自动回退 `chrome`）、复杂扫描合并表解析、老格式升格与 `--verify-libreoffice` 隔离转 PDF 验真 |

## 三、他人拿到技能后的按需配置命令

1. **只用基础功能 / 云电脑环境**：无需安装任何依赖，直接通过 `doctor.sh run` 运行即可。
2. **安装本机推荐核心环境（独立隔离在 `$HOME/.local/share/industrial-doc-translate/.venv`）**：

```bash
bash "$SKILL_DIR/scripts/doctor.sh" --setup core
```

3. **按需补装高阶可选工具**（可挑单个装，也可 `--setup pro` / `--setup all` 一键装齐；任一步安装失败立即返回非零退出码）：

```bash
uv tool install --python 3.12 pdf2zh-next   # 复杂多栏 PDF 原样直翻（BabelDOC）
brew install typst                           # 百页手册秒级双语排版（macOS）
uv tool install --python 3.12 docling        # 复杂扫描 PDF 合并表解析（体积较大）
brew install --cask libreoffice              # 老格式 .doc/.xls 转换与 Word/Excel 转 PDF 验真
```

## 四、云电脑 Fallback 降级、版本与字体注意

- **诚实降级**：当云电脑未预装 `lxml` / `PyMuPDF` / `RapidOCR` 时，原位写回脚本明确报错拒绝冒险写入（严禁用标准库 `ElementTree` 回写 Word/Excel），改为交付独立双语 HTML、Chrome 美化排版，或导出 SQLite 任务包回本机继续高保真回填（零重复翻译）。
- **4 版本戳防旧 VM 缓存冲突**：每次探查打印 `build_version`（`1.0.0`）、`glossary_version`、`template_version`、`manifest_schema_version`；旧版脚本打开高版本任务库直接拒写。
- **5 语种字体覆盖**：Chrome / Typst 模板均优先加载比例拉丁/西里尔字体（`Helvetica Neue` / `Arial` / `DejaVu Sans`），再回退 CJK 字体（`Hiragino Sans GB` / `PingFang SC` / `Noto Sans CJK SC`），确保中、英、德（`äöüß` 与长复合词折行）、西（`áéíóúñ¿¡`）、俄（西里尔字母）及工程符号（`Ø±≥≤Ra`）排版清晰。
- **macOS Headless LibreOffice CJK 字体（已知 P2 边界）**：在 macOS 上用无头 `soffice --headless --convert-to pdf` 渲染含中文的 Word/Excel 预览时，若发现系统未自动挂载中文字体，可通过 `FONTCONFIG_FILE` 指向含 `/System/Library/Fonts` 与 `/Library/Fonts` 的临时配置即可正常出字（源 `.docx`/`.xlsx` 文件本身无损）。
