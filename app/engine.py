"""核尺约束求解引擎（纯 Python，不依赖 Flask / SQLite）。

业务模型
--------
同一基准线上的每个点有一个未知的一维坐标 ``p[label]``（单位 mm）。
每条读数是一条“带方向的毫米读数 + 误差上限”，给出一个有向距离区间：

    录入点对 (A, B)，方向 AB 表示读数沿 A -> B，读数 r、误差上限 e：
        r - e <= p[B] - p[A] <= r + e
    方向 BA 表示沿 B -> A，等价于：
        -(r + e) <= p[B] - p[A] <= -(r - e)

每条区间约束 ``l <= p[y] - p[x] <= h`` 拆成两条差分约束边：

    p[y] - p[x] <= h   -> 有向边 x -> y，权值 h，归属该读数编号
    p[x] - p[y] <= -l  -> 有向边 y -> x，权值 -l，归属同一读数编号

对一块板的起止点 (S, T)，“整组读数共同允许的最窄尺寸区间”为
``p[T] - p[S]`` 的可行域：

    upper = 差分约束图上 S -> T 的最短路距离
    lower = - (T -> S 的最短路距离)

若图中存在负环，说明整组读数互不相容；用 Bellman-Ford 抽出一个负环，
环上出现的读数编号即“一组无法同时成立的读数编号”，整笔退回。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Iterable

#: 数值容差（mm）。输入通常保留 3 位小数以内，浮点误差远小于此。
EPS = 1e-7
#: 展示 / 快照保留的小数位数。
MM_DIGITS = 3


class EngineValidationError(ValueError):
    """录入数据不合法；``errors`` 为面向用户的中文错误列表。"""

    def __init__(self, errors: list[str]):
        super().__init__("; ".join(errors))
        self.errors = errors


@dataclass(frozen=True)
class ReadingIn:
    code: str
    point_a: str
    point_b: str
    direction: str  # "AB" | "BA"
    value_mm: float
    error_mm: float


@dataclass(frozen=True)
class BoardIn:
    board_no: str
    start_point: str
    end_point: str
    allowed_width_mm: float


@dataclass(frozen=True)
class Edge:
    u: str
    v: str
    weight: float
    code: str


def mm3(value: float | None, digits: int = MM_DIGITS) -> float | None:
    """把毫米值四舍五入到展示精度（None 透传）。"""
    if value is None:
        return None
    return round(float(value) + 0.0, digits)


def fmt_mm(value: float | None, digits: int = MM_DIGITS) -> str:
    if value is None:
        return "∞"
    return f"{float(value):.{digits}f}"


def normalize_constraint(r: ReadingIn) -> tuple[str, str, float, float]:
    """把一条读数归一化为 ``(x, y, low, high)``，即 low <= p[y]-p[x] <= high。"""
    a = r.point_a.strip()
    b = r.point_b.strip()
    v = float(r.value_mm)
    e = float(r.error_mm)
    if r.direction == "AB":
        return a, b, v - e, v + e
    if r.direction == "BA":
        # p[a] - p[b] ∈ [v-e, v+e]  =>  p[b] - p[a] ∈ [-(v+e), -(v-e)]
        return a, b, -(v + e), -(v - e)
    raise EngineValidationError([f"读数 {r.code or '?'} 的方向只能是 AB 或 BA"])


def build_edges(readings: Iterable[ReadingIn]) -> list[Edge]:
    edges: list[Edge] = []
    for r in readings:
        x, y, low, high = normalize_constraint(r)
        code = r.code
        # p[y] - p[x] <= high
        edges.append(Edge(x, y, high, code))
        # p[x] - p[y] <= -low
        edges.append(Edge(y, x, -low, code))
    return edges


def _number(
    row: dict[str, Any],
    key: str,
    label: str,
    errors: list[str],
    *,
    positive: bool = False,
    non_negative: bool = False,
) -> float | None:
    raw = row.get(key)
    if raw is None or (isinstance(raw, str) and raw.strip() == ""):
        errors.append(f"{label}缺少数值（{key}）")
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        errors.append(f"{label}的数值“{raw}”不是有效毫米数")
        return None
    if math.isnan(value) or math.isinf(value):
        errors.append(f"{label}的数值“{raw}”超出范围")
        return None
    if positive and value <= 0:
        errors.append(f"{label}的数值必须大于 0")
        return None
    if non_negative and value < 0:
        errors.append(f"{label}的数值不能为负")
        return None
    return value


def parse_readings(rows: list[dict[str, Any]]) -> list[ReadingIn]:
    """解析读数行；编号留空时按顺序自动分配 R001、R002…"""
    errors: list[str] = []
    readings: list[ReadingIn] = []
    seen_codes: set[str] = set()
    for i, row in enumerate(rows, start=1):
        label = f"第 {i} 行读数"
        code = str(row.get("code") or "").strip() or f"R{i:03d}"
        label = f"读数 {code}"
        if code in seen_codes:
            errors.append(f"读数编号 {code} 重复")
        seen_codes.add(code)

        a = str(row.get("point_a") or "").strip()
        b = str(row.get("point_b") or "").strip()
        if not a:
            errors.append(f"{label}：缺少点 A 编号")
        if not b:
            errors.append(f"{label}：缺少点 B 编号")
        if a and b and a == b:
            errors.append(f"{label}：点 A 与点 B 不能是同一点（{a}）")

        direction = str(row.get("direction") or "AB").strip().upper()
        if direction not in ("AB", "BA"):
            errors.append(f"{label}：方向必须是 A→B 或 B→A")

        value = _number(row, "value_mm", label, errors, positive=True)
        error = _number(row, "error_mm", label, errors, non_negative=True)
        if value is not None and error is not None and error > 1_000_000:
            errors.append(f"{label}：误差上限过大（{error} mm），请确认单位")

        if not errors or all(True for _ in ()):
            pass
        # 即使本行有数值问题也构造对象会在求解时再暴露；这里仅在关键字段齐全时加入。
        if a and b and direction in ("AB", "BA") and value is not None and error is not None:
            readings.append(
                ReadingIn(
                    code=code,
                    point_a=a,
                    point_b=b,
                    direction=direction,
                    value_mm=value,
                    error_mm=error,
                )
            )
    if errors:
        raise EngineValidationError(errors)
    if not readings:
        raise EngineValidationError(["至少需要录入一条读数"])
    return readings


def parse_boards(rows: list[dict[str, Any]]) -> list[BoardIn]:
    errors: list[str] = []
    boards: list[BoardIn] = []
    seen: set[str] = set()
    for i, row in enumerate(rows, start=1):
        board_no = str(row.get("board_no") or "").strip()
        label = f"第 {i} 行板"
        if not board_no:
            errors.append(f"第 {i} 行板缺少板号")
            continue
        label = f"板 {board_no}"
        if board_no in seen:
            errors.append(f"板号 {board_no} 在本单中重复")
        seen.add(board_no)

        start = str(row.get("start_point") or "").strip()
        end = str(row.get("end_point") or "").strip()
        if not start:
            errors.append(f"{label}：缺少起点编号")
        if not end:
            errors.append(f"{label}：缺少终点编号")
        if start and end and start == end:
            errors.append(f"{label}：起止点不能相同（{start}）")

        allowed = _number(
            row, "allowed_width_mm", label, errors, positive=True
        )
        if allowed is not None and allowed > 100_000:
            errors.append(f"{label}：允许区间宽度过大（{allowed} mm），请确认单位")

        if start and end and start != end and allowed is not None:
            boards.append(
                BoardIn(
                    board_no=board_no,
                    start_point=start,
                    end_point=end,
                    allowed_width_mm=allowed,
                )
            )
    if errors:
        raise EngineValidationError(errors)
    if not boards:
        raise EngineValidationError(["至少需要填写一块板的起止点与允许区间宽度"])
    return boards


def _node_index(readings: list[ReadingIn], boards: list[BoardIn]) -> tuple[list[str], dict[str, int]]:
    nodes: set[str] = set()
    for r in readings:
        nodes.add(r.point_a)
        nodes.add(r.point_b)
    for b in boards:
        nodes.add(b.start_point)
        nodes.add(b.end_point)
    ordered = sorted(nodes)
    return ordered, {name: i for i, name in enumerate(ordered)}


def find_negative_cycle(
    readings: list[ReadingIn],
) -> tuple[list[str], list[Edge], float] | None:
    """检测负环并抽取一个环。

    所有点初始距离 0，等价于增加一个向所有点连权 0 边的超级源，
    因此可以发现图中任意负环。返回 ``(读数编号列表, 环上边列表, 环权和)``。
    """
    edges = build_edges(readings)
    nodes = sorted({n for e in edges for n in (e.u, e.v)})
    idx = {n: i for i, n in enumerate(nodes)}
    n = len(nodes)

    dist = [0.0] * n
    pred_node = [-1] * n
    pred_edge: list[Edge | None] = [None] * n

    changed_on_nth = False
    for iteration in range(n):
        changed = False
        for e in edges:
            u, v = idx[e.u], idx[e.v]
            nd = dist[u] + e.weight
            if nd < dist[v] - 1e-12:
                dist[v] = nd
                pred_node[v] = u
                pred_edge[v] = e
                changed = True
        if not changed:
            return None  # 已收敛，不存在负环
        changed_on_nth = iteration == n - 1

    if not changed_on_nth:
        return None

    # 第 n 轮仍可松弛 => 存在负环。找一条仍能松弛的边作为入口。
    start = -1
    for e in edges:
        u, v = idx[e.u], idx[e.v]
        if dist[u] + e.weight < dist[v] - 1e-9:
            start = v
            break
    if start < 0:
        return None

    # 沿前驱链走 n 步，进入环上节点。
    x = start
    for _ in range(n):
        p = pred_node[x]
        if p < 0:
            return None
        x = p

    cycle_edges: list[Edge] = []
    cur = x
    for _ in range(n + 2):
        e = pred_edge[cur]
        p = pred_node[cur]
        if e is None or p < 0:
            return None
        cycle_edges.append(e)
        cur = p
        if cur == x:
            break
    else:
        return None

    total = sum(e.weight for e in cycle_edges)
    if total >= -EPS:
        return None

    codes: list[str] = []
    for e in cycle_edges:
        if e.code not in codes:
            codes.append(e.code)
    return codes, cycle_edges, total


def shortest_path_matrix(
    readings: list[ReadingIn], boards: list[BoardIn]
) -> tuple[list[str], list[list[float]]]:
    """Floyd-Warshall 求全源最短路上界矩阵（INF 表示不可达）。"""
    nodes, idx = _node_index(readings, boards)
    n = len(nodes)
    inf = math.inf
    dist: list[list[float]] = [[inf] * n for _ in range(n)]
    for i in range(n):
        dist[i][i] = 0.0
    for e in build_edges(readings):
        i, j = idx[e.u], idx[e.v]
        if e.weight < dist[i][j]:
            dist[i][j] = e.weight

    for k in range(n):
        dk = dist[k]
        for i in range(n):
            di = dist[i]
            dik = di[k]
            if dik == inf:
                continue
            for j in range(n):
                dkj = dk[j]
                if dkj == inf:
                    continue
                nd = dik + dkj
                if nd < di[j]:
                    di[j] = nd
    return nodes, dist


def _board_result(
    b: BoardIn,
    nodes: list[str],
    dist: list[list[float]],
) -> dict[str, Any]:
    idx = {name: i for i, name in enumerate(nodes)}
    si, ti = idx[b.start_point], idx[b.end_point]
    upper = dist[si][ti]  # p[end] - p[start] 的上界
    rev = dist[ti][si]    # p[start] - p[end] 的上界
    lower: float | None = None if rev == math.inf else -rev
    upper_v: float | None = None if upper == math.inf else upper

    base = {
        "board_no": b.board_no,
        "start_point": b.start_point,
        "end_point": b.end_point,
        "allowed_width_mm": mm3(b.allowed_width_mm),
    }

    if lower is None or upper_v is None:
        return {
            **base,
            "low_mm": None,
            "high_mm": None,
            "width_mm": None,
            "status": "unbounded",
            "reason": (
                f"起止点 {b.start_point}→{b.end_point} 之间没有完整的读数链，"
                "该板尺寸区间无界；请补测能把两点接入同一基准线约束网的读数。"
            ),
        }

    # 消除纯浮点误差导致的轻微倒挂。
    if lower > upper_v:
        mid = (lower + upper_v) / 2
        lower, upper_v = mid, mid
    width = max(0.0, upper_v - lower)

    low_r, high_r, width_r = mm3(lower), mm3(upper_v), mm3(width)
    allowed = b.allowed_width_mm
    if width > allowed + EPS:
        return {
            **base,
            "low_mm": low_r,
            "high_mm": high_r,
            "width_mm": width_r,
            "status": "too_wide",
            "reason": (
                f"推算区间过宽：整组读数共同给出的最窄区间宽 {width_r:.3f} mm，"
                f"超过允许宽度上限 {mm3(allowed):.3f} mm；请在关键段补测以收窄区间。"
            ),
        }
    return {
        **base,
        "low_mm": low_r,
        "high_mm": high_r,
        "width_mm": width_r,
        "status": "ok",
        "reason": "",
    }


def analyze(
    readings: list[ReadingIn], boards: list[BoardIn]
) -> dict[str, Any]:
    """对一组读数 + 各板起止点做完整校核，返回可直接序列化的结果字典。"""
    conflict = find_negative_cycle(readings)
    if conflict is not None:
        codes, cycle_edges, total = conflict
        return {
            "ok": False,
            "conflict": {
                "codes": codes,
                "cycle_weight_mm": mm3(total, 6),
                "edges": [
                    {
                        "code": e.code,
                        "from_point": e.u,
                        "to_point": e.v,
                        "weight_mm": mm3(e.weight, 6),
                    }
                    for e in cycle_edges
                ],
            },
            "boards": [
                {
                    "board_no": b.board_no,
                    "start_point": b.start_point,
                    "end_point": b.end_point,
                    "allowed_width_mm": mm3(b.allowed_width_mm),
                    "low_mm": None,
                    "high_mm": None,
                    "width_mm": None,
                    "status": "conflict",
                    "reason": "整组读数存在冲突，本笔整笔退回，暂不生成任何区间。",
                }
                for b in boards
            ],
        }

    nodes, dist = shortest_path_matrix(readings, boards)
    board_results = [_board_result(b, nodes, dist) for b in boards]
    ok = all(r["status"] == "ok" for r in board_results)
    return {"ok": ok, "conflict": None, "boards": board_results}


def parse_inputs(
    readings_rows: list[dict[str, Any]], boards_rows: list[dict[str, Any]]
) -> tuple[list[ReadingIn], list[BoardIn]]:
    """同时解析读数与板，汇总两段的全部校验错误后再抛出。"""
    errors: list[str] = []
    readings: list[ReadingIn] = []
    boards: list[BoardIn] = []
    try:
        readings = parse_readings(readings_rows)
    except EngineValidationError as exc:
        errors.extend(exc.errors)
    try:
        boards = parse_boards(boards_rows)
    except EngineValidationError as exc:
        errors.extend(exc.errors)
    if errors:
        raise EngineValidationError(errors)
    return readings, boards


def analyze_payload(
    readings_rows: list[dict[str, Any]], boards_rows: list[dict[str, Any]]
) -> dict[str, Any]:
    """HTTP 层入口：先解析校验，再求解。"""
    readings, boards = parse_inputs(readings_rows, boards_rows)
    return analyze(readings, boards)


def check_status_of(analysis: dict[str, Any]) -> str:
    """把 analyze 结果映射为版本校核状态：passed / conflict / issues。"""
    if analysis.get("conflict"):
        return "conflict"
    if analysis.get("ok"):
        return "passed"
    return "issues"
