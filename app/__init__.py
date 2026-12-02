"""木工核尺与领用单系统（Flask 应用包）。"""

from __future__ import annotations

import os

from flask import Flask

from .db import default_db_path, init_app, init_db


def create_app(db_path: str | None = None, seed: bool | None = None) -> Flask:
    """创建并配置 Flask 应用。

    :param db_path: SQLite 文件路径；默认取 ``NUCMDB_DB`` 或项目 ``data/`` 下。
    :param seed: 启动时是否写入演示数据；默认由环境变量 ``SEED_DEMO`` 决定（默认开）。
    """
    app = Flask(
        __name__,
        template_folder="templates",
        static_folder="static",
    )
    app.config["DB_PATH"] = db_path or os.environ.get("NUCMDB_DB") or default_db_path()
    app.config["JSON_AS_ASCII"] = False
    # flash 消息依赖签名 session；演示环境用固定开发密钥，生产可经环境变量覆盖。
    app.config["SECRET_KEY"] = os.environ.get(
        "FLASK_SECRET_KEY", "nucheng-hechi-demo-dev-secret-key"
    )
    if seed is None:
        seed = os.environ.get("SEED_DEMO", "1") == "1"

    # 首次启动自动建表 + 播种（seed_demo 自身幂等）。
    conn = init_db(app.config["DB_PATH"], seed=seed)
    conn.close()

    init_app(app)

    from .web import bp

    app.register_blueprint(bp)
    return app
