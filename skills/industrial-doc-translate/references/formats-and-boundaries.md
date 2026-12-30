# 多格式与图片安全边界

所有格式以**“绝不覆写原件、绝不静默算错数据、绝不篡改零件外形与公差、绝不放行 QA 失败译文”**为最高原则。官方支持 **中文（`zh`）、英文（`en`）、德语（`de`）、西班牙语（`es`）、俄语（`ru`）5 语种（全 LTR）**。

所有输出入口统一调用 `manifest.assert_safe_output_path`（拦截相对路径、软链/硬链指向原件）并先写临时副本、验收通过后再 `os.replace` 交付；一任务库严格只对应一源文件（`assert_single_source`），所有查询限定 `file_hash` 与状态白名单 `('done', 'needs_review')`。

## 一、Excel（`.xlsx`，`adapter_xlsx.py`）

1. **逐格建单，严禁按 `sharedStrings.xml` 暴力去重**：
   - **公式静默算错防护**：`extract` 自动扫描直接引用、范围引用、整行/整列引用（`A:A`、`2:5`）、`<definedNames>` 命名范围与共享公式依赖，受引用格标 `formula_dependency_protected`；遇无法静态确定目标的跨表动态引用（`INDIRECT`/`OFFSET`），标记 `unsafe_dynamic_formulas=1`，`apply` 拒绝原样回填并引导改用 `export-bilingual-xlsx`。
   - **同词多义隔离**：按 `Sheet + 表头 + 列角色` 隔离 `cache_key`（如「套」在零件名列为 `Sleeve`、计量单位列为 `Set`；「黑」在表面处理列为 `Black Oxide`、颜色列为 `Black`）。
   - **无共享串表兼容**：同时覆盖 `t="s"` 与 `t="inlineStr"`。
2. **现代单元格嵌图真实核验**：
   - 模式 A 严禁 `openpyxl` load→save 覆盖回存；`apply` 走 `zipfile + lxml` 手术级直改并解耦追加 `sharedStrings`。
   - 写后逐张核验 WPS `DISPIMG` 与 Excel 365 `richData` 最终目标媒体文件（`xl/media/*`）真实存在于 ZIP 包且 SHA-256 一致；损坏/缺失/越界引用单列 `broken_image_refs`，绝不计入已验证数量。
   - 默认不改公共 `styles.xml`、列宽与行高，通过 `overflow_warnings` 报告译文视觉宽度超原文 `1.6×` 的单元格坐标。

## 二、Word（`.docx`，`adapter_docx.py`）

- **强制 `lxml` 写回**：标准库 `ElementTree` 会丢失仅在 `mc:Ignorable` 中引用的命名空间声明；`extract` 保持 100% 标准库，`apply` 缺失 `lxml` 直接拒写。
- **结构与安全分段**：正文、任意深度嵌套表、`w:sdt` 内容控件（分配独立路径与分组边界，抽取完毕断言所有 `locator` 100% 唯一防串段）、`word/header*.xml`、`word/footer*.xml` 与可选文本框（`--include-textbox`，仅抽 `<mc:Choice>` 防双写）全覆盖；同一 XML 部件内跨段持续追踪复杂域嵌套深度（`fldChar begin/separate/end`），含 `w:br`/`w:tab` 的混合 Run 按子节点切分保留格式并提取可见文字。
- **安全回填与 Fallback 保护**：`<r id>` 或 `<x id>` 校验失败原段保留不强塞；Choice→Fallback 严格按原始分段序号 1-to-1 同步，无法匹配时保留原 Fallback 不动并记录告警（绝不合并清空受保护件号）。可选 `--verify-libreoffice` 用隔离 Profile 转 PDF 验真。
- **已知 P2 边界**：含 `<r id>` 的多样式段落若译文含未转义裸 `&` 或 `<`（如 `Q&T`），会被 XML 校验拦截并安全跳过保留原文，需写作 `&amp;` / `&lt;`。

## 三、PDF（`adapter_pdf.py`）

- **全页体检与混合扫描页分流拼单本（v1.4.0）**：`probe.py` 对 `<= 150` 页 PDF 做全页扫描，输出 `needs_ocr_pages`、`landscape_pages`、`vector_text_pages`。遇到**电子文字页 + 局部纯图/扫描页**（如 17 页规范仅第 17 页纯图）时，电子页走 BabelDOC 或 `apply` 原位直翻，扫描页走视觉识图 + `render_preserve_layout.py`，最后用 `adapter_pdf.py splice-pages` 按 1-based 原页号无损替换拼成单本 PDF（强验页数一致与原子落盘）。
- **本机免 PyTorch BabelDOC 路线 vs 豆包云电脑 0MB 轻装路线**：
  - **本机 BabelDOC（`run-babeldoc`）**：调用 `pdf2zh_next`（免 PyTorch），默认透传 `--openaicompatible`、`--no-dual`、`--ignore-cache`（防全局 `cache.v1.db` 跨客户串密）、`--translate-table-text`、`--no-auto-extract-glossary`、`--min-text-length 2`、`--pool-max-workers 4`、`--primary-font-family sans-serif`、`--watermark-output-mode no_watermark` 及双向导出词表 CSV（绝不传 `--ocr-workaround`）；译后自动调用 `glossary_qa.audit_translated_pdf_pages` 做页级体检（支持窄格软换行对称归一、双向术语数字抵消、精确禁译项与零跨行 `[[...]]` 残留校验）。
  - **90°/270° 旋转 CAD 矢量标注后置补译（`adapter_pdf_rotated.py`）**：针对 BabelDOC 原生跳过竖排旋转 CAD 标注的问题，提供独立后置模块 `extract-rotated` / `apply-rotated`：提取 `abs(dir[1]) >= 0.85` 的 90°/270° 矢量标注（跳过纯数字/编码与已含目标语种文字），仅放行通过 `glossary_qa.run_semantic_qa` 的译文，以零白膏药 `fill=False`（`images=0, graphics=0` 不伤 CAD 线段）+ `insert_htmlbox(..., rotate=90/270)` 透明写回并完整保真原有涂黑批注、链接与书签。
  - **豆包云电脑 0MB 轻装高成功率路线**：零额外依赖安装（`minimal`），走豆包原生多模态识图 + 5 套双向工业词库 + `render_preserve_layout.py` / `render_bilingual_doc.py` 交付。
- **副本试排、零白膏药与按框锁定校验**：`apply` 采用 `add_redact_annot(orig_rect, fill=False)` 零白膏药擦除（完好保留表格框线/底色/CAD 线；照片叠字默认 `image_protected` 保护，传 `--allow-image-overlay` 可透明直写）；保护与链接、插图或邻近文字/字符相交的区域；先空白页试排 `insert_htmlbox` 校验 `spare_height >= 0`、`scale >= 0.55`、`>= 5.0pt`，写后逐锁定块按原始 `bbox` 裁切区复核全部 `translatable=0` 锁定数字/件号 100% 存活（根治单字行号全页计数误杀）。
- **标配：图文双语重排版（扫描件 PDF、要交付双语版、或原位过密塞不下时默认）**：
  - 扫描页（`needs_ocr`）、不可原位改字的图纸 PDF，或明确要求输出**中英/多语种双语版**时，**默认优先交给豆包/宿主多模态视觉模型结合 5 套工业词库读取与翻译**（本地 RapidOCR 仅作纯离线可选兜底），正文按标题层级、段落、列表与警示框重新排版，并由 `crop_visuals.py` + `render_bilingual_doc.py` 交付精排双语 PDF 与离线 HTML。
  - **三类原件视觉块无损裁切策略（`crop_visuals.py`）**：
    1. **工程图 / 示意图（`kind: "drawing" | "diagram" | "figure"`）**：自动 ≥ 300 DPI 无损裁切并**默认关闭边缘残字清理**（绝不误删图框附近的尺寸数字与基准符号），原位嵌入正文并配双语图题及 `callouts` 标注对照，**绝不用 AI 重画**。
    2. **密集数值表（`kind: "dense_table"`）**：公差表、扭矩/性能参数矩阵、扫描数值大表**默认优先保留原表无损裁切图**（≥ 300 DPI、关闭边缘清理、零像素失真），仅在卡片下方配双语表头导读（`headers_guide`）与双语表注（`notes`），从源头杜绝 OCR/视觉识图改错数字；若误将高密度数字表写成纯文字 `table`，`render_bilingual_doc.py` 会自动输出 `dense_table_warnings` 告警。
    3. **标识 / 商标 / 冲压记号（`kind: "logo" | "stamp" | "icon"`）**：自动开启上下边缘残字清理并统一留白，既可独立成块，也可原样嵌入轻量双语文字表（`table`）单元格（完整覆盖扫描带商标规范表重建）。
  - `parse-docling` 因强依赖 PyTorch 仅保留作纯离线手动兜底。

## 四、图片与扫描件翻译（多模态视觉模型优先，本地 OCR 仅作离线/坐标兜底）

1. **首选默认路径（单图、大量图片与扫描 PDF 通用）**：直接由**豆包或宿主多模态视觉模型**结合 5 套工业词库识图翻译，走标配**图文双语重排版**（`crop_visuals.py` + `render_bilingual_doc.py`）交付——正文按标题/段落双语重排，工程图/示意图/标识与密集数值表从原件无损裁切嵌入对应位置（密集数值表优先保原表裁图防数字改错）；遇到 10–50 张大量图片或多页扫描 PDF 时，按**每批 3–6 张/页分批处理并汇总**，不因图片多就退回本地 RapidOCR 或 PyTorch/Docling。
2. **可选：工程图三件套（`render-three-piece`，仅需像素级气泡坐标或纯离线时使用）**：输出 ① `01_original_untouched`（强验 SHA-256 一致）+ ② `02_annotated_numbered.png`（高对比编号气泡，自动避让锁定尺寸区，`badge_overlaps_locked == 0`）+ ③ `03_bilingual_legend.html/png`；需坐标框时支持视觉模型输出的 `--ocr json --ocr-json` 或本机离线 `RapidOCR`（`∅/Φ/φ` 归一 `Ø`）。
3. **第二优先：宣传图美化重排（`render-poster`）**：原图 base64 原样嵌入，经 Chrome 模板出 2× 高清 PNG，不篡改主体。
4. **第三优先：白底纯色区无损原位替字（`render-inplace`）**：
   - 仅限输出无损 `.png`（拒绝 `.jpg`/`.jpeg` 防止有损重编码污染锁定区），完整保留输入 `RGBA` 透明通道；
   - 仅对低方差白底、无斜线/轮廓压字（OpenCV 边界环方差 + 穿透率 + `HoughLinesP` 拦截）且不碰锁定区的框替字；
   - **落盘后重新打开磁盘 PNG** 逐通道断言 `outside_mask_max_diff == 0` 与 `locked_max_diff == 0`；拒擦区与 `failed` 项保留原像素并转外置图例。
5. **已知 P2 边界**：
   - 铭牌紧凑原框为守住 `outside_mask_max_diff == 0` 会自动缩字，较长德/英/西/俄译文在窄框内字号偏小但完整无截断；
   - 部分中文字体下 RapidOCR 可能将全角中点 `N·m` 识别为 `N. m`，关键工程图纸建议默认走三件套或人工复核 OCR 文本。

## 五、扫描件双模式（原版式保护 / 图文重排）与逐条审查引擎

1. **扫描件原版式保护模式（`render_preserve_layout.py` + `templates/preserve_layout.html`）**：
   - **自动横向纸张 + 字色加粗透传 + 防腰斩**：按原页宽高自动切换 `@page { size: A4 landscape; }` 及匹配 `--canvas-max-h`（横向有导读 `155mm` / 无导读 `184mm`），终结横向图纸被压成竖版 A4；支持透传安全 `#rrggbb` 字色（`color`）与加粗（`bold`）保住红字修订与蓝字标注；`table_cell` 默认常规左对齐、紧凑行高 `1.1`、JS `0.25pt` 细步缩字可下探至 `4.8pt` 并垂直居中，彻底消除窄表单元格腰斩截断。
   - 以原件扫描页为底纸，白底/纯色宽松正文、纯文字表头格（`role: "table_header"`）、栏标题与图注均采用矢量文字原位替换（支持 `highlight: true` 保留修订黄底高亮）；仅将**数值数据行、工程线条剖面区、材料表数据区**划入 `protected_regions` 像素一刀不动。大批量或老旧发灰件可传 `--mode spread` 切为左原图+右中文对开页。
   - 硬门禁：受保护区与任意原位文字框重叠检测 `protected_overlaps == 0`（相交自动外置拒贴；默认隐藏保护虚线框保持纯净原件视觉，需可视化核验边界可加 `--show-protected-frames`）；复杂底纹（边界标准差超阈值）自动外置防贴膏药；QA `failed` 项拒贴原图并红标 `[QA FAILED]`。
2. **图文双语 / 纯中文重排版（`render_bilingual_doc.py` + `templates/bilingual_doc.html`）**：
   - 面向**中英 / 多语种双语版**或希望摆脱老旧扫描底纹的正式阅读交付：按标题（自动生成目录）、段落、列表、警示框与轻量表重排正文（`stacked` 上下双语 / `side-by-side` 左右双语 / `monolingual` 纯中文）；工程图、示意图、标识及密集数值表通过 `assets_manifest.json` 无损 base64 内联嵌入原位（零裂图、离线单文件可看）。
   - 强门禁：引用缺失 `asset_id` 直接阻断报错；任意块/单元格 `status == "failed"` 一律保原文并红标 `[QA FAILED]`；高密度数字文字表自动触发 `dense_table_warnings` 提醒改用 `dense_table` 原表裁图；无 Chrome 环境可传 `--allow-html-only` 交付完整离线单文件 HTML。
3. **选型对比预览器（`generate_mode_preview.py` + `examples/mode_comparison_preview.*`）**：
   - 内置 100% 虚构双栏德英规范实跑的 4 栏对比预览图与交互 HTML（点击可放大），也支持对客户真实文件第 1 页现拼专属对比预览页，先看效果再开工。
4. **SQLite 逐条审查对照表 / 百页纯文字手册（`render_beautify.py`）**：
   - **Chrome / Typst 双引擎**：`--engine chrome` 用 `templates/industrial.html` 出逐条序号/定位对照 PDF；`--engine typst` 用 `templates/industrial.typ` 秒级编译百页纯文字手册（含 TOC 书签与跨页重复表头），无 `typst` 自动回退 `chrome`。两套模板均针对 5 官方 LTR 语种（`zh`/`en`/`de`/`es`/`ru`）优化了西里尔/拉丁字体栈、西语重音（`áéíóúñ¿¡`）与德语长复合词折行（`äöüß`、`overflow-wrap: anywhere; hyphens: auto`）。
   - **状态白名单与原文覆盖清单**：严格只放行 `status IN ('done', 'needs_review')`；`failed` 项显示原文并标红 `[QA FAILED]`，绝不输出错误译文，在 `coverage_report.json` 单独记为 `failed_count`（不计入 `translated_rendered`），并强断言 `missing_count == 0`。
