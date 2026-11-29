# 团购报销本地后台

基于 Notion 数据库的本地报销处理工具：同步报销单到 SQLite，下载附件、合成 PDF、解析发票、生成入库 Excel，并把状态和发票号写回 Notion。

项目现在是 **Web-only**：只有一个 Web 入口，日常操作通过清单页的 4 个按钮完成，不再保留 CLI 菜单和子命令。

---

## 1. 功能概览

| 页面 | 功能 |
| --- | --- |
| `/` 看板 | 进行中记录/金额、状态分布、停滞预警、同步概况、历史已报销、最近进入已报销 |
| `/records` 报销清单 | 筛选、状态回写、发票号/业务编号展示、单条 PDF、4 个批量操作、本地文件浏览 |
| `/warnings` 停滞预警 | 步骤 4–7 且超过 N 天未推进的记录，可勾选导出 Excel |
| `/sync` 同步管理 | 同步历史与统计；同步动作统一在顶部导航右上角 |
| `/downloads/...` | 下载 `downloads`、`output_pdfs`、`fapiao` 中的文件 |

### 清单页的 4 个批量操作

1. **生成PDF并更新状态**
   - 处理 `PDF_SOURCE_STATUS` 的记录
   - 下载附件，生成单条 PDF，按报销人合并
   - 成功后把状态改为 `PDF_TARGET_STATUS`

2. **生成入库信息**
   - 处理 `INTAKE_SOURCE_STATUS` 的记录
   - 下载发票 PDF 到 `data/fapiao/`
   - 解析发票号写入 Notion 的发票号属性（`NUMBER_PROPERTY_NAME=发票`）和本地库
   - 生成一张「发票发货单整理」Excel，含金额核对和异常表

3. **读取发票号**
   - 读取状态 2–7 中**发票号为空**的记录
   - 从发票 PDF 补全发票号，已有发票号的记录不重复处理
   - 已归档、状态 8、done 不读

4. **清空本地Data**
   - 清空 `data/` 下各子目录内容
   - 保留 `data/reimbursement.db`

---

## 2. 项目结构

```text
Group-Reimbursement/
├─ app/
│  ├─ main.py                  # 唯一入口：启动 Web
│  ├─ config.py                # .env、路径、三个显式状态
│  ├─ logging_config.py
│  ├─ notion_client.py         # Notion 查询 / 更新 / 页面移动
│  ├─ downloader.py            # 附件下载
│  ├─ pdf_service.py           # PDF 合成 / 合并 / 文件名
│  ├─ invoice_parser.py        # 电子发票 PDF 解析
│  ├─ invoice_to_delivery.py   # 发货单 Excel
│  ├─ cleanup.py               # 清空 data 子目录
│  ├─ db/
│  │  ├─ database.py
│  │  └─ models.py             # 记录 / 版本 / 状态事件 / 同步 / 附件
│  ├─ schemas/
│  │  └─ reimbursement.py
│  ├─ services/
│  │  ├─ operations.py         # 4 个批量操作 + 单条 PDF
│  │  ├─ batch_jobs.py         # 后台任务进度
│  │  ├─ notion_sync.py        # 主库 → SQLite
│  │  ├─ archive_sync.py       # 已完成库 → SQLite
│  │  ├─ record_domain.py      # hash / version / status event
│  │  ├─ status_update.py      # 状态回写 + 审计 + 8+ 移库
│  │  ├─ record_queries.py     # 筛选 / 金额搜索 / 缺发票号查询
│  │  ├─ dashboard.py          # 看板统计
│  │  ├─ stale_records.py      # 停滞预警
│  │  ├─ warning_export.py     # 预警 Excel 导出
│  │  └─ notion_archive.py     # 8+ 移入「报销已完成记录」
│  └─ web/
│     ├─ app.py
│     ├─ routes_dashboard.py
│     ├─ routes_records.py
│     ├─ routes_warnings.py
│     ├─ routes_sync.py
│     ├─ routes_actions.py
│     ├─ routes_downloads.py
│     ├─ templates/
│     └─ static/
├─ data/                       # 运行时数据（不进 Git）
│  ├─ downloads/
│  ├─ output_pdfs/
│  ├─ fapiao/
│  └─ reimbursement.db
├─ tests/
├─ .env.example
├─ pyproject.toml
└─ README.md
```

---

## 3. 安装与配置

```bash
uv sync
cp .env.example .env
```

在 `.env` 中至少填写：

```ini
NOTION_TOKEN=ntn_xxxxxxxxxxxxxxxxxxxxx
NOTION_PAGE_ID=30399adbdb7b80fe9af4c9eb0dadad40
```

并在 Notion 页面 `...` → **Connections** 中连接该 Integration。

### 状态配置

```ini
# PDF 批量：源状态 → 目标状态
PDF_SOURCE_STATUS=3-打印出来
PDF_TARGET_STATUS=4-转交学院财务

# 入库批量：源状态
INTAKE_SOURCE_STATUS=2-申请入库清单中

# Notion 中手工维护的业务编号列（rich_text）
BUSINESS_NUMBER_PROPERTY_NAME=业务编号

FAPIAO_DIR=data/fapiao
```

旧键 `STATUS_TO_PROCESS_PDF`、`STATUS_PROCESSED`、`STATUS_TO_PROCESS_FAPIAO` 仍会作为迁移回退读取，但建议改用上面的新键。

业务编号由 Notion 手工维护，应用只读取并在清单/详情中展示，不会写回 Notion。

### 可选配置

```ini
# 状态 8+ 移入「报销已完成记录」
ENABLE_STATUS8_MOVE_TO_COMPLETED=1
NOTION_COMPLETED_ARCHIVE_DATABASE_ID=...

# 停滞预警
STALE_WARNING_DAYS=14
STALE_WARNING_STEPS=4,5,6,7
STALE_EXCLUDED_STATUSES=

# SQLite 路径
REIMBURSEMENT_DB_PATH=data/reimbursement.db
```

---

## 4. 启动

```bash
   uv run python -m app.main          
```

或直接：

```bash
.venv/bin/python -m uvicorn app.web.app:app --host 127.0.0.1 --port 8000
```

打开 http://127.0.0.1:8000 。

首次使用先到「同步管理」或点顶部「同步」拉一次数据；之后清单、看板、预警都读本地 SQLite。

---

## 5. 数据与状态规则

- 状态名格式为 `数字-描述`，数字即流程步骤。
- 清单显示状态 ≤ 7；状态 8+、done、已归档不出现在清单。
- 看板「进行中」统计状态 ≤ 6；历史已报销统计步骤 ≥ 7。
- 停滞预警默认监控步骤 4–7，超过 14 天无状态推进。
- 同步或把状态改成 8+ 时，会尝试把 Notion 页面剪切到「报销已完成记录」库。
- `data/reimbursement.db` 是 Notion 的本地镜像和审计账本；文件产物在 `data/` 子目录中。
- 「清空本地Data」只清空子目录，不删数据库。

---

## 6. 测试

```bash
# 当前环境可直接用 unittest
.venv/bin/python -m unittest discover -s tests -v

# 或安装 dev 依赖后使用 pytest
uv sync --group dev
.venv/bin/python -m pytest -q
```

---

## 7. 已知限制

- 发票解析依赖 PDF 文本层；图片扫描件或非标准版式可能读不到 20 位发票号，需要 OCR 或人工补录。
- 批量任务和导出任务的状态保存在进程内存中，重启 Web 后进度显示会丢失。
- 服务默认只监听 `127.0.0.1`，没有登录鉴权，适合本机单用户使用。
- SQLite 使用 `create_all` 建表，没有迁移工具；改表结构需要手工处理或重建本地库。
