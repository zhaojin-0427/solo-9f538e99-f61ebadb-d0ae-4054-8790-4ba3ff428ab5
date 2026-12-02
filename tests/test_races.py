"""并发与版本一致性回归测试。

覆盖修复要点：
- 发布先完成时，迟到的保存 / 校核被拒绝（409），刚发布的现行区间不消失；
- 同版本保存 / 校核 / 发布互斥，占用中的请求快速 423，提示重试而非排队盲写；
- 改稿保存原子撤下旧校核报告并推进 row_revision，旧结论不能挂到新稿；
- 发布始终用数据库当前行重新校核整份新稿，不信任旧报告；
- 发布校核期间 / 发布失败后，木工仍能查上一版现行合格区间（WAL 读不阻塞写）；
- 整份草稿发布成功后查尺与新开领用单才切新版，已领单保留开单时快照。
"""
from __future__ import annotations

import os
import tempfile
import threading
import unittest

from app import create_app, store
from app.db import connect
from app.engine import parse_boards, parse_readings
from app.store import VersionLockedError

GOOD_READINGS = [
    {"code": "R1", "point_a": "A", "point_b": "B", "direction": "AB",
     "value_mm": 1000, "error_mm": 1},
    {"code": "R2", "point_a": "B", "point_b": "C", "direction": "AB",
     "value_mm": 2000, "error_mm": 1},
]
GOOD_BOARDS = [{"board_no": "T-1", "start_point": "A", "end_point": "C",
                "allowed_width_mm": 10}]

# 改稿：收紧误差、改变中心（新区间中心 3005，半宽 0.4）。
NEW_READINGS = [
    {"code": "R1", "point_a": "A", "point_b": "B", "direction": "AB",
     "value_mm": 1000, "error_mm": 0.2},
    {"code": "R2", "point_a": "B", "point_b": "C", "direction": "AB",
     "value_mm": 2005, "error_mm": 0.2},
]
NEW_BOARDS = [{"board_no": "T-1", "start_point": "A", "end_point": "C",
               "allowed_width_mm": 2}]

# 过宽稿：误差 50 -> 区间宽 100，远超允许宽度 10。
WIDE_READINGS = [
    {"code": "R1", "point_a": "A", "point_b": "B", "direction": "AB",
     "value_mm": 1000, "error_mm": 50},
    {"code": "R2", "point_a": "B", "point_b": "C", "direction": "AB",
     "value_mm": 2000, "error_mm": 50},
]


class ConcurrencyTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "race.db")
        self.app = create_app(db_path=self.db_path, seed=False)
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def create_sheet(self, code="HC-RACE-01") -> int:
        resp = self.client.post(
            "/measure/sheets",
            data={"sheet_code": code, "baseline_name": "并发测试线"},
            follow_redirects=False,
        )
        self.assertEqual(resp.status_code, 302)
        return int(resp.headers["Location"].split("version_id=")[-1])

    def save(self, vid, readings, boards):
        return self.client.post(
            f"/api/versions/{vid}/save", json={"readings": readings, "boards": boards}
        )

    def check(self, vid):
        return self.client.post(f"/api/versions/{vid}/check", json={})

    def publish(self, vid):
        return self.client.post(f"/api/versions/{vid}/publish", json={})

    def publish_good_v1(self, code="HC-RACE-01") -> int:
        vid = self.create_sheet(code)
        self.assertEqual(self.save(vid, GOOD_READINGS, GOOD_BOARDS).status_code, 200)
        resp = self.publish(vid)
        self.assertEqual(resp.status_code, 200, resp.get_data(as_text=True))
        return vid


class SavePublishOverlapTests(ConcurrencyTestBase):
    def test_late_save_after_publish_is_rejected_and_interval_survives(self):
        vid = self.publish_good_v1()
        # 发布已提交，另一核尺页早先发出、晚到的保存此刻才到达。
        resp = self.save(vid, NEW_READINGS, NEW_BOARDS)
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.get_json()["error_code"], "version_conflict")

        # 已发布版本的读数 / 板结果原封不动，木工仍能查到刚发布的区间。
        cur = self.client.get("/api/boards/T-1/current").get_json()["board"]
        self.assertEqual(cur["version_no"], 1)
        self.assertEqual((cur["low_mm"], cur["high_mm"]), (2998.0, 3002.0))
        conn = connect(self.db_path)
        self.assertEqual(
            conn.execute(
                "SELECT value_mm FROM readings WHERE version_id=? AND code='R2'", (vid,)
            ).fetchone()[0],
            2000.0,
        )
        self.assertEqual(
            conn.execute(
                "SELECT COUNT(*) FROM board_results WHERE version_id=?", (vid,)
            ).fetchone()[0],
            1,
        )
        conn.close()

    def test_late_check_after_publish_is_rejected(self):
        vid = self.publish_good_v1()
        resp = self.check(vid)
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.get_json()["error_code"], "version_conflict")

    def test_publish_while_version_locked_returns_423(self):
        vid = self.create_sheet()
        self.assertEqual(self.save(vid, GOOD_READINGS, GOOD_BOARDS).status_code, 200)

        entered = threading.Event()
        release = threading.Event()

        def hold_lock():
            db = connect(self.db_path)
            try:
                with store.version_lock(db, vid, "save"):
                    entered.set()
                    release.wait(5)
            finally:
                db.close()

        t = threading.Thread(target=hold_lock)
        t.start()
        entered.wait(2)
        try:
            # 不排队盲写：短等待后快速得到 VersionLockedError（HTTP 层映射为 423）。
            db = connect(self.db_path)
            with self.assertRaises(VersionLockedError):
                store.publish_version(db, vid, wait_seconds=0.3)
            with self.assertRaises(VersionLockedError):
                store.save_draft_rows(
                    db,
                    vid,
                    parse_readings(NEW_READINGS),
                    parse_boards(NEW_BOARDS),
                    wait_seconds=0.3,
                )
            with self.assertRaises(VersionLockedError):
                store.check_draft(db, vid, wait_seconds=0.3)
            db.close()

            # HTTP 层同样返回 423 与可操作提示。
            resp = self.client.post(f"/api/versions/{vid}/publish", json={})
            self.assertEqual(resp.status_code, 423)
            self.assertEqual(resp.get_json()["error_code"], "version_locked")
        finally:
            release.set()
            t.join()

        # 锁释放后发布成功。
        ok = self.publish(vid)
        self.assertEqual(ok.status_code, 200, ok.get_data(as_text=True))

    def test_concurrent_saves_serialize_without_corruption(self):
        vid = self.create_sheet()
        successes = []
        lock_errors = []
        barrier = threading.Barrier(4)

        def worker(idx):
            db = connect(self.db_path)
            barrier.wait()
            try:
                for _ in range(5):
                    try:
                        info = store.save_draft_rows(
                            db,
                            vid,
                            parse_readings(GOOD_READINGS),
                            parse_boards(GOOD_BOARDS),
                            wait_seconds=2.0,
                        )
                        successes.append(info["row_revision"])
                    except VersionLockedError:
                        lock_errors.append(idx)
            finally:
                db.close()

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        conn = connect(self.db_path)
        rev = conn.execute(
            "SELECT row_revision FROM sheet_versions WHERE id=?", (vid,)
        ).fetchone()[0]
        reading_count = conn.execute(
            "SELECT COUNT(*) FROM readings WHERE version_id=?", (vid,)
        ).fetchone()[0]
        board_count = conn.execute(
            "SELECT COUNT(*) FROM boards WHERE version_id=?", (vid,)
        ).fetchone()[0]
        leftover_locks = conn.execute(
            "SELECT COUNT(*) FROM version_locks WHERE version_id=?", (vid,)
        ).fetchone()[0]
        conn.close()

        self.assertGreater(len(successes), 0)
        self.assertEqual(rev, len(successes))  # 每次成功保存恰好 +1
        self.assertEqual(reading_count, 2)    # 行集合始终完整，无半写状态
        self.assertEqual(board_count, 1)
        self.assertEqual(leftover_locks, 0)   # 锁全部释放


class ReportAndRevisionTests(ConcurrencyTestBase):
    def test_save_clears_stale_report_and_bumps_revision(self):
        vid = self.create_sheet()
        r1 = self.save(vid, GOOD_READINGS, GOOD_BOARDS)
        self.assertEqual(r1.get_json()["row_revision"], 1)
        self.assertEqual(self.check(vid).get_json()["check_status"], "passed")

        # 再保存：旧校核报告必须同步撤下，修订号 +1。
        r2 = self.save(vid, NEW_READINGS, NEW_BOARDS)
        self.assertEqual(r2.status_code, 200)
        self.assertEqual(r2.get_json()["row_revision"], 2)
        conn = connect(self.db_path)
        row = conn.execute(
            "SELECT check_status, report_json, checked_at FROM sheet_versions WHERE id=?",
            (vid,),
        ).fetchone()
        conn.close()
        self.assertIsNone(row["check_status"])
        self.assertIsNone(row["report_json"])
        self.assertIsNone(row["checked_at"])

        # 重新校核整份新稿：结论必须与新行一致（上界 3005.4，而非旧稿 3002.0）。
        chk = self.check(vid)
        self.assertEqual(chk.status_code, 200)
        data = chk.get_json()
        self.assertEqual(data["check_status"], "passed")
        self.assertEqual(data["analysis"]["boards"][0]["high_mm"], 3005.4)

    def test_publish_revalidates_full_new_draft_ignoring_stale_passed_report(self):
        vid = self.create_sheet()
        self.save(vid, GOOD_READINGS, GOOD_BOARDS)
        self.assertEqual(self.check(vid).get_json()["check_status"], "passed")

        # 改稿后不再校核：库里挂着的是旧稿的 passed 报告。
        self.save(vid, WIDE_READINGS, GOOD_BOARDS)
        resp = self.publish(vid)
        # 发布必须对整份新稿重新求解 -> 过宽 422，绝不拿旧报告放行。
        self.assertEqual(resp.status_code, 422)
        self.assertEqual(resp.get_json()["check_status"], "issues")
        conn = connect(self.db_path)
        status = conn.execute(
            "SELECT status FROM sheet_versions WHERE id=?", (vid,)
        ).fetchone()[0]
        conn.close()
        self.assertEqual(status, "draft")
        # 新结论已落痕，木工仍无错误区间可查。
        self.assertEqual(
            self.client.get("/api/boards/T-1/current").status_code, 404
        )


class CurrentIntervalAvailabilityTests(ConcurrencyTestBase):
    def test_failed_publish_keeps_previous_current_interval(self):
        vid1 = self.publish_good_v1("HC-KEEP-01")
        # 发起改单 v2 并存入过宽稿。
        rev = self.client.post(
            f"/measure/versions/{vid1}/revision", follow_redirects=False
        )
        vid2 = int(rev.headers["Location"].split("version_id=")[-1])
        self.assertEqual(self.save(vid2, WIDE_READINGS, GOOD_BOARDS).status_code, 200)

        # 发布失败期间与失败后，木工查尺始终是 v1 现行区间。
        self.assertEqual(self.publish(vid2).status_code, 422)
        cur = self.client.get("/api/boards/T-1/current").get_json()["board"]
        self.assertEqual(cur["version_no"], 1)
        self.assertEqual((cur["low_mm"], cur["high_mm"]), (2998.0, 3002.0))

        # 补测合格后重新发布，查尺才切到 v2。
        self.assertEqual(self.save(vid2, NEW_READINGS, NEW_BOARDS).status_code, 200)
        self.assertEqual(self.publish(vid2).status_code, 200)
        cur2 = self.client.get("/api/boards/T-1/current").get_json()["board"]
        self.assertEqual(cur2["version_no"], 2)
        self.assertAlmostEqual(cur2["low_mm"], 3004.6, places=3)
        self.assertAlmostEqual(cur2["high_mm"], 3005.4, places=3)

    def test_reader_keeps_seeing_current_interval_during_publish(self):
        # WAL 下读不阻塞写：另一个连接持只读事务期间，发布照常提交，
        # 读事务内始终看到发布前的现行区间。
        vid1 = self.publish_good_v1("HC-WAL-01")
        rev = self.client.post(
            f"/measure/versions/{vid1}/revision", follow_redirects=False
        )
        vid2 = int(rev.headers["Location"].split("version_id=")[-1])
        self.save(vid2, NEW_READINGS, NEW_BOARDS)

        reader = connect(self.db_path)
        reader.execute("BEGIN")
        seen_during = reader.execute(
            """
            SELECT br.low_mm, br.high_mm FROM board_results br
            JOIN sheet_versions v ON v.id = br.version_id
            WHERE br.board_no='T-1' AND v.status='published' AND br.status='ok'
            ORDER BY br.published_at DESC LIMIT 1
            """
        ).fetchone()
        try:
            self.assertEqual(self.publish(vid2).status_code, 200)
            # 读事务快照不变。
            self.assertEqual((seen_during[0], seen_during[1]), (2998.0, 3002.0))
        finally:
            reader.rollback()
            reader.close()
        # 新连接立刻看到 v2。
        fresh = connect(self.db_path)
        row = fresh.execute(
            """
            SELECT v.version_no FROM board_results br
            JOIN sheet_versions v ON v.id = br.version_id
            WHERE br.board_no='T-1' AND v.status='published' AND br.status='ok'
            ORDER BY br.published_at DESC LIMIT 1
            """
        ).fetchone()
        fresh.close()
        self.assertEqual(row[0], 2)


class OrderSnapshotSwitchTests(ConcurrencyTestBase):
    def test_orders_pin_snapshot_and_new_orders_switch_after_publish(self):
        vid1 = self.publish_good_v1("HC-ORD-01")
        # 发布成功后开的单按 v1 快照。
        o1 = self.client.post(
            "/orders",
            data={"board_no": "T-1", "qty": "2", "maker": "木工甲", "note": ""},
            follow_redirects=False,
        )
        self.assertEqual(o1.status_code, 302)
        order_id = int(o1.headers["Location"].rstrip("/").split("/")[-1])

        rev = self.client.post(
            f"/measure/versions/{vid1}/revision", follow_redirects=False
        )
        vid2 = int(rev.headers["Location"].split("version_id=")[-1])
        self.save(vid2, NEW_READINGS, NEW_BOARDS)
        # 发布前新开单仍只能按 v1。
        before = self.client.post(
            "/orders",
            data={"board_no": "T-1", "qty": "1", "maker": "木工乙", "note": ""},
            follow_redirects=False,
        )
        before_id = int(before.headers["Location"].rstrip("/").split("/")[-1])
        before_order = self.client.get(f"/api/orders/{before_id}").get_json()["order"]
        self.assertEqual(before_order["version_no"], 1)

        self.assertEqual(self.publish(vid2).status_code, 200)

        # 已领单按开单时尺寸查询，不受换版影响。
        old_order = self.client.get(f"/api/orders/{order_id}").get_json()["order"]
        self.assertEqual(old_order["version_no"], 1)
        self.assertEqual(
            (old_order["snapshot_low_mm"], old_order["snapshot_high_mm"]),
            (2998.0, 3002.0),
        )
        # 发布后新开的单才切到 v2。
        after = self.client.post(
            "/orders",
            data={"board_no": "T-1", "qty": "4", "maker": "木工丙", "note": ""},
            follow_redirects=False,
        )
        after_id = int(after.headers["Location"].rstrip("/").split("/")[-1])
        after_order = self.client.get(f"/api/orders/{after_id}").get_json()["order"]
        self.assertEqual(after_order["version_no"], 2)
        self.assertAlmostEqual(after_order["snapshot_low_mm"], 3004.6, places=3)
        self.assertAlmostEqual(after_order["snapshot_high_mm"], 3005.4, places=3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
