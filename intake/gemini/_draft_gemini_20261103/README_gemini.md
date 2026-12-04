# 外资研报库 · 增量入库工具与并行任务卡（intake）

本目录存放增量入库脚本 `intake_batch.py` 及分波次并行执行的 Gemini 任务卡（`intake/gemini/`）。

## 设计原则

1. **只增不删、保护基线**：每步首尾自动通过 `guard` 核对 `rag_data/reports.db` 三件套、`burn_t5.jsonl` 及非本批年份元数据的文件大小与修改时间；正式文件改写前自动备份至 `output/intake/<batch>/backup/`。
2. **分片互不冲突，支持多会话并行**：第 1 波的分类链接（G-020B）与 4 个分片体检速览（G-020C ×4）各自写入独立文件，可开启 5 个会话或子任务同时运行，且支持断点续跑。
3. **机械核对**：所有产出由 `check`、`classify`、`links`、`smoke` 逐项核对（含抽样复算 `sha256` 与页数、每片 5 张首页图人工/视觉核对）。

## 波次与分工

| 波次 | 任务卡 | 会话数 | 核心步骤 |
|---|---|---:|---|
| 第 0 波 | `gemini/G-020A_归位与排队.md` | 1 | 环境检查 → `relocate`（预演）→ 用户回复确认码 → `relocate --apply` → `plan --shards 4` |
| 第 1 波 | `gemini/G-020B_分类与链接.md` | 1 | `classify`（暂存比对）→ `apply`（备份并写正式元数据）→ `links`（重建并核对 `整理后/` 符号链接） |
| 第 1 波 | `gemini/G-020C_分片体检与速览.md` | 4 | 每片独立运行：`run --shard K` → `spot --shard K` → 查看 5 张首页图并 `spot-fill` → `check --shard K` |
| 第 2 波 | `gemini/G-020D_合并视图与核对.md` | 1 | `merge`（追加速览摘要与本批目录）→ `views`（重建多维与热点视图）→ `smoke`（数据中枢加载核对）→ `finalize --append-handoff` |

## 常用命令（均使用 `/opt/anaconda3/bin/python3 -B`）

```bash
cd "/Volumes/NAMEZY/外资研报"

# 查看当前批次总进度
/opt/anaconda3/bin/python3 -B intake/intake_batch.py status

# 核对受保护文件基线
/opt/anaconda3/bin/python3 -B intake/intake_batch.py guard
```
