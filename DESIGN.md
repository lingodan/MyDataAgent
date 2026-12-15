# K1-Data V0.2

项目名 **K1-Data**。本地交付目录为 `K1-Data/`，Python 包名为 `k1data`。

## 目标

验证大 Excel 能否转成可反复查询的数据集，供金钥匙的 DataAnalysis Agent 后续使用。
当前版本是本地 Web 闭环：Python 3.12 + FastAPI 后端、openpyxl 只读解析、DuckDB
Parquet 存储与只读查询、React + TypeScript 响应式单页前端。首版只使用合成数据。

核心数据流保持不变：

```text
上传 .xlsx
  -> 读取工作表与表头
  -> 用户选择工作表、数据集名称、字段类型
  -> 后台逐行转换并写入临时 DuckDB
  -> COPY 为 Parquet
  -> 原子发布 Parquet + metadata.json
  -> 数据集列表 / 预览
  -> DuckDB dataset_0..N 视图上的只读聚合与 JOIN
```

## 技术栈与迁移

| 层 | 实现 |
| --- | --- |
| API | Python 3.12、FastAPI、Uvicorn、Pydantic v2 |
| Excel | openpyxl 3.1，`read_only=True` + `data_only=True` |
| 分析 | DuckDB 2.0（Python 绑定），Parquet + ZSTD |
| 前端 | React 19、TypeScript、Vite，手写响应式 CSS |
| 测试 | pytest + FastAPI TestClient；独立 HTTP 烟测脚本 |

Java 21 / Spring Boot 原型已从应用目录移出，应用目录中不再有 Java 源码、`pom.xml`、
`.mvn` 或 `.m2repo`。备份位于 iCloud 之外的临时目录：

```text
/tmp/k1data-java-backup.d6vAks
```

备份包含 31 个 `.java` 文件、`pom.xml`、`.mvn/`、`.m2repo/` 和原
`application.yml`，仅作保存，不参与构建或运行。当前只有 Python 实现是活跃实现。
`/tmp` 可能被系统清理，需要长期保留时应在清理前自行迁移。

## 产品流程与接口

1. **导入。** 页面选择或拖拽 `.xlsx`，通过 XHR 显示上传进度。后端将文件写入系统临时目录，
   用 openpyxl 只读模式返回工作表名、预计行数与表头。用户选择工作表、数据集名称，并逐列
   指定文本/整数/金额/日期。提交后进入有界后台队列，页面轮询显示排队、转换中、成功或失败；
   失败展示能定位到单元格的错误。
2. **管理。** 数据集页展示导入时间、来源文件、工作表、行数、字段类型，支持查看有限行预览。
   数据集 ID 贯穿导入、详情和查询接口。服务重启后从本地目录恢复已完成的数据集；失败或中断
   的导入不会发布半成品。
3. **分析。** 查询页选择一个或多个数据集，按勾选顺序映射为 `dataset_0..dataset_N`，提供
   续保明细聚合和机构关联示例。后端接受受限只读 SQL，限制运行时间和返回行数，禁止外部文件
   与网络访问。结果页展示列名、结果表、耗时和截断状态。

| API | 用途 |
| --- | --- |
| `POST /api/uploads` | 上传文件并获取工作表信息 |
| `POST /api/imports`、`GET /api/imports/{id}` | 提交导入、获取进度或错误 |
| `GET /api/datasets`、`GET /api/datasets/{id}` | 列表、字段和样本预览 |
| `POST /api/queries` | 执行只读分析，返回表格结果 |
| `GET /api/nl2sql/config`、`POST /api/nl2sql/preview`、`POST /api/nl2sql/generate` | 可选自然语言转 SQL：状态、精确发送预览、生成草稿（不执行） |
| `GET /api/health` | 健康检查、版本、数据集数量、限额 |

请求/响应使用 camelCase，与前端 TypeScript 类型一致。金额以精确十进制字符串返回，日期和
时间使用 ISO-8601，`NULL` 保留为 JSON `null`。

## 导入与存储

1. **读取。** `openpyxl.load_workbook(read_only=True, data_only=True, keep_links=False)`
   流式读取目标工作表。首行为表头；表头去尾部空列、去首尾空白，空表头/重复表头在提交导入时
   拒绝。数据行按列下标补齐稀疏单元格；空单元格和空白字符串存为 `NULL`，空白行跳过。
2. **公式。** openpyxl 的 `data_only` 无法区分空白单元格与“无缓存结果的公式”。导入前额外
   用 `zipfile` + `ElementTree.iterparse` 流式扫描目标工作表 XML；发现公式 `<f>` 但没有
   非空 `<v>` 缓存时，以单元格坐标报错。公式只消费文件内已有缓存值。
3. **类型。** 默认全部文本，显式映射：
   - `text` → `VARCHAR`，保留原始字符串与前导零；
   - `integer` → `BIGINT`，必须为整数并在 64 位范围内；
   - `decimal` → `DECIMAL(38,8)`，支持千分位、货币符号、百分号、括号负数，最多 8 位小数；
   - `date` → `DATE`，支持 Excel 1900/1904 日期序列及常见中英文/分隔符格式。
   类型错误抛出 `ImportCellError(message, cell, row, column)`，例如 `B2`、第 2 行、第 2 列。
4. **写入。** 每个导入任务在 `<data>/staging/` 下创建独立暂存目录，打开本地 DuckDB 文件，
   创建 `data_rows` 表，每 1000 行 `executemany` 一次，避免全量行常驻内存。完成后执行
   `COPY (SELECT * FROM data_rows) TO '<staging>/data.parquet' (FORMAT PARQUET,
   COMPRESSION ZSTD)`，删除临时 DuckDB 文件。
5. **发布。** 写 `metadata.json`（id、name、sourceFileName、sheetName、rowCount、importedAt、
   columns），随后用同文件系统 `os.rename` 将暂存目录原子移动到
   `<data>/datasets/<uuid>/`。发布前检查 ID 冲突；失败清理暂存目录，不发布数据集。
6. **恢复。** 启动时清理 `staging/` 残留，扫描 `datasets/*/metadata.json` 与
   `data.parquet`，校验 ID 与目录名后载入内存目录。上传文件在导入成功后删除；失败时保留，
   允许用同一 `uploadId` 调整字段类型重试。原始 Excel 由调用者保管。
7. **临时与持久。** 上传目录默认在系统临时目录（`K1_UPLOAD_ROOT` 可覆盖）；DuckDB 导入
   临时库位于暂存目录。Parquet 与 metadata 是持久产物，位于 `K1_DATA_HOME`。首版由调用者
   管理目录生命周期。

## 查询

- `list` 列出数据集，`describe`（详情接口）返回字段及导入信息，并附前 N 行预览。
- `query` 按请求顺序把数据集挂为 `dataset_0..N` 视图，支持聚合和多个数据集的 JOIN。
- **入口校验**：仅单条 `SELECT`/`WITH`；拒绝多语句、`--`/`/* */` 注释；长度上限 20,000；
  拒绝 DDL/DML、`COPY`、`ATTACH`、`PRAGMA`、`SET`、扩展加载、外部文件/网络函数、
  `query()`、`duckdb_*` 等绕过函数。
- **DuckDB 沙箱**：
  - `allowed_directories` 仅包含本次选中数据集目录；
  - `enable_external_access=false`；
  - 关闭自动安装/加载扩展、社区扩展与未签名扩展；
  - 创建完视图后 `lock_configuration=true`，防止查询过程中修改配置。
- **边界**：外层包装 `LIMIT maxRows+1` 并 `fetchmany(maxRows+1)`，超出置
  `truncated=true`；计时器到点调用 `connection.interrupt()`，返回 504；默认 8 秒、200 行。
- 列名与 DuckDB 类型随结果返回；Decimal 规范化为无科学计数法的精确字符串。
- SQL 入口面向本地操作者；首版无鉴权，不应直接暴露到不可信网络。接入 ADP 前需定义受限的
  查询接口和授权边界。

## 自然语言转 SQL（可选）

- `K1_MODELS_CONFIG` 指向私有 TOML（默认 `config/models.local.toml`，已 gitignore）；文件
  不存在时功能关闭，手工 SQL 不受影响。示例配置含 DeepSeek、MiniMax，并允许任意 OpenAI
  兼容 `[providers.<id>]`。密钥可来自 `api_key` 或 `api_key_env`。
- 提示词只包含问题、`dataset_0..N` 和选中数据集的字段名/DuckDB 类型；不包含数据行、数据集
  名称、来源文件、工作表名、行数或结果。`preview` 与 `generate` 复用同一个
  `build_messages`，前端在提交前显示后端返回的完整 system/user 消息。
- 适配器为非流式 `POST /chat/completions`（`stream: false`），超时 1–120 秒、禁用重定向、
  响应体上限 512 KB。上游状态、异常与密钥不进入响应/日志；失败统一映射为 400/502/503/504。
- 模型返回纯 SQL 或单个 fenced block；后端提取后调用既有 `validate_sql`，只返回通过只读
  校验的草稿。前端只填入编辑器，必须由用户点击“运行查询”才执行。

## 前端

- 单页三视图：导入数据、数据集、查询分析；桌面/平板/手机响应式，中文界面。
- 导入：拖拽/选择、XHR 上传进度、工作表卡片、逐列类型映射、数据集名称、状态轮询
  （排队/转换中/成功/失败）、错误单元格提示、成功后跳转数据集。
- 数据集：列表 + 详情 + 字段标签 + 预览表；空状态、加载态、错误态。
- 查询：多选数据集并显示 `dataset_N` 映射、示例 SQL、只读标识、限额提示、结果摘要
  （行数/耗时/截断）、结果表；`Ctrl/⌘ + Enter` 执行。可选自然语言卡片提供提供方选择、
  问题输入、发送前消息预览、生成 SQL 草稿和错误提示；生成后不自动执行。
- 生产构建后由 FastAPI 托管 `frontend/dist`，单端口运行；开发模式由 Vite 代理 `/api`。

## 配置

主要环境变量：`K1_DATA_HOME`、`K1_UPLOAD_ROOT`、`K1_QUERY_TIMEOUT_SECONDS`、
`K1_QUERY_MAX_ROWS`、`K1_PREVIEW_ROWS`、`K1_IMPORT_CONCURRENCY`、`K1_IMPORT_QUEUE`、
`K1_MAX_UPLOAD_MB`、`K1_MAX_COLUMNS`、`K1_MAX_SHEETS`、`K1_FRONTEND_DIST`、
`K1_MODELS_CONFIG`、`K1_CORS_ORIGINS`。具体默认值见 README。

## 验收

- 合成续保明细与机构表覆盖中文表头、前导零、空值、金额精度、字符串日期、分组聚合和双表
  JOIN；独立进程重启后重新查询 Parquet，验证持久可用。
- 错误用例覆盖字段转换失败（含 `B2` 单元格坐标）、无缓存公式、重复 dataset ID、未知上传/
  工作表/数据集、只读 SQL 拒绝、行数截断和超时中断；失败后可用同一上传重试。
- `backend/tests/test_api.py` 使用 FastAPI TestClient 覆盖上述主路径；`scripts/smoke_test.py`
  启动真实 uvicorn，经 HTTP 重放上传、导入、预览、聚合、JOIN、限额、超时、错误和重启恢复。
- `backend/tests/test_nl2sql.py` 用 fake transport 覆盖未配置禁用态、手工 SQL 不受影响、
  DeepSeek/MiniMax/自定义提供方端点与鉴权、仅问题+字段 schema 的发送内容、fenced SQL 提取、
  只读校验、缺少 Key/未知提供方、上游失败及密钥不泄露；不访问真实模型服务。
- 前端 `npm run build` 必须通过 TypeScript 严格检查并产出 `frontend/dist`；FastAPI 生产
  托管检查 `/`、`/assets/*`、`/docs` 和未知 API 的 404 JSON。
- 大文件性能需由实测确认；openpyxl 的共享字符串表和行对象仍可能占用内存，后续如需支持超大
  工作簿，应评估流式 SAX/只读常量内存方案或分片导入。首版不内置基准报告；后续基准应记录
  输入大小、Parquet 大小、行数、导入/查询耗时与峰值内存。

## 执行范围

当前交付本地 Web 闭环：Python 核心、FastAPI API、React 前端、合成数据生成、pytest 与 HTTP
烟测。OSS/对象存储、ADP 接入、鉴权、多租户、清理策略和更大规模性能优化放在后续阶段。
Codex 负责独立代码审查和验收。所有演示与测试只使用合成数据。


## K1-Data 扩展：任务范围、分页、结果保存与人员特征报告

- **任务范围（单用户组织范围）**：持久化任务目录 `<data>/tasks.json`。数据集元数据新增
  `taskId`，缺失或 `null` 为公共；旧数据集自动按公共加载。导入、查询、NL2SQL、AI 分析与报告
  均可携带 `taskId`，服务端仅允许公共 + 当前任务范围；数据集页支持将已有数据分配给任务或
  移回公共。前端全局任务选择器切换时清空旧选择与结果。
- **查询分页与编辑器辅助**：`POST /api/queries` 新增可选 `page`/`pageSize`，服务端真实执行
  `LIMIT pageSize+1 OFFSET` 返回 `page`、`pageSize`、`hasPrevious`、`hasNext`，每页上限独立于
  旧客户端 `K1_QUERY_MAX_ROWS` 限制。前端显示已选表别名/原名/字段数、可搜索字段并点击插入
  带引号限定列名，支持 UTF-8 .sql 导入（不自动执行）、SQL 感知格式化与别名点号实际字段补全。
- **保存完整结果**：`POST /api/queries/save` 复用只读校验、DuckDB 沙箱、超时中断与暂存目录
  原子发布，通过 `COPY (sql) TO staging/data.parquet` 保存完整结果（不截断为可见页），发布后
  可直接作为 AI 分析数据集。
- **人员特征报告**：持久化策略目录 `<data>/strategies.json`，策略可编辑、命名并跨任务复用。
  后端使用受限 DuckDB 在本地按可选人员键去重并计算关键词组提及行数、唯一人数、占比、分母、
  缺失人员键行数、重复行折叠数与文本字段缺失。本地报告无需模型 Key；AI 预览/综合解读仅发送
  策略与聚合证据，不发送原始行值、人员 ID 值、姓名、联系方式、文本原文、数据集名称或 ID；
  Markdown 报告包含证据、问题、限制与“提及不等于证明”提示。原 `/api/analysis/*` 通用聚合计
  解读与前端旧面板保留。
