# HANDOFF — 外资研报库与投研英语生态架构

> 最后更新：2026-10-16 · 工作目录：`/Volumes/NAMEZY/外资研报`
> GitHub 私有仓库：`https://github.com/hongyuanzhou453/foreign-research-reports`
> 接手第一步：`pwd` 确认在项目根 → 读本文件 → 读 `AGENTS.md` → 读 `README.md`

## ⚠️ 数据风险：rag_data 已到 FAT32 单文件上限（2026-10-21 核验）

- `rag_data/reports.db` 为 4,294,963,200 字节（= 2^32 − 4096，4 KiB 页面下 FAT32 单文件上限）。数据库逻辑页数 1,089,023，文件最多容纳 1,048,575 页，约 40,448 页（约 166 MB）只存在于 `reports.db-wal`（2.1 GB，自 2026-07-19 起没有合并进主文件）。
- 只读核验（三个文件一起复制到隔离环境，25 段 md5 全部一致，复制前后源文件大小与修改时间不变）：`PRAGMA quick_check` = ok；逐表 `integrity_check` 全部 ok；reports 26,069 行，chunks 1,086,922 行。
- 在这个卷上：不要只复制或移动 `reports.db`；不要删除、截断 `-wal` 或 `-shm`；不要执行 checkpoint、VACUUM 或新的写入批处理。备份时三个文件一起复制。
- 备份现状：`reports_pre_ocr_backup_20260722_1843.db` 被截断（头部声明 1,089,023 页，文件只有 1,048,575 页）；`reports_pre_ocr_backup_20260722_1855.db` 首页被清零，不能直接使用；`reports_ocr_26019_20260724.db.gz` 解压后大小与头部一致（4,864,208,896 字节），未做完整性检查；`reports_before_2026_20260716.db` 等较早备份的头部与文件大小一致。
- 下一步需要用户决定存放位置：把 `rag_data` 迁到 exFAT 或 APFS 卷后再合并 WAL，或按年份拆库（每库小于 4 GB）。详细记录见 English 仓库 `docs/reviews/研报库数据库核验_2026-10-21.md`。

## 一句话现状

外资研报智能浏览器 V2.0 已稳定运行在 `http://127.0.0.1:8765`，秒级挂载 34,229 篇研报元数据与全库 100% 结构化摘要（25,753 篇大模型精读 + 8,489 篇增量速览，独立去重 32,710 篇）；**英语精读推荐与机构多空对比视图（16 标的对比对 + 动态搜索挖掘 + 四大主题流）与 12 大热点公司多空分歧专报门户（`/divergence`）全面打通**；内存预计算核心观点与多维标签，实现 0-disk-I/O 毫秒级复合检索；前端与智润买方投研视研一体化服务器（`tools/server.py`，端口 8888）与精读工坊（端口 4870）全链路闭环就绪。

## 环境红线（换机器必看）

- **Python 解释器**：默认 `python3`（homebrew）未包含 `pypdf`。任何碰 `rag_system/pdf_processor` 或 `lib/english_study_extractor.py` 的命令必须使用 `/opt/anaconda3/bin/python3`。
- **工作目录在外部卷**：路径含中文字符，所有命令务必用引号包裹路径。
- **原始数据绝对不可动**：`2025年/`、`2026年/` 原始 PDF（54GB）与 `rag_data/reports.db` 结构严格只读，不入 Git，不执行破坏性批处理。

## 阶段进度（项目自带追踪：`output/architecture_audit/architecture_audit.md`）

| 阶段 | 状态 | 说明 |
|---|---|---|
| Phase 0 止血 | ✅ 已完成 | pipeline.py 路径修复、短关键词词边界、券商映射规则完善 |
| Phase 1 共享库 | ✅ 已完成 | `lib/`（paths/io_utils/integrity/config_loader/fast_lane/multidim_views）模块化抽取 |
| Phase 2 config 外置 | ✅ 已完成 | 规则数据统一抽取至 `config/*.yaml`，支持配置热加载与 DAG 调度 |
| Phase 3 智能投研浏览器 | ✅ 已完成 | `launch_report_browser.py` 提供多维行业树、公司共识、多空立场信号及原生 PDF 唤起 |
| Phase 4 英语精读生态打通 | ✅ 已完成 | `lib/english_study_extractor.py` 纯净正文抽取；前端双向交互抽屉；协同启动脚本 `start_learning_ecosystem.sh` |
| Phase 5 热点分歧专报与代码归档 | ✅ 已完成 | 34,229 篇摘要 100% 全覆盖；12大热点公司多空分歧专报门户与关键表格深度解析上线；前端与 views 产物正式纳入 Git 归档 |
| Phase 6 浏览器全景交互与精读对比对决 | ✅ 已完成 | 内存 0-disk-I/O 复合过滤；16 组核心龙头机构对比研报对与动态挖掘；规整 2026 尾部哈希日期与主题清洗；配置契约 17/17 校验通过 |

## 数据底座真实度量（审计实测）

1. **研报总数**：34,229 篇 PDF（2025 年 20,249 篇 + 2026 年 13,980 篇）。
2. **结构化短摘要覆盖**：100%（`burn_t5.jsonl` 25,753 篇 + `quick_summaries_supplement.jsonl` 8,489 篇 = 34,242 条记录）。
3. **RAG 向量与全文索引**：
   - `rag_data/reports.db` 中包含 **26,069 篇报告记录**；
   - `chunks` 表与 `chunks_fts` (FTS5) 全文检索引擎已建好 **1,086,922 条切片**；
   - 支持向量近似检索与全文检索结合。
4. **元数据规整与分类**：
   - 修正了 2026 年 896 篇 `-YYMMDD-[0-9a-f]{8,12}.pdf` 尾部哈希截断导致的日期回退与主题噪音问题；
   - 补充 `星展银行`、`Wedbush`、`莱坊`、`贝莱德`、`东北证券`、`富瑞` 等券商识别别名规则；
   - 补充 `美国经济周报`、`欧洲市场周报`、`亚洲洞察`、`褐皮书`、`降息`、`Computex` 等宏观与科技关键词，`validate_config_contracts.py` 17/17 检查全部通过。

## 智润买方投研视研生态（`智润/`）

- **流媒体服务**：`/Volumes/NAMEZY/智润/tools/server.py` 采用 `ThreadingServer` 支持高并发与 HTTP 206 断点续传，可在 Safari/Chrome 毫秒级拖拽跳播 105 部超高清买方实战视频。
- **研报阅读器注入**：访问 `/研究报告/*.html` 时，服务端自动动态注入顶部阅读进度条、金融专业术语智能高亮（`financial-terms.js`）与番茄钟专注计时器，并支持通过 `BroadcastChannel` 跨标签页实时同步阅读状态。
- **持久化接口**：支持 `GET/POST /api/progress` 持久化用户学习与研读历史至 `user_progress.json`。

## 安全边界（每次写操作前）

- 不可动：`2025年/` `2026年/` 原始 PDF、`output/*_report_meta.jsonl` 正式元数据、`rag_data/reports.db`（schema/数据）——批量操作或删除需用户确认。
- 每次写模式前项目会查 `protected_boundaries`（DB mtime、PDF 数、正式元数据行数、保护文件 hash）。失败就停，先看 `output/refresh/last_refresh.json`。
- 任何 build 脚本先 `--dry-run`。
- **并发提醒**：开工前先 `git log` + `git status` 确认当前工作树状态。
- **刷新命令**：`python3 refresh_research_library.py --group dry_run --skip-fresh`。

## 快速启动与验收清单

```bash
cd "/Volumes/NAMEZY/外资研报" && pwd

# 1. 验证配置文件契约与分类金标准 (17 项检查应全部通过)
python3 validate_config_contracts.py

# 2. 编译检查所有核心脚本与共享库
/opt/anaconda3/bin/python3 -m py_compile *.py lib/*.py rag_system/*.py

# 3. 启动外资研报浏览器 (端口 8765)
python3 launch_report_browser.py

# 4. 启动智润买方视研服务器 (端口 8888)
/opt/anaconda3/bin/python3 /Volumes/NAMEZY/智润/tools/server.py
```


<!-- intake:2026-11-03 -->
## 增量入库 · 2026-11-03

- 新增 4,190 篇（2026-09 994, 2026-10 3,196）；浏览器现有 38,419 篇，速览摘要 12,673 条。
- 可读性：{'text': 3456, 'image': 719, 'thin': 15}。全文库 reports.db 未写入（待迁库）。
- 详细报告：`output/intake/2026-11-03/intake_report.md`；工具与任务卡：`intake/`。
- 验收：Claude 2026-11-04 通过；补回 multidim_overview.md 的 3 条热点专报导航（已写进生成器）；1 篇文件名与内容不符、5 篇未下完，见 intake_report.md「验收」一节。

## 2026-11-11 · 全文库 v2 升级（G-022，进行中）

- 不换硬盘的升级：把 `rag_data/reports.db` 改建成各自小于 4 GB 的分片，并补上 6 月以后缺的正文。工具与任务卡在 `dbv2/`，先读 `dbv2/README.md` 和 `dbv2/cards/G-022_研报库v2升级_总卡.md`。
- 工作目录 `rag_data/v2_work/`（含工作映像 `dbwork.sparsebundle`）在升级完成前不要删除或移动。本文件开头“数据风险”一节的禁令照旧：不要在 U 盘上直接对 `reports.db` 做 checkpoint、VACUUM 或写入。
- 11-12：第一批（A 全库体检与补正文、B 合并与盘点）验收通过；第二批 C（建分片并发布）、D（抽取成果并表）的卡已出，待执行。做完后新的全文库在 `rag_data/v2/`（只读，读法见 `dbv2/README.md`，入口 `dbv2/v2db.py`）；旧的 `reports.db` 三件套原样保留。
- 11-13：第二批（C 建分片并发布、D 抽取成果并表）验收通过。**新的全文库在 `rag_data/v2/`，只读**：6 个季度分片 + `meta.db` + `facts.db`，38,419 篇里 34,478 篇有 500 字符以上的正文可搜。读它用 `python3 -B dbv2/v2db.py`（`stats`、`search`、`show`、`ratings`、`moves`、`sql`），或按 `dbv2/README.md` 的规则以 `immutable=1` 打开；不要往里写、不要改名或移动。旧的 `reports.db` 三件套原样保留，仍然不要动。以后新研报并进 v2 的步骤还没做（G-022 第三批）。
- 11-13：出了 G-023（给 6 月以后的 7,906 篇新研报写短摘要、其中 3,536 篇填评级与目标价，由执行模型自己读写，分 4 片）。卡在 `dbv2/cards/G-023_新研报抽取_摘要与评级目标价.md`，工具 `dbv2/ext_kit.py`，产出在 `rag_data/extract_202611/`（其中 `packs/` 是研报原文片段）。做的过程中不要改这个目录里的文件，也不要重新发布 v2。
