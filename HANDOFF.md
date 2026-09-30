# HANDOFF — 外资研报库与投研英语生态架构

> 最后更新：2026-09-30 · 工作目录：`/Volumes/NAMEZY/外资研报`
> GitHub 私有仓库：`https://github.com/hongyuanzhou453/foreign-research-reports`
> 接手第一步：`pwd` 确认在项目根 → 读本文件 → 读 `AGENTS.md` → 读 `README.md`

## 一句话现状

外资研报智能浏览器已全面稳定运行在 `http://127.0.0.1:8765`，秒级挂载 34,229 篇研报元数据与全库 100% 结构化摘要（34,015 篇独立去重研报）；**热点公司多空分歧与观点演变专报门户及 12 大龙头单体深度 HTML 研报均已就绪（路由 `/divergence`）**；前端 SPA（`output/report_browser/`）与投研多维视图（`output/views/`）已纳入 Git 追踪并推送至 GitHub；已与「English 精读工坊（Reading Card Studio）」深度双向打通。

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

数字：根目录 80 个 .py，约 27,650 行。catalogue shim 后根目录代码量已低于重构前 27,792 行；完整实现转入 `lib/` 后，后续还要继续瘦身 fast_lane/RAG/review/status 旧入口。

## 数据侧未完成（最重要——别忘）

这两件是我 07-04 审查时 flag、用户已批准方向、但至今**代码改了、数据没跑**的断点：

### 1. 分类修复未落盘到正式 JSONL
- 现状：`output/{2025,2026}_report_meta.jsonl` 里券商还是旧名（法巴=22、兴业银行=27，**没有**东方汇理/法国兴业）；短关键词错分类也还在正式数据里。
- 影响面（07-04 diff 已验证方向正确）：2025 年约 5,992 条(29.6%)、2026 年约 416 条(7.2%) 待修正。
- 落盘路径：`output/*_report_meta.jsonl` 是 AGENTS.md 保护文件，**不可直接覆盖**。走 P2 formalize 守卫流程（`formalize_p2_output.py`：先 classify 到 `output/p2_tmp` → diff 审计 → `--apply` 备份后覆盖）。**需用户明确确认**。
- 级联：落盘后要连带重建 `整理后/` 符号链接（`organize_files.py`，当前还缺 4,203 个链接）+ RAG DB 元数据同步（`rag_system/sync_metadata.py`）。

### 2. RAG 正文提取未重启
- 现状：`rag_data/reports.db` 覆盖率仍 **1.02%**（26,069 篇中仅 267 篇有正文/摘要），自 06-17 停滞。
- pipeline.py 路径 bug 已在 Phase 0 修复，提取命令现在能跑。重启命令（用 anaconda python）：
  `/opt/anaconda3/bin/python3 rag_system/pipeline.py --year 2026 --step 2 --max-files 100`
- 提取前建议先解决 07-04 审查发现的两个 RAG 质量问题（见记忆/审查报告）：`is_image_pdf` 误触发 95.5%、FTS5 中文分词失效。这些**不阻塞**提取但影响可用性。

## Phase 3 下一步（若继续代码重构）

计划产物在 `output/script_consolidation/`。fast_lane、RAG planning、review_packet、catalogue、status_hub 五个家族已经接入 wrapper；catalogue 旧入口已瘦身为 shim。推荐下一步继续旧入口 shim 瘦身：优先选 fast_lane 或 RAG planning，把旧脚本改成调用 wrapper 的兼容入口，**每改一族都要做输出等价 diff**。

```
python3 refresh_research_library.py --group dry_run --skip-fresh
```

当前没有剩余 probe-ready 家族；五个业务家族都已接 wrapper。后续合并顺序建议：fast_lane/RAG/review/status 旧脚本瘦身成 shim → dashboard 拆模板。每合并一族重跑全链 diff 验证。

## 安全边界（每次写操作前）

- 不可动：`2025年/` `2026年/` 原始 PDF、`output/*_report_meta.jsonl` 正式元数据、`rag_data/reports.db`（schema/数据）——批量操作或删除需用户确认。
- 每次写模式前项目会查 `protected_boundaries`（DB mtime、PDF 数、正式元数据行数、保护文件 hash）。失败就停，先看 `output/refresh/last_refresh.json`。
- 任何 build 脚本先 `--dry-run`。
- **并发提醒**：过去几天有多个会话交替动这个项目。开工前先 `git log` + `git status` 确认没有别的会话正在写。
- **刷新提醒**：`refresh_research_library.py` 开头的 protected snapshot 仍会全量核对 `2025年/`、`2026年/` PDF 数，但 3D 已把共享计数从 `Path.rglob().is_file()` 改为 `os.walk()`；07-08 实测 snapshot 约 1.2 秒、`refresh --group dry_run` 34/34 通过。

## 恢复检查清单

```bash
cd "/Volumes/NAMEZY/外资研报" && pwd
git log --oneline -5          # 应见 Phase 3F 或更新
git status                     # 应为 clean
/opt/anaconda3/bin/python3 -m py_compile *.py lib/*.py rag_system/*.py && echo OK
cat output/architecture_audit/architecture_audit.md   # 项目自报阶段状态
```
