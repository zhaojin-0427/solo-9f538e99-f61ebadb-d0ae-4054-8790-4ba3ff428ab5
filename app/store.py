"""数据访问与业务写操作（SQLite）。

约定：
- 一个 ``sheet``（核尺单 / 基准线）有多个 ``sheet_versions``（版本）。
- 只有 ``status='published'`` 的版本是木工可见的“现行区间”来源；
  发布新版本时同单旧 published 版本置为 ``superseded``，数据全部保留。
- 领用单创建时把当时的合格区间固化为快照列，换版不影响原单查询。
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime

from .engine import BoardIn, ReadingIn, analyze, check_status_of, mm3


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------
# 查询
# ---------------------------------------------------------------------------

def list_sheets(db: sqlite3.Connection) -> list[sqlite3.Row]:
    return list(
        db.execute(
            """
            SELECT s.*,
                   (SELECT COUNT(*) FROM sheet_versions v WHERE v.sheet_id = s.id) AS version_count,
                   (SELECT v2.id FROM sheet_versions v2
                      WHERE v2.sheet_id = s.id
                      ORDER BY v2.version_no DESC LIMIT 1) AS latest_version_id,
                   (SELECT v3.version_no FROM sheet_versions v3
                      WHERE v3.sheet_id = s.id AND v3.status = 'published'
                      ORDER BY v3.version_no DESC LIMIT 1) AS current_version_no
            FROM sheets s
            ORDER BY s.id DESC
            """
        )
    )


def get_sheet(db: sqlite3.Connection, sheet_id: int) -> sqlite3.Row | None:
    return db.execute("SELECT * FROM sheets WHERE id=?", (sheet_id,)).fetchone()


def list_versions(db: sqlite3.Connection, sheet_id: int) -> list[sqlite3.Row]:
    return list(
        db.execute(
            "SELECT * FROM sheet_versions WHERE sheet_id=? ORDER BY version_no DESC",
            (sheet_id,),
        )
    )


def get_version(db: sqlite3.Connection, version_id: int) -> sqlite3.Row | None:
    return db.execute(
        f"""
        SELECT v.*, s.sheet_code, s.baseline_name, s.note AS sheet_note,
               s.current_version_id AS sheet_current_version_id
        FROM sheet_versions v
        JOIN sheets s ON s.id = v.sheet_id
        WHERE v.id=?
        """,
        (version_id,),
    ).fetchone()


def get_version_rows(db: sqlite3.Connection, version_id: int) -> dict[str, list[dict]]:
    readings = [
        dict(r)
        for r in db.execute(
            "SELECT * FROM readings WHERE version_id=? ORDER BY seq, id",
            (version_id,),
        )
    ]
    boards = [
        dict(r)
        for r in db.execute(
            "SELECT * FROM boards WHERE version_id=? ORDER BY seq, id",
            (version_id,),
        )
    ]
    return {"readings": readings, "boards": boards}


def get_report(version: sqlite3.Row | dict) -> dict | None:
    raw = version["report_json"] if not isinstance(version, dict) else version.get("report_json")
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return None


def current_result_for_board(
    db: sqlite3.Connection, board_no: str
) -> sqlite3.Row | None:
    """木工所见的当前合格区间：最新一个 published 版本中的该板结果。"""
    return db.execute(
        """
        SELECT br.*, v.version_no, v.id AS version_id, v.status AS version_status,
               s.id AS sheet_id, s.sheet_code, s.baseline_name,
               s.current_version_id AS sheet_current_version_id
        FROM board_results br
        JOIN sheet_versions v ON v.id = br.version_id
        JOIN sheets s ON s.id = v.sheet_id
        WHERE br.board_no = ? AND v.status = 'published' AND br.status = 'ok'
        ORDER BY br.published_at DESC, br.id DESC
        LIMIT 1
        """,
        (board_no.strip(),),
    ).fetchone()


def list_current_boards(db: sqlite3.Connection, q: str | None = None) -> list[sqlite3.Row]:
    """每个板号一行现行合格区间（同板号取最新发布）。"""
    sql = """
        SELECT br.*, v.version_no, v.id AS version_id,
               s.id AS sheet_id, s.sheet_code, s.baseline_name,
               (SELECT d.id FROM sheet_versions d
                  WHERE d.sheet_id = s.id AND d.status='draft'
                  ORDER BY d.version_no DESC LIMIT 1) AS draft_version_id,
               (SELECT d.version_no FROM sheet_versions d
                  WHERE d.sheet_id = s.id AND d.status='draft'
                  ORDER BY d.version_no DESC LIMIT 1) AS draft_version_no
        FROM board_results br
        JOIN sheet_versions v ON v.id = br.version_id
        JOIN sheets s ON s.id = v.sheet_id
        WHERE br.status='ok' AND v.status='published'
          AND br.id IN (
              SELECT br2.id FROM board_results br2
              JOIN sheet_versions v2 ON v2.id = br2.version_id
              WHERE br2.board_no = br.board_no AND v2.status='published'
              ORDER BY br2.published_at DESC, br2.id DESC
              LIMIT 1
          )
    """
    params: list = []
    if q:
        like = f"%{q.strip()}%"
        sql += """ AND (br.board_no LIKE ? OR s.sheet_code LIKE ? OR s.baseline_name LIKE ?) """
        params.extend([like, like, like])
    sql += " ORDER BY br.board_no ASC"
    return list(db.execute(sql, params))


def list_board_history(db: sqlite3.Connection, board_no: str) -> list[sqlite3.Row]:
    return list(
        db.execute(
            """
            SELECT br.*, v.version_no, v.status AS version_status,
                   v.published_at AS version_published_at,
                   s.sheet_code, s.baseline_name, s.id AS sheet_id
            FROM board_results br
            JOIN sheet_versions v ON v.id = br.version_id
            JOIN sheets s ON s.id = v.sheet_id
            WHERE br.board_no=? AND br.status='ok'
            ORDER BY br.published_at DESC, br.id DESC
            """,
            (board_no.strip(),),
        )
    )


def list_orders_for_board(db: sqlite3.Connection, board_no: str) -> list[sqlite3.Row]:
    return list(
        db.execute(
            "SELECT * FROM orders WHERE board_no=? ORDER BY id DESC",
            (board_no.strip(),),
        )
    )


def list_orders(db: sqlite3.Connection, q: str | None = None) -> list[sqlite3.Row]:
    sql = "SELECT * FROM orders"
    params: list = []
    if q:
        like = f"%{q.strip()}%"
        sql += " WHERE order_no LIKE ? OR board_no LIKE ? OR maker LIKE ?"
        params.extend([like, like, like])
    sql += " ORDER BY id DESC LIMIT 500"
    return list(db.execute(sql, params))


def get_order(db: sqlite3.Connection, order_id: int) -> sqlite3.Row | None:
    return db.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()


def get_order_by_no(db: sqlite3.Connection, order_no: str) -> sqlite3.Row | None:
    return db.execute("SELECT * FROM orders WHERE order_no=?", (order_no,)).fetchone()


def dashboard_stats(db: sqlite3.Connection) -> dict:
    return {
        "sheet_count": db.execute("SELECT COUNT(*) FROM sheets").fetchone()[0],
        "draft_count": db.execute(
            "SELECT COUNT(*) FROM sheet_versions WHERE status='draft'"
        ).fetchone()[0],
        "published_count": db.execute(
            "SELECT COUNT(*) FROM sheet_versions WHERE status='published'"
        ).fetchone()[0],
        "board_count": db.execute(
            "SELECT COUNT(DISTINCT board_no) FROM board_results WHERE status='ok'"
        ).fetchone()[0],
        "order_count": db.execute("SELECT COUNT(*) FROM orders").fetchone()[0],
        "conflict_count": db.execute(
            "SELECT COUNT(*) FROM sheet_versions WHERE check_status='conflict'"
        ).fetchone()[0],
    }


# ---------------------------------------------------------------------------
# 写操作
# ---------------------------------------------------------------------------

def create_sheet(
    db: sqlite3.Connection, sheet_code: str, baseline_name: str, note: str = ""
) -> tuple[int, int]:
    """新建核尺单并创建 v1 草稿，返回 (sheet_id, version_id)。"""
    cur = db.execute(
        "INSERT INTO sheets (sheet_code, baseline_name, note) VALUES (?,?,?)",
        (sheet_code.strip(), baseline_name.strip(), note.strip()),
    )
    sheet_id = cur.lastrowid
    cur = db.execute(
        "INSERT INTO sheet_versions (sheet_id, version_no, status, change_note) "
        "VALUES (?,1,'draft','建单录入')",
        (sheet_id,),
    )
    version_id = cur.lastrowid
    db.commit()
    return sheet_id, version_id


def create_revision(db: sqlite3.Connection, sheet_id: int) -> int:
    """基于该单最新版本复制出一个新草稿版本（读数/板原样复制，编号不变）。"""
    source = db.execute(
        "SELECT * FROM sheet_versions WHERE sheet_id=? ORDER BY version_no DESC LIMIT 1",
        (sheet_id,),
    ).fetchone()
    if source is None:
        raise ValueError("核尺单不存在")
    next_no = source["version_no"] + 1
    cur = db.execute(
        "INSERT INTO sheet_versions (sheet_id, version_no, status, change_note) "
        "VALUES (?,?, 'draft', ?)",
        (sheet_id, next_no, f"基于 v{source['version_no']} 发起改单"),
    )
    new_vid = cur.lastrowid

    for r in db.execute("SELECT * FROM readings WHERE version_id=? ORDER BY seq,id", (source["id"],)):
        db.execute(
            "INSERT INTO readings (version_id, code, point_a, point_b, direction, "
            "value_mm, error_mm, seq) VALUES (?,?,?,?,?,?,?,?)",
            (new_vid, r["code"], r["point_a"], r["point_b"], r["direction"],
             r["value_mm"], r["error_mm"], r["seq"]),
        )
    for b in db.execute("SELECT * FROM boards WHERE version_id=? ORDER BY seq,id", (source["id"],)):
        db.execute(
            "INSERT INTO boards (version_id, board_no, start_point, end_point, "
            "allowed_width_mm, seq) VALUES (?,?,?,?,?,?)",
            (new_vid, b["board_no"], b["start_point"], b["end_point"],
             b["allowed_width_mm"], b["seq"]),
        )
    db.commit()
    return new_vid


def replace_version_rows(
    db: sqlite3.Connection,
    version_id: int,
    readings: list[ReadingIn],
    boards: list[BoardIn],
) -> None:
    """用解析后的完整行集合覆盖版本下的读数与板。"""
    db.execute("DELETE FROM readings WHERE version_id=?", (version_id,))
    db.execute("DELETE FROM boards WHERE version_id=?", (version_id,))
    for seq, r in enumerate(readings):
        db.execute(
            "INSERT INTO readings (version_id, code, point_a, point_b, direction, "
            "value_mm, error_mm, seq) VALUES (?,?,?,?,?,?,?,?)",
            (version_id, r.code, r.point_a, r.point_b, r.direction,
             r.value_mm, r.error_mm, seq),
        )
    for seq, b in enumerate(boards):
        db.execute(
            "INSERT INTO boards (version_id, board_no, start_point, end_point, "
            "allowed_width_mm, seq) VALUES (?,?,?,?,?,?)",
            (version_id, b.board_no, b.start_point, b.end_point,
             b.allowed_width_mm, seq),
        )
    db.commit()


def save_check_report(db: sqlite3.Connection, version_id: int, analysis: dict) -> str:
    status = check_status_of(analysis)
    db.execute(
        "UPDATE sheet_versions SET report_json=?, check_status=?, checked_at=? WHERE id=?",
        (json.dumps(analysis, ensure_ascii=False), status, now_str(), version_id),
    )
    db.commit()
    return status


def publish_version(db: sqlite3.Connection, version_id: int) -> dict:
    """校核通过后发布：切换现行指针、归档旧版本、写入合格区间结果。

    调用方需保证 analysis 已经通过（无冲突且所有板 ok）。整个过程在一个事务里。
    """
    version = get_version(db, version_id)
    if version is None:
        raise ValueError("版本不存在")
    rows = get_version_rows(db, version_id)
    from .engine import parse_boards, parse_readings

    readings = parse_readings(
        [
            {
                "code": r["code"],
                "point_a": r["point_a"],
                "point_b": r["point_b"],
                "direction": r["direction"],
                "value_mm": r["value_mm"],
                "error_mm": r["error_mm"],
            }
            for r in rows["readings"]
        ]
    )
    boards = parse_boards(
        [
            {
                "board_no": b["board_no"],
                "start_point": b["start_point"],
                "end_point": b["end_point"],
                "allowed_width_mm": b["allowed_width_mm"],
            }
            for b in rows["boards"]
        ]
    )
    analysis = analyze(readings, boards)
    if not analysis["ok"]:
        # 双保险：发布时重新求解，不通过绝不切换现行区间。
        save_check_report(db, version_id, analysis)
        return {"published": False, "analysis": analysis}

    ts = now_str()
    try:
        db.execute("BEGIN IMMEDIATE")
        # 同单旧现行版本归档。
        db.execute(
            "UPDATE sheet_versions SET status='superseded' "
            "WHERE sheet_id=? AND status='published' AND id<>?",
            (version["sheet_id"], version_id),
        )
        db.execute(
            "UPDATE sheet_versions SET status='published', check_status='passed', "
            "report_json=?, checked_at=?, published_at=? WHERE id=?",
            (json.dumps(analysis, ensure_ascii=False), ts, ts, version_id),
        )

        result_ids: dict[str, int] = {}
        board_rows = {b["board_no"]: b for b in rows["boards"]}
        for br in analysis["boards"]:
            brow = board_rows[br["board_no"]]
            cur = db.execute(
                "INSERT INTO board_results (version_id, board_id, board_no, "
                "start_point, end_point, allowed_width_mm, low_mm, high_mm, "
                "width_mm, status, reason, published_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    version_id,
                    brow["id"],
                    br["board_no"],
                    br["start_point"],
                    br["end_point"],
                    br["allowed_width_mm"],
                    br["low_mm"],
                    br["high_mm"],
                    br["width_mm"],
                    "ok",
                    br.get("reason", ""),
                    ts,
                ),
            )
            result_ids[br["board_no"]] = cur.lastrowid

        db.execute(
            "UPDATE sheets SET current_version_id=? WHERE id=?",
            (version_id, version["sheet_id"]),
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    return {
        "published": True,
        "analysis": analysis,
        "result_ids": result_ids,
        "published_at": ts,
    }


def generate_order_no(db: sqlite3.Connection) -> str:
    prefix = "LY-" + datetime.now().strftime("%Y%m%d") + "-"
    row = db.execute(
        "SELECT order_no FROM orders WHERE order_no LIKE ? ORDER BY order_no DESC LIMIT 1",
        (prefix + "%",),
    ).fetchone()
    seq = 1
    if row:
        try:
            seq = int(row["order_no"].rsplit("-", 1)[-1]) + 1
        except ValueError:
            seq = 1
    return f"{prefix}{seq:03d}"


def create_order(
    db: sqlite3.Connection,
    board_no: str,
    qty: int,
    maker: str,
    note: str,
) -> sqlite3.Row:
    """只按木工所见的当前合格区间开单，并把区间固化为订单快照。"""
    current = current_result_for_board(db, board_no)
    if current is None:
        raise LookupError(f"板号 {board_no} 没有现行合格区间，不能开单")
    if not isinstance(qty, int) or qty <= 0:
        raise ValueError("数量必须是正整数")

    order_no = generate_order_no(db)
    cur = db.execute(
        """
        INSERT INTO orders (order_no, board_no, board_result_id, sheet_id, version_id,
                            version_no, snapshot_low_mm, snapshot_high_mm,
                            snapshot_width_mm, allowed_width_mm, start_point,
                            end_point, qty, maker, note)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
        """,
        (
            order_no,
            current["board_no"],
            current["id"],
            current["sheet_id"],
            current["version_id"],
            current["version_no"],
            current["low_mm"],
            current["high_mm"],
            current["width_mm"],
            current["allowed_width_mm"],
            current["start_point"],
            current["end_point"],
            qty,
            maker.strip(),
            note.strip(),
        ),
    )
    db.commit()
    return get_order(db, cur.lastrowid)  # type: ignore[return-value]
