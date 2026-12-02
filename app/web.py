"""HTTP 路由：核尺页（量尺员）、木工查尺、领用单。"""

from __future__ import annotations

import json
import sqlite3

from flask import (
    Blueprint,
    current_app,
    flash,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)

from .db import get_db
from .engine import (
    EngineValidationError,
    analyze_payload,
    parse_inputs,
)
from .store import (
    VersionConflictError,
    VersionLockedError,
    create_order,
    create_revision,
    create_sheet,
    dashboard_stats,
    get_order,
    get_order_by_no,
    get_report,
    get_sheet,
    get_version,
    get_version_rows,
    list_board_history,
    list_current_boards,
    list_orders,
    list_orders_for_board,
    list_sheets,
    list_versions,
    publish_version,
    check_draft,
    save_draft_rows,
    current_result_for_board,
)

bp = Blueprint("web", __name__)


# ---------------------------------------------------------------------------
# 健康检查 / 首页
# ---------------------------------------------------------------------------

@bp.get("/api/health")
def api_health():
    return jsonify(ok=True, service="nucheng-hechi", version="1.0.0")


@bp.get("/")
def index():
    db = get_db()
    return render_template(
        "index.html",
        stats=dashboard_stats(db),
        sheets=list_sheets(db)[:8],
        recent_orders=list_orders(db)[:8],
    )


# ---------------------------------------------------------------------------
# 核尺页（量尺员）
# ---------------------------------------------------------------------------

@bp.get("/measure")
def measure():
    db = get_db()
    sheets = list_sheets(db)

    selected = None
    version_id = request.args.get("version_id", type=int)
    if version_id:
        selected = get_version(db, version_id)
    if selected is None and sheets:
        selected = get_version(db, sheets[0]["latest_version_id"])

    sheet = get_sheet(db, selected["sheet_id"]) if selected else None
    versions = list_versions(db, selected["sheet_id"]) if selected else []
    rows = (
        get_version_rows(db, selected["id"])
        if selected
        else {"readings": [], "boards": []}
    )
    report = get_report(selected) if selected else None

    return render_template(
        "measure.html",
        sheets=sheets,
        selected=selected,
        sheet=sheet,
        versions=versions,
        rows=rows,
        report=report,
        initial_report=(
            json.dumps(report, ensure_ascii=False) if report is not None else None
        ),
    )


@bp.post("/measure/sheets")
def measure_create_sheet():
    sheet_code = request.form.get("sheet_code", "").strip()
    baseline_name = request.form.get("baseline_name", "").strip()
    note = request.form.get("note", "").strip()
    if not sheet_code or not baseline_name:
        flash("核尺单号和基准线名称都不能为空。", "error")
        return redirect(url_for("web.measure"))

    db = get_db()
    try:
        _sid, vid = create_sheet(db, sheet_code, baseline_name, note)
    except sqlite3.IntegrityError:
        flash(f"核尺单号 {sheet_code} 已存在，请换一个编号。", "error")
        return redirect(url_for("web.measure"))
    flash(f"核尺单 {sheet_code} 已创建（v1 草稿），请录入读数与板。", "ok")
    return redirect(url_for("web.measure", version_id=vid))


@bp.post("/measure/versions/<int:vid>/revision")
def measure_create_revision(vid: int):
    db = get_db()
    version = get_version(db, vid)
    if version is None:
        return _render_not_found("版本不存在")
    new_vid = create_revision(db, version["sheet_id"])
    new_version = get_version(db, new_vid)
    flash(
        f"已基于 v{version['version_no']} 复制出 v{new_version['version_no']} "
        "改单草稿；校核发布前，木工仍查现行区间。",
        "ok",
    )
    return redirect(url_for("web.measure", version_id=new_vid))


@bp.post("/api/preview")
def api_preview():
    """不落库的实时试算。"""
    payload = request.get_json(silent=True) or {}
    try:
        analysis = analyze_payload(
            payload.get("readings") or [], payload.get("boards") or []
        )
    except EngineValidationError as exc:
        return jsonify(ok=False, errors=exc.errors), 400
    return jsonify(ok=True, analysis=analysis)


@bp.post("/api/versions/<int:vid>/save")
def api_save_version(vid: int):
    db = get_db()
    version = get_version(db, vid)
    if version is None:
        return jsonify(ok=False, error="版本不存在"), 404
    if version["status"] != "draft":
        return (
            jsonify(
                ok=False,
                error="已发布或已归档版本为只读，请先发起改单",
                error_code="version_conflict",
            ),
            409,
        )

    payload = request.get_json(silent=True) or {}
    try:
        readings, boards = parse_inputs(
            payload.get("readings") or [], payload.get("boards") or []
        )
    except EngineValidationError as exc:
        return jsonify(ok=False, errors=exc.errors), 400

    try:
        saved = save_draft_rows(db, vid, readings, boards)
    except VersionLockedError as exc:
        # 另一页面正在校核/发布/保存：不排队盲写，提示量尺员重试。
        return jsonify(ok=False, error=str(exc), error_code="version_locked"), 423
    except VersionConflictError as exc:
        # 典型：另一页面已发布成功，迟到的保存必须退回。
        return jsonify(ok=False, error=str(exc), error_code="version_conflict"), 409
    return jsonify(ok=True, **saved)


@bp.post("/api/versions/<int:vid>/check")
def api_check_version(vid: int):
    db = get_db()
    version = get_version(db, vid)
    if version is None:
        return jsonify(ok=False, error="版本不存在"), 404
    if version["status"] != "draft":
        return (
            jsonify(
                ok=False,
                error="已发布或已归档版本无需校核，迟到的校核请求已拒绝",
                error_code="version_conflict",
            ),
            409,
        )

    try:
        result = check_draft(db, vid)
    except VersionLockedError as exc:
        return jsonify(ok=False, error=str(exc), error_code="version_locked"), 423
    except VersionConflictError as exc:
        return jsonify(ok=False, error=str(exc), error_code="version_conflict"), 409
    except EngineValidationError as exc:
        return jsonify(ok=False, errors=exc.errors), 400
    return jsonify(result)


@bp.post("/api/versions/<int:vid>/publish")
def api_publish_version(vid: int):
    db = get_db()
    version = get_version(db, vid)
    if version is None:
        return jsonify(ok=False, error="版本不存在"), 404
    if version["status"] != "draft":
        return (
            jsonify(
                ok=False,
                error="只有草稿版本可以发布",
                error_code="version_conflict",
            ),
            409,
        )

    try:
        result = publish_version(db, vid)
    except VersionLockedError as exc:
        # 另一页面的保存/校核正在进行：本次发布未执行，提示重试。
        return jsonify(ok=False, error=str(exc), error_code="version_locked"), 423
    except VersionConflictError as exc:
        # 并发下已被另一请求发布/归档。
        return jsonify(ok=False, error=str(exc), error_code="version_conflict"), 409

    if not result["published"]:
        analysis = result["analysis"]
        if analysis.get("conflict"):
            return (
                jsonify(
                    ok=False,
                    check_status="conflict",
                    error="读数冲突：以下编号无法同时成立，整笔退回",
                    analysis=analysis,
                ),
                409,
            )
        return (
            jsonify(
                ok=False,
                check_status="issues",
                error="存在无界或过宽的板，请补测后再发布（改稿需重新校核整份新稿）",
                analysis=analysis,
            ),
            422,
        )

    current_app.logger.info("版本 v%s (id=%s) 发布成功", version["version_no"], vid)
    return jsonify(
        ok=True,
        published=True,
        version_id=vid,
        published_at=result["published_at"],
        analysis=result["analysis"],
    )


# ---------------------------------------------------------------------------
# 木工查尺
# ---------------------------------------------------------------------------

@bp.get("/wood")
def wood():
    q = request.args.get("q", "").strip()
    boards = list_current_boards(get_db(), q or None)
    return render_template("wood.html", boards=boards, q=q)


@bp.get("/wood/board/<board_no>")
def wood_board(board_no: str):
    db = get_db()
    current = current_result_for_board(db, board_no)
    if current is None:
        return render_template(
            "board_detail.html",
            board_no=board_no,
            current=None,
            history=[],
            orders=[],
            drafts=[],
        ), 404
    drafts = list(
        db.execute(
            "SELECT * FROM sheet_versions WHERE sheet_id=? AND status='draft' "
            "ORDER BY version_no DESC",
            (current["sheet_id"],),
        )
    )
    return render_template(
        "board_detail.html",
        board_no=board_no,
        current=current,
        history=list_board_history(db, board_no),
        orders=list_orders_for_board(db, board_no),
        drafts=drafts,
    )


@bp.get("/api/boards/<board_no>/current")
def api_board_current(board_no: str):
    current = current_result_for_board(get_db(), board_no)
    if current is None:
        return jsonify(ok=False, error=f"板号 {board_no} 暂无现行合格区间"), 404
    return jsonify(ok=True, board=dict(current))


# ---------------------------------------------------------------------------
# 领用单
# ---------------------------------------------------------------------------

@bp.get("/orders")
def orders():
    q = request.args.get("q", "").strip()
    return render_template("orders.html", orders=list_orders(get_db(), q or None), q=q)


@bp.get("/orders/new")
def order_new():
    db = get_db()
    board_no = request.args.get("board_no", "").strip()
    current = current_result_for_board(db, board_no) if board_no else None
    return render_template(
        "order_new.html",
        boards=list_current_boards(db),
        board_no=board_no,
        current=current,
        form_error=None,
        form_qty="1",
        form_maker="",
        form_note="",
    )


@bp.post("/orders")
def order_create():
    db = get_db()
    board_no = request.form.get("board_no", "").strip()
    maker = request.form.get("maker", "").strip()
    note = request.form.get("note", "").strip()
    try:
        qty = int(request.form.get("qty", "1"))
    except (TypeError, ValueError):
        qty = 0

    try:
        order = create_order(db, board_no, qty, maker, note)
    except LookupError as exc:
        return _render_order_form_error(str(exc), board_no, qty, maker, note, 400)
    except ValueError as exc:
        return _render_order_form_error(str(exc), board_no, qty, maker, note, 400)

    order_no = order["order_no"]
    flash(f"领用单 {order_no} 已按木工所见的现行合格区间开具。", "ok")
    return redirect(url_for("web.order_detail", order_id=order["id"]))


def _render_order_form_error(
    message: str, board_no: str, qty: int, maker: str, note: str, status: int
):
    db = get_db()
    current = current_result_for_board(db, board_no) if board_no else None
    return render_template(
        "order_new.html",
        boards=list_current_boards(db),
        board_no=board_no,
        current=current,
        form_error=message,
        form_qty=str(qty) if qty else "",
        form_maker=maker,
        form_note=note,
    ), status


@bp.get("/orders/<int:order_id>")
def order_detail(order_id: int):
    db = get_db()
    order = get_order(db, order_id)
    if order is None:
        return _render_not_found("领用单不存在")
    current = current_result_for_board(db, order["board_no"])
    return render_template(
        "order_detail.html",
        order=order,
        current=current,
        same_snapshot=bool(current and current["id"] == order["board_result_id"]),
    )


@bp.get("/api/orders")
def api_orders():
    return jsonify(ok=True, orders=[dict(o) for o in list_orders(get_db())])


@bp.get("/api/orders/<int:order_id>")
def api_order_detail(order_id: int):
    order = get_order(get_db(), order_id)
    if order is None:
        return jsonify(ok=False, error="领用单不存在"), 404
    return jsonify(ok=True, order=dict(order))


# ---------------------------------------------------------------------------
# 错误页
# ---------------------------------------------------------------------------

def _render_not_found(message: str):
    if request.path.startswith("/api/"):
        return jsonify(ok=False, error=message), 404
    return render_template("error.html", code=404, message=message), 404


@bp.app_errorhandler(404)
def handle_404(_exc):
    if request.path.startswith("/api/"):
        return jsonify(ok=False, error="资源不存在"), 404
    return render_template("error.html", code=404, message="页面不存在"), 404


@bp.app_errorhandler(405)
def handle_405(_exc):
    if request.path.startswith("/api/"):
        return jsonify(ok=False, error="请求方法不允许"), 405
    return render_template("error.html", code=405, message="请求方法不允许"), 405


@bp.app_errorhandler(500)
def handle_500(exc):
    current_app.logger.exception("服务器错误: %s", exc)
    if request.path.startswith("/api/"):
        return jsonify(ok=False, error="服务器内部错误"), 500
    return render_template("error.html", code=500, message="服务器内部错误，请查看日志"), 500
