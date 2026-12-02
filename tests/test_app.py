"""Flask 端到端自测：页面渲染、演示数据、版本闸门、冲突退回、开单快照与换版追溯。"""

import json
import os
import tempfile
import unittest

from app import create_app


class DemoDataTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = os.path.join(cls.tmp.name, "demo.db")
        cls.app = create_app(db_path=cls.db, seed=True)
        cls.client = cls.app.test_client()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_health_and_pages_render(self):
        self.assertEqual(self.client.get("/api/health").status_code, 200)
        for path in ["/", "/measure", "/wood", "/wood/board/B-101",
                     "/orders", "/orders/new", "/orders/new?board_no=B-101"]:
            resp = self.client.get(path)
            self.assertEqual(resp.status_code, 200, f"{path} -> {resp.status_code}")

    def test_demo_current_interval_matches_engine(self):
        resp = self.client.get("/api/boards/B-101/current")
        self.assertEqual(resp.status_code, 200)
        b = resp.get_json()["board"]
        self.assertEqual((b["low_mm"], b["high_mm"]), (3000.0, 3001.0))
        self.assertEqual(b["version_no"], 1)

        wood = self.client.get("/wood").get_data(as_text=True)
        self.assertIn("B-101", wood)
        self.assertIn("3000.000 ~ 3001.000", wood)
        # v2 改单草稿存在 -> 木工页有校核中提示，但区间仍是 v1
        self.assertIn("改单 v2 校核中", wood)

    def test_seed_order_snapshot_and_detail(self):
        orders = self.client.get("/api/orders").get_json()["orders"]
        seed_order = next(o for o in orders if o["order_no"] == "LY-20261201-001")
        self.assertEqual((seed_order["snapshot_low_mm"], seed_order["snapshot_high_mm"]),
                         (3000.0, 3001.0))
        page = self.client.get(f"/orders/{seed_order['id']}")
        self.assertEqual(page.status_code, 200)
        text = page.get_data(as_text=True)
        self.assertIn("LY-20261201-001", text)
        self.assertIn("3000.000 ~ 3001.000", text)
        # 快照版本与现行 v1 一致 -> 一致提示
        self.assertIn("完全一致", text)

    def test_unknown_board_404_and_cannot_order(self):
        resp = self.client.get("/wood/board/NO-SUCH-BOARD")
        self.assertEqual(resp.status_code, 404)
        api = self.client.get("/api/boards/NO-SUCH-BOARD/current")
        self.assertEqual(api.status_code, 404)
        resp = self.client.post("/orders", data={
            "board_no": "NO-SUCH-BOARD", "qty": "1", "maker": "x"})
        self.assertEqual(resp.status_code, 400)


class WorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.db = os.path.join(cls.tmp.name, "flow.db")
        cls.app = create_app(db_path=cls.db, seed=False)
        cls.client = cls.app.test_client()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def _create_sheet(self, code="HC-TEST-01", name="测试基准线"):
        resp = self.client.post("/measure/sheets", data={
            "sheet_code": code, "baseline_name": name}, follow_redirects=False)
        self.assertEqual(resp.status_code, 302)
        loc = resp.headers["Location"]
        vid = int(loc.split("version_id=")[-1])
        return vid

    def _save(self, vid, readings, boards):
        return self.client.post(f"/api/versions/{vid}/save", json={
            "readings": readings, "boards": boards})

    def test_full_publish_order_revision_snapshot_flow(self):
        vid = self._create_sheet()

        readings = [
            {"code": "R1", "point_a": "A", "point_b": "B", "direction": "AB",
             "value_mm": 1000, "error_mm": 1},
            {"code": "R2", "point_a": "B", "point_b": "C", "direction": "AB",
             "value_mm": 2000, "error_mm": 1},
        ]
        boards = [{"board_no": "T-1", "start_point": "A", "end_point": "C",
                   "allowed_width_mm": 10}]
        saved = self._save(vid, readings, boards)
        self.assertEqual(saved.status_code, 200, saved.get_data(as_text=True))

        # 试算
        prev = self.client.post("/api/preview", json={"readings": readings, "boards": boards})
        self.assertEqual(prev.status_code, 200)
        self.assertTrue(prev.get_json()["analysis"]["ok"])
        self.assertEqual(prev.get_json()["analysis"]["boards"][0]["low_mm"], 2998.0)

        # 校核落痕
        chk = self.client.post(f"/api/versions/{vid}/check", json={})
        self.assertEqual(chk.status_code, 200)
        self.assertEqual(chk.get_json()["check_status"], "passed")

        # 发布
        pub = self.client.post(f"/api/versions/{vid}/publish", json={})
        self.assertEqual(pub.status_code, 200, pub.get_data(as_text=True))
        self.assertTrue(pub.get_json()["ok"])

        cur = self.client.get("/api/boards/T-1/current").get_json()["board"]
        self.assertEqual(cur["version_no"], 1)
        self.assertEqual((cur["low_mm"], cur["high_mm"]), (2998.0, 3002.0))

        # 木工页能查到
        wood = self.client.get("/wood?q=T-1").get_data(as_text=True)
        self.assertIn("T-1", wood)

        # 开单：服务端按现行区间快照
        order_resp = self.client.post("/orders", data={
            "board_no": "T-1", "qty": "3", "maker": "李木工", "note": "测试单"},
            follow_redirects=False)
        self.assertEqual(order_resp.status_code, 302)
        order_id = int(order_resp.headers["Location"].rstrip("/").split("/")[-1])
        order = self.client.get(f"/api/orders/{order_id}").get_json()["order"]
        self.assertEqual(order["qty"], 3)
        self.assertEqual((order["snapshot_low_mm"], order["snapshot_high_mm"]),
                         (2998.0, 3002.0))
        self.assertEqual(order["version_no"], 1)

        # 发起改单草稿：发布前木工仍查 v1
        rev = self.client.post(f"/measure/versions/{vid}/revision", follow_redirects=False)
        self.assertEqual(rev.status_code, 302)
        vid2 = int(rev.headers["Location"].split("version_id=")[-1])
        self.assertNotEqual(vid2, vid)
        cur_still = self.client.get("/api/boards/T-1/current").get_json()["board"]
        self.assertEqual(cur_still["version_no"], 1)
        self.assertEqual((cur_still["low_mm"], cur_still["high_mm"]), (2998.0, 3002.0))

        # 修改读数（收紧并改变中心）后发布 v2
        new_readings = [
            {"code": "R1", "point_a": "A", "point_b": "B", "direction": "AB",
             "value_mm": 1000, "error_mm": 0.2},
            {"code": "R2", "point_a": "B", "point_b": "C", "direction": "AB",
             "value_mm": 2005, "error_mm": 0.2},
        ]
        new_boards = [{"board_no": "T-1", "start_point": "A", "end_point": "C",
                       "allowed_width_mm": 2}]
        self.assertEqual(self._save(vid2, new_readings, new_boards).status_code, 200)
        pub2 = self.client.post(f"/api/versions/{vid2}/publish", json={})
        self.assertEqual(pub2.status_code, 200, pub2.get_data(as_text=True))

        cur2 = self.client.get("/api/boards/T-1/current").get_json()["board"]
        self.assertEqual(cur2["version_no"], 2)
        # 新区间中心 3005，半宽 0.4 -> [3004.6, 3005.4]
        self.assertAlmostEqual(cur2["low_mm"], 3004.6, places=3)
        self.assertAlmostEqual(cur2["high_mm"], 3005.4, places=3)

        # 旧单快照保持 v1 原尺寸
        order_after = self.client.get(f"/api/orders/{order_id}").get_json()["order"]
        self.assertEqual((order_after["snapshot_low_mm"], order_after["snapshot_high_mm"]),
                         (2998.0, 3002.0))
        self.assertEqual(order_after["version_no"], 1)

        # 订单详情页出现换版对照提示
        detail = self.client.get(f"/orders/{order_id}").get_data(as_text=True)
        self.assertIn("已换版", detail)
        self.assertIn("2998.000 ~ 3002.000", detail)
        # 板号历史包含两个版本
        history_page = self.client.get("/wood/board/T-1").get_data(as_text=True)
        self.assertIn("v1", history_page)
        self.assertIn("v2", history_page)

    def test_conflict_batch_rejected_and_no_interval(self):
        vid = self._create_sheet(code="HC-CONF-01", name="冲突单")
        readings = [
            {"code": "R01", "point_a": "A", "point_b": "B", "direction": "AB",
             "value_mm": 1000, "error_mm": 1},
            {"code": "R02", "point_a": "B", "point_b": "C", "direction": "AB",
             "value_mm": 500, "error_mm": 1},
            {"code": "R03", "point_a": "A", "point_b": "C", "direction": "AB",
             "value_mm": 1400, "error_mm": 1},
        ]
        boards = [{"board_no": "CF-1", "start_point": "A", "end_point": "C",
                   "allowed_width_mm": 10}]
        self._save(vid, readings, boards)

        chk = self.client.post(f"/api/versions/{vid}/check", json={})
        self.assertEqual(chk.status_code, 200)
        data = chk.get_json()
        self.assertEqual(data["check_status"], "conflict")
        self.assertEqual(set(data["analysis"]["conflict"]["codes"]),
                         {"R01", "R02", "R03"})

        pub = self.client.post(f"/api/versions/{vid}/publish", json={})
        self.assertEqual(pub.status_code, 409)
        self.assertEqual(pub.get_json()["check_status"], "conflict")

        # 没有现行区间 -> 木工查不到、不能开单
        self.assertEqual(self.client.get("/api/boards/CF-1/current").status_code, 404)
        order_resp = self.client.post("/orders", data={
            "board_no": "CF-1", "qty": "1", "maker": ""})
        self.assertEqual(order_resp.status_code, 400)

        # 核尺页仍可打开该草稿并看到冲突报告（落痕）
        page = self.client.get(f"/measure?version_id={vid}")
        self.assertEqual(page.status_code, 200)
        self.assertIn("R01", page.get_data(as_text=True))

    def test_unbounded_and_too_wide_block_publish(self):
        vid = self._create_sheet(code="HC-WIDE-01", name="补测单")
        readings = [
            {"code": "R1", "point_a": "A", "point_b": "B", "direction": "AB",
             "value_mm": 1200, "error_mm": 0.5},
            {"code": "R2", "point_a": "C", "point_b": "D", "direction": "AB",
             "value_mm": 600, "error_mm": 50},
        ]
        boards = [
            {"board_no": "W-1", "start_point": "A", "end_point": "D", "allowed_width_mm": 20},
            {"board_no": "W-2", "start_point": "C", "end_point": "D", "allowed_width_mm": 10},
        ]
        self._save(vid, readings, boards)
        pub = self.client.post(f"/api/versions/{vid}/publish", json={})
        self.assertEqual(pub.status_code, 422)
        statuses = {b["board_no"]: b["status"] for b in pub.get_json()["analysis"]["boards"]}
        self.assertEqual(statuses, {"W-1": "unbounded", "W-2": "too_wide"})
        self.assertEqual(self.client.get("/api/boards/W-1/current").status_code, 404)

    def test_save_validation_errors(self):
        vid = self._create_sheet(code="HC-BAD-01", name="坏单")
        resp = self._save(vid, [
            {"code": "", "point_a": "A", "point_b": "A", "direction": "AB",
             "value_mm": "x", "error_mm": "-1"},
        ], [])
        self.assertEqual(resp.status_code, 400)
        errors = resp.get_json()["errors"]
        self.assertTrue(any("同一点" in e for e in errors))
        self.assertTrue(any("至少需要填写一块板" in e for e in errors))

    def test_publish_readonly_version_rejected(self):
        vid = self._create_sheet(code="HC-RO-01", name="只读单")
        readings = [{"code": "R1", "point_a": "A", "point_b": "B", "direction": "AB",
                     "value_mm": 100, "error_mm": 1}]
        boards = [{"board_no": "RO-1", "start_point": "A", "end_point": "B",
                   "allowed_width_mm": 5}]
        self._save(vid, readings, boards)
        self.assertEqual(self.client.post(f"/api/versions/{vid}/publish", json={}).status_code, 200)
        # 已发布版本不能再次通过保存接口改写
        resp = self.client.post(f"/api/versions/{vid}/save", json={
            "readings": readings, "boards": boards})
        self.assertEqual(resp.status_code, 409)


if __name__ == "__main__":
    unittest.main(verbosity=2)
