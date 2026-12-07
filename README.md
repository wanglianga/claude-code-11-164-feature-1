# 星桥门店 · 员工排班与换班办理应用

一个面向虚构门店的**排班 + 换班 + 现场接班 + 请假销假 + 工资衔接**全栈演示系统：

- **前端**：React 18 + TypeScript + Vite + React Router（排班编辑、个人承诺、请假申请/详情、请假审批与同岗替班核查、工资锁期页、换班征询、主管审查、现场接班、办理追溯、总览）。
- **后端**：FastAPI（Python 3.12）+ SQLite，业务规则全部在服务端用**整数分钟坐标**计算；请假/工资模块自带本地工资模拟端（`/api/payroll`，完整协议见 `GET /api/payroll/spec` 与本文第 9 节）。
- **交付**：根目录 `Dockerfile`（多阶段构建）+ `docker-compose.yml`，一条命令一键启动；本地开发方式见下。

> 本轮新增「请假—销假—替班—假额—工资」闭环：员工在已发布班次内选分钟范围（休息空档不扣、跨班分别记录、跨午夜连续坐标），主管核同岗替班后批准；实际回岗经「员工申报 → 现场记录 → 经理确认」三段证据才销假；事假按核实实际分钟 10 元/小时、整数分半分进一扣薪（未核实际按批准时长列暂定），有薪假扣给定分钟额度、不扣工资且额度不足不得自动转事假。工资端采用**带来源的正负事件**衔接（持久 seq 顺序、event_uid/transport_no 去重、查缺、同号重试、版本对账防双扣），接受/锁期/发薪三分离，锁后更正进下期差额、原工资单不回写。

> 题目中的工时/休息/技能规则是**虚构教学规则**，不是对真实劳动法规的推断。门店、人员、班表、账号均为虚构数据。

---

## 1. 一键启动（Docker / Compose，推荐）

```bash
# 在仓库根目录 /workspace/164-feature-1 下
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
cd /workspace/164-feature-1/backend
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

**请假/工资剧本的账号分工（密码同为 `demo1234`）**：

| 账号 | 在本题中的角色 |
| --- | --- |
| `S101` 沈一（A） | 主角：周一 `W1-MON-A` 请 8h 事假（候选扣 80 元），提前 3h 经三段确认销假，实休 5h → 扣 **50 元**；替班 G 实际接 3h |
| `S102` 韩二（B） | 有薪额度两案并发争用（额度设 300 分钟、两单各 300），恰一成一败；败者本人 reselect 改事假；胜者销假 60 分钟回补额度 |
| `S103` 楚三（C） | 周五 `W1-FRI-C` 8h 事假先锁期发薪（80 元），之后迟到销假 3h → 原单保留，`PW-01` 承接 **-30 元**差额 |
| `S104` 孟四（D） | 跨午夜夜班 `W1-TUE-NIGHT-D` 只休前段 4h（240 分钟）；另一条范围跨夜班+晚班、600 分钟休息空档被裁剪（240+160 两段） |
| `S002` 周砚 | 主管：批准请假/核查同岗替班、经理确认销假、锁期与真正发薪（工资接口仅 supervisor 可 pay） |
| `S003` 陈岸 | 现场负责人：记录实际回岗、记录替班实际接岗、明确剩余责任归属 |
| `S001` 林知夏 | 排班员：登记有薪额度、锁期（scheduler 可 lock）、查看发件箱/传输台账、一键加载请假剧本 |
| `S107` 钱七（G） / `S108` 孙八（H） | 全岗位技能备用员工，担任同岗替班人（H 也用于 C 单，避开 E 周五自有短班冲突） |

> 最快浏览路径：`S001` 登录后在「工资锁期」页点 **「▶ 一键加载请假演示剧本」**（等价 `POST /api/demo/leave-showcase`），
> 或直接用 `S101` 登录打开「请假申请 → LV-001」查看完整销假链与 50 元扣项；`S002` 登录「请假审批」可见待批的 LV-003。

---

## 4. 自动化验证方式与实际结论

### 4.1 端到端验证脚本（推荐，纯 Python 标准库）

先启动后端（本地 8000 或 Docker 映射的 8000），然后在仓库根目录：

```bash
./scripts/verify.sh                 # 依次跑 3 个脚本，全部通过退出码 0
# 也可单独运行：
python3 scripts/verify_e2e.py              # 排班/换班/现场基线（118 项）
python3 scripts/verify_leave_payroll.py    # 请假/销假/工资衔接 + 载荷基准（236 项）
python3 scripts/verify_leave_restart.py    # 自起 8013 临时进程，真实 kill/重启（17 项）
# 自定义地址： BASE=http://127.0.0.1:8000 python3 scripts/verify_e2e.py
```

`verify.sh` 第 1、2 个脚本默认打 `http://127.0.0.1:8000`（可用 `BASE` 覆盖）；
第 3 个脚本自带临时 SQLite 库与 8013 端口的 uvicorn 子进程，不依赖 8000 服务。

基线脚本会先调用 `POST /api/demo/reset` 重置为种子数据，然后按 11 个小节驱动真实 HTTP 接口（含多线程并发），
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

**最近一次实际执行结果（本环境，`bash scripts/verify.sh`，后端 `http://127.0.0.1:8000`）：
基线 `PASS=118 FAIL=0`、请假工资 `PASS=236 FAIL=0`、重启恢复 `PASS=17 FAIL=0`，合计 371 项断言全过，`verify.sh` 退出码 0。**

### 4.2 前端验证（实际执行）

- `npm run typecheck`（TypeScript 5.6 `--noEmit`，strict）：**通过，0 错误**；
- `npm run build`（Vite 5）：**通过**，53 个模块，产物 `dist/assets/index-*.js`（约 275 KB / gzip 87.7 KB）+ `index-*.css`（18.5 KB / gzip 4.7 KB）；
- 基线页面曾用 jsdom 加载**生产构建 bundle**、把 `fetch` 桥接到本机 FastAPI，模拟 S001 登录走查
  总览、排班编辑、个人承诺、换班征询、主管审查、现场接班、办理追溯、R1/R2 详情，**20 项断言全部通过（UI_SMOKE_OK）**；
- 本轮新增页面同样用 jsdom（`jsdom` 以 `--no-save` 临时安装，未写入 `package.json`）加载**最新生产 bundle**，
  以 S002 登录真实走查：登录渲染、新导航、请假列表（LV-001 的 80/50 金额）、请假审批（LV-003 + 逐段替班选择 + 批准按钮）、
  工资锁期页（PW-00、基准面板 3.9%）、LV-001 详情（三段销假链、`50.00`、来源键 `LV-001#S1`、发件箱表），
  **13/13 断言通过、无未捕获运行时错误（UI_SMOKE OK）**；临时冒烟脚本已删除；
- 后端服务以 `uvicorn` 实际运行，`/api/health`、登录、周表、换班、现场、请假、工资模拟等接口均经脚本与 curl 实际调用验证；
  生产构建产物由 FastAPI 同源托管，`GET /` 与 `/assets/index-*.js` 均实测 200。

### 4.3 请假 / 销假 / 工资衔接验证（`scripts/verify_leave_payroll.py`，236 项断言）

脚本先 `POST /api/demo/reset`，然后以真实 HTTP（含 `threading.Barrier` 并发与逐笔原始字节计量）覆盖题目全部验收点：

1. **L1 额度种子**：每人每薪资期（PW-00/PW-01）默认 480 分钟有薪额度；
2. **L2 小例与丢事件恢复**：A 的 `LV-001` 周一 8h 事假 → 批准候选 **¥80.00**（事件 provisional）；
   替班 G 实际接 3h；A 申报 14:00–17:00 返回 → 现场记录 → 经理确认，实际 300 分钟 → **¥50.00**。
   用工资端一次性故障注入让 **revoke 事件丢失**（发件箱 `unknown`、`GET /payroll/transmissions/{tx}` → 404 `TRANSPORT_UNKNOWN`、
   查缺报 `emp-a 缺 seq=2`、锁期被 `EVENT_GAP` 拦截）→ 同一传输号重试补投 → 缺口闭合；
   同信封重放返回 `duplicate`，再 flush 无待发；版本对账使后到的 add-v2 直接收敛到 300 分钟，**不出现 480+300 双份扣薪**；
3. **L3 时间裁剪**：D 跨午夜夜班 22:00→次日 02:00 局部请假 = 240 分钟（¥40.00，标注跨午夜）；
   另一条 Wed 02:00→18:40 范围切出夜班尾 240 + 晚班头 160 两段，**中间 600 分钟休息空档不扣**，跨班分别成段；
4. **L4 有薪额度两案争用**：B 的 PW-00 额度设 300，两笔各 300 分钟有薪假在 Barrier 同刻并发批准，
   恰好一成一败，败者 `409 PAID_QUOTA_EXCEEDED` 且额度快照 available=0；败者保持 `submitted/paid`、无工资事件
   （**未自动转事假**）；本人 `/reselect` 改事假后批准扣 ¥50.00 且不占额度；胜者销假 60 分钟后额度 300→240，
   重复确认幂等、额度不二次回补；
5. **L5 旧页重放/权限/删除**：E 撤回单旧页批准 → `409 LEAVE_NOT_SUBMITTED` 回带 `cancelled` 快照；员工批准 → 403；
   `DELETE /api/leave/{id}` → 405（无删除接口，事实保留）；跨人查看 → 403；
6. **L6 锁期与更正并发**：4 个独立薪期各跑 Barrier 同时「锁期 + 更正事件」，SQLite 写锁串行化；
   实测 2 轮锁先于事件（原快照 100 分钟=16.67 元保留、+0.33 元差额进 `RACE-n-NEXT`）、2 轮事件先于锁
   （120 分钟=20.00 直接入快照），均无 5xx、查缺无缺口；随后锁定 PW-00 并逐人核对扣项
   （A=50.00；D 两张假单 40.00+66.67=106.67；B 有薪实际 240 分钟不扣 + 改事假单 50.00；C=80.00 暂定）；
7. **L7 三分离权限**：主管 `pay` 成功、重复发薪 `409 PERIOD_ALREADY_PAID`、员工锁期 403；
8. **L8 上期迟到销假**：C 的 8h 单在 PW-00 锁期并**发薪**（原单 80.00 快照保留不回写）后，
   周六补登记周五 15:00–18:00 销假 180 分钟并经理确认 → PW-01 生成 `-180 分钟 / -30.00 元` 更正（证据含锁定值 8000 分与当前值 5000 分）；
   锁 PW-01 后 C 工资单为「当期 0 + 往期差额 -30.00 = -30.00」；
9. **L9 载荷基准（真实发送计字节，非理论值）**：同员工一期 80 段、20 次各改一段，结果写入 `scripts/leave_benchmark_result.json`：
   - 整期声明：初始 80 段 + 20 份全稿各 80 段 → 编辑流量 **1600 段记录 / 320,000 B**，含初始共 1680 段 / 335,997 B / 21 笔传输；
   - 来源事件（本应用采用）：初始 80 条 add + 20×(revoke+add) = **编辑流量 40 条 / 12,439 B**，含初始共 120 条 / 37,165 B / 120 笔，
     每条带 `seq`（同员工同期 1..120 单调）、`event_uid`、`transport_no`、`source_key/version`；
   - 两种方式最终对账均为 7200 分钟；编辑载荷字节比 **事件/声明 = 0.0389**；客户端发送字节与工资端 `payload_bytes` 逐笔一致；
10. **L10 规范与追溯**：`GET /api/payroll/spec` 返回完整协议；A 单审计链覆盖 `leave.created/approved/return_claimed/return_site_recorded/return_confirmed`；
    `POST /api/demo/leave-showcase` 留下可浏览剧本态（A=LV-001 实休 5h/50 元、D=LV-002 有薪跨午夜、C=LV-003 待批）。

### 4.4 真实进程重启恢复（`scripts/verify_leave_restart.py`，17 项断言）

脚本用 `backend/.venv` 的 uvicorn 在 **8013 端口 + 临时 SQLite** 上启动真实子进程，驱动 L2 的丢事件场景后
`SIGTERM` 杀掉进程，再用**同一数据库**重启：启动钩子 `leave.flush_outbox` 自动补投 `unknown` 的 revoke，
轮询确认 seq 缺口闭合、发件箱全 `acked`，锁期后 A 工资单严格为 300 分钟 / **5000 分（50.00 元）**，随后发薪成功。
**实测 `PASS=17 FAIL=0`**，证明「丢中间撤销事件 + 重启」后最终工资只采用 5 小时，且不会重复恢复额度/在岗资格。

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
/workspace/164-feature-1
├── Dockerfile, docker-compose.yml, .dockerignore, .gitignore
├── README.md
├── scripts/
│   ├── verify_e2e.py            # 排班/换班/现场基线 E2E（118 项断言，纯标准库）
│   ├── verify_leave_payroll.py   # 请假/销假/工资衔接 E2E + 80×20 载荷基准（236 项）
│   ├── verify_leave_restart.py    # 自管 8013 子进程的真实 kill/重启恢复（17 项）
│   ├── leave_benchmark_result.json  # 基准脚本实际发送后写出的字节/段数报告
│   └── verify.sh                 # 依次运行以上三套脚本
├── backend/
│   ├── requirements.txt
│   └── app/
│       ├── main.py          # FastAPI 入口、CORS、静态托管、启动时发件箱补投
│       ├── db.py            # SQLite schema（含请假/工资 17 张新表）/连接/立即事务
│       ├── timeutil.py      # 整数分钟坐标与格式化
│       ├── paymoney.py      # 10 元/h→分、半分进一（整数 ROUND_HALF_UP）
│       ├── rules.py         # 重叠/休息/跨周工时/技能引擎
│       ├── seed.py          # 虚构门店与剧本数据（含每人每期 480 分钟有薪额度）
│       ├── schemas.py       # Pydantic 模型
│       ├── serializers.py   # 行→API 字典、范围指纹
│       ├── deps.py          # 连接依赖、登录/角色校验
│       ├── services.py      # 排班/承诺/换班状态机/现场/剧本业务层
│       ├── leave.py         # 请假裁剪/批准/销假三段链/替班核查/额度/发件箱/请假剧本
│       ├── payroll.py       # 工资模拟端：事件/声明接收、版本对账、查缺、锁期、发薪、更正
│       └── routers/         # auth clock catalog schedule swaps site audit demo leave payroll
└── frontend/
    ├── package.json, vite.config.ts, tsconfig.json, .npmrc, index.html
    └── src/
        ├── main.tsx, App.tsx, api.ts, auth.tsx, format.ts, leaveUtils.ts, styles.css
        ├── components/      # Layout、common（Modal/Toast/IssueList/useAsync…）
        └── pages/           # Login Dashboard Schedule Commitments
                             # Leave(请假申请+额度) LeaveDetail(销假/替班/事件链)
                             # LeaveReview(主管替班核查审批) Payroll(工资锁期页)
                             # Swaps SwapDetail Review Site Trace
```

## 8. 备注

- 数据库与账号仅供隔离开发/演示；`demo1234` 不是生产凭据。
- 容器内若需重跑验证：`docker compose exec app bash scripts/verify.sh`（容器内服务在 `127.0.0.1:8000`；
  其中重启恢复脚本会在容器内另起 8013 临时进程与临时库）；也可单独 `docker compose exec app python scripts/verify_leave_payroll.py`。
- 本项目未使用 PostgreSQL/Redis（题目明确要求 SQLite）；环境中预装的 PG/Redis 与本题无关。

---

## 9. 请假 / 销假 / 工资衔接设计（本题新增）

### 9.1 事实模型与状态机（append-only，不能删单抹事实）

新增 17 张表（见 `backend/app/db.py` SCHEMA），核心链路：

- `leave_requests`（请假单 `LV-001`…）：`submitted → approved / rejected / cancelled`。
  **没有删除接口**（`DELETE /api/leave/{id}` 为 405）；`cancelled` 只允许发生在批准前，记录保留。
  批准后的变更只能走销假/更正——这保证“删除请假单会把已休的 5 小时也抹掉”在本系统不可能发生。
- `leave_segments`（请假段 `LV-001#S1`…）：员工选择区间与**当前已发布责任班次**求交后的按班片段，
  带 `planned_minutes`（批准冻结）、`effective_minutes`（销假后当前有效）、`version`；
  `leave_segment_versions` 保存每版分钟数（撤旧加新的旧值证据）。
- `leave_returns`（销假记录 `LR-001`…）：`claimed → site_recorded → confirmed`（或 rejected/cancelled）。
  员工申报只是意向；**只有现场负责人记录 + 主管确认后**才缩减段有效分钟、回补额度、释放计划块。
- `leave_paid_quota`：按 `(员工, 薪资期 PW-xx)` 直接给定的有薪分钟额度，`consumed_minutes` 在批准时占用、确认销假时按未休分钟回补。
- `leave_coverages` / `leave_coverage_actuals` / `leave_responsibility_decisions`：同岗替班安排、替班实际接岗区间、现场主管对剩余范围的责任归属决定。
- `leave_sync_outbox`：工资事件发件箱（`event_uid`、`transport_no`、同员工同期单调 `seq`、完整 `envelope_json`、`payload_bytes`、状态机 pending/acked/unknown/failed、attempts）。
- 工资模拟端：`pay_periods`（open/locked/paid）、`pay_transmissions`（每笔原始传输+实际字节）、
  `pay_events`（去重后的事件台账，`UNIQUE(employee,period,seq)`）、`pay_source_state`（按来源版本对账的当前值）、
  `pay_declarations`（整期全稿快照）、`pay_slips`（candidate/locked/paid 工资单与 JSON 扣项明细）、
  `pay_corrections`（锁后/发薪后更正 → 下期差额）。

薪资期按公司周划分：`PW-{t // 10080:02d}`，与既有整数分钟坐标同一锚点；跨周范围的请假单会被 `LEAVE_CROSSES_PERIOD` 拒绝，需分单提交。

### 9.2 分钟范围裁剪：休息空档不扣、跨班分别记录、跨午夜不拆班

`leave.clip_ranges_to_shifts` 把每个请求区间与该员工 `responsibilities`（已发布责任快照）逐班求交 `[max(起), min(止))`：

- 交集为空 → `RANGE_OUTSIDE_SHIFTS`（请假必须落在已发布班次内）；
- 一个请求跨越多个班次（含班间 10h 休息空档）→ 每个相交班次生成独立 segment，空档/班外分钟自然不计；
- 跨午夜的班次仍是**一条连续绝对坐标**的段（如 D 的 `W1-TUE-NIGHT-D` = 坐标 2760→3240，墙钟周二 22:00→周三 06:00），
  展示层用 `range_text` 标注“跨午夜”；“跨午夜只休部分”即取该段的子区间（如 2760→3000 = 240 分钟）；
- 与在途/已批准请假段区间重叠 → `409 LEAVE_OVERLAP`（端点相接不算重叠，左闭右开）。
- 批准后，段区间减去**已确认返回区间**得到 `leave.availability` 的剩余请假块与可工作区间；未休范围的销假确认只释放对应计划承诺。

### 9.3 虚构计薪规则（`paymoney.py`，全整数、半分进一）

- 事假**无带薪额度**：扣薪 = 确认实际请假分钟 × 10 元/小时，精确到**分**，ROUND_HALF_UP（半分进一）。
  整数实现：`deduct_fen(m) = (2·(m·10·100) + 60) // (2·60)`，即对 `m·50/3` 分做半入。
  例：480 分钟 → 8000 分 = **¥80.00**（原请 8h 候选）；300 分钟 → 5000 分 = **¥50.00**（实休 5h）；
  240 → ¥40.00；400 → 6667 分 = **¥66.67**；1 分钟 → 17 分 = **¥0.17**。
- 未核实际前，工资候选按**批准时长**计算并在事件/工资单上标 `provisional=true`（“暂定”）；
  销假确认后发出 `provisional=false` 的新版本，工资端按核实实际重算。
- 有薪假按本条直接给定的分钟额度扣用，**不产生工资扣项**（工资单行 `deduct_fen=0`、`paid_minutes` 记录额度占用）。
- 金额按**每张请假单聚合**其全部段的有效分钟后一次半入；工资单 `line_items` 保留到假单→段→事件版本，每条扣项均可追原证据（假单、销假记录、现场记录、审计 `operation_id`）。

### 9.4 有薪额度争用：并发串行化、不足不自动转事假

- 批准在 `BEGIN IMMEDIATE` 事务内先做额度门禁再写任何数据；SQLite 写锁把同员工两笔并发批准串行化，
  后到者读到胜者已提交的 `consumed_minutes`，不足即 `409 PAID_QUOTA_EXCEEDED`（响应带回 granted/consumed/available/required 快照）。
- 额度不足时假单保持 `submitted/paid`，**系统绝不自动改成事假**；员工必须调用
  `POST /api/leave/{id}/reselect` 重新选择假别与范围并确认（旧段重建、审计 `leave.reselected`），随后再由主管批准。
- 销假确认回补额度用条件更新（`consumed = MAX(0, consumed - r)`），且确认接口对已 `confirmed` 的记录幂等返回
  （`idempotent=true`），重复点击/重试不会二次恢复余额；重启补投的事件由 `event_uid/transport_no` 去重，也不会重复。

### 9.5 销假三段证据与“提前回来不自动踢替班”

- 员工 `POST /leave/{id}/returns` 只创建 `claimed`（可带区间与说明）；
  现场负责人/主管 `POST /leave/returns/{rid}/site-record` 写入现场记录（可按实测修正区间）→ `site_recorded`；
  主管 `POST /leave/returns/{rid}/confirm` 才在同一事务内：条件置 confirmed → 段 `effective_minutes` 递减、版本 +1、写版本历史
  → 假单汇总 actual/扣薪 → 有薪额度回补 → 入发件箱一对 `revoke(旧版本全量) + add(新版本全量)` 事件 → 审计同一 `operation_id`。
  停在 `claimed` 的确认被 `409 RETURN_NEEDS_SITE_RECORD` 拒绝——员工点撤回/申报不证明已经工作。
- 替班安排在批准时逐段落 `leave_coverages`：指定替班人必须是 active 员工、非本人、对该段 `post_id` 的技能在 `[start,end]` 全程有效
  （`valid_from <= start` 且 `valid_to 为空或 >= end`）、且替班人在该时段没有自己的已发布责任班次（`COVERAGE_SKILL_MISSING/COVERAGE_SHIFT_OVERLAP`）；
  也可由主管显式选择“无替班”（status=`none` + 备注）。缺少任一段的覆盖决议 → `422 COVERAGE_REQUIRED`。
- 替班者实际接岗由现场 `POST /leave/coverages/{cid}/actual` 记录区间（累计分钟更新 partial/full）。
  原人提前回岗**不会**自动移除替班责任；现场主管/负责人须 `POST /leave/coverages/{cid}/resolve` 对剩余范围明确
  `owner_employee_id`（只能是原请假人或本案已核岗替班人），写 `leave_responsibility_decisions` 并把覆盖置 `resolved`。
  剧本中 G 实际接了 09:00–12:00 三小时，A 14:00 经确认回岗，12:00–17:00 责任决定由陈岸落账，G 的接岗证据保留。

### 9.6 工资衔接：实现者选择「带来源的正负事件」，模拟端同时兼容整期声明

题目给了两种衔接方式，本系统**采用事件模式**（少载荷、可追单案），并在同一本地工资模拟端实现声明模式用于基准对照：

**事件信封**（`POST /api/payroll/ingest`，`mode:"events"`，每笔传输一个事件；应用发件箱一笔一行）：

```json
{
  "transport_no": "TX-...",          // 传输号：幂等键；未知回执时 GET /api/payroll/transmissions/{transport_no} 查询，再用同号重试
  "mode": "events",
  "employee_id": "emp-a", "period_code": "PW-00",
  "event": {
    "event_uid": "EV-LV-001-S1-add-v1-xxxx",  // 事件去重键
    "seq": 1,                                  // 同员工同期从 1 单调持久序号（查缺）
    "kind": "add",                             // add=该来源版本的全量分钟；revoke=撤销指定版本（minutes 为被撤版本正数）
    "source_key": "LV-001#S1",                 // 原假单段稳定来源，跨版本不变
    "leave_code": "LV-001", "segment_no": 1, "version": 1,
    "minutes": 480, "signed_minutes": 480,    // 更正对为 revoke(-旧值) + add(新全量)
    "leave_type": "personal", "provisional": 1,// 1=批准时长暂定；0=已核实实际
    "evidence": { "return_code": "LR-001", "confirmed_by": "emp-zhou", "...": "..." }
  }
}
```

**接收方语义（`payroll.py`，与 `GET /api/payroll/spec` 一致）**：

1. `transport_no` 已存在 → 直接回 `status:"duplicate"` 与原回执，不重复应用；
2. `event_uid` 已在 `pay_events` → 跳过（deduped）；
3. 按 `source_key` 做**版本对账**而非朴素正负相加：`add` 仅当 `version` 更高时覆盖当前值
   （因此丢失 revoke、或旧 revoke 迟到、或 add-v2 先到，都不会把 480 与 300 双份相加——这正是题目警告的“漏一条撤销留下双份扣薪”的防线）；
   `revoke` 仅在匹配当前版本时清零，针对旧版本的迟到撤销不降级；
4. `seq` 连续性由 `gap_report` 检查（按员工列出缺号）；**锁期时仍有缺号 → `409 EVENT_GAP`**，必须凭原传输号查询/补投；
5. 每笔传输的原始请求体字节数（HTTP 入口读 `await request.body()` 的真实长度，进程内网关用紧凑序列化长度）记入 `pay_transmissions.payload_bytes`，
   基准脚本逐笔核对客户端发送字节与服务端台账一致。

**整期声明模式**（`mode:"declaration"`）：信封带 `revision` 与当期该员工完整 `segments[]`；接收方存 `pay_declarations` 全稿、
按全稿替换来源状态（稿外来源置零），后到全稿可纠正漏中间通知；同 `(employee,period,revision)` 不同传输 → `409 DECL_REVISION_CONFLICT`
（同一传输号重放走幂等）。代价是每次小改也重传整期——9.9 的基准给出实测对比。

**发送侧可靠性**：所有请假状态变更在业务事务内写 `leave_sync_outbox`（与业务事实同库同事务），提交后由路由调用 `flush_outbox` 投递；
投递失败按异常类型置 `unknown`（模拟丢包/无回执）或 `failed`（协议错误），保留信封与错误；`POST /api/leave/sync/flush` 可手动补投，
**应用启动钩子也执行一次 flush**——进程重启后持久发件箱自动续传（`verify_leave_restart.py` 已用真实 kill/重启验证）。

### 9.7 工资三分离与锁后更正（接受 ≠ 锁期 ≠ 发薪）

- `POST /api/payroll/ingest`：接受传输、维护候选工资单（`pay_slips.status=candidate`，随事件实时聚合）；
- `POST /api/payroll/periods/{code}/lock`（scheduler/supervisor）：先查缺，再为所有有活动员工生成 **locked 快照**
  （`line_items_json` 固化到假单/段/版本/分钟/分），把转入本期的更正挂到工资单；薪期置 `locked`；
- `POST /api/payroll/periods/{code}/pay`（**仅 supervisor**）：locked 工资单置 `paid`、记录发薪人与时间；重复发薪 `409 PERIOD_ALREADY_PAID`。
- 锁期/发薪后到达的事件**不回写原工资单**：`_route_locked_correction` 把来源当前聚合与锁单 `line_items` 快照按假单比对，
  差额 **upsert** 一条 `pay_corrections` 到下一薪期（`PW-00 → PW-01`，同 `(from,leave_code)` 累计净额），证据含锁定值/当前值/最近事件；
  下期锁单的 `correction_fen` 与 `total_deduct_fen = 当期扣项 + 更正差额` 即“已锁更正进入下期差额、发薪后追补也不能少”。
  原 `pay_slips` 快照与 `leave_requests/leave_returns` 事实永久保留。
- 并发：锁期与事件接收都走 `BEGIN IMMEDIATE`，由 SQLite 写锁串行；验证脚本 4 轮并发实测两种先后均收敛且 invariants 成立。

### 9.8 新增 HTTP 接口（均在 `/api` 下，鉴权沿用 Bearer 会话）

| 方法路径 | 角色 | 说明 |
| --- | --- | --- |
| `GET /leave` | 登录（员工仅本人，管理角色全部） | 请假单列表（含段/销假/替班/事件/时间线） |
| `POST /leave` | 员工本人（管理角色可代发） | 提交请假（ranges 绝对坐标，服务端裁剪） |
| `GET /leave/{id}` | 本人或管理角色 | 请假详情 |
| `POST /leave/{id}/reselect` | 本人 | 额度不足后重新选择假别/范围并确认 |
| `POST /leave/{id}/approve` | supervisor | 批准（body.coverages 逐段替班决议 + 额度门禁 + 发事件） |
| `POST /leave/{id}/reject`、`/cancel` | supervisor / 本人或排班主管 | 拒绝 / 批准前撤回 |
| `POST /leave/{id}/returns` | 本人 | 申报回岗（claimed） |
| `POST /leave/returns/{rid}/site-record` | lead/supervisor | 现场记录回岗证据 |
| `POST /leave/returns/{rid}/confirm` | supervisor | 经理确认销假（生效 + 撤旧加新事件） |
| `POST /leave/coverages/{cid}/actual` | lead/supervisor | 记录替班实际接岗区间 |
| `POST /leave/coverages/{cid}/resolve` | lead/supervisor | 明确剩余范围后续责任人 |
| `GET /leave/balances`、`PUT /leave/quota` | 登录 / scheduler+supervisor | 假额查询 / 登记额度 |
| `GET /leave/mine-shifts`、`GET /leave/availability` | 登录 | 向导班次选项 / 某日请假块与可工作区间 |
| `GET /leave/sync/outbox`、`POST /leave/sync/flush` | scheduler/supervisor | 发件箱台账 / 手动补投 |
| `POST /payroll/ingest` | 登录（协议接收面） | 事件或全稿声明（传输号幂等，记录真实字节） |
| `GET /payroll/transmissions/{tx}` | 登录 | 按原传输号查回执（未知 404 `TRANSPORT_UNKNOWN`） |
| `POST /payroll/periods`、`GET /payroll/periods`、`GET /payroll/periods/{code}` | scheduler/supervisor | 建期 / 列表 / 详情（工资单+传输+更正+查缺） |
| `POST /payroll/periods/{code}/lock`、`/pay` | scheduler+supervisor / supervisor | 锁期 / 发薪 |
| `GET /payroll/spec`、`GET /payroll/benchmark-result` | 登录 | 协议规范 / 基准实测报告 |
| `POST /payroll/test/fault`、`/test/fault/clear` | scheduler/supervisor | 验证用一次性丢包注入/清除 |
| `POST /api/demo/leave-showcase` | scheduler/supervisor | 一键请假剧本（重置后构建 A/D/C 剧本态） |

### 9.9 载荷基准实测（`scripts/verify_leave_payroll.py` L9，结果文件 `scripts/leave_benchmark_result.json`）

同员工一期 80 段记录、20 次各改一段（每次改不同段、分钟 +12），全部经真实 HTTP 发送并以服务端 `payload_bytes` 核对：

| 方式 | 初始 | 20 次编辑流量 | 总传输 | 编辑载荷字节 | 总字节 |
| --- | --- | --- | --- | --- | --- |
| 整期声明（每稿 80 段） | 1 份 80 段 | **1600 段记录**（20×80） | 21 笔 | **320,000 B** | 1,680 段 / 335,997 B |
| 来源正负事件（撤旧+加新） | 80 条 add | **40 条事件**（20×2） | 120 笔 | **12,439 B** | 120 条 / 37,165 B |

事件方式编辑载荷仅为声明方式的 **3.89%**；事件侧另含顺序元数据（每事件 `seq` 及 `UNIQUE(employee,period,seq)`）。
两种方式最终对账到同一总分钟 7200。基准同时验证了“事件方式必须持久顺序、去重与查缺”——这些机制在本系统均为强制门禁而非可选。

### 9.10 前端页面与角色

- **请假申请 `/leave`**（员工）：有薪额度卡片、假别切换（事假/有薪）、多行范围向导（选本人已发布班次 + 起止 HH:MM + 跨午夜勾选，坐标由 `leaveUtils.buildRange` 按班次起点日构造）、班次已有请假段冲突提示、我的请假列表与金额/暂定徽章；管理角色访问时为全部请假只读列表。
- **请假详情 `/leave/:id`**：时间口径与计薪卡片、段表（来源键/版本/有效分钟）、销假三段 stepper 与按角色出现的操作（本人申报表单含“末 3 小时”快捷填充；lead 现场记录；supervisor 确认）、替班面板（实际接岗记录 + 责任归属决定表单，责任人下拉限原人/替班人）、发件箱事件表（seq/类型/版本/状态/字节/错误）、审计时间线。
- **请假审批 `/leave-review`**（supervisor 操作）：待批卡片逐段给出客户端预筛的同岗技能候选（服务端终判），每段可选替班人或“无替班”，额度不足预警，批准/拒绝内联错误（完整 `ErrorBox` 展示 issues/quota/current 快照）；非主管显示分权提示。
- **工资锁期 `/payroll`**（scheduler/supervisor）：薪期表（状态/单数/扣项合计/传输数/字节）、期详情（缺号告警、锁期/发薪按钮按角色、工资单明细表可展开到假单来源与更正）、跨期更正表、传输台账与传输号查询/重投发件箱、载荷基准面板（读 `/payroll/benchmark-result`）、空薪期时可一键加载请假剧本。员工角色访问显示角色提示。

### 9.11 验收场景与证据对应

题目要求的验证场景均有自动化断言与界面/API 证据：有薪额度两案争用（L4 并发）、跨午夜只休部分与休息空档裁剪（L3）、
上期销假迟到与发薪后追补（L8）、工资锁期与更正并发（L6 四轮）、已撤申请旧页重放（L5）、丢中间撤销事件+重启最终 5 小时且不重复恢复
（L2 + `verify_leave_restart.py` 真实重启）、80×20 载荷实测（L9）；时间（整数坐标+墙钟文本）、额度（quota 台账与回补幂等）、
班次责任（coverages/actuals/decisions + 审计 operation_id）、工资扣项（slip line_items → leave_code → segment source_key → returns/evidence）
均可逐级追溯到原始证据。
