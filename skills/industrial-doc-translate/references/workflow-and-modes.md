# 工作流与五维正交模式

官方支持 **5 语种（全 LTR）：中文（`zh`）、英文（`en`）、德语（`de`）、西班牙语（`es`）、俄语（`ru`）**。

## 一、5 个正交独立决策维度

不要把「原样直翻 / 美化排版 / 双语对照 / 大文件协作」当成互斥选项。用户经常同时需要多个组合（例如：美化重排 + 左右双语对照 + 先试翻 3 页）。因此决策拆为 5 个独立维度：

| 维度 | 可选值 | 默认推荐规则 |
| --- | --- | --- |
| **1. 翻什么（范围）** | 全文 / 指定页或章节 / 风险抽样（`--pages preview-risk`）/ 指定 Sheet 或图片 | 小文件全文；超 30 页 PDF 或超大表默认先做风险抽样试翻 |
| **2. 怎么排（版式）** | 原件格式直翻（默认优先） / 标配图文双语重排（`render_bilingual_doc.py`） / 逐条对照表（`render_beautify.py`） | **全局默认优先原件格式直翻**：Word、Excel 及**可编辑电子版 PDF（含图文电子版）只要能原位翻一律优先原件直翻**；仅在要求**双语版**、原件为**扫描件/图片**或原位实在塞不下时，标配走「图文双语重排」 |
| **3. 怎么呈现（形态）** | 原件纯译文（默认） / 图文双语版（上下双语默认 / 左右双语） / 独立双语对照表 / 工程图三件套 | 可编辑电子件默认原件格式纯译文直翻；需要双语版或遇扫描件/图片时默认标配图文双语版（正文按标题段落重排，工程图/示意图/标识与密集数值表无损裁图嵌入）；单张纯尺寸工程图可选三件套 |
| **4. 怎么翻（语种与术语）** | 目标语种 `zh`/`en`/`de`/`es`/`ru` + 5 个内置行业包 + `--extra-terms` | 默认标准精翻 + 按域加载内置包；合同与对外画册可选深度审校 |
| **5. 怎么执行（大文件）** | 直接完成 / 风险样张试翻 + 冻结词表 / Agent 分批 / 并发 API / 断点续跑 | 超过阈值先试翻并冻结词表快照，再整本推进；一源文件一独立 SQLite 库 |

## 二、最佳实践自动询问模板

探查脚本完成后，直接给用户一份**逐文件可执行的推荐方案**，避免让用户从十几个技术参数里拼装：

> **已识别 N 个文件（当前运行环境：本机满血版 / 云电脑基础版），默认优先按原件格式直翻，建议方案如下：**
> - `<电子版规范>.pdf`（12 页，可编辑电子版）：**默认优先原件格式直翻**（保原版面、插图、链接与目录；若你需要中英双语版或遇版面过密塞不下，可改走标配图文双语重排版）。
> - `<扫描件>.pdf`（12 页，扫描版/不可原位改字）：默认交付**标配图文双语重排版**——正文按标题 / 段落上下双语重新排版，工程图、示意图、表格与标识从原件无损裁切后嵌入对应位置；**密集数值表优先保留原表无损裁切图**并配双语表头与注释导读，避免 OCR/识图改错数字。
> - `<大手册>.pdf`（86 页，电子版）：建议先用 `preview-risk` **风险抽样试翻 3 页**（普通正文、最密表格、图文混排各 1 页）并确认核心词表，满意后再按原件格式直翻（或按需改走图文双语重排版）整本推进。
> - `<报价表>.xlsx` / `<合同>.docx`：**默认优先原件格式直翻**（保护公式、样式与 `DISPIMG`/Excel 365 嵌图；动态跨表活公式区域保原表另附独立双语对照表）。
> - `<图纸>.png`（图片/含尺寸线）：默认交付标配图文双语重排版（无损原图 + 双语标注对照），或按需交付「零改动原图 + 独立编号标注图 + 中外文对照图例」三件套。
>
> 支持语种：中 / 英 / 德 / 西 / 俄（启用 5 套工业通用词库 250 条核心术语）。
> **回复“按推荐开始”即可执行，或直接说明想改的语种、版式（如改为中英双语版/纯译文重排）或指定译名。**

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
