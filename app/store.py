"""数据访问与业务写操作（SQLite）。

约定：
- 一个 ``sheet``（核尺单 / 基准线）有多个 ``sheet_versions``（版本）。
- 只有 ``status='published'`` 的版本是木工可见的“现行区间”来源；
  发布新版本时同单旧 published 版本置为 ``superseded``，数据全部保留。
- 领用单创建时把当时的合格区间固化为快照列，换版不影响原单查询。

并发约定（两个核尺页同时操作同一份草稿）：
- 保存 / 校核 / 发布同版本时先抢 ``version_locks`` 行级咨询锁，把写操作串行化；
  抢不到锁的请求快速失败（HTTP 423），提示量尺员重试，绝不排队后盲目写入。
- 每次保存令 ``row_revision`` 自增并清空校核报告：晚到的旧校核结论不能再挂到新稿。
- 发布在锁内复查版本状态与整份新稿：改稿先存入则必须重新校核整份新稿，
  发布先完成则迟到的保存/校核因状态已变而被拒绝（HTTP 409）。
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from datetime import datetime

from .engine import BoardIn, ReadingIn, analyze, check_status_of


class VersionConflictError(Exception):
    """版本状态 / 修订号已被其它请求推进，当前请求必须放弃并请用户重试。"""


class VersionLockedError(Exception):
    """同一草稿版本正被另一个保存 / 校核 / 发布占用。"""


#: 锁等待上限（秒）：超时返回 423，避免请求长时间挂起。
LOCK_WAIT_SECONDS = 8.0
#: 锁租约（秒）：超过该时长仍未释放视为持有者崩溃，由后来者清理。
LOCK_TTL_SECONDS = 60.0


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


@contextmanager
def version_lock(
    db: sqlite3.Connection,
    version_id: int,
    operation: str,
    *,
    wait_seconds: float = LOCK_WAIT_SECONDS,
):
    """对单个草稿版本加互斥咨询锁。

    锁是 ``version_locks`` 中的一行：插入成功即持锁。SQLite 同一时刻只允许一个
    写事务，因此插入在 busy_timeout 内等待；拿到后先提交，让其它连接立刻可见，
    随后的业务事务再显式 ``BEGIN IMMEDIATE`` 抢写锁。锁在退出时按 owner 删除。
    """
    token = uuid.uuid4().hex
    deadline = time.monotonic() + max(0.0, wait_seconds)
    acquired = False
    while True:
        try:
            db.execute(
                "INSERT INTO version_locks (version_id, owner_token, operation, acquired_at) "
                "VALUES (?,?,?,?)",
                (version_id, token, operation, now_str()),
            )
            db.commit()
            acquired = True
            break
        except sqlite3.IntegrityError:
            # 已有同版本锁：若为崩溃残留的过期锁则清理后重试。
            row = db.execute(
                "SELECT owner_token, operation, acquired_at FROM version_locks WHERE version_id=?",
                (version_id,),
            ).fetchone()
            if row is not None and _lock_is_stale(row["acquired_at"]):
                db.execute(
                    "DELETE FROM version_locks WHERE version_id=? AND owner_token=?",
                    (version_id, row["owner_token"]),
                )
                db.commit()
                continue
            if time.monotonic() >= deadline:
                held = row["operation"] if row is not None else "另一操作"
                label = {"save": "保存", "check": "校核", "publish": "发布"}.get(
                    held, held
                )
                raise VersionLockedError(
                    f"该草稿正在被另一页面{label}占用，请稍后重试；"
                    "为避免覆盖刚发布或刚校核的内容，本次操作未执行。"
                )
            time.sleep(0.1)
    try:
        yield token
    finally:
        if acquired:
            try:
                db.execute(
                    "DELETE FROM version_locks WHERE version_id=? AND owner_token=?",
                    (version_id, token),
                )
                db.commit()
            except sqlite3.Error:
                pass


def _lock_is_stale(acquired_at: str) -> bool:
    try:
        acquired_ts = datetime.strptime(acquired_at, "%Y-%m-%d %H:%M:%S").timestamp()
    except (TypeError, ValueError):
        return False
    return time.time() - acquired_ts > LOCK_TTL_SECONDS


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
    """基于该单最新版本复制出一个新草稿版本（读数/板原样复制，编号不变）。

    两个页面同时发起改单时可能撞 ``UNIQUE(sheet_id, version_no)``：
    在事务内重试，按最新版本号重新取号，避免 500。
    """
    for attempt in range(5):
        try:
            source = db.execute(
                "SELECT * FROM sheet_versions WHERE sheet_id=? "
                "ORDER BY version_no DESC LIMIT 1",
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

            for r in db.execute(
                "SELECT * FROM readings WHERE version_id=? ORDER BY seq,id", (source["id"],)
            ):
                db.execute(
                    "INSERT INTO readings (version_id, code, point_a, point_b, direction, "
                    "value_mm, error_mm, seq) VALUES (?,?,?,?,?,?,?,?)",
                    (new_vid, r["code"], r["point_a"], r["point_b"], r["direction"],
                     r["value_mm"], r["error_mm"], r["seq"]),
                )
            for b in db.execute(
                "SELECT * FROM boards WHERE version_id=? ORDER BY seq,id", (source["id"],)
            ):
                db.execute(
                    "INSERT INTO boards (version_id, board_no, start_point, end_point, "
                    "allowed_width_mm, seq) VALUES (?,?,?,?,?,?)",
                    (new_vid, b["board_no"], b["start_point"], b["end_point"],
                     b["allowed_width_mm"], b["seq"]),
                )
            db.commit()
            return new_vid
        except sqlite3.IntegrityError:
            # 并发改单撞版本号唯一约束：回滚后按最新版本号重试。
            db.rollback()
            if attempt == 4:
                raise
    raise RuntimeError("发起改单重试次数耗尽")  # pragma: no cover


def replace_version_rows(
    db: sqlite3.Connection,
    version_id: int,
    readings: list[ReadingIn],
    boards: list[BoardIn],
    *,
    commit: bool = True,
) -> None:
    """用解析后的完整行集合覆盖版本下的读数与板。

    ``commit=False`` 时不自行提交，由调用方把它和报告清理 / 修订号自增
    放进同一个事务，保证“改行 + 撤旧报告”原子生效。
    """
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
    if commit:
        db.commit()


def save_draft_rows(
    db: sqlite3.Connection,
    version_id: int,
    readings: list[ReadingIn],
    boards: list[BoardIn],
    *,
    wait_seconds: float = LOCK_WAIT_SECONDS,
) -> dict:
    """保存草稿读数 / 板信息（并发安全）。

    - 仅草稿可保存；版本若已发布/归档（例如另一页面刚发布成功），整笔拒绝；
    - 行内容覆盖与“撤下旧校核报告、修订号 +1”在同一事务内完成，
      晚到的旧校核结论从此无法再挂到新稿上。
    """
    with version_lock(db, version_id, "save", wait_seconds=wait_seconds):
        version = get_version(db, version_id)
        if version is None:
            raise VersionConflictError("版本不存在或已被删除")
        if version["status"] != "draft":
            raise VersionConflictError(
                f"v{version['version_no']} 已发布或已归档，迟到的保存已拒绝；"
                "请刷新页面查看现行版本，如需调整请发起改单。"
            )

        db.execute("BEGIN IMMEDIATE")
        try:
            replace_version_rows(db, version_id, readings, boards, commit=False)
            # 行内容已变：旧校核结论一并撤下，修订号自增，等待重新校核整份新稿。
            db.execute(
                "UPDATE sheet_versions SET report_json=NULL, check_status=NULL, "
                "checked_at=NULL, row_revision=row_revision+1 WHERE id=?",
                (version_id,),
            )
            db.commit()
        except Exception:
            db.rollback()
            raise

    saved = get_version(db, version_id)
    return {
        "version_id": version_id,
        "row_revision": saved["row_revision"],
        "saved_readings": len(readings),
        "saved_boards": len(boards),
    }


def check_draft(
    db: sqlite3.Connection,
    version_id: int,
    *,
    wait_seconds: float = LOCK_WAIT_SECONDS,
) -> dict:
    """对草稿当前落库的整份内容重新求解并落校核报告（并发安全）。

    校核只基于数据库行，不信任前端；保存会撤下报告并推进修订号，因此校核与
    保存交叠时二者被锁串行，且只对“校核当下”的整份内容出结论。
    """
    with version_lock(db, version_id, "check", wait_seconds=wait_seconds):
        version = get_version(db, version_id)
        if version is None:
            raise VersionConflictError("版本不存在或已被删除")
        if version["status"] != "draft":
            raise VersionConflictError(
                f"v{version['version_no']} 已发布或已归档，无需再校核；"
                "迟到的校核请求已拒绝。"
            )

        from .engine import analyze_payload

        rows = get_version_rows(db, version_id)
        analysis = analyze_payload(rows["readings"], rows["boards"])
        status = save_check_report(db, version_id, analysis)
        return {
            "ok": analysis["ok"],
            "check_status": status,
            "analysis": analysis,
            "row_revision": get_version(db, version_id)["row_revision"],
        }


def save_check_report(db: sqlite3.Connection, version_id: int, analysis: dict) -> str:
    status = check_status_of(analysis)
    db.execute(
        "UPDATE sheet_versions SET report_json=?, check_status=?, checked_at=? WHERE id=?",
        (json.dumps(analysis, ensure_ascii=False), status, now_str(), version_id),
    )
    db.commit()
    return status


def publish_version(
    db: sqlite3.Connection,
    version_id: int,
    *,
    wait_seconds: float = LOCK_WAIT_SECONDS,
) -> dict:
    """校核通过后发布（并发安全）：串行化 + 状态复查 + 整份新稿重新求解。

    - 与同版本的保存 / 校核抢同一把版本锁，拿到锁后再次确认仍是草稿：
      若已被另一请求发布/归档，拒绝本次请求（调用方转 409）。
    - 不信任任何前端结论，用数据库当前行重新求解；不通过则只落痕，绝不切换
      现行区间，木工此前查到的区间保持可用。
    - 切换现行指针、归档旧版本、写入合格区间结果在单事务内原子完成。
    """
    with version_lock(db, version_id, "publish", wait_seconds=wait_seconds):
        version = get_version(db, version_id)
        if version is None:
            raise VersionConflictError("版本不存在或已被删除")
        if version["status"] != "draft":
            raise VersionConflictError(
                f"v{version['version_no']} 已发布或已归档，重复 / 迟到的发布请求已拒绝。"
            )
        return _publish_version_locked(db, version_id, version)


def _publish_version_locked(
    db: sqlite3.Connection, version_id: int, version: sqlite3.Row
) -> dict:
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
        # 双保险：发布时对整份新稿重新求解，不通过绝不切换现行区间，
        # 只把最新结论落痕（可能是改稿后尚未重新校核的新稿）。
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
