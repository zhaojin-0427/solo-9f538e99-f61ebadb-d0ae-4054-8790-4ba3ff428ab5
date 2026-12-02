"""引擎单元测试：区间求解、方向归一、冲突负环、无界/过宽判定、录入校验。"""

import unittest

from app.engine import (
    BoardIn,
    EngineValidationError,
    ReadingIn,
    analyze,
    analyze_payload,
    parse_boards,
    parse_readings,
)


def R(code, a, b, direction, value, error):
    return ReadingIn(code=code, point_a=a, point_b=b, direction=direction,
                     value_mm=value, error_mm=error)


def B(no, s, e, width):
    return BoardIn(board_no=no, start_point=s, end_point=e, allowed_width_mm=width)


class EngineTest(unittest.TestCase):
    def test_single_reading_gives_error_interval(self):
        a = analyze([R("R1", "A", "B", "AB", 1000, 0.5)], [B("B1", "A", "B", 10)])
        self.assertTrue(a["ok"])
        row = a["boards"][0]
        self.assertEqual(row["status"], "ok")
        self.assertAlmostEqual(row["low_mm"], 999.5, places=3)
        self.assertAlmostEqual(row["high_mm"], 1000.5, places=3)
        self.assertAlmostEqual(row["width_mm"], 1.0, places=3)

    def test_chain_worst_case_sum(self):
        readings = [R("R1", "A", "B", "AB", 1000, 1), R("R2", "B", "C", "AB", 2000, 1)]
        a = analyze(readings, [B("B1", "A", "C", 10)])
        row = a["boards"][0]
        self.assertEqual(row["status"], "ok")
        self.assertAlmostEqual(row["low_mm"], 2998.0, places=3)
        self.assertAlmostEqual(row["high_mm"], 3002.0, places=3)
        self.assertAlmostEqual(row["width_mm"], 4.0, places=3)

    def test_redundant_consistent_reading_narrows_interval(self):
        # 链式区间 [2998,3002]，直接读数 3000±1 => [2999,3001]，联合后取紧界 [2999,3001]
        readings = [
            R("R1", "A", "B", "AB", 1000, 1),
            R("R2", "B", "C", "AB", 2000, 1),
            R("R3", "A", "C", "AB", 3000, 1),
        ]
        a = analyze(readings, [B("B1", "A", "C", 5)])
        row = a["boards"][0]
        self.assertTrue(a["ok"], a)
        self.assertAlmostEqual(row["low_mm"], 2999.0, places=3)
        self.assertAlmostEqual(row["high_mm"], 3001.0, places=3)
        self.assertAlmostEqual(row["width_mm"], 2.0, places=3)

    def test_direction_ba_reverses_sign(self):
        # 录入 A,B 点对、方向 B→A、读数 500±1：p_A - p_B ∈ [499,501]
        readings = [R("R1", "A", "B", "BA", 500, 1)]
        ab = analyze(readings, [B("B-AB", "A", "B", 10)])["boards"][0]
        self.assertAlmostEqual(ab["low_mm"], -501.0, places=3)
        self.assertAlmostEqual(ab["high_mm"], -499.0, places=3)
        ba = analyze(readings, [B("B-BA", "B", "A", 10)])["boards"][0]
        self.assertAlmostEqual(ba["low_mm"], 499.0, places=3)
        self.assertAlmostEqual(ba["high_mm"], 501.0, places=3)

    def test_conflict_negative_cycle_lists_codes(self):
        readings = [
            R("R01", "A", "B", "AB", 1000, 1),
            R("R02", "B", "C", "AB", 500, 1),
            R("R03", "A", "C", "AB", 1400, 1),
            R("R04", "D", "E", "AB", 200, 0.5),  # 无关分量，不应进入冲突集合
        ]
        a = analyze(readings, [B("B301", "A", "C", 10), B("B302", "D", "E", 3)])
        self.assertFalse(a["ok"])
        self.assertIsNotNone(a["conflict"])
        codes = set(a["conflict"]["codes"])
        self.assertEqual(codes, {"R01", "R02", "R03"})
        self.assertNotIn("R04", codes)
        # 冲突时所有板标记 conflict，不给出区间
        self.assertTrue(all(b["status"] == "conflict" for b in a["boards"]))

    def test_disconnected_endpoints_unbounded(self):
        readings = [R("R1", "A", "B", "AB", 1200, 0.5), R("R2", "C", "D", "AB", 600, 10)]
        a = analyze(readings, [B("B401", "A", "D", 20)])
        row = a["boards"][0]
        self.assertEqual(row["status"], "unbounded")
        self.assertIsNone(row["low_mm"])
        self.assertIsNone(row["high_mm"])
        self.assertIn("无界", row["reason"])

    def test_too_wide(self):
        readings = [R("R2", "C", "D", "AB", 600, 50)]
        a = analyze(readings, [B("B402", "C", "D", 10)])
        row = a["boards"][0]
        self.assertEqual(row["status"], "too_wide")
        self.assertAlmostEqual(row["width_mm"], 100.0, places=3)
        self.assertIn("过宽", row["reason"])

    def test_width_at_threshold_is_ok(self):
        readings = [R("R1", "A", "B", "AB", 1000, 1)]  # 宽 2
        a = analyze(readings, [B("B1", "A", "B", 2)])
        self.assertEqual(a["boards"][0]["status"], "ok")

    def test_parse_assigns_codes_and_validates(self):
        readings = parse_readings([
            {"code": "", "point_a": "A", "point_b": "B", "direction": "AB",
             "value_mm": "100", "error_mm": "1"},
            {"code": "", "point_a": "B", "point_b": "C", "direction": "BA",
             "value_mm": 200, "error_mm": 2},
        ])
        self.assertEqual([r.code for r in readings], ["R001", "R002"])
        boards = parse_boards([
            {"board_no": "X1", "start_point": "A", "end_point": "C", "allowed_width_mm": "5"},
        ])
        self.assertEqual(boards[0].board_no, "X1")

    def test_parse_rejects_duplicate_and_bad_values(self):
        with self.assertRaises(EngineValidationError) as ctx:
            parse_readings([
                {"code": "R1", "point_a": "A", "point_b": "B", "direction": "AB",
                 "value_mm": 10, "error_mm": 1},
                {"code": "R1", "point_a": "B", "point_b": "A", "direction": "AB",
                 "value_mm": -3, "error_mm": -1},
            ])
        joined = " ".join(ctx.exception.errors)
        self.assertIn("重复", joined)
        self.assertIn("大于 0", joined)
        self.assertIn("不能为负", joined)

    def test_analyze_payload_http_shape(self):
        a = analyze_payload(
            [{"code": "R1", "point_a": "A", "point_b": "B", "direction": "AB",
              "value_mm": 100, "error_mm": 0.2}],
            [{"board_no": "P1", "start_point": "A", "end_point": "B", "allowed_width_mm": 1}],
        )
        self.assertTrue(a["ok"])
        self.assertEqual(a["boards"][0]["low_mm"], 99.8)
        self.assertEqual(a["boards"][0]["high_mm"], 100.2)


if __name__ == "__main__":
    unittest.main()
