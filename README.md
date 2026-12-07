# 星桥门店 · 员工排班与换班办理应用

一个面向虚构门店的**排班 + 换班 + 现场接班**全栈演示系统：

- **前端**：React 18 + TypeScript + Vite + React Router（排班编辑、个人承诺、换班征询、主管审查、现场接班、办理追溯、总览）。
- **后端**：FastAPI（Python 3.12）+ SQLite，业务规则全部在服务端用**整数分钟坐标**计算。
- **交付**：根目录 `Dockerfile`（多阶段构建）+ `docker-compose.yml`，一条命令一键启动；本地开发方式见下。

> 题目中的工时/休息/技能规则是**虚构教学规则**，不是对真实劳动法规的推断。门店、人员、班表、账号均为虚构数据。

---

## 1. 一键启动（Docker / Compose，推荐）

```bash
# 在仓库根目录 /workspace/164 下
docker compose up --build
# 首次构建约几分钟（前端 npm 构建 + Python 依赖）
```

启动后：

- 应用（页面 + API 同源）：<http://localhost:8000>
- FastAPI 自带 Swagger / OpenAPI 文档：<http://localhost:8000/docs>
- 健康检查：<http://localhost:8000/api/health>

SQLite 数据保存在 Compose 命名卷 `xingqiao_sched_data`（容器内 `/data/app.db`），首次启动自动建表并写入种子数据。

```bash
docker compose logs -f app      # 看日志
docker compose down             # 停止
docker compose down -v          # 停止并删除数据卷（下次启动重新种子）
```

> 无 Docker 时按第 2 节本地开发启动；本仓库已在自带 Python/Node 运行时的隔离容器中完成开发与验证。

---

## 2. 本地开发启动

环境已预装：Python 3.12（`/opt/python-3.12/bin/python3`）、Node 22 / npm 10（`/opt/node-22/bin/node`）。
依赖源已配置为清华 pip 镜像与 npmmirror。

### 2.1 后端（FastAPI + SQLite）

```bash
cd backend
/opt/python-3.12/bin/python3 -m venv .venv
.venv/bin/pip install -r requirements.txt \
  -i https://pypi.tuna.tsinghua.edu.cn/simple
.venv/bin/uvicorn app.main:app --reload --port 8000
```

当前开发容器内已建好虚拟环境，可直接：

```bash
cd /workspace/164/backend
.venv/bin/uvicorn app.main:app --port 8000
```

后端启动时若库为空会自动建表 + 种子（1 个虚构门店、4 个岗位、11 个账号、19 条技能、26 个班次）。
数据库默认 `backend/data/app.db`，可用环境变量 `SCHED_DB_PATH` / `SCHED_DATA_DIR` 覆盖。

### 2.2 前端（React + TS）

方式 A —— 开发服务器（热更新，`/api` 代理到 `127.0.0.1:8000`）：

```bash
cd frontend
/opt/node-22/bin/npm install        # frontend/.npmrc 已指定 npmmirror
npm run dev                         # http://localhost:5173
```

方式 B —— 构建后由 FastAPI 同源托管（与 Docker 形态一致）：

```bash
cd frontend
npm run build                       # 产物在 frontend/dist
cd ../backend && .venv/bin/uvicorn app.main:app --port 8000
# 直接访问 http://localhost:8000 即得到完整页面
```

类型检查：`npm run typecheck`（`tsc --noEmit`）；生产构建：`npm run build`。

---

## 3. 测试账号（密码统一为 `demo1234`）

登录页可点击账号芯片一键登录。

| 工号 | 姓名 | 角色 | 用途 |
| --- | --- | --- | --- |
| `S001` | 林知夏 | 排班员 scheduler | 编周表、改班次、发布、登记技能、推进/设置公司时钟、重置与加载剧本 |
| `S002` | 周砚 | 主管 supervisor | 审查换班、批准 / 拒绝 |
| `S003` | 陈岸 | 现场负责人 lead | 确认实际交接（双方确认的第二方） |
| `S101` | 沈一（A） | 员工 | 周一与 B 互换、周五与 C 互换的主角 |
| `S102` | 韩二（B） | 员工 | 周一 A/B 等长互换对手 |
| `S103` | 楚三（C） | 员工 | 周五 A/C 等长互换对手 |
| `S104` | 孟四（D） | 员工 | 跨午夜夜班、10h 休息边界、单向代班接人 |
| `S105` | 许五（E） | 员工 | 跨公司周工时拆分（周 0 恰好 40h） |
| `S106` | 赵六（F） | 员工 | 岗位技能班中到期草稿、代班场景 |
| `S107` | 钱七（G） | 备用员工 | 批准/撤回同刻并发竞争的接人 |
| `S108` | 孙八（H） | 备用员工 | 确定性撤回/关闭与旧页回写场景 |

---

## 4. 自动化验证方式与实际结论

### 4.1 端到端验证脚本（推荐，纯 Python 标准库）

先启动后端（本地 8000 或 Docker 映射的 8000），然后在仓库根目录：

```bash
./scripts/verify.sh
# 或： python3 scripts/verify_e2e.py
# 自定义地址： BASE=http://127.0.0.1:8000 python3 scripts/verify_e2e.py
```

脚本会先调用 `POST /api/demo/reset` 重置为种子数据，然后按 11 个小节驱动真实 HTTP 接口（含多线程并发），
覆盖题目全部关键验收点：

1. 种子规则：跨午夜一班与恰好 600 分钟休息边界、跨周班按相交分钟拆分（E 周 0=2400 分钟/40h、周 1=840）、F 技能周三 02:00（坐标 3000）在班中失效；
2. 临时违规草稿被引擎检出：休息 480 分钟、周工时 2460、同人重叠；F 确认后发布仍被技能规则拦截；
3. **R1**：A/B 周一等长班互换（`SW-001`），A 提交即同意、B 在公司时钟 +2880 分钟（2 个公司日）后同意；
   第二申请争抢 `W1-MON-A` 返回 `409 SHIFT_LOCKED`；非当事人表态 403；
4. **R2**：A/C 周五等长互换（`SW-002`），锁集合 `{W1-FRI-A,W1-FRI-C,W1-THU-A,W1-THU-C}` 与 R1 的
   `{W1-MON-A,W1-MON-B,W1-TUE-A,W1-TUE-B}` 不相交，先行批准并在同一事务内互换双方责任，R1 周一责任不动；
5. **44h 变体**：把 R1 拟接班 `W1-MON-B` 改为周一 13:00→次日 01:00（12h），旧同意立即变 `stale`；
   旧同意下批准被 `CONSENTS_NOT_READY` 拒；按新范围重新同意后，批准仍被整周规则 `WEEK_HOURS_EXCEEDED`（A=2640 分钟=44h）拦截；
   调回 8h + 重新同意后才放行，周一双方责任原子互换；
6. **单向代班 + 技能证据终判**：F→D 的 `W1-F-MON-K`，同意后把 D 的后厨技能有效期改到班中，批准被 `SKILL_*` 拦截；恢复长期有效后批准生效；
7. **批准与撤回同刻**：4 轮并发（Barrier 同时发批准/撤回），每轮恰好一方成功，且申请状态、同意状态、责任快照严格一致（实测 2 轮批准胜、2 轮撤回胜）；
8. **旧页回写**：已批准单上重复批准 / 旧页撤回均 `409 REQUEST_NOT_CONSULTING` 并回带最新 `current` 快照；员工调主管接口 403；
9. **现场接班**：时钟设周二 22:30，夜班先显示「待接 / 预计 D」；D 签到记录迟到 30 分钟但仍不算在岗；员工确认交接 403；陈岸（lead）确认后 D 才进入在岗列表；重复签到 409；周三 17:00 的晚班未交接仍列待接；
10. **追溯链**：审计流覆盖创建/承诺/同意/撤回/关闭/批准/签到/交接；批准事件与双方 `assignment_history`、新承诺共享同一 `operation_id`；
11. 末尾调用 `POST /api/demo/showcase` 留下可浏览的剧本态（R1 征询中、R2 已生效）。

**最近一次实际执行结果（本环境，后端 `http://127.0.0.1:8000`）：`PASS=118  FAIL=0`，退出码 0。**

### 4.2 前端验证（实际执行）

- `npm run typecheck`（TypeScript 5.6 `--noEmit`）：**通过，0 错误**；
- `npm run build`（Vite 5）：**通过**，产物 `dist/assets/index-*.js`（约 230 KB / gzip 75 KB）+ CSS；
- 用 jsdom 加载**生产构建 bundle**、把 `fetch` 桥接到本机 FastAPI，模拟 S001 登录并依次走查
  总览、排班编辑（含 W1-MON-A）、个人承诺、换班征询、主管审查、现场接班、办理追溯、R1/R2 详情，
  **20 项渲染/数据断言全部通过（UI_SMOKE_OK）**；
- 后端服务以 `uvicorn` 实际运行，`/api/health`、登录、周表、换班、现场等接口均经脚本与 curl 实际调用验证。

---

## 5. 建议的手动剧本走查（UI）

1. **S001 林知夏登录** → 总览点击 **「▶ 一键加载演示剧本」**（等价于验证脚本结尾状态；也可先点「↺ 重置种子数据」）。
2. 打开 **换班征询**：看到 `SW-001`（A/B 周一，征询中，等待约 2 天，同意点 A 已同意、B 已同意）与 `SW-002`（A/C 周五，已批准）。
   进 `SW-001` 详情可看：双方承担范围指纹、当前责任仍是原人、窄范围锁标签（交换行 vs 休息依赖）、投影复核、逐人同意与时间线。
3. **争抢同一班**：S001 在换班页点「发起代班/双向换班」，以沈一（A）名义、原班选 `W1-MON-A`、拟接人选孟四（D）、类型单向代班 →
   提交后出现红色 `409 SHIFT_LOCKED`，提示已在 `SW-001` 中。
4. **44 小时拦截**：S001 → 排班编辑 → 点开 `W1-MON-B`（周一 13:00–21:00）→ 结束时间改为 `01:00`（早于开始即自动跨午夜到次日 01:00，共 12h）→ 保存。
   回到 `SW-001` 详情：两位同意变为「范围变更·需重新同意」，投影复核出现 A 周总 **44 小时**。
   退出换 **S101（A）** 登录 → 详情点「按最新范围重新同意」；退出换 **S102（B）** → 同意；
   换 **S002 周砚（主管）** → 点「批准生效」→ 被 `422 RULE_VIOLATIONS` 拦截并列出 44h 问题（任何路线都不能沿旧同意放行）。
   再由 S001 把该班结束时间改回 `21:00`，A/B 重新同意，周砚批准 → 周一两班责任互换成功。
5. **规则演示**：排班页顶部问题面板可见 `W1-EXPIRE-F` 的「技能班中到期」；底部工时表可见 E 演示周 0 恰为 2400 分钟；
   `W1-TUE-NIGHT-D`（跨午夜 8h）与 `W1-WED-EVE-D` 间隔正好 600 分钟且无休息问题。
6. **现场接班**：S001 在顶部时钟控件选「周二 22:30」并点「设置」；进入现场接班页，`W1-TUE-NIGHT-D` 显示
   「现场责任：待接」、预计接人 D。退出换 **S104 孟四（D）** 登录 → 点「接班员工签到」（迟到 30 分钟，仍待负责人确认）；
   退出换 **S003 陈岸（现场负责人）** → 点「确认实际交接」→ D 变为在岗人。批准换班不会产生任何现场在岗记录。
7. **追溯**：办理追溯页可按班次编码（如 `W1-FRI-A`）查责任历史/承诺/交接/事件，或从任意换班详情进入带 `request_id` 过滤的审计流。

---

## 6. 关键设计与规则口径

### 6.1 时间坐标

- 所有班次/时间点在服务端保存为**整数分钟**：坐标 `t` = 自锚点 `2026-12-07（周一）00:00` 起的分钟数；
  每天 1440 分钟、公司周 10080 分钟，周序号 `t // 10080`（锚点正是周一 00:00）。
- 区间一律**左闭右开 `[start, end)`**：端点相接不算重叠；跨午夜用连续绝对坐标表示，仍是一个班。
- 前端表单用「日期 + HH:MM」录入，结束时刻不晚于开始时按跨午夜 +1440 处理；展示文本由后端坐标格式化。

### 6.2 虚构规则（`backend/app/rules.py`，对候选整份班表执行）

1. **重叠**：同一员工任意两班满足 `max(starts) < min(ends)` 即 `OVERLAP`；
2. **休息**：同一员工按开始排序后的相邻班，`next.start - prev.end < 600` 分钟即 `REST_TOO_SHORT`（跨午夜同样按绝对坐标）；
3. **周工时**：每个班与每个公司周 `[wi*10080, (wi+1)*10080)` 求相交分钟并按人按周求和，`> 2400`（40h）即 `WEEK_HOURS_EXCEEDED`；跨周班分别计入两周；
4. **技能覆盖**：员工对岗位的任一技能有效期须满足 `valid_from <= shift.start` 且（`valid_to` 为空或 `valid_to >= shift.end`）；
   若技能在班中失效会给出 `SKILL_EXPIRED_MIDSHIFT` 及到期坐标。

排班编辑页对**全部工作表（含草稿）**实时校验以暴露问题；换班预检/批准使用「已发布责任 + 与本案相关的草稿交换行」构成候选班表，
并叠加换班投影，只阻断受影响两人的问题——既保证终判看当前整周，又不让无关草稿误伤。

### 6.3 换班保护协议（题目二选一，本系统采用「窄范围依赖锁定」）

- 征询中的申请锁定：**交换行本身** + 投影后每位受影响人在时间轴上的**相邻休息依赖班**（如 R1 锁 `W1-MON-A/W1-MON-B/W1-TUE-A/W1-TUE-B`）。
- 新申请引用任一在询交换行 → `409 SHIFT_LOCKED`（两申请争同一班被前置阻止）。
- 锁定的休息依赖班与远处无关班**仍可由排班员调整**；但每次批准都按**当前整周**重新累计工时、重算两侧间隔与岗位证据，
  不是只比较被交换的两行。
- 若排班员修改了**交换行范围**（时间/岗位/承担人）：该申请所有已同意记录置为 `stale`、`scope_dirty=1`，
  必须由每位受影响人按最新范围重新同意；仅修改休息依赖班则标记计划脏，批准时由整周复核拦截。
- 对照剧本：R1（周一）与 R2（周五）的依赖集合不相交，因此 R2 不必等 R1 的 2 日征询，可先行完成——界面展示每个申请的
  **真实等待时长、逐人同意状态与当前责任**，而不是只数锁的条数。

### 6.4 状态机与原子性

- 班次：`draft`（工作表）↔ `published`（责任快照 `responsibilities`）。员工确认写入 `commitments`（含范围指纹 SHA-256 前 16 位）；
  发布要求当前承担人有与当前范围指纹一致的有效承诺，并通过规则校验。**修改已发布班次会把工作表转回草稿，责任快照保留旧范围**，草稿永不改变已发布责任。
- 换班：`consulting → approved / rejected / cancelled`。创建即生成每位受影响人的同意行（发起人提交即对本人范围明确同意，其余 `pending`）；
  同意可 `consent / withdraw`，已同意在范围变更后变 `stale`。
- 批准在 `BEGIN IMMEDIATE` 事务内完成四道门禁（同意齐备 → 指纹一致 → 无新争抢 → 整周规则通过），
  然后对每个交换行：更新 `shifts` 承担人、upsert `responsibilities`、写 `assignment_history(swap_effect)`、
  为新承担人写 `source=swap` 的承诺、更新申请与审计——**全部成功才提交，任一失败整体回滚**，不可能只成功一半。
  并发的批准/撤回由 SQLite 写锁串行化，条件状态检查保证恰好一个生效。
- 现场：`handovers` 状态 `checked_in → completed`，分别由接班员工签到与现场负责人确认驱动；
  看板的 `site_status` 为 `awaiting / checked_in / completed`，只有 completed 且当前坐标在时段内才计入「在岗」。

### 6.5 可追溯

`audit_events`（append-only，带 `operation_id`、公司时钟坐标、演员、类型、申请/班次关联、JSON 载荷）+
`assignment_history` + `commitments` + `handovers` 共同构成链路；前端「办理追溯」页提供全局事件流、按申请过滤与按班次编码的全链路查询。

---

## 7. 目录结构

```
/workspace/164
├── Dockerfile, docker-compose.yml, .dockerignore, .gitignore
├── README.md
├── scripts/
│   ├── verify_e2e.py        # 118 项断言的端到端验证（纯标准库）
│   └── verify.sh            # 验证入口
├── backend/
│   ├── requirements.txt
│   └── app/
│       ├── main.py          # FastAPI 入口、CORS、静态托管、启动种子
│       ├── db.py            # SQLite schema/连接/密码哈希/立即事务
│       ├── timeutil.py      # 整数分钟坐标与格式化
│       ├── rules.py         # 重叠/休息/跨周工时/技能引擎
│       ├── seed.py          # 虚构门店与剧本数据
│       ├── schemas.py       # Pydantic 模型
│       ├── serializers.py   # 行→API 字典、范围指纹
│       ├── deps.py          # 连接依赖、登录/角色校验
│       ├── services.py      # 排班/承诺/换班状态机/现场/剧本业务层
│       └── routers/         # auth clock catalog schedule swaps site audit demo
└── frontend/
    ├── package.json, vite.config.ts, tsconfig.json, .npmrc, index.html
    └── src/
        ├── main.tsx, App.tsx, api.ts, auth.tsx, format.ts, styles.css
        ├── components/      # Layout、common（Modal/Toast/IssueList/useAsync…）
        └── pages/           # Login Dashboard Schedule Commitments Swaps
                             # SwapDetail Review Site Trace
```

## 8. 备注

- 数据库与账号仅供隔离开发/演示；`demo1234` 不是生产凭据。
- 容器内若需重跑验证：`docker compose exec app python scripts/verify_e2e.py`（容器内服务在 `127.0.0.1:8000`）。
- 本项目未使用 PostgreSQL/Redis（题目明确要求 SQLite）；环境中预装的 PG/Redis 与本题无关。
