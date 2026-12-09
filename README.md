# 前序 · Qianxu

面向前沿科技与产业动态的自动化资讯采集、AI 中文整理与站内检索问答系统。

Python 采集与富化管线**仅使用标准库（零 `pip` 依赖）**，前端采用轻量静态页面 + Vercel Serverless Functions，数据以分片 JSON 存储，适合个人自托管或按需扩展数据源与模型。

---

## 核心特性

- **多源并发 RSS/Atom 采集（[fetch_rss.py](fetch_rss.py)）**：内置 56 路公开科技/财经/科研/官方博客源，16 路并发抓取并支持 `ETag` / `If-Modified-Since` HTTP 304 条件缓存、同站限频礼貌锁、gzip 解压、Atom 原文链接优选，以及发现时间与原文发布时间分离。
- **原文完整性与安全补抓（[source_evidence.py](source_evidence.py)）**：80 字/80 词净正文门槛（剔除标题、URL、广告配置、侧边栏推荐卡片）、SSRF 防护的受限补抓（支持代理优先 fast-path）、追踪参数归一化，以及截断/付费墙显式拦截。
- **批量预筛、受控并发改写与跨源去重（[enrich_news.py](enrich_news.py)）**：兼容任意 OpenAI `/v1/chat/completions` 接口及 Anthropic Messages 接口；支持 `/video/` 等噪声前置过滤、单次批量预筛（fail-open）、12 路并发原文抓取、按批改写（自动单篇兜底）、36 小时跨源同事件去重、二次转义换行清洗、今日综述限频生成，以及按错误类型分层的重试退避。
- **分片存储与硬链接事务发布保护（[news_export.py](news_export.py)、[data_transaction.py](data_transaction.py)）**：
  - 权威归档按 ID 前两位分片存于 `data/articles/00.json..ff.json`；
  - 搜索索引按北京时间月份分片存于 `data/index/YYYY-MM.json` + `data/index/manifest.json`；
  - 写入采用硬链接增量暂存 + 日志回滚 + 历史 ID 不丢失校验 + `data/batch.json` SHA-256 清单，空跑/无变更批次自动跳过整包复制与重复校验。
- **轻量 Web 与 AI 问答（[api/](api/)、[lib/](lib/)）**：支持按月裁剪的归档搜索（兼容 `C++`/`C#`/`.NET`/`5G` 与中文别名）、按需读取文章分片、实时行情代理、流式站内问答与联网检索。

---

## 目录结构

```text
.
├── fetch_rss.py               # RSS/Atom 抓取与日期元数据提取
├── source_evidence.py         # 净正文门槛、SSRF 防护补抓与完整性拦截
├── enrich_news.py             # AI 结构化改写、跨源去重、综述限频与主流程
├── news_export.py             # 分片归档、按月索引与 status.json 导出
├── data_transaction.py        # 文件锁、暂存、日志回滚与批次校验和
├── backfill_queue.py          # 历史日期补抓队列
├── api/                       # Vercel Serverless 接口（news / chat / quote / image）
├── lib/                       # 分片索引读取与检索、模型调用、联网搜索
├── assets/ & *.html           # 首页、详情页、标的页静态前端
├── scripts/                   # 定时发布、校验、本地开发服务器、导出修复脚本
├── data/                      # 脱敏示例数据（生产建议与代码分仓）
└── tests/                     # Python（129 项）与 Node.js（22 项）回归测试
```

---

## 快速开始

### 1. 本地预览网站（无需配置 API Key）

仓库自带脱敏示例数据，安装 Node 依赖后可直接启动预览：

```bash
npm install
npm run build
AID_LOCAL_DATA=1 npm run dev
```

浏览器访问 `http://127.0.0.1:4187` 即可查看首页、详情页与站内搜索。

### 2. 运行一次采集与富化

复制 `.env.example` 为 `.env`，按你的模型服务填写环境变量（示例使用任意本机或远程 OpenAI 兼容接口）：

```bash
export ENRICH_PROVIDER=local
export LOCAL_URL=http://127.0.0.1:8799/v1/chat/completions
export LOCAL_MODEL=your-model-name
export LOCAL_KEY=your-api-key

python3 enrich_news.py
```

校验当前批次完整性（不推送）：

```bash
python3 scripts/publish_news_data.py
```

### 3. 生产部署建议（代码与数据分仓）

- **网站部署（Vercel）**：将本仓库导入 Vercel，设置环境变量 `DATA_BASE_URL` 指向你的数据仓库 `https://raw.githubusercontent.com/<owner>/<data-repo>/main/data/`（以及按需配置 `CHAT_*` 变量）。
- **定时更新**：可通过 `.github/workflows/update-news.yml`（在仓库 Secrets 中配置对应模型 Key）或自托管定时任务运行 `enrich_news.py` + `scripts/publish_news_data.py --publish`。
- 建议将高频更新的 `data/` 放在独立数据仓或对象存储，避免代码仓被定时数据提交撑大。

---

## 运行测试

```bash
# Python 离线单元测试（标准库，无需安装依赖）
python3 -B -m unittest discover -s tests -p 'test_*.py'

# Node.js 接口与分片检索测试
npm test
```

---

## 合规与免责声明

- 本仓库仅开源程序代码与少量虚构示例数据，不包含第三方媒体的批量历史文章语料。
- 使用者自行部署采集时，请遵守各 RSS/网站的服务条款、版权声明及 `robots.txt` 规范，合理控制抓取频率。
- 站内关联标的与 AI 摘要仅供信息检索参考，不构成任何投资建议。

## License

[MIT](LICENSE)
