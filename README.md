# YouTube Creator Audit CLI

面向海外技术/SaaS 投放场景的 **YouTube 达人自动化初筛与排雷命令行工具**（零前端 MVP）。通过官方 YouTube Data API v3 与 DeepSeek 结构化推理，在发首联或内审前自动拦截假均播、禁投地区与硬伤垂类。

---

## 1. 项目背景与问题定义

1. **均播水分严重**：代理或建联表中常只填“最近几条平均值”，单个 Shorts 或偶然爆款会把均播拉高 3~20 倍，导致按表内均播谈价严重溢价。
2. **非标 Brief 排雷耗时**：实际投放规则包含 12 国禁投、Shorts 占比、商广浓度、3~5 个月竞品冷却期等非结构化约束，人工逐个点开频道核查 10 条视频简介成本极高。
3. **前置止损刚需**：历史业务漏斗审计显示，前端建联回报价后的内审淘汰率高达 85.6%，将 A 类硬伤过滤前移至首联/内审前可最大化节省团队沟通成本。

---

## 2. 架构流程图

```mermaid
flowchart LR
    A["Excel 输入<br/>(兼容超链接单元格)"] --> B["URL 解析与<br/>SHA-256 本地缓存"]
    B -->|缓存未命中| C["YouTube API v3<br/>(3次请求/频道 + 退避重试)"]
    B -->|缓存命中| D["metrics.py<br/>本地确定性指标解耦"]
    C --> D
    D --> E["盲测隔离 Prompt<br/>(屏蔽原表内审与报价)"]
    E --> F["DeepSeek JSON Output<br/>(围栏剥离 + 枚举归一化)"]
    F --> G["输出体检结果<br/>(.xlsx + .json)"]
```

---

## 3. 核心工程设计与取舍（FDE 亮点）

1. **官方免费 API 替代重爬虫**：放弃脆弱的 Playwright/Selenium/非官方字幕抓取，仅用 YouTube Data API v3 的 `channels.list` + `playlistItems.list(15)` + 单次批量 `videos.list`，每频道仅耗 **3 units**，稳定抗封且零反爬维护成本。
2. **本地算指标 + LLM 审语义（防幻觉解耦）**：将长视频（`>60s`）与 Shorts 拆分、中位播放、单条爆款倍差（`>3.0x` 标红）、中位互动率及疑似推广链接统计全部在 `metrics.py` 本地确定性计算，LLM 只负责语义画像与 Brief 规则判定。
3. **盲测字段隔离与容错机制**：`build_audit_messages` 严格隔离原表 `内审意见`、`状态`、`报价说明` 防标签泄露；网络层复用 `requests.Session` 连接池，对 `429/5xx` 实现 3 次线性退避重试，并对 `uploads` 404 与 JSON 格式漂移做兜底解析。
4. **收口为零前端 CLI 而非重型 SaaS**：实测业务瓶颈在“前置 A 类硬伤过滤”而非复杂多租户看板；零前端 CLI 直接吞吐运营现有的 `.xlsx` 表格并回写 23 个体检列，零部署门槛、单号成本低至半分钱。

---

## 4. 实测性能与成本基准

基于真实线上跑数与 25 个本地频道缓存样本测算（`deepseek-chat` 官方阶梯价估算）：

| 指标 | 单频道口径 | 100 频道口径 | 说明 |
| :--- | :---: | :---: | :--- |
| **YouTube API Quota** | **3 units** | **300 units** | 仅占每日 10,000 免费额度的 **3%** |
| **DeepSeek Token** | 输入 `~4,371` / 输出 `~309` | 输入 `~0.437M` / 输出 `~0.031M` | 基于 25 个真实频道 + Brief 实测字符折算 |
| **DeepSeek 费用** | **¥0.0047 ~ ¥0.0112** | **¥0.47 ~ ¥1.12** | 缓存命中输入 ¥0.5/M，未命中 ¥2.0/M，输出 ¥8.0/M |
| **串行执行耗时** | **4 ~ 7 秒**（冷启动） | **7 ~ 12 分钟**（冷启动） | 命中缓存重跑 5~8 分钟；后续可扩展 `ThreadPoolExecutor` 并发 |

---

## 5. 3 步快速运行指南

> 说明：`examples/sample_input.xlsx` 与 `examples/sample_brief.txt` 均为**纯虚构演示数据**，仅用于格式参考与流程验证。

1. **安装依赖**
   ```bash
   pip install -r requirements.txt
   ```
2. **配置环境变量**
   ```bash
   cp .env.example .env
   # 在 .env 中填入你的 YOUTUBE_API_KEY 与 DEEPSEEK_API_KEY
   ```
3. **运行 Dry-Run 预览或正式审号**
   ```bash
   # 1) 零 API 消耗预览输入表与筛选结果
   python screener.py --dry-run

   # 2) 使用自定义表格与 Brief 执行批量审号（结果自动写入 output/）
   python screener.py --input your_creators.xlsx --sheet 有报价 --brief your_brief.txt --limit 10
   ```
