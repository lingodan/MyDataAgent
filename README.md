# K1-Data

本地 Excel → Parquet → DuckDB 只读分析工作台。

当前活跃实现是 **Python 3.12 + FastAPI + openpyxl(read_only) + DuckDB** 后端，以及
**React 19 + TypeScript + Vite** 响应式单页前端。界面为中文，覆盖任务范围管理、上传、
选表、类型映射、异步导入状态、数据集列表、字段预览、聚合和双表 JOIN。查询页提供**可选的**
“自然语言生成 SQL 草稿”、服务端真实分页、字段点击插入、.sql 导入、SQL 格式化与别名补全，
并可将完整查询结果保存为新的本地 Parquet 数据集。AI 分析页包含可复用的**人员特征报告**
（本地关键词信号、按人员去重、可编辑策略、Markdown 下载与可选 AI 综合解读），并保留原
**通用聚合解读**面板；未配置模型时本地报告、手工 SQL 与全部数据功能不受影响。

> 仅使用合成数据。仓库不包含任何真实业务数据，测试与演示数据均由脚本生成。

## 交付状态与 Java 迁移

- **只有 Python 实现处于活跃状态。** 应用目录中已没有 Java 源码、`pom.xml`、`.mvn` 或
  `.m2repo`。
- 之前生成的 Java 21 / Spring Boot 原型已移动到 iCloud 之外的临时备份：
  `/tmp/k1data-java-backup.d6vAks`
- 备份包含 31 个 `.java` 文件以及 `pom.xml`、`.mvn/`、`.m2repo/` 和
  `src/main/resources/application.yml`，仅作保存，不会被 Python 应用构建或运行。
- `/tmp` 属于临时目录，系统重启或清理后可能消失；若需要长期保留，请在清理前自行迁移。
- 本次迁移保留了原设计的核心数据流：上传工作簿 → 读取工作表/表头 → 按字段类型导入 →
  Parquet + 元数据 → 数据集列表/预览 → 受限 DuckDB 只读查询。

## 数据流

```text
.xlsx 上传
   │  openpyxl read_only + data_only
   ▼
工作表列表 / 表头 / 预计行数
   │  用户选择 sheet + 字段类型（text/integer/decimal/date）
   ▼
后台导入线程（单并发，有界队列）
   │  逐行校验 + 单元格级错误定位
   ▼
暂存 DuckDB 表（分批 INSERT）
   │  COPY ... (FORMAT PARQUET, COMPRESSION ZSTD)
   ▼
<data>/datasets/<uuid>/data.parquet
<data>/datasets/<uuid>/metadata.json
   │  原子 rename 发布；启动时重新载入
   ▼
数据集列表 / 预览 / DuckDB 只读查询
   │  dataset_0, dataset_1, ... 视图
   ▼
SELECT / WITH + 聚合 / JOIN
   │  allowed_directories + external access off + lock_configuration
   ▼
最多 N 行结果、超时中断、截断标记
```

## 目录结构

```text
K1-Data/
├── DESIGN.md                 # 更新后的 Python 设计
├── README.md
├── pyproject.toml            # pytest 配置
├── config/
│   ├── models.example.toml   # 可选模型提供方示例（无密钥）
│   └── models.local.toml     # 私有配置，已 gitignore；不存在时功能关闭
├── backend/
│   ├── requirements.txt
│   ├── requirements-dev.txt
│   ├── k1data/
│   │   ├── main.py           # FastAPI app / lifespan / 静态前端
│   │   ├── api.py            # /api 路由
│   │   ├── config.py         # K1_* 环境变量
│   │   ├── models.py         # Pydantic camelCase 契约
│   │   ├── store.py          # 数据集目录、上传、发布、恢复
│   │   ├── workbook.py       # openpyxl 只读检查 + 无缓存公式扫描
│   │   ├── importer.py       # 逐行类型转换 + DuckDB → Parquet
│   │   ├── imports.py        # 后台任务、状态、队列
│   │   ├── datasets.py       # 列表 / 预览
│   │   ├── query.py          # 只读 SQL 校验 + DuckDB 沙箱
│   │   ├── nl2sql.py         # 可选 TOML + OpenAI 兼容适配器 + SQL 提示词
│   │   ├── analysis.py       # 原通用聚合 AI 分析：服务端聚合统计 + 中文解读提示词
│   │   ├── tasks.py          # 持久化任务目录（公共 / 任务范围）
│   │   ├── person_report.py  # 可复用关键词策略目录 + 人员特征报告与模型提示词
│   │   ├── result.py         # 行数上限、JSON 安全转换
│   │   └── fixtures.py       # 合成 Excel 生成
│   └── tests/
│       ├── test_api.py       # TestClient 端到端/错误/重启测试
│       └── test_nl2sql.py    # mock transport、禁用态、SQL 校验、AI 分析聚合证据/隐私测试
├── frontend/
│   ├── src/
│   │   ├── App.tsx
│   │   ├── components/       # Import / Datasets / Query / Analysis / Table
│   │   ├── api.ts
│   │   ├── types.ts
│   │   ├── sql.ts            # SQL 感知格式化、别名解析与列名引用
│   │   └── styles.css        # 响应式样式
│   ├── vite.config.ts        # 开发代理 /api -> 127.0.0.1:8000
│   └── dist/                 # npm run build 产物（生产时由 FastAPI 托管）
└── scripts/
    ├── generate_fixtures.py  # 生成 renewals.xlsx / institutions.xlsx
    └── smoke_test.py         # 真实 HTTP 端到端烟测（含重启恢复）
```

## 快速开始

### 1. Python 环境

```bash
cd "/Users/liujinlin/Library/Mobile Documents/com~apple~CloudDocs/Code/K1-Data"
python3.12 -m venv .venv
.venv/bin/pip install -r backend/requirements-dev.txt
```

不使用 `requirements-dev.txt` 时，生产运行只需：

```bash
.venv/bin/pip install -r backend/requirements.txt
```

### 2. 生成合成数据

```bash
.venv/bin/python scripts/generate_fixtures.py --out fixtures
# renewals.xlsx: 续保明细 + 说明；institutions.xlsx: 机构
```

固定 5 行续保明细包含中文表头、前导零手机号、空值、金额小数、Excel 日期和文本日期，
另有可选 `--extra-rows N` 用于规模测试。

### 3. 运行测试

```bash
.venv/bin/python -m pytest
.venv/bin/python scripts/smoke_test.py
```

`smoke_test.py` 会启动真实 uvicorn 进程、调用全部 HTTP API、验证聚合/JOIN/超时/错误定位，
然后重启服务验证 Parquet 持久化，最后清理临时目录。加 `--keep` 可保留日志与数据。

### 4. 前端开发模式

终端 1（后端）：

```bash
K1_DATA_HOME=./data \
  .venv/bin/uvicorn k1data.main:app \
  --app-dir backend --host 127.0.0.1 --port 8000 --reload
```

终端 2（前端）：

```bash
cd frontend
npm install
npm run dev
```

打开 <http://127.0.0.1:5173/>。Vite 将 `/api` 代理到 `127.0.0.1:8000`。

### 5. 前端生产构建与单端口运行

```bash
cd frontend
npm ci
npm run build
cd ..

K1_DATA_HOME=./data \
  .venv/bin/uvicorn k1data.main:app \
  --app-dir backend --host 127.0.0.1 --port 8000
```

打开 <http://127.0.0.1:8000/>。FastAPI 在启动时检测 `frontend/dist` 并托管
`/`、`/assets/*` 和 `/favicon.svg`；若尚未构建，根路径会返回一段构建提示 HTML。

也可以：

```bash
PYTHONPATH=backend PORT=8000 .venv/bin/python -m k1data.main
```

## API

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| `GET` | `/api/health` | 健康检查、版本、数据集数量、限额（含每页上限） |
| `GET` | `/api/tasks` | 持久化任务目录 |
| `POST` | `/api/tasks` | 创建命名任务 `{name}` |
| `POST` | `/api/uploads` | multipart `file` 上传 `.xlsx`，返回 `uploadId`、文件名、大小、工作表列表（名称、预计行数、表头） |
| `POST` | `/api/imports` | `{uploadId, sheetName, datasetName, columnTypes, taskId?}`，按任务或公共范围导入，返回 202 与任务状态 |
| `GET` | `/api/imports/{id}` | 排队 / 转换中 / 成功 / 失败，含 `rowsProcessed`、`cell`、`row`、`column`、`elapsedMs` |
| `GET` | `/api/datasets` | 数据集列表；`?taskId=` 返回公共 + 该任务，`?scope=public` 仅公共；无参数保留旧客户端全量行为 |
| `GET` | `/api/datasets/{id}` | 数据集元数据 + 有限行预览（`truncated` 标记）；元数据含 `taskId`（旧数据默认 `null` 公共） |
| `PATCH` | `/api/datasets/{id}/task` | `{taskId}` 将已有数据集分配给任务或移回公共（`null`） |
| `POST` | `/api/queries` | `{datasetIds, sql, page?, pageSize?, taskId?}`；旧客户端无分页参数仍按 `queryMaxRows` 截断，新客户端真实分页并可翻页超过 200 行 |
| `POST` | `/api/queries/save` | `{datasetIds, sql, name, taskId?}`；在受限沙箱与超时内执行完整只读查询，原子发布为新 Parquet 数据集 |
| `GET` | `/api/nl2sql/config` | 可选自然语言功能状态、可用提供方和默认提供方（不返回密钥） |
| `POST` | `/api/nl2sql/preview` | 返回实际将发送给模型的 system/user 消息，供提交前预览；不调用模型 |
| `POST` | `/api/nl2sql/generate` | `{datasetIds, question, provider?}`，生成并校验 SQL 草稿，不执行查询 |
| `GET` | `/api/analysis/config` | 可选 AI 分析状态、可用提供方和默认提供方（不返回密钥） |
| `POST` | `/api/analysis/preview` | 原通用聚合分析：返回实际将发送的 system/user 消息；不调用模型 |
| `POST` | `/api/analysis/generate` | 原通用聚合分析：基于聚合证据生成中文分析，返回证据与局限性 |
| `GET` | `/api/analysis/strategies` | 可复用人员特征关键词策略列表（持久化、跨任务共享） |
| `POST` | `/api/analysis/strategies` | 创建命名策略 `{name, groups:[{name, keywords:[]}]}` |
| `PUT` | `/api/analysis/strategies/{id}` | 编辑命名策略与关键词组 |
| `DELETE` | `/api/analysis/strategies/{id}` | 删除策略 |
| `POST` | `/api/analysis/report/local` | 人员特征本地报告：按人员去重、信号人数/占比/分母/缺失数据、证据与 Markdown；无需模型 Key |
| `POST` | `/api/analysis/report/preview` | 返回将发送给模型的实际策略与聚合证据消息；不含原始行值、ID 值或文本原文 |
| `POST` | `/api/analysis/report/generate` | 复用已配置模型，基于实际策略聚合证据生成综合解读与可下载 Markdown |

数据集按请求中 `datasetIds` 的顺序映射为 `dataset_0`、`dataset_1`……，查询结果中的
`tables` 同时返回映射，便于前端展示。金额（`DECIMAL`）在 JSON 中以精确十进制字符串返回，
避免浮点精度损失；日期/时间为 ISO-8601 字符串。

示例：

```bash
curl -s http://127.0.0.1:8000/api/health

curl -s -X POST http://127.0.0.1:8000/api/queries \
  -H 'Content-Type: application/json' \
  -d '{"datasetIds":["<datasetId>"],"sql":"SELECT 机构编码, COUNT(*) AS 保单数, SUM(保费金额) AS 总保费 FROM dataset_0 GROUP BY 机构编码 ORDER BY 机构编码"}'
```

## 自然语言生成 SQL（可选）

查询页顶部提供“自然语言生成 SQL”卡片：选择提供方、输入问题、查看**提交前发送预览**，
再点击“生成 SQL”。生成结果只会填入 SQL 编辑器，**不会自动执行**；仍须人工检查并点击原有
“运行查询”按钮。没有模型配置时该卡片显示未启用，手工 SQL、导入、预览和查询全部照常工作。

### 配置模型

示例见 [`config/models.example.toml`](config/models.example.toml)，内置：

- DeepSeek：`https://api.deepseek.com` + `deepseek-flash`
- MiniMax：`https://api.minimax.io/v1` + `MiniMax-M3.1-Flash`
- 任意其他 OpenAI 兼容提供方：新增 `[providers.<id>]` 即可，使用其
  `/chat/completions` 端点。

复制示例后填写密钥：

```bash
mkdir -p "$HOME/.config/k1-data"
cp config/models.example.toml "$HOME/.config/k1-data/models.toml"
# 编辑 models.toml，设置 api_key_env 指向的环境变量，或直接填写 api_key
export K1_MODELS_CONFIG="$HOME/.config/k1-data/models.toml"
export DEEPSEEK_API_KEY="..."   # 若配置使用 api_key_env
```

也可以使用仓库内已被 gitignore 的 `config/models.local.toml`。**推荐使用
`K1_MODELS_CONFIG` 指向 iCloud 之外的私有文件**，避免密钥随 iCloud 同步。不要把真实
`api_key` 写入 `config/models.example.toml`、README、测试或提交记录。配置在应用启动时读取；
修改后重启 API。功能默认关闭，缺少文件不报错。

### 发送内容与隐私

模型只收到：

1. 用户输入的自然语言问题；
2. 按当前勾选顺序生成的合成别名 `dataset_0`、`dataset_1`……；
3. 每个别名的**字段名与 DuckDB 类型**（如 `"保费金额" DECIMAL(38,8)`）。

不会发送数据行、单元格值、数据集名称、来源文件名、工作表名、行数或查询结果。
`POST /api/nl2sql/preview` 返回的 system/user 消息与真正提交时完全一致，前端在生成按钮上方
展示这份预览。

### 安全与失败处理

- 适配器为非流式 OpenAI 兼容 `POST /chat/completions`，请求体固定
  `stream: false`。超时按提供方配置，限制在 1–120 秒；HTTP 客户端禁用重定向，
  API Key 不会跟随跳转发往其他主机。
- API Key 只在后端解析并放入 `Authorization: Bearer ...`，不会出现在
  `/api/nl2sql/config`、预览、错误响应或日志中；日志只记录提供方 ID、失败类型和上游 HTTP
  状态码。
- 上游错误正文、原始异常文本和密钥不会透传给前端。超时返回 504，不可用/上游异常返回
  502/503，并统一为可读的中文错误。
- 模型响应可以是纯 SQL 或单个 ```` ```sql ```` 代码块。后端提取后调用现有
  `validate_sql`：只允许单条 `SELECT` / `WITH`，拒绝注释、DDL/DML、外部文件与网络函数等。
  未通过校验时返回 400，不返回可执行 SQL。

## 任务与范围（单用户组织范围）

- 顶部“当前任务范围”选择器可在“公共”与已创建命名任务之间切换；任务目录持久化在
  `<data>/tasks.json`，服务重启后恢复。
- 所有视图（导入、数据集、查询、AI 分析）只显示**公共数据 + 当前任务数据**，并显式标注
  “公共 / 任务：名称”范围徽标。切换任务会清空旧选择、结果与上传表单状态。
- 导入时可归属到当前任务或公共范围；数据集详情页可将已有数据集重新分配给任意任务或移回
  公共范围。旧版 `metadata.json` 缺少 `taskId` 时自动视为公共数据。
- `POST /api/queries`、NL2SQL 与报告接口可携带 `taskId`；携带时服务端拒绝访问不属于该任务且
  非公共的数据集。

## 查询分页、字段辅助与保存完整结果

- 查询结果由服务端真实分页：请求携带 `page` / `pageSize`，响应返回 `page`、`pageSize`、
  `hasPrevious`、`hasNext`。每页上限由 `K1_QUERY_MAX_PAGE_SIZE` 控制（默认 1000），支持翻页
  查看超过 200 行的结果；页面明确提示加入 `ORDER BY` 以保证跨页顺序一致。未携带分页参数的
  旧客户端仍按 `K1_QUERY_MAX_ROWS`（默认 200）截断，保持兼容。
- 已选表面板显示 `dataset_N` 别名、原数据集名称、字段数，并可按字段名/类型搜索；点击字段在
  光标处插入带引号的限定列名（如 `"dataset_0"."机构编码"`）。编辑器支持 UTF-8 `.sql`
  导入（仅填入编辑器供检查，不自动执行）、SQL 感知格式化、以及表别名点号后的实际字段补全
  （如 `r.`）。
- SQL 或数据集/每页大小变化会重置页码并清除旧结果。
- “保存完整结果”使用与查询相同的只读校验、DuckDB 沙箱配置、超时中断与暂存目录原子发布，
  但保存的是完整查询结果而不是当前页，随后自动打开该数据集的 AI 人员特征分析。

## AI 分析：人员特征报告与通用聚合解读

AI 分析页默认展示可复用的**人员特征报告**，并保留原有“通用聚合解读”模式：

- 选择当前范围内的单个数据集、可选人员键（用于跨重复行按人去重；不选时按数据行计数）、
  一个或多个文本字段，以及可编辑、可保存、可跨任务复用的命名关键词策略（例如“解绑”“续保
  流程”“咨询”关键词组）。
- 本地计算并展示总行数、分母、唯一人员数、缺失人员键行数、重复行折叠数、文本字段缺失
  统计，以及每个关键词组的提及行数、唯一人数、占比与分母。关键词仅做大小写不敏感的子串
  匹配；缺失人员键的行不计入去重人数分母。
- 本地报告、策略保存与 Markdown 下载**无需任何模型配置或 API Key**。页面与后端始终明确提示：
  **关键词提及只是文本信号，不代表事实或已证实行为，提及不等于证明，需人工核验**。
- 配置模型后，可先查看实际将发送给模型的完整 system/user 消息，再生成 AI 综合解读。模型只
  收到策略配置与去重后的聚合统计（行数、分母、缺失计数、各组人数/占比等），不会收到原始
  数据行、人员标识值、姓名、联系方式、文本字段原文、数据集名称或 ID；模型不生成也不执行 SQL。
- Markdown 报告包含分析设置、本地聚合证据、策略信号分布、缺失数据、业务问题、证据边界提示、
  局限性与可选 AI 综合解读，可直接下载。

原有“通用聚合解读”仍通过 `/api/analysis/*` 使用固定本地聚合统计，继续保留并复用同一模型配置。

## AI 分析（旧版：可选，仅聚合证据）

前端有独立标签页“AI 分析”（与手工 SQL 查询页分开）：选择数据集、模型提供方并输入业务问题，
先查看**提交前发送预览**，再提交生成模型撰写的中文分析。没有模型配置时页面显示未启用，
手工 SQL 查询完全不受影响。AI 分析与自然语言生成 SQL 复用同一份
`config/models.local.toml`、DeepSeek/MiniMax/自定义 OpenAI 兼容配置及非流式传输实现。

MVP 只发送服务器端用**固定、可信的受限 DuckDB 聚合查询**计算的统计，不接受模型生成的 SQL：

- 数据集行数；
- 每列完整度（非空数、空值数、完整度比例）与去重计数；
- 数值列（整数/金额）的最小值、最大值、均值、合计；
- 日期列的日期范围（最小/最大日期）。

文本列只发送计数，不发送类别值、样本值或长文本。上游请求不包含原始数据行、ID/标识符、
长文本/健康内容、类别值、数据集名称/ID、来源文件名、工作表名或查询结果；列名与类型作为
聚合统计的标签使用，但响应绝不退化为“仅 schema”而没有实际统计。预览消息与真正提交给
模型的 `messages` 完全一致。

前端明确提示：**模型撰写的文字叙述和个别结论不属于 MVP 证据**；MVP 证据仅为页面下方展示的
本地聚合统计，必须人工核验。后端响应同时返回结构化 `evidence` 与固定的 `limitations`。
AI 分析结果只作为文字展示，模型不生成 SQL，也不会触发任何自动或不受限的本地执行。

## 导入规则

- 仅接受 `.xlsx`；首行为表头；一次导入一个工作表。
- `text` → `VARCHAR`，`integer` → `BIGINT`，`decimal` → `DECIMAL(38,8)`，`date` → `DATE`。
- 空单元格、空白字符串 → `NULL`；空白行跳过。
- 文本保留原始字符串，因此前导零手机号不会丢失；数值按十进制/整数规则解析。
- `decimal` 支持千分位、`￥/¥/元`、百分号和括号负数；最多 8 位小数，超出报单元格错误。
- `date` 支持 Excel 日期（含 1900/1904 工作簿基准）、ISO、`yyyy/M/d`、`yyyy-M-d`、
  `yyyy.M.d`、`yyyy年M月d日` 及带时间的常见格式。
- 公式只消费 xlsx 内的缓存值。导入前会以流式 XML 扫描目标工作表，发现没有 `<v>` 缓存结果的
  公式时直接失败并给出单元格坐标。
- 字段类型错误返回 `{message, cell, row, column}`，例如“单元格 B2 · 第 2 行，第 2 列”。
- 导入失败不会发布数据集；上传文件保留，可用同一 `uploadId` 调整类型后重试。成功后上传文件删除。
- 上传返回的 `rowCount` 是基于工作表维度的预计值（可能包含空白行），最终以导入结果
  `rowCount` 为准。

## 查询边界与安全

- 只允许单条 `SELECT` / `WITH`；拒绝多语句、`--` / `/* */` 注释。
- 拒绝 DDL/DML、`COPY`、`ATTACH`、`PRAGMA`、`SET`、扩展加载、外部文件函数、网络函数，
  以及 `query()`、`duckdb_*` 等可绕过入口的函数。
- DuckDB 连接配置为：
  - `allowed_directories` 仅包含本次选中数据集的目录；
  - `enable_external_access=false`；
  - `autoinstall_known_extensions=false`、`autoload_known_extensions=false`；
  - `allow_community_extensions=false`、`allow_unsigned_extensions=false`；
  - 装好视图后 `lock_configuration=true`。
- 外层包装 `SELECT * FROM (<sql>) AS k1_result LIMIT maxRows+1`，只取 `maxRows+1` 行；
  超出时 `truncated=true`。
- 查询计时器到点调用 `connection.interrupt()`，返回 HTTP 504；默认 8 秒。
- 这是本地单用户工具，没有登录/鉴权；不要直接暴露到不可信网络。

## 系统设置

前端新增响应式中文 **系统设置** 页（`SettingsView`），包含 Parquet 存储位置与 AI 工具两部分。
设置写入仅接受同源请求（含本机开发 CORS 源），跨来源 `Origin` / 跨站请求返回 403。

### Parquet 目录

- 页面显示当前实际 Parquet 绝对路径、默认路径、是否默认位置与可写状态，支持编辑保存和
  恢复默认；偏好保存在 `<data_home>/settings.json` 的 `parquet_dir` 字段。
- 保存时校验绝对路径、路径是否为目录及目录可写性（在所选目录的专用子目录中写入探针文件
  后删除，不写入/清理用户目录其他内容）；相对路径、文件路径、不可写目录均返回 400。
- 用户选择基础目录 `B` 后，新导入与新 SQL 保存结果写入 `B/K1-Data/datasets/<uuid>/`，
  每个数据集使用唯一 UUID 目录并原子发布；暂存位于 `B/K1-Data/.staging/`，与目标目录同
  文件系统。跨文件系统发布时先在目标文件系统内的应用临时目录复制，再原子重命名。
- 原有默认位置 `<data_home>/datasets/` 以及所有曾使用过的位置登记在
  `<data_home>/dataset_roots.json`；启动时扫描全部已知根目录，因此切换位置、反复切换
  或重启后旧数据集仍可读取，绝不移动或删除旧数据。
- 应用只清理自己的暂存目录（`<data_home>/staging/` 与当前自定义位置的
  `K1-Data/.staging/`），不会清理用户所选目录或其他文件。恢复默认仅改变之后的新写入
  位置，不删除任何历史数据。

### AI 工具

- 支持配置 DeepSeek、MiniMax 或自定义 OpenAI 兼容提供方：提供方类型/自定义 ID、Base URL、
  模型名称、API Key（只写不回显，状态仅返回是否已设置与固定掩码 `••••••••`）以及默认
  NL-to-SQL 提供方；同一模型配置立即供 NL-to-SQL、AI 分析与人员报告使用，无需重启。
- 界面覆盖独立保存于项目/iCloud 之外的本地私有目录
  `ai_settings.json`（目录权限 `0700`、文件 `0600`）；测试使用临时 `data_home` 时自动隔离在
  临时目录。可用 `K1_PRIVATE_CONFIG_DIR` 显式指定。保存/修改/清除覆盖都不会改写
  `config/models.local.toml`；“停用界面覆盖”或“清除界面覆盖”会立即恢复原 TOML 配置。
- 接口地址仅允许 `https://` 或本机 `http://localhost`、`127.0.0.1`、`[::1]`；拒绝 URL
  内嵌凭据、查询参数与片段。同一提供方更改 Base URL（端点）时必须重新输入新的 API Key，
  否则返回 400，旧 Key 绝不会发送到新地址；留空 Key 仅在端点未变化时沿用本地已保存 Key。
- API 响应与日志绝不返回或记录 API Key；畸形/非法请求的校验错误也不会回显提交内容。
  设置页明确说明发送给模型的元数据（仅问题 + 合成别名/字段名/类型，或本地聚合统计证据），
  保存配置本身不会自动调用任何模型；只有用户主动预览或生成时才会发起请求。

| 方法 | 路径 | 用途 |
| --- | --- | --- |
| `GET` | `/api/settings` | 返回 Parquet 与 AI 设置状态（不含密钥） |
| `GET` | `/api/settings/parquet` / `/api/settings/ai` | 分节读取状态 |
| `PUT`/`POST` | `/api/settings/parquet` | `{directory}` 校验并保存新 Parquet 基础目录 |
| `POST` | `/api/settings/parquet/reset`；`DELETE /api/settings/parquet` | 恢复默认 Parquet 目录（不删除旧数据） |
| `PUT`/`POST` | `/api/settings/ai` | 保存/更新界面覆盖；`{enabled:false}` 停用覆盖 |
| `POST` | `/api/settings/ai/disable` | 停用界面覆盖，立即恢复 TOML |
| `POST` | `/api/settings/ai/reset`；`DELETE /api/settings/ai` | 清除界面覆盖与保存的 Key |
| `DELETE` | `/api/settings/ai/key`；`POST /api/settings/ai/key/clear` | 仅清除界面覆盖中保存的 API Key |

限制：单用户本地工具，设置接口没有账号鉴权，依赖同源写入校验与仅本机监听；不要将服务
暴露到不可信网络。界面覆盖一次保存一个提供方；多提供方 TOML 配置仍可作为其他提供方与
默认选择保留。

## 配置

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `K1_DATA_HOME` | 项目根目录 `data/` | 持久数据集根目录 |
| `K1_UPLOAD_ROOT` | 系统临时目录 `k1-data/uploads-<pid>` | 上传源文件，成功后清理 |
| `K1_QUERY_TIMEOUT_SECONDS` | `8` | 查询超时，1–300 |
| `K1_QUERY_MAX_ROWS` | `200` | 旧客户端 / 未分页查询最大返回行数 |
| `K1_QUERY_MAX_PAGE_SIZE` | `1000` | 分页查询每页最大行数（支持超过 200 行） |
| `K1_PREVIEW_ROWS` | `50` | 数据集预览最大行数 |
| `K1_IMPORT_CONCURRENCY` | `1` | 导入工作线程数 |
| `K1_IMPORT_QUEUE` | `20` | 导入等待队列长度；满时 503 |
| `K1_MAX_UPLOAD_MB` | `100` | 上传大小上限 |
| `K1_MAX_COLUMNS` | `512` | 工作表列数上限 |
| `K1_MAX_SHEETS` | `200` | 工作表数量上限 |
| `K1_FRONTEND_DIST` | `./frontend/dist` | 生产静态文件目录 |
| `K1_MODELS_CONFIG` | `./config/models.local.toml` | 可选自然语言功能的私有 TOML；文件不存在时功能关闭 |
| `K1_PRIVATE_CONFIG_DIR` | 项目/iCloud 之外的用户私有目录（如 `~/.config/k1-data`） | 保存界面 AI 覆盖与 API Key（目录 0700 / 文件 0600）；临时/测试路径自动隔离 |
| `K1_CORS_ORIGINS` | `localhost:5173,127.0.0.1:5173` | 逗号分隔的开发 CORS 源 |
| `PORT` / `K1_HOST` | `8000` / `127.0.0.1` | `python -m k1data.main` 的监听参数 |

持久数据布局：

```text
<data>/datasets/<uuid>/data.parquet
<data>/datasets/<uuid>/metadata.json  # 含 taskId（null 为公共）
<data>/tasks.json                # 持久化任务目录
<data>/strategies.json           # 持久化人员特征关键词策略
<data>/settings.json             # Parquet 目录偏好（非密钥）
<data>/dataset_roots.json        # 已知数据集根目录登记（支持多位置只读历史数据）
<data>/staging/                  # 导入/保存暂存，启动时清理
<selected>/K1-Data/datasets/<uuid>/{data.parquet,metadata.json}  # 自定义位置新数据
<selected>/K1-Data/.staging/     # 自定义位置暂存（仅应用自用）
```

上传目录与 DuckDB 导入临时库位于系统临时目录/暂存目录，不写入仓库；Parquet 与 metadata
需要跨重启保留。开发过程中 pip/npm 缓存放在 `/tmp/k1data-pip-cache` 与
`/tmp/k1data-npm-cache`，不会进入交付目录。

## 验收结果（本机一次运行）

环境：Python 3.12.4、FastAPI 0.168.0、openpyxl 3.1.5、DuckDB 2.0.1、Node 24.11.1、
npm 11.15.0。

### Python 测试

```text
$ .venv/bin/python -m pytest
...........................                                              [100%]
27 passed
```

覆盖：健康检查、上传/多工作表、异步类型化导入、前导零与 NULL 预览、聚合、双表 JOIN、
字符串日期/金额、行数上限与截断、只读 SQL 拒绝、单元格 B2 类型错误、失败后重试、
无缓存公式拒绝、服务重启恢复、重复 dataset ID 冲突、查询超时；以及自然语言功能的未配置
禁用态、手工 SQL 不受影响、DeepSeek/MiniMax/自定义提供方 mock transport、请求端点/模型/
超时/鉴权头、只发送问题与字段 schema、fenced SQL 提取、现有只读校验拒绝危险 SQL、缺少
Key/未知提供方、上游错误与日志不泄露密钥；AI 分析 mock 端到端覆盖实际聚合证据
（行数/完整度/去重计数/数值摘要/日期范围）、预览与上游请求一致、上游不含原始字符串/
标识符/类别值/数据集名称或 ID、中文分析与局限性返回、禁用态和 MiniMax 传输；并新增覆盖
旧数据集默认公共、任务目录持久化与范围过滤/分配/重启恢复、服务端分页（含 >200 行与旧客户端
限额兼容）、完整结果保存与超时清理、人员键去重信号人数/占比/分母/缺失、策略 CRUD 跨任务复用、
本地报告免 Key、mock AI 仅发送聚合证据并生成可下载 Markdown 报告。

### HTTP 烟测

```text
$ .venv/bin/python scripts/smoke_test.py
PASS  server ready
PASS  health + limits
PASS  upload + multi-sheet inspection
PASS  async typed import (rows=5)
PASS  second dataset import
PASS  dataset catalog + typed metadata
PASS  dataset preview (leading zero, NULL, decimal, date)
PASS  real DuckDB aggregation
PASS  real DuckDB two-dataset JOIN
PASS  string date/decimal conversion
PASS  bounded row limit + truncation flag
PASS  read-only SQL guard
PASS  query timeout enforced (~2.03s)
PASS  cell-level type error (B2, row 2, column 2)
PASS  retry with same upload after failure
PASS  uncached formula rejected at B2
PASS  server restart + Parquet persistence

SMOKE TEST PASSED  datasets=3
```

### 前端生产构建

```text
$ cd frontend && npm run build
vite v8.4.2 building client environment for production...
✓ 24 modules transformed.
dist/index.html                   0.63 kB │ gzip: 0.43 kB
dist/assets/index-WOCg_XZr.css   29.77 kB │ gzip: 6.74 kB
dist/assets/index-CZmyv209.js   303.21 kB │ gzip: 91.29 kB
✓ built in 103ms
```

### 生产静态托管检查

```text
GET /                 200 text/html; charset=utf-8
GET /assets/*.js      200 text/javascript; charset=utf-8
GET /docs             200
GET /api/health       200 {"status":"ok", ...}
GET /api/nope         404 {"message":"接口不存在", ...}
```

## 已知限制

- 一次导入一个工作表；同一上传成功导入后源文件删除，其他工作表需重新上传。
- 上传目录是进程级临时目录，服务重启后未完成任务不能直接续跑，需要重新上传；已完成数据集不受影响。
- 无缓存公式会拒绝导入；公式缓存由 Excel/WPS 等生成，openpyxl 写入的公式没有缓存。
- SQL 校验是“只读入口 + 沙箱”双层防御，不是完整的 SQL 解析器；字符串中包含 `;`、`--`
  或关键字也会被拒绝。
- 金额以字符串返回，前端展示精确十进制；如需图表数值化，可在调用方显式转换。
- 预览是前 N 行，不是排序后的样本。
- 模型功能（自然语言生成 SQL 与 AI 分析）是可选的外部服务集成：测试只使用 mock transport，
  没有调用真实 DeepSeek / MiniMax，也没有读取既有真实数据集或密钥；上线前需用真实密钥自行
  验证提供方可用性、模型质量和网络策略。
- AI 分析 MVP 的证据仅限本地聚合统计；模型中文叙述与个别结论不属于 MVP 证据。
  AI 分析不会生成或执行 SQL，也不会读取聚合证据之外的数据。
- 模型配置在 API 启动时读取，修改后需重启；没有 UI 密钥管理或热更新。生成内容仅为草稿，
  可能语义错误，必须人工检查后点击“运行查询”，不会自动执行。
- 提供方仅支持非流式、Bearer 鉴权的 OpenAI 兼容 `/chat/completions`；不支持自定义鉴权头、
  流式响应或多轮对话。发送给第三方模型的字段 schema 仍受该提供方的数据政策约束。
- 本地单用户，无鉴权、无多租户、无对象存储。

## 合成数据声明

`backend/k1data/fixtures.py` 与 `scripts/generate_fixtures.py` 只生成虚构的续保明细、机构表、
错误样例和公式样例。姓名、机构、保单号、手机号均为合成值，不对应任何真实个人或业务数据。
