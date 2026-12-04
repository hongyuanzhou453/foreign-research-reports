# intake/ · 研报库增量入库

新研报放进 `2025年/`、`2026年/` 的日期文件夹以后，用这里的工具把它们补进研报库的派生数据。原文 PDF 只读（唯一例外是 `relocate`，要用户回复确认码）；`rag_data/reports.db` 不碰。

- 工具：`intake/intake_batch.py`（1.1；只用标准库和 pypdf；必须用 `/opt/anaconda3/bin/python3 -B` 运行）
- Gemini 任务卡：`intake/gemini/`（G-020 总卡 + A、B、C、D 四张；第 1 波 5 个会话可并行；每次放新研报都可原样再用）
- 每批的产出：`output/intake/<批次>/`（批次名默认当天日期；`output/intake/CURRENT` 指向当前批次）；所有批次的逐篇目录累积在 `output/intake/intake_catalog.jsonl`

## 一批的流程

| 步 | 命令 | 写入 | 可并行 |
|---|---|---|---|
| 0 | `relocate`（预演）→ 用户回复确认码 → `relocate --apply --confirm RELOC-…` | 只移动放错层级的日期文件夹（如 `2026年/10.15` → `2026年/10月/10.15`） | — |
| 0 | `plan --shards 4` | 清单 manifest、plan.md、受保护文件基线 | — |
| 1 | `classify` → `apply` → `links` | 正式元数据（`output/<年>_report_meta.jsonl`、`_index.md` 及 `classified_with_summary/` 同名文件，写前备份）；`整理后/` 新链接 | 与各片同时 |
| 1 | 每片：`run --shard k --limit 300`（重复到跑完）→ `spot` → `spot-fill` ×5 → `check` | `shards/shard_k.jsonl` 等 | 各片同时 |
| 2 | `merge` → `views` → `smoke` → `finalize --append-handoff` → `guard` | 速览摘要库（只追加，写前备份）、`output/views/`、本批目录与报告、HANDOFF.md 末尾一段 | — |

`status` 随时看进度；`guard` 随时核对受保护文件。

## 每篇记录了什么（`shards/shard_k.jsonl` → `catalog_new.jsonl`）

- `report_id`（sha256 前 16 位）、`sha256`、`size`、`pages`、`eof_ok`（文件末尾有 `%%EOF`，判断是否下载完整）
- 前 3 页文字层：英文词数、中文字数 → `tier`：
  - `image`：英文词 < 20 且中文字 < 50（整页图片，没有可用文字层）
  - `thin`：英文词 < 150 且中文字 < 300
  - `text`：其余
  - `error`：pypdf 打不开或没有页
  这是 probe-v1 的阈值，与 English 仓库目录 v1.1 的“文字版 / 图片版 / 很薄”不是同一套口径。
- `meta`：`classify_reports.parse_filename` 的结果（与正式元数据同一套规则）
- `quick_summary`：`build_quick_summaries_supplement.build_single_summary` 生成的速览摘要（标题解析＋前 3 页摘录的模板，不是阅读摘要）；文件名带尾部哈希时先去掉再拼文本；读 PDF 超时或出错时退回只用标题（`summary_fallback: title_only`）

## 核对点

- `check`：每片逐行查字段；抽 3 篇重新算 sha256、页数和词数（页数必须一致，词数允许 max(3, 1%) 的差，因为不同版本 pypdf 分词会差一两个词）；看图记录必须填全。故意改错（页数、漏篇、重复、哈希混进摘要、sha256 造假、写坏的末行）都会被拦下。
- `classify`：旧记录只允许已知修正（尾部哈希文件名的日期与标题；行业；「未知券商」被认出时的机构与标题），其他变化一律不通过；新记录必须与清单一一对应。
- `apply`、`merge`：写前备份，写后核对内容或行数。
- `links`：每篇新研报在 `整理后/<年>年/` 至少有一条链接、没有断链。
- `views`：重建后比 git 里的版本小 5% 以上的文件会打印提醒（可能丢了手工补的内容）。
- `smoke`：用研报浏览器的数据中枢（`launch_report_browser.ReportDataManager`）在进程内加载全库，总数与元数据一致、每篇新研报查得到、有摘要。
- 守护：`rag_data/reports.db`、`-wal`、`-shm`、`burn_t5.jsonl` 以及本批不涉及年份的元数据，大小与修改时间在每一步开始和结束时核对，变了就以退出码 3 停下。

## 不在这套流程里

- 全文库 `reports.db`：FAT32 单文件上限，等迁库后另做。
- 图片版 PDF 的 OCR、大模型精读摘要（burn_t5）。
- English 仓库的研报目录 v1.1（在 English 仓库里另跑）。
- 2025 年元数据按现行规则重跑。

## 测试用环境变量

`INTAKE_LIB_ROOT`、`INTAKE_OUT`、`INTAKE_OFFICIAL_OUTPUT`、`INTAKE_SUPPLEMENT`、`INTAKE_CATALOGUE`、`INTAKE_HANDOFF` 可把读写位置引到副本上。

## 记录

- 2026-11-03 Claude：写本工具与 G-020 任务卡；修 `classify_reports.py` 去尾部哈希的规则（原规则会把「-20260301」这类 8 位日期当成哈希删掉，令 152 篇旧研报的日期退回文件夹日期；改为只去紧跟 6 位以上日期数字的哈希；改前文件在 `output/intake/code_backup/`）。
- 2026-11-03 Gemini：首批 4,190 篇入库（A→B＋C×4→D）。电脑断开期间它按 Claude 发在对话里的卡自写了简版卡，现移到 `intake/gemini/_draft_gemini_20261103/`。
- 2026-11-04 Claude 验收：通过。补回 `output/views/multidim_overview.md` 重建时丢掉的 3 条热点专报导航，并把它们写进 `build_multidim_classification.py`（改前文件在 `output/intake/code_backup/`）；工具升 1.1（跨机器复算词数容差、视图变小提醒、归位后空壳文件夹不再列出）；任务卡改为可复用版。
