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
| **L1 浏览器排版层** | 本机自带 Chrome 或云电脑自带 Chromium | 系统已有 Chrome / Chromium（零额外装包） | 标配图文双语重排（`render_bilingual_doc.py`，正文重排 + 无损裁图嵌入）、`render_beautify.py --engine chrome` 5 语种精排 PDF/2× PNG、宣传图 2× 重排、双语图例渲染 |
| **L2 本机推荐主力层（`--setup core-lite`）** | **默认本机电脑推荐安装**（独立 `.venv`，约 90 MB，**零 PyTorch 依赖**） | `lxml`、`pymupdf`、`pdfplumber`、`pikepdf`、`pypdfium2`、`openpyxl`、`python-docx`、`docxtpl`、`pillow`、`pyyaml`、`httpx`、`openai` | Word/Excel 手术级保真回填（护 `DISPIMG`/`richData`/`mc:Ignorable`/`w:sdt`）与独立 `.xlsx` 对照表、PDF 风险抽样/邻行防误擦试排/字体子集化；图片/图纸/扫描 PDF **默认优先走豆包或宿主多模态视觉模型识图** |
| **L3 本机高阶可选层（`--setup pro`）** | 有复杂多栏数字 PDF、百页双语手册或老 `.doc/.xls` / Office 转 PDF 需求时按需安装 | `pdf2zh-next`（BabelDOC）、`typst`、`libreoffice`（不含 `docling`） | 多栏数字 PDF 高保真直翻、百页手册 Typst 秒级双语编译（缺 `typst` 自动回退 `chrome`）、老格式升格与 `--verify-libreoffice` 隔离转 PDF 验真 |

## 三、首次使用交互引导与按需组件勾选（v1.1.1）

任何人首次在自己电脑或豆包云电脑上调用本技能时，Agent 应先跑只读体检 `bash "$SKILL_DIR/scripts/doctor.sh" --first-run-check`：

1. **自动识别宿主环境与视觉优先策略**：
   - 图片、工程图纸、扫描 PDF 与复杂扫描合并表**默认优先直接调用豆包或宿主多模态视觉模型**（结合 5 套工业词库），免装本地 PyTorch / Docling / 重型 OCR。
   - `cloud_desktop`（豆包云电脑/容器）：默认推荐 `minimal`（0 MB 零安装）。
   - `local_desktop`（本机 Mac/PC）：默认推荐 `core-lite`（~90 MB，零 PyTorch 兼容风险）。
2. **用大白话展示可选组件表让用户按需勾选**（已安装的自动标绿跳过，未选的大件绝不强装）：
   - `minimal`（0 MB）：豆包云电脑默认，零下载，直接用标准库 + 豆包原生多模态识图 + HTML/Chrome 排版。
   - `core-lite`（~90 MB，本机推荐）：独立 `.venv` 高保真回填 Word/Excel/PDF（兼容无 `uv` 机器自动退回 `python3 -m venv`）。
   - `libreoffice`（~600 MB，可选）：老 `.doc/.xls` 升格与 `--verify-libreoffice` 验真。
   - `typst`（~40 MB，可选）/ `babeldoc`（~200 MB，可选）：百页双语手册秒级编译 / 复杂多栏数字 PDF 直翻。
   - `ocr`（~150 MB，纯离线兜底可选）：仅当宿主无视觉模型或要求 100% 离线识图时才装 RapidOCR。
   - `docling`（已移出推荐与 `--setup pro`）：强依赖 PyTorch（~1.5 GB），在老 Intel Mac、非 3.12 Python 或部分 Windows/云电脑上易出现兼容问题，仅保留手动 `--setup docling` 给极少数纯离线重排场景。
3. **保存首启偏好不重复打扰**：执行对应安装命令后自动写入 `$HOME/.local/share/industrial-doc-translate/.setup_profile.json`，下次直接开翻；日后遇到新文件类型需补装某组件时，再跑单组件命令即可：

```bash
bash "$SKILL_DIR/scripts/doctor.sh" --setup minimal                                    # 豆包云电脑/零安装（默认走豆包多模态）
bash "$SKILL_DIR/scripts/doctor.sh" --setup core-lite                                  # 本机推荐轻量核心（~90MB，零 PyTorch）
bash "$SKILL_DIR/scripts/doctor.sh" --setup custom --components core-lite,libreoffice  # 按需任意组合
bash "$SKILL_DIR/scripts/doctor.sh" --setup ocr                                        # 仅纯离线场景手动补装 RapidOCR
```

## 四、云电脑 Fallback 降级、版本与字体注意

- **诚实降级**：当云电脑未预装 `lxml` / `PyMuPDF` / `RapidOCR` 时，原位写回脚本明确报错拒绝冒险写入（严禁用标准库 `ElementTree` 回写 Word/Excel），改为交付独立双语 HTML、Chrome 美化排版，或导出 SQLite 任务包回本机继续高保真回填（零重复翻译）。
- **4 版本戳防旧 VM 缓存冲突**：每次探查打印 `build_version`（`1.3.0`）、`glossary_version`、`template_version`（`1.2.0`）、`manifest_schema_version`；旧版脚本打开高版本任务库直接拒写。
- **5 语种字体覆盖**：Chrome / Typst 模板均优先加载比例拉丁/西里尔字体（`Helvetica Neue` / `Arial` / `DejaVu Sans`），再回退 CJK 字体（`Hiragino Sans GB` / `PingFang SC` / `Noto Sans CJK SC`），确保中、英、德（`äöüß` 与长复合词折行）、西（`áéíóúñ¿¡`）、俄（西里尔字母）及工程符号（`Ø±≥≤Ra`）排版清晰。
- **macOS Headless LibreOffice CJK 字体（已知 P2 边界）**：在 macOS 上用无头 `soffice --headless --convert-to pdf` 渲染含中文的 Word/Excel 预览时，若发现系统未自动挂载中文字体，可通过 `FONTCONFIG_FILE` 指向含 `/System/Library/Fonts` 与 `/Library/Fonts` 的临时配置即可正常出字（源 `.docx`/`.xlsx` 文件本身无损）。
