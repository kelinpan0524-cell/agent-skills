---
name: industrial-doc-translate
description: 细分行业通用多格式翻译：面向汽配与制造业术语，支持表格、文档、PDF 与图片原样直翻、美化重排及双语对照，默认本机满血、支持云电脑轻量兜底，含自动询问、断点续传与语义质检。
version: 1.0.0
author: Kelin Pan (kelinpan0524-cell), Antigravity
license: MIT
platforms: [macos, linux, windows]
metadata:
  hermes:
    tags: [翻译, 制造业, 汽配, 术语, 多格式, Excel, PDF, Word, 图片]
    related_skills: []
---

# 制造业与细分行业通用多格式翻译

> `$SKILL_DIR` 指本技能目录，执行脚本前替换为实际路径。本技能专注纯粹翻译与排版，**不内置脱敏流程**；涉密文件请先在外部脱敏后再交本技能处理。

默认按**本机电脑为主力**（按需装齐最合适工具链），同时保留 **100% Python 标准库零安装底座**，可在云电脑等受限环境中自动降级兜底。所有格式围绕一份本地 **SQLite 逐位置任务清单**运转，支持原样直翻、美化重排、双语对照、大文件风险试翻与断点续跑。

## When to Use

- 翻译汽车零部件（底盘、NVH、紧固件）、制造工艺与材料、IATF 16949 质量体系、外贸单证（报价表、BOM、技术协议、手册、产品图/工程图）。
- 需要**保持原样格式/公式/嵌图/域代码/书签**，或在原文基础上**美化排版 / 双语对照 / 工程图三件套**，或处理**几十上百页大文件**。

不适用：纯聊天短句随手翻（直接对话即可）；需要脱敏/隐去真实客户名（先走 `contract-redact`）。

## Prerequisites

1. **先做 1 秒环境体检**（只读，自动识别本机满血工具链或云电脑基础底座）：

```bash
bash "$SKILL_DIR/scripts/doctor.sh"
```

2. **首次在本机使用时按需装环境**（独立虚拟环境，详见 [按需环境配置](references/env-setup.md)）：

```bash
bash "$SKILL_DIR/scripts/doctor.sh" --setup core   # 推荐：uv Python 3.12（lxml/PyMuPDF/openpyxl/RapidOCR 等）
bash "$SKILL_DIR/scripts/doctor.sh" --setup pro    # 可选：BabelDOC / Typst / Docling / LibreOffice
```

## Procedure（5 步闭环）

1. **探查文件与环境（零改动）**：识别格式、公式、嵌图、域代码、页数与能力档位：

```bash
python3 "$SKILL_DIR/scripts/probe.py" <输入文件或目录> --out work/probe.json
```

2. **自动推荐最佳实践并询问用户**：按探查结果给出逐文件可执行方案，用户一键确认或只改其中一项（5 维正交配置见 [工作流与五维模式](references/workflow-and-modes.md)）：
   - 翻什么（全文 / 指定页 / 风险抽样 / 指定表或图）
   - 怎么排（原样直翻 / 美化重排）
   - 怎么呈现（纯译文 / 上下双语 / 左右双语 / 工程图三件套）
   - 怎么翻（行业词库包 + 本次指定译名 `--extra-terms`）
   - 怎么执行（Agent 原生分批 / 并发 API / 断点续跑）

3. **抽取建单与分批翻译**：按格式调用对应适配器写入统一 SQLite 清单，按需组合 5 个内置词库包（`L0-industrial-core.json` + `auto-chassis-mfg.json` + `mfg-process-materials.json` + `quality-iatf16949.json` + `trade-logistics.json`，共 250 条唯一工业术语）：

```bash
PACKS="$SKILL_DIR/packs/L0-industrial-core.json,$SKILL_DIR/packs/auto-chassis-mfg.json,$SKILL_DIR/packs/mfg-process-materials.json,$SKILL_DIR/packs/quality-iatf16949.json,$SKILL_DIR/packs/trade-logistics.json"

# 1) Excel（inlineStr/公式依赖保护/WPS DISPIMG + Excel 365 richData 归属）
python3 "$SKILL_DIR/scripts/adapter_xlsx.py" extract <输入.xlsx> --db work/job.sqlite --packs "$PACKS"

# 2) Word（正文/嵌套表/页眉页脚/可选文本框 Choice-only；跳过域代码与 w:del）
python3 "$SKILL_DIR/scripts/adapter_docx.py" extract <输入.docx> --db work/job.sqlite --packs "$PACKS" --include-textbox

# 3) PDF（--pages preview-risk 自动跳过封面目录抽正文/密表/图文各 1 页，或 all / 1-5）
python3 "$SKILL_DIR/scripts/adapter_pdf.py" extract <输入.pdf> --db work/job.sqlite --packs "$PACKS" --pages preview-risk

# 4) 图片（本机 RapidOCR 或云端 --ocr json --ocr-json boxes.json；自动锁定尺寸线与件号）
python3 "$SKILL_DIR/scripts/adapter_image.py" extract <输入.png> --db work/job.sqlite --packs "$PACKS"

# 5) 取批翻译：Agent 原生零 Key 分批，或配置 OPENAI_API_KEY 走并发 API（含 QA 失败定向重试）
python3 "$SKILL_DIR/scripts/manifest.py" next-batch --db work/job.sqlite --limit 30 --out work/batch_001.in.json
python3 "$SKILL_DIR/scripts/manifest.py" commit --db work/job.sqlite --in work/batch_001.out.json
python3 "$SKILL_DIR/scripts/translate_api.py" --db work/job.sqlite --batch-size 20 --concurrency 4
```

4. **安全回填或美化交付**（一律写进独立输出目录，**绝不覆写原件**；回滚只需删除输出目录）：

```bash
# Excel：lxml 手术回填（报 >1.6x 溢出格，不改 styles.xml）；复杂活表另交独立双语表
python3 "$SKILL_DIR/scripts/adapter_xlsx.py" apply <输入.xlsx> --db work/job.sqlite --out work/out.xlsx
python3 "$SKILL_DIR/scripts/adapter_xlsx.py" export-bilingual-xlsx <输入.xlsx> --db work/job.sqlite --out work/bilingual.xlsx

# Word：lxml 手术回填（保 mc:Ignorable/媒体/域/超链接/书签 + 同步 Fallback + 可选 LibreOffice 验真）
python3 "$SKILL_DIR/scripts/adapter_docx.py" apply <输入.docx> --db work/job.sqlite --out work/out.docx --verify-libreoffice

# PDF：原件副本试排回填（溢出进 overflow.html，保链接/TOC 并做字体子集化）；复杂多栏/扫描可选 BabelDOC / Docling
python3 "$SKILL_DIR/scripts/adapter_pdf.py" apply <输入.pdf> --db work/job.sqlite --out work/out.pdf --overflow-html work/overflow.html
python3 "$SKILL_DIR/scripts/adapter_pdf.py" run-babeldoc <输入.pdf> --out-dir work/babeldoc --packs "$PACKS"
python3 "$SKILL_DIR/scripts/adapter_pdf.py" parse-docling <输入.pdf> --out-dir work/docling

# 图片：工程图默认三件套（零改动原图+编号图+双语图例）；白底清晰铭牌原位替字；宣传图 2× 美化重排
python3 "$SKILL_DIR/scripts/adapter_image.py" render-three-piece <输入.png> --db work/job.sqlite --out-dir work/three_piece
python3 "$SKILL_DIR/scripts/adapter_image.py" render-inplace <输入.png> --db work/job.sqlite --out work/out.png --legend-out work/legend.html
python3 "$SKILL_DIR/scripts/adapter_image.py" render-poster <输入.png> --db work/job.sqlite --out work/poster.png --theme industrial-red

# 模式 B 美化排版与双语对照（Chrome HTML→PDF 或 Typst 秒级多页手册，含 RTL BiDi 工程符号隔离与覆盖清单）
python3 "$SKILL_DIR/scripts/render_beautify.py" --db work/job.sqlite --out work/beautified.pdf --engine chrome --layout side-by-side --coverage work/coverage.json
python3 "$SKILL_DIR/scripts/manifest.py" export-html --db work/job.sqlite --out work/bilingual_report.html --mode side-by-side
```

5. **强制验收与全量漏斗汇报**：交付前必跑全量漏斗，如实汇报「应翻 / 实翻 / 主动保留 / 跳过 / 待审 / 失败」：

```bash
python3 "$SKILL_DIR/scripts/manifest.py" status --db work/job.sqlite
```

## Red Lines（硬底线）

- **不改坏活公式与嵌图**：无法证明计算不变的 Excel 保留原表并交独立双语表；模式 A 严禁 `openpyxl` load→save 毁掉 WPS `DISPIMG` / Excel 365 `richData`。
- **不用标准库回写 Word**：原位回填必须用 `lxml` 保留 `mc:Ignorable`、域代码、超链接与书签；`<r id>` 校验失败原段保留不强塞。
- **不擅自缩小技术标准**：严禁把未指明试验方法的 `ISO 9227` 缩成 `NSS`；所有译文必过分级语义 QA。
- **不物理拆页毁 PDF 链接**：大 PDF 只切翻译任务，在完整副本试排回填并执行字体子集化。
- **工程图绝不用 AI 生图重绘**：原图永远只读零改动，斜线压轮廓框自动拒绝硬擦转外置图例。
- **不直接覆写原文件**：所有产出写入独立输出目录，原件始终完好可随时回滚。

## Verification

```bash
bash "$SKILL_DIR/scripts/doctor.sh" --self-test
```

## References

- [工作流与五维模式](references/workflow-and-modes.md) — 5 个正交决策维度、自动询问模板、风险抽样与断点恢复
- [多格式与图片边界](references/formats-and-boundaries.md) — Excel/Word/PDF/图片/美化双引擎安全规则与已知 P2 边界
- [术语体系与语义 QA](references/terminology-and-qa.md) — 5 包 250 词库、`<x id/>` 保护、官方术语差集抵消与分级 QA 门禁
- [按需环境配置](references/env-setup.md) — L0–L3 四档能力、按需安装、云电脑 Fallback 与字体注意
