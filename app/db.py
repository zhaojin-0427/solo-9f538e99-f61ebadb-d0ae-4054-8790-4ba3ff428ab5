"""SQLite 连接与建表脚本。

所有业务数据（核尺单 / 版本 / 读数 / 板 / 合格区间结果 / 领用单）都落在
同一个 SQLite 文件中；容器内通过环境变量 ``NUCMDB_DB`` 指向挂载卷。
"""

from __future__ import annotations

import os
import sqlite3
from pathlib import Path

from flask import Flask, g

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS sheets (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    sheet_code         TEXT NOT NULL UNIQUE,
    baseline_name      TEXT NOT NULL,
    current_version_id INTEGER,
    note               TEXT NOT NULL DEFAULT '',
    created_at         TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS sheet_versions (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    sheet_id      INTEGER NOT NULL REFERENCES sheets(id) ON DELETE CASCADE,
    version_no    INTEGER NOT NULL,
    status        TEXT NOT NULL DEFAULT 'draft',
                  -- draft=录入/改单草稿；published=当前现行；superseded=已换版归档；rejected=退回留痕
    check_status  TEXT,
                  -- NULL=未校核；passed=校核通过；conflict=读数冲突整笔退回；issues=无界/过宽等待补测
    report_json   TEXT,
    checked_at    TEXT,
    change_note   TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL DEFAULT (datetime('now','localtime')),
    published_at  TEXT,
    UNIQUE (sheet_id, version_no)
);

CREATE TABLE IF NOT EXISTS readings (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    version_id  INTEGER NOT NULL REFERENCES sheet_versions(id) ON DELETE CASCADE,
    code        TEXT NOT NULL,
    point_a     TEXT NOT NULL,
    point_b     TEXT NOT NULL,
    direction   TEXT NOT NULL CHECK (direction IN ('AB','BA')),
    value_mm    REAL NOT NULL,
    error_mm    REAL NOT NULL,
    seq         INTEGER NOT NULL DEFAULT 0,
    UNIQUE (version_id, code)
);

CREATE TABLE IF NOT EXISTS boards (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    version_id         INTEGER NOT NULL REFERENCES sheet_versions(id) ON DELETE CASCADE,
    board_no           TEXT NOT NULL,
    start_point        TEXT NOT NULL,
    end_point          TEXT NOT NULL,
    allowed_width_mm   REAL NOT NULL,
    seq                INTEGER NOT NULL DEFAULT 0,
    UNIQUE (version_id, board_no)
);

CREATE TABLE IF NOT EXISTS board_results (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    version_id       INTEGER NOT NULL REFERENCES sheet_versions(id) ON DELETE CASCADE,
    board_id         INTEGER NOT NULL REFERENCES boards(id) ON DELETE CASCADE,
    board_no         TEXT NOT NULL,
    start_point      TEXT NOT NULL,
    end_point        TEXT NOT NULL,
    allowed_width_mm REAL,
    low_mm           REAL,
    high_mm          REAL,
    width_mm         REAL,
    status           TEXT NOT NULL,
                     -- ok / unbounded / too_wide / conflict
    reason           TEXT NOT NULL DEFAULT '',
    published_at     TEXT NOT NULL,
    created_at       TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS orders (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    order_no         TEXT NOT NULL UNIQUE,
    board_no         TEXT NOT NULL,
    board_result_id  INTEGER NOT NULL REFERENCES board_results(id),
    sheet_id         INTEGER REFERENCES sheets(id),
    version_id       INTEGER REFERENCES sheet_versions(id),
    version_no       INTEGER,
    snapshot_low_mm  REAL,
    snapshot_high_mm REAL,
    snapshot_width_mm REAL,
    allowed_width_mm REAL,
    start_point      TEXT NOT NULL DEFAULT '',
    end_point        TEXT NOT NULL DEFAULT '',
    qty              INTEGER NOT NULL DEFAULT 1 CHECK (qty > 0),
    maker            TEXT NOT NULL DEFAULT '',
    note             TEXT NOT NULL DEFAULT '',
    created_at       TEXT NOT NULL DEFAULT (datetime('now','localtime'))
);

CREATE TABLE IF NOT EXISTS meta (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_versions_sheet ON sheet_versions(sheet_id, version_no);
CREATE INDEX IF NOT EXISTS idx_readings_version ON readings(version_id, seq);
CREATE INDEX IF NOT EXISTS idx_boards_version ON boards(version_id, seq);
CREATE INDEX IF NOT EXISTS idx_results_board ON board_results(board_no, published_at);
CREATE INDEX IF NOT EXISTS idx_orders_board ON orders(board_no, created_at);
"""


def default_db_path() -> str:
    env_path = os.environ.get("NUCMDB_DB")
    if env_path:
        return env_path
    root = Path(__file__).resolve().parent.parent
    return str(root / "data" / "nucheng.db")


def connect(db_path: str) -> sqlite3.Connection:
    path = Path(db_path)
    if not path.parent.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    """对早期演示库做轻量列补齐（SQLite 不支持 IF NOT EXISTS 加列）。"""
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(board_results)")}
    if "allowed_width_mm" not in cols:
        conn.execute("ALTER TABLE board_results ADD COLUMN allowed_width_mm REAL")


def init_db(db_path: str, seed: bool = True) -> sqlite3.Connection:
    """建表并可选写入演示数据；返回一个独立连接（脚本 / 初始化用）。"""
    conn = connect(db_path)
    try:
        conn.executescript(SCHEMA)
        _migrate(conn)
        conn.commit()
        if seed:
            # 延迟导入，避免 engine/seed 循环依赖。
            from .seed import seed_demo

            seed_demo(conn)
        return conn
    except Exception:
        conn.close()
        raise


def init_app(app: Flask) -> None:
    app.config.setdefault("DB_PATH", default_db_path())

    @app.teardown_appcontext
    def _close_db(_exc: BaseException | None) -> None:
        db = g.pop("db", None)
        if db is not None:
            db.close()


def get_db() -> sqlite3.Connection:
    from flask import g, current_app

    if "db" not in g:
        g.db = connect(current_app.config["DB_PATH"])
    return g.db
