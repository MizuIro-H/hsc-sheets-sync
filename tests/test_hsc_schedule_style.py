"""赛程普通样式维护的纯本地回归测试。"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import style_hsc_schedule as schedule


def score(value: int | None) -> dict:
    if value is None:
        return {"value_type": "STRING", "number_value": 0, "string_value": ""}
    return {"value_type": "NUMBER", "number_value": value}


def cell_style(style: schedule.CellStyle) -> dict:
    return {
        "background_color": style.background,
        "font_color": style.font,
        "bold": style.bold,
    }


class ScheduleStyleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.scores = {
            (row, col): score(None)
            for row in schedule.MATCH_ROWS
            for col in (schedule.RED_SCORE_COL, schedule.BLUE_SCORE_COL)
        }
        self.styles = {
            (row, col): cell_style(style)
            for row in schedule.MATCH_ROWS
            for col, style in enumerate(schedule.desired_styles(None, None), schedule.FIRST_STYLE_COL)
        }

    def set_scores(self, row: int, red: int | None, blue: int | None) -> None:
        self.scores[row, schedule.RED_SCORE_COL] = score(red)
        self.scores[row, schedule.BLUE_SCORE_COL] = score(blue)

    def test_winners_and_close_losses(self) -> None:
        self.set_scores(3, 6, 5)
        self.set_scores(4, 2, 6)
        self.set_scores(5, 5, 6)
        changes, skipped, completed = schedule.plan_changes(self.scores, self.styles)
        self.assertEqual(skipped, [])
        self.assertEqual(completed, 3)
        self.assertEqual(changes, [
            schedule.StyleChange(3, 6, 7, schedule.WINNER),
            schedule.StyleChange(3, 8, 9, schedule.CLOSE_LOSS),
            schedule.StyleChange(4, 8, 9, schedule.WINNER),
            schedule.StyleChange(5, 6, 7, schedule.CLOSE_LOSS),
            schedule.StyleChange(5, 8, 9, schedule.WINNER),
        ])

    def test_corrected_result_resets_previous_winner(self) -> None:
        self.set_scores(3, 2, 6)
        for col in (6, 7):
            self.styles[3, col] = cell_style(schedule.WINNER)
        changes, skipped, _ = schedule.plan_changes(self.scores, self.styles)
        self.assertEqual(skipped, [])
        self.assertEqual(changes, [
            schedule.StyleChange(3, 6, 6, schedule.NORMAL_TEAM_RED),
            schedule.StyleChange(3, 7, 7, schedule.NORMAL_OTHER),
            schedule.StyleChange(3, 8, 9, schedule.WINNER),
        ])

    def test_blank_and_invalid_scores_do_not_clear_existing_styles(self) -> None:
        self.styles[3, 6] = cell_style(schedule.WINNER)
        self.set_scores(4, 6, 6)
        del self.scores[5, 7]
        changes, skipped, completed = schedule.plan_changes(self.scores, self.styles)
        self.assertEqual(changes, [])
        self.assertEqual(skipped, [4, 5, 6])
        self.assertEqual(completed, 0)

    def test_idempotent_reconcile_and_style_only_writes(self) -> None:
        self.set_scores(3, 6, 5)
        calls = []
        scores = self.scores
        styles = self.styles

        class FakeClient:
            def call_tool(self, endpoint: str, name: str, args: dict) -> dict:
                calls.append((name, args))
                if name == "sheet.get_cell_data":
                    if args["start_col"] == schedule.MATCH_ID_COL:
                        return {"cells": [
                            {"row": row, "col": schedule.MATCH_ID_COL,
                             "value_type": "NUMBER", "number_value": match}
                            for row, match in schedule.MATCH_ROWS.items()
                        ]}
                    return {"cells": [
                        {"row": row, "col": col, **value} for (row, col), value in scores.items()
                    ]}
                if name == "sheet.get_cell_style":
                    return {"cells": [
                        {"row": row, "col": col, **value} for (row, col), value in styles.items()
                    ]}
                if name == "sheet.set_cell_style":
                    if set(args["format"]) != {"bg_color", "font_color", "bold"}:
                        raise AssertionError("不应写入其他样式属性")
                    for col in range(args["start_col"], args["end_col"] + 1):
                        fmt = args["format"]
                        styles[args["start_row"], col] = {
                            "background_color": fmt["bg_color"],
                            "font_color": fmt["font_color"],
                            "bold": fmt["bold"],
                        }
                    return {}
                raise AssertionError(f"意外工具：{name}")

        client = FakeClient()
        target = {"file_url": "https://docs.qq.com/sheet/example", "sheet_id": "example"}
        schedule.reconcile_styles(client, target, apply=False)
        self.assertFalse(any(name == "sheet.set_cell_style" for name, _ in calls))
        schedule.reconcile_styles(client, target, apply=True)
        self.assertEqual(sum(name == "sheet.set_cell_style" for name, _ in calls), 2)
        calls.clear()
        schedule.reconcile_styles(client, target, apply=True)
        self.assertFalse(any(name == "sheet.set_cell_style" for name, _ in calls))

    def test_bad_match_id_stops_before_style_writes(self) -> None:
        class BadLayoutClient:
            def call_tool(self, endpoint: str, name: str, args: dict) -> dict:
                if name == "sheet.get_cell_data":
                    return {"cells": []}
                raise AssertionError("比赛编号未验证前不得写入或读取样式")
        with self.assertRaises(schedule.ScheduleError):
            schedule.reconcile_styles(BadLayoutClient(), {}, apply=True)


if __name__ == "__main__":
    unittest.main()
