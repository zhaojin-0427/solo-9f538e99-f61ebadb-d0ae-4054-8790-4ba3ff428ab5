# 木工核尺与领用单系统（Flask + SQLite + Docker Compose）

木工下料前按板号查尺寸的核尺演示系统。量尺员录入同一基准线上的**点对、带方向的毫米读数、误差上限**，
以及各板的**起止点和允许区间宽度**；系统用整组读数求每块板**共同允许的最窄尺寸区间**：

- 区间**无界**（起止点之间没有完整读数链）或**过宽**（推算宽度 > 允许宽度）→ 提示补测，禁止发布；
- 读数互相矛盾（差分约束负环）→ 列出**一组无法同时成立的读数编号**，**整笔退回**；
- 核尺单**版本化**：改单草稿校核未结束时，木工照常查询/开单使用上一版**现行合格区间**；
- 木工只能按所见的当前合格区间开领用单；订单保存区间**快照**，板号换版后原尺寸仍可查。

## 并发一致性（两个核尺页同时操作同一份草稿）

保存 / 校核 / 发布同版本通过 `version_locks` 行级咨询锁串行化，并配合版本状态复查与
`row_revision` 修订号，保证：

- **改存读数或板信息时一并撤下旧校核报告**（同一事务内清空报告、修订号 +1），
  晚到的旧结论不会挂到新稿上；校核只对数据库当前整份内容出结论。
- **改稿先存入时，发布必须重新校核整份新稿**：发布始终用数据库行重新求解，不信任旧报告；
  若新稿无界/过宽/冲突则拒绝（422/409）并提示量尺员补测重试，绝不拿旧的 passed 报告放行。
- **发布先完成时，迟到的保存 / 校核被退回**（HTTP 409 `version_conflict`），已发布版本只读，
  不会再被改写、`board_results` 不会被级联删除，刚发布的区间不消失。
- **同版本写操作互斥**：占用中的另一请求快速返回 HTTP 423 `version_locked`（默认等待 8s），
  提示重试而非排队盲写；锁有 60s 租约，持有者崩溃后后来者可清理残留锁。
- 数据库启用 **WAL**：发布校核期间或发布失败后，木工查尺（只读）不被写阻塞，始终能查现行区间。
- 整份草稿**发布成功后**查尺与随后新开的领用单才切到新版；已领单按开单时的尺寸快照查询。

## 快速开始（Docker Compose，推荐）

```bash
docker compose up --build -d
# 首次启动会自动建表并写入演示数据（约几秒）
docker compose logs -f nucheng-hechi   # 看启动日志
```

打开 <http://localhost:8000> ：

| 入口 | 地址 | 用途 |
| --- | --- | --- |
| 首页 | <http://localhost:8000/> | 总览、统计、业务闭环 |
| 核尺页（量尺员） | <http://localhost:8000/measure> | 录入读数/板、试算、校核、冲突退回、发布、发起改单 |
| 木工查尺 | <http://localhost:8000/wood> | 按板号查现行合格区间、换版历史 |
| 板号详情 | <http://localhost:8000/wood/board/B-101> | 现行区间 + 历史版本 + 该板领用单 |
| 领用单列表 | <http://localhost:8000/orders> | 所有单据与尺寸快照 |
| 新开领用单 | <http://localhost:8000/orders/new?board_no=B-101> | 只按现行区间开单 |
| 演示领用单 | <http://localhost:8000/orders/1> | 已领单换版后查原尺寸 |
| 健康检查 | <http://localhost:8000/api/health> | 容器 HEALTHCHECK 使用 |

数据保存在 Docker 命名卷 `nucheng-hechi_nucheng-data`（容器内 `/data/app.db`）。
重置演示数据：`docker compose down -v && docker compose up --build -d`。

停止：`docker compose down`。

## 本地直接运行（无 Docker）

```bash
python3 -m pip install -r requirements.txt
export NUCMDB_DB=./data/nucheng.db   # 可选，默认 ./data/nucheng.db
python3 -m app.seed                  # 可选：仅建表+播种（容器入口会自动执行）
python3 wsgi.py                      # 开发服务器 0.0.0.0:8000；或 gunicorn wsgi:app
```

> 启动时 `create_app()` 会自动建表并幂等播种演示数据（`SEED_DEMO=0` 可关闭）。

## 建议的演示动线

1. 打开 `/wood`：看到 `B-101/B-102/B-103` 的现行区间（v1，如 `B-101 = 3000.000 ~ 3001.000 mm`），
   `B-101` 带琥珀色「改单 v2 校核中」标记，但区间仍是 v1。
2. 打开 `/orders/1`（`LY-20261201-001`）：该单按 v1 的 `3000.000~3001.000` 快照开具；
   右侧「换版对照」说明它与现行一致。
3. 进入 `/measure`，左侧选 `HC-DEMO-01` 的 **v2 草稿**（已含 7 条读数、校核通过报告）：
   可点「实时试算」查看 v2 新区间；点「发布现行」→ 页面刷新为只读现行版；
   回到 `/wood/board/B-101` 可见 v2 区间与 v1 历史；再打开 `/orders/1`，
   出现「已换版」对照，**原单仍显示 v1 原尺寸**。
4. 左侧选 `HC-DEMO-02`（冲突退回示例）：报告区红色列出冲突读数 `R01/R02/R03`
   （构成负环的一组编号），表格对应行高亮；对该版本点发布只会得到 409 整笔退回。
5. 左侧选 `HC-DEMO-03`（补测示例）：`B-401` 无界（读数链断开）、`B-402` 过宽（宽 100 > 允许 10），
   发布被 422 拒绝并提示补测。
6. 亲手新建核尺单：填两行以上读数和板，观察「实时试算」；故意把第三条交叉读数改冲突，
   点「提交校核」即可看到冲突编号列表与整笔退回。

## 核心算法（`app/engine.py`，纯函数、可独立测试）

- 每条读数归一化为区间约束 `l ≤ p[y]-p[x] ≤ h`（方向 AB/BA 已处理符号），
  拆成两条差分约束边 `x→y 权 h`、`y→x 权 -l`，边携带读数编号。
- **最窄区间**：Floyd-Warshall 求全源最短路。板起止点 S→T 的上界为 `dist(S,T)`，
  下界为 `-dist(T,S)`；不可达即无界。
- **冲突检测**：Bellman-Ford（全零点初始 = 超级源）检测负环并沿前驱链抽取一个环，
  环上读数编号去重即为「一组无法同时成立的读数编号」。
- **宽度判定**：`width = high-low`；`width > allowed_width + 1e-7` 判过宽。
- 发布时服务端用数据库行**重新求解**，不信任前端结果；只有无冲突且所有板 `ok` 才切换现行版本。

## HTTP API（JSON）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/health` | 健康检查 |
| POST | `/api/preview` | 不落库试算，body `{readings:[...], boards:[...]}` |
| POST | `/api/versions/<id>/save` | 保存草稿行（解析校验，错误返回 400 + 中文 errors）；同版本被占用返回 423，已发布/归档迟到保存返回 409 |
| POST | `/api/versions/<id>/check` | 对数据库当前整份内容求解并把报告/校核状态落痕（`passed/conflict/issues`）；占用 423、非草稿 409 |
| POST | `/api/versions/<id>/publish` | 锁内复查并用数据库行重新校核后发布；冲突 409、无界/过宽 422、占用 423、成功 200 |
| GET | `/api/boards/<board_no>/current` | 木工所见现行合格区间 |
| GET | `/api/orders` / `/api/orders/<id>` | 领用单（含快照） |

页面路由：`/`、`/measure`、`/measure/sheets`(POST)、`/measure/versions/<id>/revision`(POST)、
`/wood`、`/wood/board/<no>`、`/orders`、`/orders/new`、`/orders`(POST)、`/orders/<id>`。

## 数据模型（SQLite，`app/db.py`）

`sheets`（核尺单/基准线）1—N `sheet_versions`（版本：draft/published/superseded，
校核状态与报告 JSON、`row_revision` 内容修订号）1—N `readings`、`boards`；
发布时写 `board_results`（每板每版区间）；`orders` 领用单通过 `board_result_id`
关联并冗余 `snapshot_low/high/width_mm` 与版本号。同一核尺单发布新版本时旧 published
版本置 `superseded`，历史结果与订单快照永久保留。`version_locks` 为同版本保存/校核/发布
的互斥咨询锁（含 owner 与租约时间）。连接启用 WAL，老库启动时自动补齐
`row_revision` 列与 `version_locks` 表（轻量迁移，不破坏既有数据）。

## 自测

```bash
bash scripts/selftest.sh
```

该脚本执行：Python 编译检查 → 29 个 unittest（引擎边界/方向/冲突/无界/过宽 +
Flask 端到端：页面渲染、演示数据、版本闸门、冲突 409、补测 422、开单快照、换版不变 +
并发回归：迟到保存/校核 409、占用 423、保存撤报告与修订号、发布重新校核、WAL 读不阻塞写）
→ 临时 gunicorn + 独立临时库启动 → `scripts/live_smoke.py` 的 42 项 HTTP 冒烟（含并发交叠）。

也可单独运行：

```bash
python3 -m unittest discover -s tests -v
python3 -m pytest tests -q          # 安装了 pytest 时
python3 scripts/live_smoke.py http://127.0.0.1:8000
```

## 目录结构

```
app/
  __init__.py    # 应用工厂（自动建表/播种、密钥、蓝图）
  engine.py      # 差分约束求解、负环抽取、录入校验
  db.py          # SQLite schema、连接、轻量迁移
  store.py       # 数据访问与发布事务、订单快照
  seed.py        # 幂等演示数据（经引擎真实求解）
  web.py         # 页面 + JSON API 路由
  templates/     # base/index/measure/wood/board_detail/orders/order_* /error + macros
  static/        # app.css、measure.js（动态录入与报告渲染）、app.js（开单板号校验）
wsgi.py          # Gunicorn/Flask 入口
Dockerfile / docker-compose.yml / docker-entrypoint.sh / .dockerignore
tests/           # test_engine.py / test_app.py
scripts/         # selftest.sh / live_smoke.py
```

## 说明与边界

- 演示系统未做登录/权限与多租户；角色（量尺员/木工）通过页面与操作入口区分，适合单机演示与验收。
- 坐标为一维基准线模型；点标签在同一核尺单内共享，读数与板起止点按标签关联。
- 冲突报告返回 Bellman-Ford 抽到的**一个**负环对应的读数集合（足以证明整组不相容并指导排查）；
  未枚举全部冲突环。
- 本仓库开发/自测环境为 Linux + Python 3.11（本机无 Docker 守护进程），
  已用与镜像相同的 `gunicorn wsgi:app` 入口（2 worker）完成 HTTP 验证，
  并用 Compose v2 对 `docker-compose.yml` 做了 `config` 渲染校验；
  镜像构建与 `docker compose up` 需在装有 Docker Engine 的环境执行。
