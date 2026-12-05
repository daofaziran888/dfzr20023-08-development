# 海洋牧场监测管理平台

养殖企业登记养殖区、记录水质检测与投喂数据，追踪鱼苗投放到收获的全周期。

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
| 养殖区登记 | `aquafarm` | 养殖区 | 海域编号、养殖品种、投放密度 |
| 水质检测 | `water_test` | 水质记录 | 监测点位、pH值、溶解氧 |
| 投喂记录 | `feed_log` | 投喂批次 | 饲料类型、投喂量、投喂时间 |
| 鱼苗投放 | `fry_batch` | 鱼苗批次 | 鱼苗品种、投放数量、来源苗场 |
| 收获批次 | `harvest` | 收获批次 | 收获日期、养殖区、出塘规格 |
| 设备维护 | `equip_maint` | 养殖设备 | 设备名称、安装位置、型号 |
| 疫病防治 | `disease_ctrl` | 防治记录 | 养殖区、病症描述、用药名称 |
| 环境观测 | `env_observe` | 环境数据 | 观测日期、气温、海风等级 |
| 人员排班 | `schedule` | 值班记录 | 值班日期、值班人员、负责区域 |
| 销售合同 | `sale_contract` | 销售合同 | 合同编号、收购商、品种 |
| 船只调度 | `ship_schedule` | 作业船只 | 船名、船号、作业类型 |
| 环境评估 | `env_assess` | 评估报告 | 评估日期、评估区域、评估指标 |
| 溯源链 | `trace_link` | 溯源码 | 产品批次、溯源码、养殖区 |
| 巡塘记录 | `patrol` | 巡塘日志 | 巡塘日期、巡塘区域、异常现象 |
| 饲料采购 | `feed_purchase` | 采购记录 | 采购日期、供应商、饲料类型 |
| 质量检测 | `quality` | 质检报告 | 检测日期、检测批次、检测项目 |
| 证照管理 | `certificate` | 资质证照 | 证照名称、发证机关、有效期 |
| 亲本管理 | `parent_fish` | 亲本档案 | 亲本编号、品种、来源 |
| 成本核算 | `cost_calc` | 成本科目 | 科目名称、费用类型、金额 |
| 合规检查 | `audit_check` | 检查记录 | 检查日期、检查部门、检查内容 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 复开回访链路（设备维修 → 复开调度回执 → 船只回访）

设备维修完工交回后若验收再次掉线（示例：浮标 `F9` 午前由原派修船 `B2` 换件交回、
下午验收又掉线；值班台另有资质齐全、尚未领工的 `B3`），走独立的复开回访闭环，
领域逻辑集中在 `app/services/reopen_dispatch.py`，路由在 `app/routers/reopen.py`，
状态以 `reopen_flow` 单据集合与 `equip_maint` / `ship_schedule` 记录在同一 SQLite
事务内联动写入（`Store.transaction`）。

核心不变量：

- **同一维修编号可追查**：复开不换维修编号（种子为 `WX-F9-20261205-01`），
  首次换件明细、验收记录、历次复开原因、首次维修回执（含补交）与事件流水都在
  `GET /api/reopen/trace/{维修编号}` 中串联。
- **复开幂等**：同一维修编号存在未归档回访时，重复点击/中断重试只返回原
  复开调度回执（`FK-F9-YYYYMMDD-01`）与同一条回访待办（`HF-...`），
  不会再派一趟，也不会向同一船只重复发单；领工重试同样幂等。
- **回执与待办同步**：复开即生成复开调度回执并把回访推入调度待办，
  待办带明确认领入口 `POST /api/reopen/claim/{回执号}`；
  `GET /api/reopen/takeover?ref=复开号` 返回可接手船只（`B2` 追加领工 / `B3` 独立领工）
  或带认领入口的待调度事项。
- **资格唯一化**：值班台 `POST /api/reopen/assign`（`领工方式=追加领工|独立领工`）
  后调度确认（assign 默认确认，也可先 `confirm:false` 再 `POST /api/reopen/confirm`）：
  B2 追加领工时旧航次 `VY-B2-...-AM` 的签到资格并入复开回访新航次，
  旧航次与新回访只留一份可签到资格；只有新回访航次
  （`可从复开号上报=true`）能从原复开号上报结果，用旧航次上报会被拒绝。
- **真实返航不对冲**：`POST /api/reopen/return-receipt` 只写 `实际返航时间`
  并关闭对应旧航次签到资格，不清空已登记的 `返航时间/计划返航时间`；
  船已真实返航后再对旧航次 `POST /api/reopen/sign` 会被拒绝。
- **首次回执不结案复开**：`POST /api/reopen/first-receipt` 补交午前首次维修回执
  （`WXRC-F9-01`，含换件明细）只登记首次维修事实，复开记录与回访待办保持开放。
- **做完才归档**：`POST /api/reopen/result` 提交回访结果与验收结论后状态才到
  `已完成待归档`，`POST /api/reopen/archive` 才允许归档并把维修记录恢复为已确认；
  归档重复调用幂等。同一维修编号再次复开生成 `-02` 轮次，历史全部保留。

接口同时兼容通用动作契约：`POST /api/equip_maint/6/actions`
（`{"action":"复开","params":{"复开原因":"..."}}`）与
`POST /api/ship_schedule/6/actions`（`追加领工/独立领工/调度确认/签到/
提交真实返航回执/提交回访结果/归档回访`，参数走 `params` 或顶层字段），
另有资源别名 `POST /api/equip_maint/{id}/reopen` 与统一命令口
`POST /api/reopen/action`。前端调度台位于 `/reopen-dispatch`
（`frontend/src/views/ReopenView.vue`）。

场景回归脚本（不参与 pytest 默认收集）：

```bash
cd backend
.venv/bin/python -m unittest verification.reopen_chain_scenario -v
# 或：.venv/bin/python -m pytest verification/reopen_chain_scenario.py -q
```

