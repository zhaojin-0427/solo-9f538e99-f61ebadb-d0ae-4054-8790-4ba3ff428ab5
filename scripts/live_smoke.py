#!/usr/bin/env python3
"""对运行中的演示服务做端到端 HTTP 冒烟（只用标准库）。

用法：python3 scripts/live_smoke.py [BASE_URL]
默认 BASE_URL=http://127.0.0.1:8000
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.parse
import urllib.request

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
FAILS: list[str] = []
CHECKS = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global CHECKS
    CHECKS += 1
    print(f"[{'PASS' if cond else 'FAIL'}] {name}" + (f" -- {detail}" if detail and not cond else ""))
    if not cond:
        FAILS.append(name)


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):  # noqa: D401
        return None


opener = urllib.request.build_opener(NoRedirect)


def request(method: str, path: str, data=None, json_body=None, form=None):
    url = BASE + path
    headers = {}
    body = None
    if json_body is not None:
        body = json.dumps(json_body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif form is not None:
        body = urllib.parse.urlencode(form).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        resp = opener.open(req, timeout=15)
        raw = resp.read().decode("utf-8")
        return resp.status, dict(resp.headers), raw
    except urllib.error.HTTPError as exc:
        return exc.code, dict(exc.headers), exc.read().decode("utf-8", "replace")


def j(raw: str):
    try:
        return json.loads(raw)
    except ValueError:
        return None


def create_sheet(code: str, name: str) -> int:
    status, headers, _ = request("POST", "/measure/sheets", form={
        "sheet_code": code, "baseline_name": name})
    check(f"建单 {code} 返回 302", status == 302, f"status={status}")
    loc = headers.get("Location") or headers.get("location") or ""
    return int(urllib.parse.parse_qs(urllib.parse.urlparse(loc).query)["version_id"][0])


def save(vid: int, readings, boards):
    status, _, raw = request("POST", f"/api/versions/{vid}/save",
                            json_body={"readings": readings, "boards": boards})
    data = j(raw)
    check(f"保存 v{vid} 行数据", status == 200 and data and data.get("ok"), raw[:200])


def main() -> int:
    status, _, raw = request("GET", "/api/health")
    check("健康检查", status == 200 and j(raw).get("ok") is True, raw[:120])

    # ---- 正常流程：建单 -> 保存 -> 试算 -> 校核 -> 发布 -> 开单 -> 改版 ----
    vid = create_sheet("SMOKE-OK-01", "冒烟测试基准线")
    readings = [
        {"code": "R1", "point_a": "A", "point_b": "B", "direction": "AB",
         "value_mm": 1000, "error_mm": 1},
        {"code": "R2", "point_a": "B", "point_b": "C", "direction": "AB",
         "value_mm": 2000, "error_mm": 1},
    ]
    boards = [{"board_no": "SMK-1", "start_point": "A", "end_point": "C",
               "allowed_width_mm": 10}]
    save(vid, readings, boards)

    status, _, raw = request("POST", "/api/preview",
                             json_body={"readings": readings, "boards": boards})
    prev = j(raw)
    check("实时试算合格且区间 [2998,3002]",
          status == 200 and prev["analysis"]["boards"][0]["low_mm"] == 2998.0
          and prev["analysis"]["boards"][0]["high_mm"] == 3002.0, raw[:200])

    status, _, raw = request("POST", f"/api/versions/{vid}/check", json_body={})
    chk = j(raw)
    check("提交校核 passed", status == 200 and chk.get("check_status") == "passed", raw[:200])

    status, _, raw = request("POST", f"/api/versions/{vid}/publish", json_body={})
    pub = j(raw)
    check("发布 v1 成功", status == 200 and pub and pub.get("ok") is True, raw[:200])

    status, _, raw = request("GET", "/api/boards/SMK-1/current")
    cur = j(raw)["board"]
    check("木工现行区间为 v1 [2998,3002]",
          cur["version_no"] == 1 and cur["low_mm"] == 2998.0 and cur["high_mm"] == 3002.0,
          raw[:200])
    check("现行结果含允许宽度列", cur.get("allowed_width_mm") == 10.0, str(cur.keys()))

    status, headers, _ = request("POST", "/orders", form={
        "board_no": "SMK-1", "qty": "2", "maker": "冒烟木工", "note": "live smoke"})
    check("开单返回 302", status == 302, f"status={status}")
    loc = headers.get("Location") or headers.get("location") or ""
    order_id = int(loc.rsplit("/", 1)[-1])
    status, _, raw = request("GET", f"/api/orders/{order_id}")
    order = j(raw)["order"]
    check("领用单快照 = 现行区间且版本 v1",
          order["snapshot_low_mm"] == 2998.0 and order["snapshot_high_mm"] == 3002.0
          and order["version_no"] == 1 and order["qty"] == 2, raw[:260])

    # 改单草稿期间，木工仍查 v1
    status, headers, _ = request("POST", f"/measure/versions/{vid}/revision")
    check("发起改单 302", status == 302, f"status={status}")
    vid2 = int((headers.get("Location") or "").split("version_id=")[-1])
    status, _, raw = request("GET", "/api/boards/SMK-1/current")
    check("改单草稿未发布时现行仍是 v1", j(raw)["board"]["version_no"] == 1, raw[:160])

    new_readings = [
        {"code": "R1", "point_a": "A", "point_b": "B", "direction": "AB",
         "value_mm": 1000, "error_mm": 0.2},
        {"code": "R2", "point_a": "B", "point_b": "C", "direction": "AB",
         "value_mm": 2005, "error_mm": 0.2},
    ]
    new_boards = [{"board_no": "SMK-1", "start_point": "A", "end_point": "C",
                   "allowed_width_mm": 2}]
    save(vid2, new_readings, new_boards)
    status, _, raw = request("POST", f"/api/versions/{vid2}/publish", json_body={})
    check("发布 v2 成功", status == 200 and j(raw).get("ok") is True, raw[:200])

    status, _, raw = request("GET", "/api/boards/SMK-1/current")
    cur2 = j(raw)["board"]
    check("换版后现行 v2 [3004.6,3005.4]",
          cur2["version_no"] == 2 and cur2["low_mm"] == 3004.6 and cur2["high_mm"] == 3005.4,
          raw[:200])
    status, _, raw = request("GET", f"/api/orders/{order_id}")
    old = j(raw)["order"]
    check("旧领用单原尺寸快照保持 v1 不变",
          old["version_no"] == 1 and old["snapshot_low_mm"] == 2998.0
          and old["snapshot_high_mm"] == 3002.0, raw[:260])

    status, _, page = request("GET", f"/orders/{order_id}")
    check("订单详情页提示已换版且含原尺寸",
          status == 200 and "已换版" in page and "2998.000 ~ 3002.000" in page, "")
    status, _, page = request("GET", "/wood/board/SMK-1")
    check("板号历史页含 v1/v2", status == 200 and "v1" in page and "v2" in page, "")

    # ---- 冲突流程：整笔退回，不能发布、不能开单 ----
    cvid = create_sheet("SMOKE-CONF-01", "冒烟冲突线")
    conf_readings = [
        {"code": "R01", "point_a": "A", "point_b": "B", "direction": "AB",
         "value_mm": 1000, "error_mm": 1},
        {"code": "R02", "point_a": "B", "point_b": "C", "direction": "AB",
         "value_mm": 500, "error_mm": 1},
        {"code": "R03", "point_a": "A", "point_b": "C", "direction": "AB",
         "value_mm": 1400, "error_mm": 1},
    ]
    conf_boards = [{"board_no": "SMK-C", "start_point": "A", "end_point": "C",
                    "allowed_width_mm": 10}]
    save(cvid, conf_readings, conf_boards)
    status, _, raw = request("POST", f"/api/versions/{cvid}/check", json_body={})
    cchk = j(raw)
    check("冲突校核列出 R01/R02/R03",
          cchk.get("check_status") == "conflict"
          and set(cchk["analysis"]["conflict"]["codes"]) == {"R01", "R02", "R03"},
          raw[:260])
    status, _, raw = request("POST", f"/api/versions/{cvid}/publish", json_body={})
    check("冲突发布被拒 409", status == 409 and j(raw).get("check_status") == "conflict",
          f"status={status}")
    status, _, _ = request("GET", "/api/boards/SMK-C/current")
    check("冲突板无现行区间 404", status == 404, f"status={status}")
    status, _, _ = request("POST", "/orders", form={
        "board_no": "SMK-C", "qty": "1", "maker": "", "note": ""})
    check("冲突板开单被拒 400", status == 400, f"status={status}")

    # ---- 无界 / 过宽 ----
    wvid = create_sheet("SMOKE-WIDE-01", "冒烟补测线")
    wide_readings = [
        {"code": "R1", "point_a": "A", "point_b": "B", "direction": "AB",
         "value_mm": 1200, "error_mm": 0.5},
        {"code": "R2", "point_a": "C", "point_b": "D", "direction": "AB",
         "value_mm": 600, "error_mm": 50},
    ]
    wide_boards = [
        {"board_no": "SMK-U", "start_point": "A", "end_point": "D", "allowed_width_mm": 20},
        {"board_no": "SMK-W", "start_point": "C", "end_point": "D", "allowed_width_mm": 10},
    ]
    save(wvid, wide_readings, wide_boards)
    status, _, raw = request("POST", f"/api/versions/{wvid}/publish", json_body={})
    wpub = j(raw)
    statuses = {b["board_no"]: b["status"] for b in (wpub or {}).get("analysis", {}).get("boards", [])}
    check("无界/过宽发布被拒 422 且状态正确",
          status == 422 and statuses == {"SMK-U": "unbounded", "SMK-W": "too_wide"},
          f"status={status} {statuses}")

    # ---- 并发交叠：发布先完成后，迟到的保存 / 校核必须退回，现行区间不消失 ----
    rvid = create_sheet("SMOKE-RACE-01", "冒烟并发线")
    save(rvid, readings, boards)
    status, _, raw = request("POST", f"/api/versions/{rvid}/publish", json_body={})
    check("并发线 v1 发布成功", status == 200 and j(raw).get("ok") is True, raw[:200])

    status, _, raw = request(
        "POST", f"/api/versions/{rvid}/save",
        json_body={"readings": new_readings, "boards": new_boards})
    check("发布后迟到保存被拒 409",
          status == 409 and j(raw).get("error_code") == "version_conflict", raw[:200])
    status, _, raw = request("POST", f"/api/versions/{rvid}/check", json_body={})
    check("发布后迟到校核被拒 409",
          status == 409 and j(raw).get("error_code") == "version_conflict", raw[:200])

    status, _, raw = request("GET", "/api/boards/SMK-1/current")
    cur_kept = j(raw)["board"]
    check("刚发布区间仍可查（未被迟到保存破坏）",
          cur_kept["version_no"] == 1 and cur_kept["low_mm"] == 2998.0
          and cur_kept["high_mm"] == 3002.0, raw[:200])

    # 改稿必须走改单：新草稿保存会撤下旧报告，发布按整份新稿重新校核。
    status, headers, _ = request("POST", f"/measure/versions/{rvid}/revision")
    rvid2 = int((headers.get("Location") or "").split("version_id=")[-1])
    status, _, raw = request(
        "POST", f"/api/versions/{rvid2}/save",
        json_body={"readings": new_readings, "boards": new_boards})
    sdata = j(raw)
    check("改稿保存成功并返回修订号",
          status == 200 and sdata.get("ok") and sdata.get("row_revision") == 1, raw[:200])
    status, _, raw = request("POST", f"/api/versions/{rvid2}/check", json_body={})
    cdata = j(raw)
    check("改稿后重新校核整份新稿（区间切到 3005 中心）",
          status == 200 and cdata.get("check_status") == "passed"
          and cdata["analysis"]["boards"][0]["high_mm"] == 3005.4, raw[:260])
    status, _, raw = request("POST", f"/api/versions/{rvid2}/publish", json_body={})
    check("改单 v2 发布成功", status == 200 and j(raw).get("ok") is True, raw[:200])
    status, _, raw = request("GET", "/api/boards/SMK-1/current")
    check("发布后查尺切到 v2", j(raw)["board"]["version_no"] == 2, raw[:160])
    # 改单发布失败时木工仍查上一版（过宽稿 -> 422，现行不动）。
    fvid = create_sheet("SMOKE-FAIL-01", "冒烟发布失败线")
    save(fvid, readings, boards)
    request("POST", f"/api/versions/{fvid}/publish", json_body={})
    status, headers, _ = request("POST", f"/measure/versions/{fvid}/revision")
    fvid2 = int((headers.get("Location") or "").split("version_id=")[-1])
    save(fvid2, wide_readings, wide_boards)
    status, _, _ = request("POST", f"/api/versions/{fvid2}/publish", json_body={})
    check("改单发布失败返回 422", status == 422, f"status={status}")
    status, _, raw = request("GET", "/api/boards/SMK-1/current")
    check("发布失败后木工仍查现行 v1",
          j(raw)["board"]["version_no"] == 1 and j(raw)["board"]["high_mm"] == 3002.0,
          raw[:200])

    print(f"\n{CHECKS - len(FAILS)}/{CHECKS} 项冒烟检查通过")
    if FAILS:
        print("失败项:", ", ".join(FAILS))
        return 1
    print("LIVE SMOKE ALL PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
