# 工作流与五维正交模式

官方支持 **5 语种（全 LTR）：中文（`zh`）、英文（`en`）、德语（`de`）、西班牙语（`es`）、俄语（`ru`）**。

## 一、5 个正交独立决策维度

不要把「原样直翻 / 美化排版 / 双语对照 / 大文件协作」当成互斥选项。用户经常同时需要多个组合（例如：美化重排 + 左右双语对照 + 先试翻 3 页）。因此决策拆为 5 个独立维度：

| 维度 | 可选值 | 默认推荐规则 |
| --- | --- | --- |
| **1. 翻什么（范围）** | 全文 / 指定页或章节 / 风险抽样（`--pages preview-risk`）/ 指定 Sheet 或图片 | 小文件全文；超 30 页 PDF 或超大表默认先做风险抽样试翻 |
| **2. 怎么排（版式）** | 原件格式直翻（电子件默认） / **左原图+右中文对开** / **原版式保护模式** / **图文重排版** / 逐条对照表 | Word、Excel 及可编辑电子版 PDF **默认优先原件格式直翻，同时同样支持任选其他全部样式**；**扫描件/图片/双语版提供 4 种保原图样式供先看对比预览再拍板** |
| **3. 怎么呈现（形态）** | 原件纯译文（电子件默认） / 原版式保护（页底导读或对开对照） / 图文重排版（上下双语 / 左右双语 / 纯译文） / 独立双语对照表 / 工程图三件套 | 电子件默认原件纯译文直翻；扫描件或双语版先给对比预览再按选定形态批量执行；单张纯尺寸工程图可选三件套 |
| **4. 怎么翻（语种与术语）** | 目标语种 `zh`/`en`/`de`/`es`/`ru` + 5 个内置行业包 + `--extra-terms` | 默认标准精翻 + 按域加载内置包；合同与对外画册可选深度审校 |
| **5. 怎么执行（大文件）** | 直接完成 / 风险样张试翻 + 冻结词表 / Agent 分批 / 并发 API / 断点续跑 | 超过阈值先试翻并冻结词表快照，再整本推进；一源文件一独立 SQLite 库 |

## 二、开工前先问排版方式并讲清区别（最佳实践询问模板）

全页体检脚本（`probe.py`，`<= 150` 页全页扫描，输出 `needs_ocr_pages` / `landscape_pages` / `vector_text_pages`）完成后，**正式开工前务必先向用户询问排版方式并讲清各模式核心区别**，避免默认盲翻或从十几个技术参数里拼装：

> **已完成全页体检，识别 N 个文件（当前运行环境：本机免 PyTorch 原位主力 / 豆包云电脑 0MB 轻装高成功率路线），请先确认排版方式：**
> - `<电子版规范>.pdf` / `<报价表>.xlsx` / `<合同>.docx`（可编辑电子件）：**默认优先原件格式直翻**（本机多栏 PDF 可走免 PyTorch 的 BabelDOC 原位直翻并双向注入词库；若检出局部纯图扫描页如 `needs_ocr_pages=[17]`，电子页直翻 + 第 17 页视觉识图原版式保护，最后用 `splice-pages` 无损拼为单本 PDF）；**同样支持按需改选下方任意样式**。
> - `<扫描件>.pdf`（扫描版 / 不可原位改字；或需要双语版）：已备好 **4 种均守住“工程图与密集数值表原图零改动、防 OCR 改错数字”的样式**，区别如下（可先看内置对比预览图 `$SKILL_DIR/examples/mode_comparison_preview.png` 或抽第 1 页试翻再选）：
>   - **样式 1 · 左原图 + 右中文对开**（`--mode spread`）：**精确度★★★★★ / 速度与大批量效率最高★★★★★** —— 左页完整原件一刀不动、右页清爽中文对照与表头导读；最适合大批量扫描规范、发灰歪斜旧件与严格一页对一页查阅。
>   - **样式 2 · 原版式保护模式**（`--mode inline-footer`）：**单页最像原件★★★★★ / 精确度★★★★★ / 速度★★★★☆** —— 自动识别横向/竖向 A4、保留红蓝修订字色与修订黄底、紧凑单元格细步缩字防腰斩；仅锁死数值数据行与工程线条区像素不动。
>   - **样式 3 · 图文双语重排版**（`--layout stacked`）：**精读校对最佳★★★★★ / 精确度★★★★★ / 速度★★★☆☆** —— 正文上下双语重排极清晰可搜索，工程图与密集数值表无损裁切原位嵌入 + 双语表头导读。
>   - **样式 4 · 图文纯中文重排版**（`--layout monolingual`）：**中文扫读最快★★★★★ / 精确度★★★★★ / 速度★★★☆☆** —— 正文只留纯中文（页数接近原件），工程图与密集数值表同样保原图无损裁切 + 中文表头导读。
>
> 支持语种：中 / 英 / 德 / 西 / 俄（启用 5 套工业通用词库 250 条双向术语，中→英与英→中均自动命中）。
> **回复选定样式（如“电子件原位直翻，扫描页分流拼单本” / “先看对比预览” / “选样式 1 左原图右中文” / “选样式 2 原版式保护” / “选样式 3 图文双语” / “选样式 4 纯中文重排”）即可开工。**

## 三、大文件执行与断点恢复协议

1. **一源文件一独立任务库**：每个输入文件使用独立 `.sqlite`（如 `work/xlsx.sqlite`、`work/pdf.sqlite`）；若误用存有其他源文件指纹的库，`extract` 直接拒写，防止跨文件串译。
2. **风险抽样试翻（`adapter_pdf.py extract --pages preview-risk`）**：自动跳过封面、版权页与目录，精准抽取 **1 页普通正文 + 1 页最密集表格 + 1 页复杂图文混排**，并把扫描页记入 `job_meta["needs_ocr"]`。
3. **冻结词库快照后再并发**：建单时将全部 pack 内容与 `--extra-terms`（按内容 SHA-256 指纹计入 `version_tag`）写入 `job_meta['glossary_snapshot_json']`；修改任意译名时旧缓存与旧译文自动清零重翻。
4. **诚实区分两种执行模式**：
   - **Agent 原生模式（零 API Key）**：通过 `doctor.sh run manifest.py next-batch` / `commit` 分批落盘；若上轮中途断开遗留 `running` 记录，先跑 `doctor.sh run manifest.py recover-running --db <job.sqlite>` 恢复为 `retry` 再继续取批。`next-batch` 遇到连续缓存命中会继续向后扫描填满当前批，直到确实无剩余 `pending`/`retry`。
   - **独立并发 API 模式（`translate_api.py`）**：主线程单写入 SQLite + 工作线程并发请求 OpenAI 兼容接口（读 `OPENAI_API_KEY`/`OPENAI_BASE_URL`/`OPENAI_MODEL`，离线验证可用 `--mock-translator`）；严格核对返回 `item_id` 集合拒绝缺项、重复项与空译文，自动恢复 `running` 记录，循环复查 HTTP 429 `Retry-After` 全局退避，退出前二次查库确认 `pending`/`retry`/`running` 全归零。
5. **缓存键防误复用与状态白名单**：缓存键包含 `原文 + 语向 + 栏目语境 + 列角色 + 词库版本指纹 + 质量档位`；`attempt_no` 条件提交保证迟到或重复回包零覆盖；所有正式回填与美化渲染仅接受 `status IN ('done', 'needs_review')`。

## 四、标配：图文双语重排版 4 步工作流（`crop_visuals.py` + `render_bilingual_doc.py`）

只要交付**中英 / 多语种双语版**（尤其是含工程图、示意图、标识或密集数值表的 PDF 与扫描件），默认执行以下 4 步标配流程：

1. **视觉拆解与正文翻译**：按页（扫描件/图片每批 3–6 页）读取文档结构，结合 5 套工业词库翻译标题、正文段落、列表、警示框与轻量纯文字表，并标记所有需原样保留的视觉区块坐标（`0..1000` 归一化坐标）。
2. **分类决策（防 OCR 改错数字铁律）**：
   - **工程图 / 示意图（`drawing` / `diagram`）**：一律原件无损裁切嵌入，配双语图题与 `callouts` 关键标注对照，绝不 AI 重画。
   - **密集数值表（`dense_table`）**：凡含大量参数、公差、尺寸矩阵或测试数据的表格（尤其是扫描件），**默认整表或按页分段无损裁切为原表图片嵌入**，下方配 `headers_guide`（表头/单位双语导读）与 `notes`（双语表注），严禁靠 OCR 重打整表数字；仅文字说明为主的轻量表才重建为 `table` 双语文字表。
   - **商标 / 冲压标识 / 图标（`logo` / `stamp` / `icon`）**：无损裁切后可直接作视觉卡片或嵌进 `table` 单元格（`{"asset_id": "..."}`）。
3. **高清无损裁图（自动分类型护边缘）**：

```bash
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/crop_visuals.py" <原件.pdf> --spec work/crops.json --out-dir work/assets
```

   - `drawing` / `diagram` / `dense_table` 自动使用 **≥ 300 DPI** 且**关闭边缘清理**（保住边缘细小尺寸数字与表框）；`icon` / `logo` / `stamp` 自动开启边缘残字清理，去除误截的邻行半截字。
4. **一键渲染标配双语 PDF + 自包含离线 HTML**：

```bash
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/render_bilingual_doc.py" \
  --doc work/bilingual_doc.json --assets work/assets/assets_manifest.json \
  --out work/out_bilingual.pdf --layout stacked --theme slate
```

   - 支持块类型：`heading`（`level: 1..4`）、`paragraph`、`list`、`callout`（`info|warn|danger|note`）、`drawing` / `diagram` / `figure` / `dense_table` / `logo` / `stamp` / `icon`、`table`（支持单元格内嵌 `asset_id`、`colspan`/`rowspan`、`highlight`）与 `page_break`。
   - 渲染器自动执行强门禁：**缺图硬阻断**（`missing_assets == 0`）、**QA `failed` 项保原文红标 `[QA FAILED]`**、以及对未用裁图的高密度数字文字表输出 `dense_table_warnings` 告警。

## 五、扫描件「原版式保护模式」与先看预览选型流程

当客户处理几十~数百份扫描规范且希望**译件与原件页码、外观几乎一致**时，使用 `render_preserve_layout.py` 并配合 `generate_mode_preview.py` 先让客户预览选型：

1. **展示内置案例或客户第 1 页双模式试看**：
   - 先给客户看 `$SKILL_DIR/examples/mode_comparison_preview.png`（或交互版 `.html`）；需要用客户真实文件试看时，只抽第 1 页同时跑出模式 1（原版式保护）与模式 2（图文重排），再用下命令拼成客户专属对比图：

```bash
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/generate_mode_preview.py" --compare --spec work/compare_spec.json --out-dir work/preview
```

2. **执行「原版式保护模式」（`render_preserve_layout.py`）**：

```bash
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/render_preserve_layout.py" \
  --source <扫描.pdf> --spec work/preserve_spec.json --out work/preserve.pdf --mode inline-footer
```

   - **精细分层保护（表头图注原位直译 + 仅锁数值与图线）**：图表中的**纯文字表头格**（标 `role: "table_header"`，自动采样格内浅灰/白底色并保留外圈黑框线）、工程图栏标题与图下注释均优先直接原位换中文；**仅将纯数值数据行与工程线条剖面区划入 `protected_regions` 像素锁死**（`protected_overlaps == 0`，默认隐藏绿虚线框保持纯净原件观感，核验边界时可加 `--show-protected-frames`）。当表头图注均已原位翻完时，页底不再挂大块解释区，仅对极少数图内压线词汇作 1 行简注。
   - **自动横向 A4、字色加粗透传与防腰斩**：自动检测原页宽高（横向页面自动用 `A4 landscape` 及匹配 `--canvas-max-h`），支持透传 `#rrggbb` 字色（保红字修订/蓝字标注）与 `bold`，`table_cell` 默认常规左对齐并采用 `0.25pt` 细步缩字（可下探至 `4.8pt` 并垂直居中）防窄表腰斩。
   - **混合扫描页无损拼单本**：单页渲染完毕后，可用下方命令把扫描页按 1-based 页号无损替换回电子直翻主 PDF，交付单本完整成品：

```bash
bash "$SKILL_DIR/scripts/doctor.sh" run "$SKILL_DIR/scripts/adapter_pdf.py" splice-pages work/main_translated.pdf --replace 17=work/p17_preserve.pdf --out work/final_merged.pdf
```
