# 客服意图自动分拣台

客服人员将用户咨询文本输入分拣台，系统基于本地规则匹配和文本相似度计算自动预测意图分类，低置信度转人工复核，复核结果回流参与下一次匹配优化。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 咨询登记 | `inquiry` | 咨询记录 | 用户编号、咨询内容、咨询渠道 |
| 意图预测 | `intent_predict` | 预测结果 | 原始咨询、预测分类、置信度分数 |
| 人工复核 | `human_review` | 复核记录 | 原预测分类、人工判定、修正原因 |
| 意图分类 | `category` | 意图类别 | 类别名称、关键词集、优先级 |
| 关键词库 | `keyword_lib` | 关键词 | 关键词、所属类别、匹配权重 |
| 相似案例 | `similar_case` | 历史案例 | 参考咨询、参考分类、相似度分值 |
| 用户反馈 | `feedback` | 反馈记录 | 关联咨询、反馈类型、反馈日期 |
| 转接路由 | `routing` | 路由规则 | 意图类别、目标坐席、转接条件 |
| 模型统计 | `model_stats` | 统计指标 | 统计日期、总预测量、准确率 |
| 批量导入 | `batch_load` | 导入批次 | 数据来源、导入数量、导入日期 |
| 坐席管理 | `agent` | 坐席信息 | 坐席姓名、技能组、在线状态 |
| 升级报送 | `escalation` | 升级记录 | 咨询编号、升级原因、当前处理 |
| 应答模板 | `template_reply` | 话术模板 | 模板名称、适用类别、话术内容 |
| 响应时效 | `sla` | 时效记录 | 咨询编号、首次响应、解决时长 |
| 质检抽样 | `quality` | 质检记录 | 被检咨询、质检标准、抽检评分 |
| 知识条目 | `knowledge` | 知识库 | 条目标题、所属分类、内容摘要 |
| 标注工具 | `label_tool` | 标注数据 | 原始文本、标注类别、标注人员 |
| 阈值配置 | `threshold` | 配置参数 | 参数名称、当前阈值、生效时间 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 工作台使用

分类器在本机用带标签的反馈样本构建 TF-IDF 向量，按余弦相似度寻找邻近样本。样本不足或类别分数接近时转人工复核，复核记录会进入后续预测。无需模型密钥。

## 预测契约 V1 / V2 与迁移

V1（旧页面）继续使用通用资源路由，原表格字段和字符串置信度完全不变：

- `GET/POST /api/intent_predict`、`POST /api/human_review/{id}/actions`
- 主题、置信度、待复核状态仍揉在 `预测分类`（含 `(低置信度)` 后缀）、字符串 `置信度分数`、`abnormal` 中。

V2（新页面，路由前缀 `/api/contract/v2`）把主题、可比较数值分数、待复核状态拆成独立字段，并为每次实际发出的判断分配判定身份 `decision_id`：

| 接口 | 说明 |
| --- | --- |
| `GET /predictions` / `GET /predictions/{decision_id}` | 预测契约列表/按判定身份回查，返回 `topic`、`score`(float)、`review_state`、`provenance` |
| `POST /migration-credential` | 凭旧页面持有的复核记录编号补发预测契约迁移凭据（HMAC，对同一编号恒定） |
| `POST /reviews/confirm` | 幂等确认复核；以复核记录编号为幂等键，新旧客户端补发同一次提交最多完成一次，已受理记录保留首次所选判断 |
| `GET /reviews/{review_ref}` | 按复核记录编号回查回执（含已确认的真实旧判断） |
| `POST /inquiries/{ref}/reestimate` | 同一咨询仅可重估一次，生成新一代独立预测和强制人工核对待办 |
| `POST /inquiries/{ref}/takeover` | 持迁移凭据从 V2 接手，返回 `continue_existing`（继续已有办理）或 `await_reestimate_reconciliation`（等重估核对后另办） |
| `GET /inquiries/{ref}` | 咨询详情：指出是否已用旧结果接手、重估产生了什么待办 |

关键约束：

- **冲突防护**：复核记录绑定具体 `decision_id`。接口切换期间到达的旧确认缺少判定身份时，只按原预测分类补链回旧判断，绝不挂到 V2 刚生成的重估预测上；补链失败则标记 `needs_reconciliation`（待核对）。
- **历史归属**：新版本首次访问 V2 接口时幂等回填历史记录；能解析咨询归属的为 `real`，缺少真实预测归属的历史记录明确标记 `needs_reconciliation`。
- **幂等**：同一 `review_ref` 的重复确认返回首次回执，标注回流只在首次修正时发生一次。
- 前端新页面入口为「预测契约V2」（`/contract-v2`），旧模块页面行为不变。
