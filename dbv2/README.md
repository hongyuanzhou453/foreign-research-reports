# dbv2 — 研报库 v2 升级（G-022）

目的：不换硬盘，把卡在 FAT32 4 GB 上限的全文库 `rag_data/reports.db` 改建成几个各自小于 4 GB 的分片，并补上 6 月以后缺的正文。背景与实测见 claude.ai 项目文档《研报库完善评估_不换固态硬盘_2026-11-10》和《G-022_研报库v2升级_第二批任务卡_2026-11-12》。

| 文件 | 用途 |
|---|---|
| `dbv2_kit.py` | 建库工具（1.2）。`status` 看进度；`scan-*` 是 A 卡；`mig-*` 是 B 卡；`build-*` 是 C 卡；`facts-*` 是 D 卡；`guard` 核对受保护文件 |
| `v2db.py` | v2 的只读入口：`stats`、`search`、`show`、`ratings`、`moves`、`sql`；也可以 `import v2db` 当库用 |
| `cards/G-022_研报库v2升级_总卡.md` | 总卡：顺序、怎么开会话、共用的规矩、回报格式、批次记录 |
| `cards/G-022A_全库体检与补正文.md`、`cards/G-022B_全文库合并与盘点.md` | 第一批（已完成，11-12 验收通过） |
| `cards/G-022C_建分片并发布.md` | C 卡：按季度建分片、建目录库、核对、发布到 `rag_data/v2/` |
| `cards/G-022D_抽取成果并表.md` | D 卡：7 月抽取成果整理成 `facts.db` |
| `ext_kit.py` | 新研报抽取的出题、核对、汇总工具（`plan`、`next`、`check`、`status`、`merge`）。只读 v2，产出在 `rag_data/extract_202611/` |
| `cards/G-023_新研报抽取_摘要与评级目标价.md` | G-023：给 6 月以后的 7,906 篇写短摘要、其中 3,536 篇填评级与目标价（执行模型自己读、自己写，分 4 片并行） |

运行：`/opt/anaconda3/bin/python3 -B dbv2/dbv2_kit.py <子命令>`（在研报库根目录）。

## 发布目录 `rag_data/v2/`（C、D 卡生成，只读）

- `meta.db`：每篇研报一行（表 `reports`，38,419 行），不含正文。`id` 是研报编号：1–26069 沿用旧库，26070 起是 6 月以后的新研报。`uid` 是文件内容的指纹（sha256 前 16 位）。`text_id` 指向存放正文的那篇（自己，或内容完全相同的另一篇），没有正文时为空；`text_shard` 是正文所在的分片；`text_source` 是正文来源（`old_db` 旧库切片、`old_db_ocr` 旧库正文重新切片、`pdf` A 卡新抽、`dup` 与另一篇完全相同、`none` 没有）。
- `text_<年>Q<季>.db`：按研报所在的年月目录分季度。表 `chunks`、英文全文索引 `chunks_fts`、中文索引 `chunks_cjk`（把每个汉字切开；查询时把词拆成单字短语）。切片编号 = 研报编号 × 100000 + 篇内序号。
- `facts.db`：7 月抽取成果，13 张表，说明见 `README_facts.md`。
- `MANIFEST.json`、`MANIFEST_facts.json`：文件清单、sha256、行数。

读取规则：用 `immutable=1` 只读打开，不加锁、不写任何文件；不要用 WAL；不要往里写。现成入口：

```bash
/opt/anaconda3/bin/python3 -B dbv2/v2db.py stats
/opt/anaconda3/bin/python3 -B dbv2/v2db.py search "price target" --since 2026-07-01 --broker 高盛 --limit 10
/opt/anaconda3/bin/python3 -B dbv2/v2db.py search "目标价 上调"
/opt/anaconda3/bin/python3 -B dbv2/v2db.py show 26070
/opt/anaconda3/bin/python3 -B dbv2/v2db.py ratings --code NVDA                      # 评级与目标价时间线（facts.db）
/opt/anaconda3/bin/python3 -B dbv2/v2db.py moves --kind rating --since 2025-10-01   # 评级上调、下调
/opt/anaconda3/bin/python3 -B dbv2/v2db.py moves --kind target --min-pct 20 --sort pct
/opt/anaconda3/bin/python3 -B dbv2/v2db.py sql --db facts "SELECT m.shard, count(*) FROM ratings t JOIN meta.reports m ON m.id = t.report_id GROUP BY 1"
```

- 检索按“命中的切片数”给研报排序；内容完全相同的重复文件只返回存放正文的那一篇。`--snippets`、`--text` 会输出研报原文，只在本机看，不要外传。
- `ratings`、`moves` 来自 7 月的模型抽取，只覆盖编号 1–26069 里抽过评级的 6,632 篇；用之前回到原文核对（目标价的大幅变动里混有拆股、换币种之类的情况）。
- `sql` 只接受一条 SELECT / WITH；`--db` 可以是 `meta`、`facts` 或分片名（如 `2025Q4`），查后两种时目录库挂在 `meta` 这个名字下。
- 系统自带的 `python3` 也能跑 `v2db.py`（只用标准库）；经 Claude 桥接实测，六个分片一起检索热的时候不到 1 秒，冷的时候几秒。

状态：C、D 两卡 11-12 执行完，11-13 验收通过（8 个发布文件的 sha256 复算一致；10 个检索词与旧库对照，旧库能搜到的研报在 v2 里都能搜到）。

## 工作目录 `rag_data/v2_work/`（已被 .gitignore 排除）

- `scan/`：A 卡的清单、各片结果（`shard_k.jsonl`）和逐页正文（`text_k.jsonl`，含研报正文，不要外传）。
- `catalog_v2.jsonl`：每篇一行，`uid`、sha256、页数、可读性分档 `tier`。
- `dup_sha256.csv`、`needs_ocr.csv`、`scan_report.md`：完全相同的文件、需要识别的文件、汇总数字。
- `dbwork.sparsebundle`：工作映像（HFS+，挂载后是 `/Volumes/rrdbwork`）。里面的 `live/reports.db` 是合并后的现库副本，`ocr/reports_ocr.db` 是 7 月的 OCR 快照，`build/`、`facts/` 是 C、D 卡建库的地方。以后更新分片还要用，不要删。
- `mig/`：B 卡各步的记录和盘点结果（`inventory_report.md`、`inventory_reports.csv`、`inventory.json`）。
- `build/`：C 卡的建库计划（`plan.jsonl`、`plan.json`）、各步记录（`step_*.json`）、后台日志。
- `facts/`：D 卡的记录（`step_*.json`）和结果报告（`facts_report.md`）。
- `build_test/`、`build_t2/`、`build_full/`、`facts_t/`：Claude 11-12 预演留下的，可以删。

红线：原文 PDF、`reports.db` 三件套、各备份、7 月的成果文件只读。工具每一步首尾核对受保护文件的大小与修改时间，变了就以退出码 3 停下。

## v2 的取材规则（11-12 验收 A、B 后定）

- 7 月的 OCR 快照包含现库的全部内容（22,305 篇两边正文相同，3,714 篇只有快照有正文），所以旧研报一律取快照。
- 旧库里已经切好片、切片盖满全文的研报，切片原样复制；有正文没切片的（7 月识别的结果只写了 `full_text`）按旧规则重新切片。工具内置的切片规则与 `rag_system/pdf_processor.py` 一致，每个分片抽 150 篇自检。
- 6 月以后的新研报用 A 卡抽的逐页正文。旧流程会把一部分表格数字行当成乱码滤掉（约 2% 的字符），v2 对新研报只去掉整行 40 个以上连续字母数字的行，数字行保留。旧研报的正文没有重抽。
- 内容完全相同的文件（1,066 组，多出 1,079 个）只存一份正文，其余用 `text_id` 指过去。
- 72 篇旧研报的正文里有 NUL 字符（旧流程从 PDF 里带出来的）。SQLite 的 `length()` 数到 NUL 就停，所以在 SQL 里对这些篇算出的长度偏短；内容是完整的。

## 这台 Mac（macOS 27）上的已知情况

- FAT32 盘上的 APFS 映像挂不上，所以工作映像用 HFS+（日志式）。映像里可以放 4 GB 以上的单个文件（B 卡实测 4.6 GB）。
- FAT32 盘上的 WAL 模式数据库不能以只读方式打开（disk I/O error）。发布到 FAT32 上的文件都不用 WAL，读的时候用 `immutable=1`。
- 旧库里的 `is_image_pdf` 是按 PDF 生成软件判断的，很多有正文的研报也被标成 1，不能当“图片版”用；可读性以 `catalog_v2.jsonl` 的 `tier` 为准。
