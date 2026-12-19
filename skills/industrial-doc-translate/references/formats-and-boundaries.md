# 多格式与图片安全边界

所有格式以**“绝不静默算错数据、绝不篡改零件外形与公差、失败保留原件并给干净退路”**为最高原则。

## 一、Excel（`.xlsx`，`adapter_xlsx.py`）

1. **逐格建单，严禁按 `sharedStrings.xml` 暴力去重**：
   - **公式静默算错陷阱**：如 `=IF(A2=B2,1,0)` 不含双引号，仅翻 A2 而 B2 未同步会导致结果静默翻转；`extract` 自动扫描公式依赖（含 `INDIRECT`/`OFFSET` 全表保护），将受引用单元格标为 `formula_dependency_protected`。
   - **同词多义陷阱**：按 `Sheet + 表头 + 列角色` 隔离 `cache_key`（如「套」在零件名列为 `Sleeve`、计量单位列为 `Set`；「黑」在表面处理列为 `Black Oxide`、颜色列为 `Black`）。
   - **无共享串表兼容**：同时覆盖 `t="s"` 与 `t="inlineStr"`。
2. **保守活表策略**：复杂活公式表保留原表不冒险硬改，使用 `export-bilingual-xlsx`（`openpyxl`）导出含「双语对照 + 汇总」双 Sheet 的独立工作簿。
3. **现代单元格嵌图保护**：
   - 严禁模式 A 用 `openpyxl` load→save 覆盖回存——会清空 WPS `DISPIMG`（`xl/cellimages.xml`）与 Excel 365 单元格图（`xl/richData/` + `xl/metadata.xml` + `vm="..."`）。
   - `apply` 走 `zipfile + lxml` 手术级直改并解耦追加 `sharedStrings`，写后逐张校验 `DISPIMG`、`richData`（支持多 `metadataTypes`）、`xl/media/*` SHA-256 与公式 100% 一致。
   - 默认不改公共 `styles.xml`、列宽与行高，并在返回 JSON 中通过 `overflow_warnings` 报告译文视觉宽度超原文 `1.6×` 的单元格坐标。

## 二、Word（`.docx`，`adapter_docx.py`）

- **强制 `lxml` 写回**：标准库 `ElementTree` 会丢失仅在 `mc:Ignorable` 中引用的命名空间声明；`extract` 保持 100% 标准库，`apply` 缺失 `lxml` 时直接拒写。
- **结构与 Run 合并红线**：正文、任意深度嵌套表格、`word/header*.xml`、`word/footer*.xml` 与可选文本框（`--include-textbox`，`mc:AlternateContent` 严格只抽 `<mc:Choice>` 防双写，写回同步回填 `<mc:Fallback>`）均按屏障安全分段；合并被 `w:proofErr`/`w:rsidR` 打碎的等价 Run，跨样式/超链接/书签/修订用 `<r id="1">...</r>` 标记，严格跳过 `<w:instrText>`/`<w:fldChar>` 域与 `<w:del>`。
- **失败原段保留**：多样式 `<r id>` 或 `<x id>` 归属校验失败时严禁粗暴塞回主样式 Run，保留原段不动并写入 `skipped` 清单；写后自动强验 XML、域代码、超链接、书签、`word/media/*` 与 `mc:Ignorable`，可选 `--verify-libreoffice` 用隔离 Profile 转 PDF 验真。
- **已知 P2 边界**：含 `<r id>` 的多样式段落若译文含未转义裸 `&` 或 `<`（如 `Q&T`），会被 XML 校验拦截并安全跳过保留原文，需写作 `&amp;` / `&lt;`。

## 三、PDF（`adapter_pdf.py`）

- **大文件只切任务、不物理拆页**：跨页切分原件会毁掉内部链接、目录书签并重复嵌字；`--pages preview-risk` 自动跳过封面目录抽选正文/密表/图文各 1 页，在完整原件副本按页回填并执行 `subset_fonts()`（实测可显著压缩嵌字体积）。
- **副本试排安全闸门**：`apply` 自动保护与链接 `rect` 或插图 `bbox` 重叠的区域；每块先在临时空白页试排 `insert_htmlbox` 校验 `spare_height >= 0`、`scale >= 0.55` 且等效字号 `>= 5.0pt`，通过才采样原底色 `redact` 回填，否则保留原文并汇总输出至 `--overflow-html`。
- **本机满血扩展**：支持 `export-babeldoc-glossary`（导出 BabelDOC CSV，过滤危险缩写）、`run-babeldoc`（多栏数字 PDF 直翻，调用 `pdf2zh_next`）与 `parse-docling`（复杂扫描合并表解析，调用 `docling`）；扫描页在探查与抽取阶段标 `needs_ocr`。

## 四、图片翻译（`adapter_image.py`，4 档优先级）

1. **第一优先：原图 + 外置双语对照表**（零毁图风险，本机与云电脑立即可用）。
2. **第二优先：工程图三件套（`render-three-piece`）**：输出 ① `01_original_untouched`（强验 SHA-256 一致）+ ② `02_annotated_numbered.png`（高对比编号气泡，自动避让锁定尺寸区，`badge_overlaps_locked == 0`）+ ③ `03_bilingual_legend.html/png`；本机默认 `RapidOCR`（`∅/Φ/φ` 归一 `Ø`），云电脑支持 `--ocr json --ocr-json`。
3. **第二优先：宣传图美化重排（`render-poster`）**：原图 base64 原样嵌入，经 Chrome 模板出 2× 高清 PNG，不篡改主体。
4. **第三优先：白底纯色区原位安全替字（`render-inplace`）**：仅对低方差白底、无斜线/轮廓压字（OpenCV 边界环方差 + 穿透率 + `HoughLinesP` 拦截）且不碰锁定区的框替字，强制断言 `outside_mask_max_diff == 0` 与 `locked_max_diff == 0`；阿语等 RTL 自动走 Chrome 切片贴回；拒擦区转外置图例。
5. **已知 P2 边界**：
   - 铭牌紧凑原框为守住 `outside_mask_max_diff == 0` 会自动缩字，较长英译在极窄框内字号偏小但完整无截断；
   - 部分中文字体下 RapidOCR 可能将全角中点 `N·m` 识别为 `N. m`，关键工程图纸建议默认走三件套或人工复核 OCR 文本。

## 五、美化排版与双语对照（`render_beautify.py`）

- **Chrome / Typst 双引擎**：`--engine chrome` 用 `templates/industrial.html` 出精排 PDF/2× PNG；`--engine typst` 用 `templates/industrial.typ` 秒级编译多页手册（含 TOC 书签与跨页重复表头），无 `typst` 时自动回退 `chrome`。
- **RTL BiDi 工程符号隔离**：阿语等 RTL 输出自动对含 `≥≤±Ø∅Φ`、数字公差单位（如 `≥720h`、`85 ±5 N·m`、`Ø42.0 ±0.05 mm`）及标准件号片段施加 LTR 隔离（Chrome 用 `<bdi dir="ltr">`，Typst 用 `#box(text(dir: ltr)[...])`），杜绝比较符镜像翻转或单位倒排。
- **原文覆盖清单**：每次渲染生成 `coverage_report.json` 并强制校验 `missing_count == 0`。
