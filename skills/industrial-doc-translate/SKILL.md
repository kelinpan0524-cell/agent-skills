---
name: industrial-doc-translate
description: 细分行业通用多格式翻译：面向汽配与制造业术语，支持表格、文档、PDF 与图片原样直翻、美化重排及双语对照，默认本机满血、支持云电脑轻量兜底，含自动询问、断点续传与语义质检。
version: 0.1.0
author: Kelin Pan (kelinpan0524-cell), Antigravity
license: MIT
platforms: [macos, linux, windows]
metadata:
  hermes:
    tags: [翻译, 制造业, 汽配, 术语, 多格式, Excel, PDF, Word, 图片]
    related_skills: []
---

# 制造业与细分行业通用多格式翻译

> `$SKILL_DIR` 指本技能目录，执行脚本前替换成实际路径。本技能专注纯粹翻译与排版，**不内置脱敏流程**；涉密文件请先在外部脱敏后再交本技能处理。

默认按**本机电脑为主力**（按需装齐最合适工具链），同时保留 **100% Python 标准库零安装底座**，可在云电脑等受限环境中自动降级兜底。所有翻译围绕一份本地 **SQLite 逐位置任务清单**运转，支持原样回填、美化重排、双语对照、大文件分批续跑与跨端接力。

## When to Use

- 翻译汽车零部件（底盘、NVH、紧固件）、通用制造工艺与模具、材料与表面处理、IATF 16949 质量文件、外贸单证（报价表、BOM、技术协议、手册、产品图/工程图）。
- 需要**保持原样格式/公式/嵌图**，或在原文基础上**美化排版 / 出双语对照**，或处理**几十上百页大文件**。

不适用：纯聊天短句随手翻（直接对话翻译即可）；需要脱敏/隐去真实客户名（先走 `contract-redact`）。

## Prerequisites

1. **先做 1 秒环境与能力体检**（只读，自动识别本机满血工具链或云电脑基础底座）：

```bash
bash "$SKILL_DIR/scripts/doctor.sh"
```

2. **别人首次拿到本技能时，按需安装本机环境**（不强制一次装齐所有重型依赖，详见 [按需环境配置](references/env-setup.md)）：

```bash
bash "$SKILL_DIR/scripts/doctor.sh" --setup core   # 推荐：独立 uv Python 3.12 环境（lxml/PyMuPDF/RapidOCR 等）
bash "$SKILL_DIR/scripts/doctor.sh" --setup pro    # 可选：加装 BabelDOC / Typst / Docling / LibreOffice
```

## Procedure（5 步闭环）

1. **探查文件与环境（零改动）**：对用户丢入的单文件或目录跑探查，识别格式、公式、嵌图、页数、运行能力与版本戳。

```bash
python3 "$SKILL_DIR/scripts/probe.py" <输入文件或目录> --out work/probe.json
```

2. **自动给出最佳实践并询问用户**：不要把几十个技术参数扔给用户自己拼，直接按探查结果给出**逐文件推荐方案**，让用户一键确认或只改其中一项（5 个正交维度见 [工作流与五维模式](references/workflow-and-modes.md)）：
   - 翻什么（全文 / 指定页 / 指定表 / 指定图）
   - 怎么排（原样直翻 / 美化重排）
   - 怎么呈现（纯译文 / 上下双语 / 左右双语 / 原页对照）
   - 怎么翻（快速 / 标准 / 深度审校 + 行业包 + 本次指定译名）
   - 怎么执行（直接完成 / 风险样张试翻 / 分批执行 / 断点继续）

3. **建立逐位置任务清单并分批翻译**：将每个单元格/段落/图注登记进 SQLite 清单，冻结本轮词库版本，按批取出待翻内容（支持 Agent 原生零配置分批，或配置 API 并发）：

```bash
# Excel 抽取建单（自动识别 inlineStr、公式依赖与 WPS/Excel365 嵌图）
python3 "$SKILL_DIR/scripts/adapter_xlsx.py" extract <输入.xlsx> \
  --db work/job.sqlite --packs "$SKILL_DIR/packs/L0-industrial-core.json,$SKILL_DIR/packs/auto-chassis-mfg.json"

# 取下一批待翻单元（带命中术语与 <x id/> 保护占位）
python3 "$SKILL_DIR/scripts/manifest.py" next-batch --db work/job.sqlite --limit 30 --out work/batch_001.in.json

# 提交译文（自动跑语义 QA + attempt_no 条件提交防乱序覆盖）
python3 "$SKILL_DIR/scripts/manifest.py" commit --db work/job.sqlite --in work/batch_001.out.json
```

4. **安全回填或渲染交付**：
   - **Excel**：无复杂公式冲突的常规表走 `lxml` 手术回填（保护 WPS `DISPIMG` 与公式）；复杂活表默认保留原表不冒险硬改，另交带精确格号的双语对照表/HTML：

```bash
python3 "$SKILL_DIR/scripts/adapter_xlsx.py" apply <输入.xlsx> --db work/job.sqlite --out work/out_translated.xlsx
python3 "$SKILL_DIR/scripts/manifest.py" export-html --db work/job.sqlite --out work/bilingual_report.html --mode side-by-side
```

   - **Word / PDF / 图片**（分期能力与安全边界见 [多格式与图片边界](references/formats-and-boundaries.md)）：PDF 原件副本试排不物理拆页；工程图默认交付三件套（零改动原图 + 独立标注图 + 双语图例），严禁 AI 生图重画零件。

5. **强制验收与全量漏斗汇报**：交付前必跑状态与语义 QA 汇总，向用户如实报告「应翻 / 实翻 / 主动保留 / 跳过 / 待人工确认 / 失败」全量漏斗：

```bash
python3 "$SKILL_DIR/scripts/manifest.py" status --db work/job.sqlite
```

## Red Lines（硬底线）

- **不冒险改坏活公式**：无法证明计算结果不变的 Excel（如 `=IF(A2=B2,1,0)` 依赖中文比较），保留原表并交付带坐标双语对照，严禁按 `sharedStrings` 暴力去重。
- **不静默删嵌图**：模式 A 原样回填严禁 `openpyxl` load→save 删掉 WPS `DISPIMG` / Excel 365 单元格图，并须逐张核对“单元格 ↔ 关系 ↔ 媒体文件”归属。
- **不擅自缩小技术标准**：`concise_alt` 或缩写严禁篡改原技术含义（如仅写 ISO 9227 盐雾试验不得擅自缩成 `NSS`），所有缩略译文必重跑完整 QA。
- **不物理拆页毁 PDF 链接**：大 PDF 默认只切翻译任务，在完整原件副本上回填并执行字体子集化。
- **工程图绝不用 AI 生图重绘**：保护尺寸线、公差框与零件几何轮廓，原件永远只读保留。
- **不直接覆写原文件**：所有产出一律写进独立输出目录，原文件始终保持原样可随时回滚。

## Verification

```bash
bash "$SKILL_DIR/scripts/doctor.sh" --self-test
```

## References

- [工作流与五维模式](references/workflow-and-modes.md) — 5 个正交决策维度、最佳实践自动询问话术、大文件风险试翻与断点恢复
- [多格式与图片边界](references/formats-and-boundaries.md) — Excel/Word/PDF/图片安全回填规则、分期能力边界与双端排版策略
- [术语体系与语义 QA](references/terminology-and-qa.md) — 3 层运行时词库、`<x id/>` 保护校验、分级阻断/告警门禁与 18 项回归样件
- [按需环境配置](references/env-setup.md) — 本机默认满血安装档位、他人按需配置命令、云电脑 Fallback 降级规则与版本缓存防护
