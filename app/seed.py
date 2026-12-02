"""演示数据播种。

通过引擎真实求解后写入校核报告与合格区间，保证页面上看到的数字与
``engine.analyze`` 的结果完全一致。数据场景：

1. HC-DEMO-01 健康主单：v1 已发布（木工现行），已有一张领用单快照 v1；
   v2 改单草稿已校核通过但尚未发布 —— 木工此时仍查 v1 区间。
2. HC-DEMO-02 冲突退回单：三条读数构成负环，报告列出冲突读数编号。
3. HC-DEMO-03 补测示例单：一块板读数链断开（无界），一块板误差过大（过宽）。

幂等：meta 中写入 ``seed_demo`` 标记；已有业务数据时也不会重复播种。
"""

from __future__ import annotations

import json
import sqlite3

from .engine import BoardIn, ReadingIn, analyze

SEED_KEY = "seed_demo"
SEED_VALUE = "v1-2026-12-02"


def _reading_inputs(rows: list[tuple]) -> list[ReadingIn]:
    return [
        ReadingIn(
            code=code,
            point_a=a,
            point_b=b,
            direction=direction,
            value_mm=value,
            error_mm=error,
        )
        for code, a, b, direction, value, error in rows
    ]


def _board_inputs(rows: list[tuple]) -> list[BoardIn]:
    return [
        BoardIn(board_no=no, start_point=s, end_point=e, allowed_width_mm=w)
        for no, s, e, w in rows
    ]


def _insert_readings(conn: sqlite3.Connection, vid: int, rows: list[tuple]) -> None:
    for seq, (code, a, b, direction, value, error) in enumerate(rows):
        conn.execute(
            "INSERT INTO readings (version_id, code, point_a, point_b, direction, "
            "value_mm, error_mm, seq) VALUES (?,?,?,?,?,?,?,?)",
            (vid, code, a, b, direction, value, error, seq),
        )


def _insert_boards(conn: sqlite3.Connection, vid: int, rows: list[tuple]) -> dict[str, int]:
    ids: dict[str, int] = {}
    for seq, (no, s, e, width) in enumerate(rows):
        cur = conn.execute(
            "INSERT INTO boards (version_id, board_no, start_point, end_point, "
            "allowed_width_mm, seq) VALUES (?,?,?,?,?,?)",
            (vid, no, s, e, width, seq),
        )
        ids[no] = cur.lastrowid
    return ids


def _add_version(
    conn: sqlite3.Connection,
    sheet_id: int,
    version_no: int,
    status: str,
    change_note: str,
    created_at: str,
) -> int:
    cur = conn.execute(
        "INSERT INTO sheet_versions (sheet_id, version_no, status, change_note, created_at) "
        "VALUES (?,?,?,?,?)",
        (sheet_id, version_no, status, change_note, created_at),
    )
    return cur.lastrowid


def _store_report(conn: sqlite3.Connection, vid: int, analysis: dict, checked_at: str) -> str:
    status = "conflict" if analysis.get("conflict") else ("passed" if analysis["ok"] else "issues")
    conn.execute(
        "UPDATE sheet_versions SET report_json=?, check_status=?, checked_at=? WHERE id=?",
        (json.dumps(analysis, ensure_ascii=False), status, checked_at, vid),
    )
    return status


def _insert_results(
    conn: sqlite3.Connection,
    vid: int,
    board_ids: dict[str, int],
    analysis: dict,
    published_at: str,
) -> dict[str, int]:
    result_ids: dict[str, int] = {}
    for br in analysis["boards"]:
        cur = conn.execute(
            "INSERT INTO board_results (version_id, board_id, board_no, start_point, "
            "end_point, allowed_width_mm, low_mm, high_mm, width_mm, status, reason, "
            "published_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                vid,
                board_ids[br["board_no"]],
                br["board_no"],
                br["start_point"],
                br["end_point"],
                br["allowed_width_mm"],
                br["low_mm"],
                br["high_mm"],
                br["width_mm"],
                br["status"],
                br.get("reason", ""),
                published_at,
            ),
        )
        result_ids[br["board_no"]] = cur.lastrowid
    return result_ids


def seed_demo(conn: sqlite3.Connection) -> bool:
    marker = conn.execute("SELECT value FROM meta WHERE key=?", (SEED_KEY,)).fetchone()
    if marker is not None:
        return False
    if conn.execute("SELECT COUNT(*) FROM sheets").fetchone()[0] > 0:
        conn.execute(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
            (SEED_KEY, "existing-data-skip"),
        )
        conn.commit()
        return False

    # ------------------------------------------------------------------ S1
    s1 = conn.execute(
        "INSERT INTO sheets (sheet_code, baseline_name, note, created_at) "
        "VALUES (?,?,?,?)",
        (
            "HC-DEMO-01",
            "一车间 · 1号下料基准线",
            "演示主单：现行 v1、改单草稿 v2、已领单 LY-20261201-001",
            "2026-12-01 08:10:00",
        ),
    )
    s1_id = s1.lastrowid

    v1 = _add_version(
        conn, s1_id, 1, "published", "首次建线校核并发布", "2026-12-01 08:15:00"
    )
    v1_readings = [
        ("R01", "A", "B", "AB", 1000.0, 0.5),
        ("R02", "B", "C", "AB", 2000.0, 0.5),
        ("R03", "C", "D", "AB", 1500.0, 1.0),
        ("R04", "D", "E", "AB", 800.0, 0.5),
        ("R05", "A", "C", "AB", 3001.0, 1.0),
        ("R06", "B", "D", "AB", 3500.0, 1.0),
    ]
    v1_boards = [
        ("B-101", "A", "C", 6.0),
        ("B-102", "B", "D", 8.0),
        ("B-103", "A", "E", 12.0),
    ]
    _insert_readings(conn, v1, v1_readings)
    v1_board_ids = _insert_boards(conn, v1, v1_boards)
    a1 = analyze(_reading_inputs(v1_readings), _board_inputs(v1_boards))
    assert a1["ok"], f"演示主单 v1 应全部合格: {json.dumps(a1, ensure_ascii=False)}"
    _store_report(conn, v1, a1, "2026-12-01 09:28:00")
    v1_published_at = "2026-12-01 09:30:00"
    r1_ids = _insert_results(conn, v1, v1_board_ids, a1, v1_published_at)
    conn.execute(
        "UPDATE sheet_versions SET published_at=? WHERE id=?", (v1_published_at, v1)
    )
    conn.execute(
        "UPDATE sheets SET current_version_id=? WHERE id=?", (v1, s1_id)
    )

    # 已领单：快照 v1 的 B-101 区间。
    b101 = next(b for b in a1["boards"] if b["board_no"] == "B-101")
    conn.execute(
        """
        INSERT INTO orders (order_no, board_no, board_result_id, sheet_id, version_id,
                            version_no, snapshot_low_mm, snapshot_high_mm,
                            snapshot_width_mm, allowed_width_mm, start_point,
                            end_point, qty, maker, note, created_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            "LY-20261201-001", "B-101", r1_ids["B-101"], s1_id, v1, 1,
            b101["low_mm"], b101["high_mm"], b101["width_mm"],
            b101["allowed_width_mm"], "A", "C", 2, "王木工",
            "客厅柜体侧板（演示领用单，换版后仍查原尺寸）",
            "2026-12-01 10:05:00",
        ),
    )

    # v2 改单草稿：修正 R05、收紧误差并补测 R07；已试算通过但尚未发布。
    v2 = _add_version(
        conn,
        s1_id,
        2,
        "draft",
        "复核 A-C 段读数并补测 C-E（改单校核中，未发布）",
        "2026-12-02 08:40:00",
    )
    v2_readings = [
        ("R01", "A", "B", "AB", 1000.0, 0.5),
        ("R02", "B", "C", "AB", 2000.0, 0.5),
        ("R03", "C", "D", "AB", 1500.0, 1.0),
        ("R04", "D", "E", "AB", 800.0, 0.5),
        ("R05", "A", "C", "AB", 3000.0, 0.5),
        ("R06", "B", "D", "AB", 3500.0, 1.0),
        ("R07", "C", "E", "AB", 2300.0, 0.5),
    ]
    v2_boards = [
        ("B-101", "A", "C", 4.0),
        ("B-102", "B", "D", 6.0),
        ("B-103", "A", "E", 10.0),
    ]
    _insert_readings(conn, v2, v2_readings)
    v2_board_ids = _insert_boards(conn, v2, v2_boards)
    a2 = analyze(_reading_inputs(v2_readings), _board_inputs(v2_boards))
    assert a2["ok"], f"演示改单 v2 应全部合格: {json.dumps(a2, ensure_ascii=False)}"
    _store_report(conn, v2, a2, "2026-12-02 08:52:00")

    # ------------------------------------------------------------------ S2
    s2 = conn.execute(
        "INSERT INTO sheets (sheet_code, baseline_name, note, created_at) "
        "VALUES (?,?,?,?)",
        (
            "HC-DEMO-02",
            "二车间 · 冲突退回示例线",
            "交叉复核读数互不相容，整笔退回并列出冲突编号",
            "2026-12-02 09:00:00",
        ),
    )
    s2_id = s2.lastrowid
    v2conf = _add_version(
        conn, s2_id, 1, "draft", "录入交叉复核读数后提交校核", "2026-12-02 09:00:00"
    )
    conf_readings = [
        ("R01", "A", "B", "AB", 1000.0, 1.0),
        ("R02", "B", "C", "AB", 500.0, 1.0),
        ("R03", "A", "C", "AB", 1400.0, 1.0),
        ("R04", "D", "E", "AB", 200.0, 0.5),
    ]
    conf_boards = [
        ("B-301", "A", "C", 10.0),
        ("B-302", "D", "E", 3.0),
    ]
    _insert_readings(conn, v2conf, conf_readings)
    _insert_boards(conn, v2conf, conf_boards)
    ac = analyze(_reading_inputs(conf_readings), _board_inputs(conf_boards))
    assert ac["conflict"] is not None, "冲突示例应检出负环"
    assert set(ac["conflict"]["codes"]) == {"R01", "R02", "R03"}, ac["conflict"]
    _store_report(conn, v2conf, ac, "2026-12-02 09:10:00")

    # ------------------------------------------------------------------ S3
    s3 = conn.execute(
        "INSERT INTO sheets (sheet_code, baseline_name, note, created_at) "
        "VALUES (?,?,?,?)",
        (
            "HC-DEMO-03",
            "三车间 · 补测提示示例线",
            "无界（读数链断开）与过宽（误差上限过大）两种补测提示",
            "2026-12-02 09:20:00",
        ),
    )
    s3_id = s3.lastrowid
    v3 = _add_version(
        conn, s3_id, 1, "draft", "首次录入，待补测", "2026-12-02 09:20:00"
    )
    wide_readings = [
        ("R01", "A", "B", "AB", 1200.0, 0.5),
        ("R02", "C", "D", "AB", 600.0, 50.0),
    ]
    wide_boards = [
        ("B-401", "A", "D", 20.0),   # 两个连通分量 -> 无界
        ("B-402", "C", "D", 10.0),   # 区间宽 100 > 10 -> 过宽
    ]
    _insert_readings(conn, v3, wide_readings)
    _insert_boards(conn, v3, wide_boards)
    aw = analyze(_reading_inputs(wide_readings), _board_inputs(wide_boards))
    statuses = {b["board_no"]: b["status"] for b in aw["boards"]}
    assert statuses == {"B-401": "unbounded", "B-402": "too_wide"}, statuses
    _store_report(conn, v3, aw, "2026-12-02 09:25:00")

    conn.execute(
        "INSERT INTO meta (key, value) VALUES (?, ?)", (SEED_KEY, SEED_VALUE)
    )
    conn.commit()
    return True


def main() -> None:
    from .db import default_db_path, init_db

    path = default_db_path()
    conn = init_db(path, seed=True)
    conn.close()
    print(f"demo database ready at {path}")


if __name__ == "__main__":
    main()
