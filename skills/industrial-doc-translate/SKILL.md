---
name: industrial-doc-translate
description: 细分行业通用多格式翻译：面向汽配与制造业术语，电子件默认原件格式直翻；扫描件/双语版提供「原版式保护」与「图文重排」双模式（图与密集数值表均保原图防改错），支持先看对比预览再选型。
version: 1.3.0
author: Kelin Pan (kelinpan0524-cell), Antigravity
license: MIT
platforms: [macos, linux, windows]
metadata:
  version: "1.3.0"
  display_name: 禾田多格式与图纸翻译
  display_description: 面向汽配与制造业的中/英/德/西/俄五语多格式翻译（内置 250 条工业词库）。可编辑 Word/Excel/电子版 PDF 默认优先原件格式直翻；扫描件、图片与双语版提供「原版式保护模式（正文原位换译文、图表原像素不动）」与「图文重排版（正文清爽重排 + 图表无损裁切嵌入）」双选，支持先看对比案例或 1 页试翻预览再拍板，零 PyTorch 依赖。
  hermes:
    tags: [翻译, 制造业, 汽配, 术语, 多格式, Excel, PDF, Word, 图片]
    related_skills: []
---

# 制造业与细分行业通用多格式翻译

> `$SKILL_DIR` 指本技能目录，执行脚本前替换为实际路径。本技能专注纯粹翻译与排版，**不内置脱敏流程**；涉密文件请先在外部脱敏后再交本技能处理。**官方支持 5 语种（全 LTR）：中文（`zh`）、英文（`en`）、德语（`de`）、西班牙语（`es`）、俄语（`ru`）。**

默认按**本机电脑为主力**（独立 `.venv`，按需装齐工具链），同时保留 **100% Python 标准库零安装底座**，可在云电脑等受限环境中自动降级兜底。所有格式均通过 `doctor.sh run` 统一调用，**一源文件对应一份独立 SQLite 任务清单**，支持原样直翻、美化重排、双语对照、大文件风险试翻与断点续跑。

## When to Use

- 翻译汽车零部件（底盘、NVH、紧固件）、制造工艺与材料、IATF 16949 质量体系、外贸单证（报价表、BOM、技术协议、手册、产品图/工程图）。
- 需要**保持原样格式/公式/嵌图/域代码/书签**，或在原文基础上**美化排版 / 双语对照 / 工程图三件套**，或处理**几十上百页大文件**。

不适用：纯聊天短句随手翻（直接对话即可）；需要脱敏/隐去真实客户名（先走 `contract-redact`）；RTL 语种专业排版。

## Prerequisites（首次使用智能引导，组件全部可选）

1. **先做 1 秒环境与首启体检**（只读，自动区分本机电脑 vs 豆包云电脑/受限容器，并列出已装与可选组件）：

```bash
bash "$SKILL_DIR/scripts/doctor.sh" --first-run-check
```

2. **首次使用按环境弹出“可选组件菜单”让用户勾选**（当 `is_first_run: true` 时，**先问用户再装，绝不静默下载大包**；选完写入 `.setup_profile.json`，后续不再打扰）：
   - **视觉识别默认优先走豆包/宿主多模态模型**：工程图纸、外文图片、扫描版 PDF 及复杂扫描合并表，**默认直接交给豆包多模态或当前宿主视觉模型识别并结合 5 套工业词库翻译**，无需在本地安装 PyTorch、Docling 或重型本地 OCR，免去跨平台兼容坑且识别更准。
   - **豆包云电脑 / 受限容器（默认推荐 `minimal`）**：零安装秒用（纯 Python 标准库 + 豆包原生多模态识图 + HTML/Chrome 排版）；仅当要高保真原位写回 `.docx/.xlsx` 时才按需选 `core-lite`（~90MB），**默认不装** RapidOCR / LibreOffice / Docling。
   - **本机电脑 macOS / Windows / Linux（默认推荐 `core-lite`，零 PyTorch 依赖）**：
     - `core-lite`（~90MB，推荐）：独立 `.venv` + Word/Excel/PDF 高保真原位回填（不污染系统 Python，无 `uv` 自动回退 `python3 -m venv`；图片/扫描件默认走豆包/宿主多模态视觉模型）
     - `libreoffice`（~600MB，可选）：老版 `.doc/.xls` 升格与转 PDF 验真
     - `typst`（~40MB，可选）/ `babeldoc`（~200MB，可选）：百页双语手册秒级编译 / 复杂多栏数字 PDF 直翻
     - `ocr`（~150MB，纯离线兜底可选）：仅当宿主无视觉识图能力或需 100% 离线跑图时才装 RapidOCR；`docling`（依赖 PyTorch 约 1.5GB，易出兼容问题）已移出推荐与 `--setup pro` 套餐，默认不再推荐安装。

```bash
bash "$SKILL_DIR/scripts/doctor.sh" --setup minimal                                # 云电脑/零安装模式（默认走豆包多模态）
bash "$SKILL_DIR/scripts/doctor.sh" --setup core-lite                              # 本机推荐轻量核心（~90MB，零 PyTorch）
bash "$SKILL_DIR/scripts/doctor.sh" --setup custom --components core-lite,typst    # 按用户勾选自由组合
bash "$SKILL_DIR/scripts/doctor.sh" --setup core                                   # 仅纯离线场景（core-lite + 本地 RapidOCR）
```

> **大文件多页 PDF 与大量图片批量处理须知（坚持视觉模型优先，不退回本地 OCR）**：
> - 多页文字 PDF：先走 `probe.py` 评估页数与扫描页占比，按 `--pages preview-risk` 或分段页码配合 SQLite 清单断点续跑；
> - **多页扫描 PDF 与大量图片（如 10–50 张图）**：**依然优先走豆包/宿主多模态视觉模型**（而非退回本地 RapidOCR/Docling），通过**每批 3–6 张/页并发分批识图 + 逐批写入任务清单/汇总双语报告 + 及时释放中间大图内存**解决上下文与内存上限问题。详见 [按需环境配置](references/env-setup.md)。

## Procedure（5 步闭环）

1. **探查文件与环境（零改动）**：统一经 `doctor.sh run` 调用（自动优先用独立 `.venv`，无则回退系统 Python）：

```bash
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/probe.py" <输入文件或目录> --out work/probe.json
```

2. **自动推荐最佳实践 + 对比预览选型**：按探查结果给出逐文件可执行方案，用户一键确认或只改其中一项（详见 [工作流与五维模式](references/workflow-and-modes.md) 与 [内置样式对比预览](examples/mode_comparison_preview.html)）：
   - **电子件第一默认：原件格式直翻（亦支持任选全部多种样式）**：Word、Excel 与可编辑电子版 PDF **默认优先原件格式直翻**（保原版面/样式/公式/嵌图），同时**同样支持按用户需求切换为下方任意样式**（如双语重排、左原图右中文对开、原版式保护或独立双语对照表）。
   - **扫描件 / 图片 / 双语版（4 种样式供用户预览后自选，均守住“工程图与密集数值表保留原图，绝不靠 OCR 改错数字”，且须明确提醒精确度、速度与效率差异）**：
     - **样式 1 · 左原图 + 右中文对开**（`render_preserve_layout.py --mode spread`）：**精确度★★★★★ / 速度与大批量效率最高★★★★★**，左页完整原件零改动、右页干净中文对照与表头导读，最适合几十~几百份大批量或发灰歪斜扫描件。
     - **样式 2 · 原版式保护模式**（`render_preserve_layout.py --mode inline-footer`）：**单页最像原件★★★★★ / 速度★★★★☆**，正文、图表纯文字表头与图注均原位换矢量中文（保修订黄底与表头底色），仅锁死数值行与工程线条区像素不动，极少压线词才页底简注。
     - **样式 3 · 图文双语重排版**（`crop_visuals.py` + `render_bilingual_doc.py --layout stacked`）：**精读校对最佳★★★★★ / 速度★★★☆☆**，正文清爽上下双语重排，图表与密集数值表无损裁切嵌入。
     - **样式 4 · 图文纯中文重排版**（`render_bilingual_doc.py --layout monolingual`）：**扫读最快★★★★★ / 页数近原件**，正文留纯中文、图表保原图无损裁切 + 表头中文导读。
   - **开工前先看预览**：遇到扫描件或大批量任务，先展示 `$SKILL_DIR/examples/mode_comparison_preview.png`（或抽客户文件第 1 页用 `generate_mode_preview.py` 现出对比图）再拍板。

3. **抽取建单与分批翻译**：**每个源文件建独立 `.sqlite` 任务库**（建单时冻结词库快照），按需组合 5 个内置词库包（共 250 条唯一工业术语）：

```bash
PACKS="$SKILL_DIR/packs/L0-industrial-core.json,$SKILL_DIR/packs/auto-chassis-mfg.json,$SKILL_DIR/packs/mfg-process-materials.json,$SKILL_DIR/packs/quality-iatf16949.json,$SKILL_DIR/packs/trade-logistics.json"

# 1) Excel（inlineStr/全公式依赖与命名范围保护/WPS DISPIMG + Excel 365 richData 归属）
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/adapter_xlsx.py" extract <输入.xlsx> --db work/xlsx.sqlite --packs "$PACKS" --target-lang en

# 2) Word（正文/嵌套表/内容控件 w:sdt/页眉页脚/可选文本框 Choice-only；跨段域与混合 Run 保护）
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/adapter_docx.py" extract <输入.docx> --db work/docx.sqlite --packs "$PACKS" --target-lang de --include-textbox

# 3) PDF（--pages preview-risk 自动跳过封面目录抽正文/密表/图文各 1 页，或 all / 1-5）
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/adapter_pdf.py" extract <输入.pdf> --db work/pdf.sqlite --packs "$PACKS" --target-lang es --pages preview-risk

# 4) 图片与扫描 PDF（单图与大量多图均优先走豆包/宿主多模态视觉模型，每批 3–6 张结合 5 套词库直接翻译汇总）；
#    仅当宿主无视觉能力、100% 离线或用户明确要像素级气泡编号/无损 PNG 原位替字时，才运行下方 adapter_image.py：
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/adapter_image.py" extract <输入.png> --db work/img.sqlite --packs "$PACKS" --target-lang ru

# 5) 取批翻译：Agent 原生分批（中断可先 recover-running），或配 OPENAI_API_KEY 走并发 API
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/manifest.py" next-batch --db work/xlsx.sqlite --limit 30 --out work/batch_001.in.json
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/manifest.py" commit --db work/xlsx.sqlite --in work/batch_001.out.json
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/manifest.py" recover-running --db work/xlsx.sqlite
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/translate_api.py" --db work/pdf.sqlite --batch-size 20 --concurrency 4
```

4. **安全回填或美化交付**（一律写进独立新路径，原子落盘验收通过后再替换，**严禁覆写原件**；`failed` 项绝不放行进正式交付）：

```bash
# Excel：lxml 手术回填（报 >1.6x 溢出格，不改 styles.xml）；动态跨表公式表另交独立双语表
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/adapter_xlsx.py" apply <输入.xlsx> --db work/xlsx.sqlite --out work/out.xlsx
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/adapter_xlsx.py" export-bilingual-xlsx <输入.xlsx> --db work/xlsx.sqlite --out work/bilingual.xlsx

# Word：lxml 手术回填（保 mc:Ignorable/媒体/域/超链接/书签 + 1-to-1 同步 Fallback + 可选 LibreOffice 验真）
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/adapter_docx.py" apply <输入.docx> --db work/docx.sqlite --out work/out.docx --verify-libreoffice

# PDF 原样直翻（可编辑电子版 PDF 默认优先：副本试排保原版面/链接/TOC 并子集化字体，或 BabelDOC 多栏直翻）：
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/adapter_pdf.py" apply <输入.pdf> --db work/pdf.sqlite --out work/out.pdf --overflow-html work/overflow.html
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/adapter_pdf.py" run-babeldoc <输入.pdf> --out-dir work/babeldoc --packs "$PACKS"

# 扫描件样式 1（左原图+右中文对开，速度/大批量效率最高）与样式 2（原版式保护，单页最像原件）：
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/render_preserve_layout.py" --source <扫描.pdf> --spec work/preserve_spec.json --out work/spread.pdf --mode spread
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/render_preserve_layout.py" --source <扫描.pdf> --spec work/preserve_spec.json --out work/preserve.pdf --mode inline-footer

# 扫描件 / 双语版模式 2：图文重排版（无损裁图 + 正文重排上下双语/纯中文 + 密集数值表原图保真与表头导读）：
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/crop_visuals.py" <原件.pdf> --spec work/crops.json --out-dir work/assets
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/render_bilingual_doc.py" --doc work/bilingual_doc.json --assets work/assets/assets_manifest.json --out work/bilingual.pdf --layout stacked

# 选型对比预览（生成内置 4 栏案例图，或将客户文件第 1 页双模式试翻结果拼成对比预览图与交互 HTML）：
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/generate_mode_preview.py" --compare --spec work/compare_spec.json --out-dir work/preview

# 图片：单张工程图可选三件套，多图/图文报告默认走上方标配图文双语重排版；白底铭牌仅限无损 .png 原位替字
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/adapter_image.py" render-three-piece <输入.png> --db work/img.sqlite --out-dir work/three_piece
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/adapter_image.py" render-inplace <输入.png> --db work/img.sqlite --out work/out.png --legend-out work/legend.html
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/adapter_image.py" render-poster <输入.png> --db work/img.sqlite --out work/poster.png --theme industrial-red

# 逐条审查对照表 / 百页纯文字 Typst 手册（从 SQLite 直接导出，覆盖清单 missing=0 & 独立统计 failed_count）
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/render_beautify.py" --db work/pdf.sqlite --out work/review_table.pdf --engine chrome --layout side-by-side --coverage work/coverage.json
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/manifest.py" export-html --db work/xlsx.sqlite --out work/bilingual_report.html --mode side-by-side
```

5. **强制验收与全量漏斗汇报**：交付前必跑全量漏斗，如实汇报「应翻 / 实翻 / 主动保留 / 跳过 / 待审 / 失败」：

```bash
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/manifest.py" status --db work/xlsx.sqlite
```

## Red Lines（硬底线）

- **绝不覆写原件、绝不跨文件复用任务库**：所有输出入口强校验与输入非同一文件（含相对路径与软硬链）并原子写入；一库只对应一源文件。
- **不改坏活公式与嵌图**：整列/命名范围/共享公式全保护，无法静态确定目标的动态引用拒写原表并交独立双语表；嵌图须核验媒体真实存在。
- **不放行 QA 失败译文**：所有回填与美化输出严格走状态白名单 `('done', 'needs_review')`，`failed` 项一律保原文并标红 `[QA FAILED]`。
- **不擅自缩小技术标准或改错工程量**：严禁将 `ISO 9227` 缩成 `NSS`；严拦截负号（`-40 °C`）、严格比较符（`<`/`>`）与公差基准值（`85 ±5 N·m`）改动。
- **不物理拆页毁 PDF 链接或误擦邻行数字**：大 PDF 完整副本试排并子集化字体，擦除框与邻行文字相交即放弃擦除转外置对照。
- **工程图、示意图、标识绝不 AI 重绘，密集数值表优先保原表裁图**：原图只读零改动，一律由 `crop_visuals.py` 无损裁切后原位嵌入双语正文；密集数值参数/公差表默认保留原表裁切图并配双语表头与注释导读，避免 OCR/视觉识图改错数字；原位替字仅限白底无损 PNG 且落盘强验像素 Diff = 0。

## Verification

```bash
bash "$SKILL_DIR/scripts/doctor.sh" --self-test
```

## References

- [工作流与五维模式](references/workflow-and-modes.md) — 5 语种支持、5 维正交配置、自动询问模板与断点恢复
- [多格式与图片边界](references/formats-and-boundaries.md) — Excel/Word/PDF/图片/美化双引擎安全规则与已知 P2 边界
- [术语体系与语义 QA](references/terminology-and-qa.md) — 5 包 250 词库、词库快照冻结、`<x id/>` 保护与分级 QA 门禁
- [按需环境配置](references/env-setup.md) — L0–L3 四档能力、`doctor.sh run` 统一入口、按需安装与云电脑 Fallback
- [内置样式对比预览案例](examples/mode_comparison_preview.html) — 100% 虚构双栏德英规范实跑的原件 vs 原版式保护 vs 图文双语 vs 纯中文 4 栏可视化对比（另有 [PNG 预览大图](examples/mode_comparison_preview.png)）
