# 术语体系与分级语义 QA 门禁

## 一、术语库结构：5 包 250 词条，运行时零编译依赖

逻辑上保留 4 级覆盖优先级（`本次 --extra-terms 指定 > 企业私有包 > 行业词库包 > L0 工业基础保护`），运行时采用 **预编译 JSON + 纯 Python 首字索引最长覆盖匹配**（零 C 扩展，本机与云电脑通用）：

- `packs/L0-industrial-core.json`：L0 通用工业保护规则——标准号（ISO / IATF / DIN / EN / IEC / GB/T / QC/T / ASTM / SAE / JIS / VDA / ASME / ISPM / ZFN / ZF-Norm）、材料牌号、螺纹规格、件号、GD&T 符号与 Incoterms 禁译正则（使用明确 ASCII 边界 `(?<![A-Za-z0-9])...(?![A-Za-z0-9])`，稳定保护紧邻中文的 `选用EPDM材料`、`按ISO9227试验`），直径符等价归一（`Ø / ∅ / Φ / φ / ø`），以及兼容有无空格的技术标准防缩窄守卫（禁止把未指定方法的 `ISO 9227` / `ISO9227` 缩成 `NSS`）。
- `packs/auto-chassis-mfg.json`（81 条）：汽车底盘、NVH 减震、转向/悬架与紧固件通用术语。
- `packs/mfg-process-materials.json`（70 条）：冲压、热锻、冷镦、压铸、硫化、机加工、热处理、表面处理与工业材料。
- `packs/quality-iatf16949.json`（65 条）：IATF 16949、APQP、PPAP、FMEA、SPC、MSA、8D 与检验放行术语。
- `packs/trade-logistics.json`（55 条）：商业发票、装箱单、关务、物流、包装与外贸交付单证。
- 5 包合计 **250 条唯一中文术语 / 438 个索引词形**，零 ID 重复、零跨包冲突。每条含 `zh`、`aliases`、`en`、`safe_short` 与 `forbidden`。
- **词库快照冻结与指纹**：建单时通过 `manifest.store_glossary_snapshot` 将全部 pack 内容与排序后的 `extra_terms`（按内容 SHA-256 指纹计入 `version_tag`）冻结进 `job_meta['glossary_snapshot_json']`；提交与恢复质检必须加载该快照，快照缺失直接报错拒绝质检；修改 `--extra-terms` 时旧缓存与旧译文自动失效清理。

## 二、保护占位符与校验铁律

1. **优先留在程序侧**：纯件号、纯数值/符号、纯 DNT 编码、活公式与嵌图单元格直接标 `translatable = 0`，不送入模型。
2. **句内实体硬掩码 `<x id="P1"/>`**：OE 号、材料牌号、标准号、GD&T 符号在送翻前掩码为 `<x id="P1"/>`，提交时由 `manifest.py` 自动还原并校核。
3. **双检占位符与样式绑定**：校验 XML 合法性、标签数量相等，以及 Word 多样式 `<r id>` 与 `<x id>` 的归属绑定未互换；严禁空字符串/纯空白译文通过 QA。失败由 `translate_api.py` 附 `qa_blockers_to_fix` 定向重试最多 2 轮，仍失败标 `failed` 且绝不进入任何正式交付。

## 三、分级语义 QA 门禁（`glossary_qa.py`）

| 检查项 | 级别 | 校验逻辑 | 失败处置 |
| --- | --- | --- | --- |
| 原文件/XML 结构损坏、公式受损、嵌图缺失或媒体归属异常 | **🔴 Blocker** | ZIP/XML 解析、公式字节级核对、`DISPIMG`/`richData`/域代码/媒体真实存在与 SHA-256 一致 | 禁止正式交付 |
| OE 号、件号、材料牌号、标准号异常 | **🔴 Blocker** | ASCII 边界精确掩码与逐字比对（含 `Ø/∅/Φ` 归一） | 定向重试 / 阻断 |
| 正负号、尺寸、公差组合（`85 ±5 N·m`）、严格/非严格比较符（`<`/`>`/`≥`/`≤`）、单位异常 | **🔴 Blocker** | 先按 `_neutralize_term_num_diffs` 抵消已命中官方术语自带差集，再把符号+基准值+公差+单位作为整体及顺序联合核对（拦截 `-40°C→40°C`、`<5→>5`、`85 ±5→58 ±5`） | 定向重试 / 阻断 |
| 未批准的缩写篡改技术标准 | **🔴 Blocker** | 拦截 `ISO 9227` / `ISO9227` 未指明方法却缩成 `NSS`/`AASS`/`CASS` | 阻断并重译 |
| 空译文、段落缺失、重复或 `<x>`/`<r>` 占位符损坏 | **🔴 Blocker** | 清单逐条核销 + 非空校验 + XML 绑定解析 | 补齐后重验 |
| 强制术语错误或命中 `forbidden` 禁用词 | **🔴 Blocker** | 忽略大小写与词边界检索 | 定向重译 |
| 普通数量、千分位、序号差异 | **🟡 Warn** | 先规范化千分位（`1,000`↔`1000`）、中英序号（`第一`↔`1st`）并抵消官方术语自带数字后比对 | 仅告警不阻断 |
| 一般术语偏好不一致 / 源语残留 / 溢出风险 | **🟡 Warn** | 精确到页/段/格号输出，不因单点告警作废整份文档 | 写入质检清单人工复核 |

> **官方词库自带数值/标准防误杀机制（Q03）**：如 `全检` → `100% Inspection / 100% Insp.`、`熏蒸木托盘` → `ISPM 15 Heat-Treated Wooden Pallet`、`T6热处理` → `Solution Heat Treatment and Artificial Aging`。QA 按同句命中的所有词形（含 canonical + 别名）统计配额精准抵消自带差集，同句其余真实公差（如 `≥28°` 改为 `≤28°`）与参数顺序仍 100% 硬阻断。

## 四、验收必报全量漏斗与回归覆盖

每次交付必须报告：**应翻 / 实际已翻 / 主动保留 / 跳过 / 待人工确认 / 失败** 六项计数；`failed` 项绝不混入正式交付。

自动化回归（`tests/test_industrial_translate.py` + `tests/test_e2e_scenarios.py`）覆盖：P0-01 禁覆写原件与原子落盘、P1-01 至 P1-14 全部对抗用例，以及 E01–E05、W01–W02、P01–P03、I01–I04（5 语种 `zh`/`en`/`de`/`es`/`ru` + RGBA 透明 PNG 落盘复检）、Q01–Q03、L01–L03 与 V01。
