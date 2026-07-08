# HANDOFF — 外资研报库架构重构

> 最后更新：2026-07-08 · 工作目录在 U 盘 `/Volumes/NAMEZY/外资研报`（可能已拔出）
> 接手第一步：`pwd` 确认在项目根 → 读本文件 → 读 `AGENTS.md` → `git log --oneline -20`

## 一句话现状

代码侧重构 Phase 0/1/2 **已完成并提交**；Phase 3 已完成 fast-lane helper 抽取、fast-lane wrapper CLI 接入、RAG planning helper 抽取、RAG planning wrapper CLI 接入、review-packet wrapper CLI 接入、catalogue wrapper CLI 接入，并修复 refresh protected snapshot 的慢 PDF 计数，**旧脚本兼容入口尚未瘦身删除**；**数据侧两件事完全没做**：分类修复未落盘到正式元数据、RAG 正文提取未重启。

## 环境红线（换机器/重插盘必看）

- **Python 解释器**：默认 `python3`（homebrew 3.14）**没装 pypdf**。任何碰 `rag_system/pdf_processor` 的命令必须用 `/opt/anaconda3/bin/python3`（或 `/usr/bin/python3`）。纯分类/build 脚本用哪个都行。
- **工作目录在 U 盘**，路径含中文与空格，命令里务必用引号包裹绝对路径。
- **不是 GitHub 仓库**，只有本地 `master` 分支。没有 remote，`git push` 不适用。
- 本机记忆在 `~/.claude/projects/-Volumes-NAMEZY-----/memory/`（**不在盘上**，换机器读不到）。

## 阶段进度（项目自带追踪：`output/architecture_audit/architecture_audit.md`）

| 阶段 | 状态 | 说明 |
|---|---|---|
| Phase 0 止血 | ✅ 已提交 | pipeline.py 路径 bug、短关键词词边界、config 冲突 key、券商映射(CACIB→东方汇理/SocGen→法国兴业)、日期正则 |
| Phase 1 共享库 | ✅ 已提交 | `lib/`（paths/io_utils/integrity/config_loader/fast_lane）；helper 复制违规=0，由 validate_library 守卫 |
| Phase 2 config 外置 | ✅ 已提交 | 规则数据 → `config/*.yaml`（brokers/classification_rules/entities）经 `lib/config_loader.py` 加载；刷新 DAG → `config/refresh_workflow.yaml`（84 命令，支持 --group/--from-step/--affected-by/--skip-fresh 选择器） |
| Phase 3 脚本合并 | ⏸ wrapper 接入中·旧脚本仍保留 | 23 个 builder 脚本仍在，6 个 fast_lane 脚本、4 个 RAG planning 脚本、3 个 review-packet 脚本、2 个 catalogue 脚本仍作为兼容入口保留；3B 已抽 `lib/fast_lane.py`，3C 已抽 `lib/rag_planning.py`，3D 已将 PDF 计数改为 `os.walk` 快速路径，3E 已接 `build_fast_lane_workflow.py`，3F 已接 `build_rag_extract_workflow.py`，3G 已接 `build_review_workflow.py`，3H 已接 `build_catalogue_workflow.py`，refresh 中 fast-lane、RAG planning、review-packet 与 catalogue 命令均走 wrapper。**下一步推荐 status_hub probe**（见下） |

数字：根目录 78 个 .py，约 28,653 行。相比重构前 27,792 行略增（新增了自追踪脚本 `build_architecture_audit.py`/`plan_script_consolidation.py` 和 wrapper/config 加载层），但重复样板已大幅收敛；行数下降要等 Phase 3 合并/旧入口瘦身才体现。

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

计划产物在 `output/script_consolidation/`。fast_lane、RAG planning、review_packet、catalogue 四个家族已经接入 wrapper，旧脚本先保留为兼容入口。推荐下一步先对 status_hub 家族跑 affected-path probe，**确认无副作用再合并脚本**：

```
python3 refresh_research_library.py --write --group write \
  --affected-by output/next_actions/ --skip-fresh
```

probe_ready 家族当前推荐 `status_hub`；fast_lane 已经接入 `build_fast_lane_workflow.py`，RAG planning 已经接入 `build_rag_extract_workflow.py`，review_packet 已经接入 `build_review_workflow.py`，catalogue 已经接入 `build_catalogue_workflow.py`，但旧脚本仍保留为兼容入口。后续合并顺序建议：status 5→1 wrapper → fast_lane/RAG/review/catalogue 旧脚本瘦身成 shim → dashboard 拆模板。每合并一族重跑全链 diff 验证。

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
