# 外资研报智能分析系统与投研知识库 (Foreign Research Reports Intelligence Hub)

> 本仓库为本地外资投行研报库的管理、分类、深度摘要生成、多维投研分析与智能检索系统，并深度打通 [English 精读工坊 (Reading Card Studio)](https://github.com/hongyuanzhou453/reading-card-studio) 开展商业英语对练。

---

## 🌟 核心能力概览

1. **秒级轻量智能浏览器 (`launch_report_browser.py`)**：
   - 零重型外部 Web 依赖，基于 Python 标准库秒级挂载 28,000+ 篇研报元数据与 75MB 结构化摘要索引；
   - 提供全景总览、行业板块树、公司一致性共识、观点立场分歧（看多/看空/上调/下调）及全文检索；
   - 原生支持 macOS 本地一键调用默认 PDF 阅读器。
2. **多维分类与实体识别引擎 (`classify_reports.py`)**：
   - 覆盖 10+ 一级产业、40+ 二级细分赛道；
   - 实体词库与规则外置（`config/` 目录），由 `lib/config_loader.py` 驱动，支持热更新与一致性校验。
3. **英语精读生态深度联动 (`lib/english_study_extractor.py`)**：
   - 智能抽取 PDF 前 1~3 页的核心英文正文（Executive Summary / Investment Thesis）；
   - 自动过滤法律免责申明、合规条款、分析师通讯录与图表噪声；
   - 一键直达 AI 精读教练（`train.html`）或精读制卡工坊（`index.html`），开展 5 轮互动对练与词汇点查。
4. **全自动化工作流与红线守卫 (`refresh_research_library.py`)**：
   - 严格遵循只读契约，数据完整性校验（`integrity.py`）与快速通道审核（`fast_lane.py`）。

---

## 🏗️ 架构全景

```mermaid
flowchart TD
    subgraph DataLayer ["数据源与存储层"]
        P1["2025年/ 2026年 原始 PDF\n(只读·只保留在本地)"]
        R1["rag_data/reports.db\n(SQLite 全文检索与分块)"]
        S1["rag_data/t5_summaries/burn_t5.jsonl\n(全库高精结构化摘要)"]
        M1["output/*_report_meta.jsonl\n(全量分类元数据)"]
    end

    subgraph CoreEngine ["核心计算与抽取引擎 (Python 3)"]
        C1["classify_reports.py\n(行业/公司/评级多维分类)"]
        C2["lib/multidim_views.py\n(公司共识与观点聚合)"]
        C3["lib/english_study_extractor.py\n(纯净英文正文抽取与清洗)"]
        C4["refresh_research_library.py\n(DAG 刷新编排与红线守卫)"]
    end

    subgraph Presentation ["展示与消费端"]
        UI1["外资研报智能浏览器\nhttp://127.0.0.1:8765"]
        UI2["English 精读工坊\nhttp://127.0.0.1:4870"]
    end

    P1 --> C1
    C1 --> M1
    M1 --> C2
    C2 --> UI1
    S1 --> UI1
    P1 --> C3
    C3 --> UI1
    UI1 -- "一键直通精读" --> UI2
    UI2 -. "研报智库选材抽屉" .-> UI1
```

---

## 📂 目录结构与职责划分

```
.
├── launch_report_browser.py      # 本地智能研报浏览器后端（端口 8765）
├── start_learning_ecosystem.sh   # 研报库 × 英语精读工坊一键协同生态启动脚本
├── classify_reports.py           # 研报规则化多维分类核心脚本
├── refresh_research_library.py   # 全库一键式 DAG 刷新与状态守卫
├── organize_files.py             # 建立「整理后/」符号链接目录
├── config/                       # 外置规则配置库（YAML 格式）
│   ├── brokers.yaml              # 券商识别映射表
│   ├── classification_rules.yaml # 行业及赛道关键词规则
│   ├── entities.yaml             # 核心上市公司与股票代码映射
│   └── refresh_workflow.yaml     # 任务依赖 DAG 编排配置
├── lib/                          # 共享底层函数库
│   ├── paths.py                  # 全局路径常量定义
│   ├── english_study_extractor.py# 英语精读纯净正文抽取器
│   ├── multidim_views.py         # 板块/共识/立场多维数据聚合器
│   ├── config_loader.py          # 零外部依赖的轻量 YAML 加载器
│   ├── io_utils.py               # 安全 I/O 辅助函数
│   └── integrity.py              # 数据指纹与完整性防窜校验
├── rag_system/                   # RAG 文本抽取、分块与 SQLite 导入引擎
│   ├── pdf_processor.py          # pypdf / pdfplumber 双轨 PDF 抽取
│   ├── database.py               # SQLite 表结构与 FTS5 全文索引管理
│   └── pipeline.py               # 批量抽取与分块流水线
├── AGENTS.md                     # 本地智能体协作规则与目录红线约束
├── HANDOFF.md                    # 深度工程交接文档与演进记录
└── README.md                     # 项目说明（本文件）
```

> **注意（关于原始数据与产物目录）**：
> - 原始 PDF 目录（`2025年/`、`2026年/`）与衍生产物（`output/`、`rag_data/`、`整理后/`）体积庞大且属本地专有数据，已被 `.gitignore` 排除，不提交至 Git。

---

## ⚡ 快速开始

### 1. 环境准备
- macOS 系统，推荐使用带有 `pypdf` 和 `pdfplumber` 的 Python 环境（如 `/opt/anaconda3/bin/python3`）：
  ```bash
  /opt/anaconda3/bin/python3 -c "import pypdf, pdfplumber; print('PDF 抽取环境就绪')"
  ```

### 2. 启动外资研报智能浏览器 (8765 端口)
```bash
/opt/anaconda3/bin/python3 launch_report_browser.py
```
终端将输出访问链接，并在浏览器中自动打开：`http://127.0.0.1:8765`。

### 3. 一键协同启动生态（研报浏览器 + 英语精读工坊）
```bash
./start_learning_ecosystem.sh
```
该脚本将一键拉起研报浏览器服务（8765）与精读工坊（4870），并自动配置好双方跨域通信通道。

---

## 🎓 英语精读联动操作指南

1. **从研报浏览器发起学习**：
   - 打开 `http://127.0.0.1:8765`，在任意感兴趣的宏观或科技深度研报右侧详情中；
   - 点击 **「🚀 启动 AI 精读教练」** 或 **「📇 送入制卡工坊」**；
   - 系统将自动提取并清洗前 1~3 页正文，在新标签页无缝注入学习。
2. **在精读训练端直接挑库**：
   - 打开 `http://127.0.0.1:4870/train.html`；
   - 点击文本框上方的 **「📚 研报智库选材」**；
   - 在侧边抽屉中挑选「宏观与策略」或「前沿科技」分类，点击研报卡片即可自动运行 Slicer 测算黄金段落并一键载入。

---

## 🔒 安全与红线规则

1. **原件不可动**：`2025年/` 与 `2026年/` 中的原始 PDF 保持只读，严禁重命名、修改或移动原文件；
2. **数据库结构保护**：`rag_data/reports.db` 结构保持稳定，不执行未经明确授权的数据迁移或批量删除；
3. **版权自用边界**：研报素材仅供个人投研与私人精读训练使用，严禁公开发布包含外资券商版权全文的商业卡片。
