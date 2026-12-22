#!/usr/bin/env python3
"""按 HSC2S8E 比赛记录的实际比分维护普通单元格样式。"""

from __future__ import annotations

import argparse
import os
import sys
from typing import NamedTuple

import sync


SHEET_NAME = "比赛记录"
WIN_SCORE = 6
MATCH_ROWS = {
    3 + block * 8 + slot: 41 - block * 5 + slot
    for block in range(9)
    for slot in range(5)
}
FIRST_ROW = min(MATCH_ROWS)
LAST_ROW = max(MATCH_ROWS)
MATCH_ID_COL = 2
RED_SCORE_COL = 7
BLUE_SCORE_COL = 8
FIRST_STYLE_COL = 6
LAST_STYLE_COL = 9


class CellStyle(NamedTuple):
    background: str
    font: str
    bold: bool

    def as_format(self) -> dict:
        return {
            "bg_color": self.background,
            "font_color": self.font,
            "bold": self.bold,
        }


WINNER = CellStyle("FF485368", "FFFFFFFF", True)
CLOSE_LOSS = CellStyle("FFC5CAD3", "", True)
NORMAL_TEAM_RED = CellStyle("FFF5F5F5", "", False)
NORMAL_OTHER = CellStyle("FFF2F2F2", "", False)


class StyleChange(NamedTuple):
    row: int
    first_col: int
    last_col: int
    style: CellStyle


class ScheduleError(RuntimeError):
    """可安全记录的赛程结构或比分错误。"""


def read_range(client: sync.TencentMcpClient, target: dict, tool: str,
               first_col: int, last_col: int) -> dict:
    arguments = {
        **target,
        "start_row": FIRST_ROW,
        "end_row": LAST_ROW,
        "start_col": first_col,
        "end_col": last_col,
    }
    if tool == "sheet.get_cell_data":
        arguments["return_csv"] = False
    result = client.call_tool(sync.MCP_SHEET_URL, tool, arguments)
    cells = result.get("cells")
    if not isinstance(cells, list):
        raise ScheduleError(f"{tool} 未返回单元格列表")
    return {(c["row"], c["col"]): c for c in cells}


def read_match_scores(client: sync.TencentMcpClient, target: dict) -> dict:
    ids = read_range(client, target, "sheet.get_cell_data", MATCH_ID_COL, MATCH_ID_COL)
    for row, expected in MATCH_ROWS.items():
        cell = ids.get((row, MATCH_ID_COL), {})
        if cell.get("value_type") != "NUMBER" or cell.get("number_value") != expected:
            raise ScheduleError(f"第 {row + 1} 行比赛编号不符，停止样式更新")
    return read_range(client, target, "sheet.get_cell_data", RED_SCORE_COL, BLUE_SCORE_COL)


def parse_score(cell: dict | None) -> int | None:
    if cell is None:
        raise ScheduleError("未返回比分单元格")
    if cell.get("value_type") == "STRING" and cell.get("string_value") == "":
        return None
    value = cell.get("number_value")
    if (cell.get("value_type") == "NUMBER" and isinstance(value, (int, float))
            and not isinstance(value, bool) and 0 <= value <= WIN_SCORE
            and value == int(value)):
        return int(value)
    raise ScheduleError("比分为空或 0 至 6 的整数之外的值")


def desired_styles(red: int | None, blue: int | None) -> tuple[CellStyle, ...]:
    normal = (NORMAL_TEAM_RED, NORMAL_OTHER, NORMAL_OTHER, NORMAL_OTHER)
    if red is None or blue is None:
        return normal
    if red == WIN_SCORE and blue == WIN_SCORE:
        raise ScheduleError("双方均为胜局数，无法判胜")
    if red == WIN_SCORE:
        loser = CLOSE_LOSS if blue == WIN_SCORE - 1 else NORMAL_OTHER
        return (WINNER, WINNER, loser, loser)
    if blue == WIN_SCORE:
        return (CLOSE_LOSS, CLOSE_LOSS, WINNER, WINNER) if red == WIN_SCORE - 1 else (
            NORMAL_TEAM_RED, NORMAL_OTHER, WINNER, WINNER)
    return normal


def actual_style(cell: dict | None, row: int, col: int) -> CellStyle:
    if cell is None or not isinstance(cell.get("bold"), bool):
        raise ScheduleError(f"第 {row + 1} 行第 {col + 1} 列缺少样式信息")
    return CellStyle(
        (cell.get("background_color") or "").upper(),
        (cell.get("font_color") or "").upper(),
        cell["bold"],
    )


def plan_changes(scores: dict, styles: dict) -> tuple[list[StyleChange], list[int], int]:
    changes: list[StyleChange] = []
    skipped: list[int] = []
    completed = 0
    for row in MATCH_ROWS:
        try:
            red = parse_score(scores.get((row, RED_SCORE_COL)))
            blue = parse_score(scores.get((row, BLUE_SCORE_COL)))
            desired = desired_styles(red, blue)
        except ScheduleError:
            skipped.append(row + 1)
            continue
        # 空值可能只是在跨表同步或公式重算期间暂时出现。保留已有普通样式，
        # 避免把已结束场次的高亮误清；有明确数字比分后再处理。
        if red is None or blue is None:
            if any(actual_style(styles.get((row, col)), row, col) != style
                   for col, style in enumerate(desired, FIRST_STYLE_COL)):
                skipped.append(row + 1)
            continue
        if WIN_SCORE in (red, blue):
            completed += 1
        for col, style in enumerate(desired, FIRST_STYLE_COL):
            if actual_style(styles.get((row, col)), row, col) == style:
                continue
            if changes and changes[-1].row == row and changes[-1].last_col == col - 1 and changes[-1].style == style:
                changes[-1] = changes[-1]._replace(last_col=col)
            else:
                changes.append(StyleChange(row, col, col, style))
    return changes, skipped, completed


def reconcile_styles(client: sync.TencentMcpClient, target: dict, apply: bool) -> None:
    scores = read_match_scores(client, target)
    styles = read_range(client, target, "sheet.get_cell_style", FIRST_STYLE_COL, LAST_STYLE_COL)
    changes, skipped, completed = plan_changes(scores, styles)
    print(f"赛程 {len(MATCH_ROWS)} 场，已结束 {completed} 场，待更新 {len(changes)} 个区域。")
    if skipped:
        print(f"比分异常或计算尚未完成的行：{', '.join(map(str, skipped))}", file=sys.stderr)
    if apply and changes:
        for change in changes:
            client.call_tool(sync.MCP_SHEET_URL, "sheet.set_cell_style", {
                **target,
                "start_row": change.row,
                "end_row": change.row,
                "start_col": change.first_col,
                "end_col": change.last_col,
                "format": change.style.as_format(),
            })
        # 比分可能在写入期间更新。按最新比分和实际样式检查，留待下一轮重试。
        fresh_scores = read_match_scores(client, target)
        fresh_styles = read_range(client, target, "sheet.get_cell_style", FIRST_STYLE_COL, LAST_STYLE_COL)
        remaining, skipped, _ = plan_changes(fresh_scores, fresh_styles)
        if remaining:
            raise ScheduleError(f"读取到 {len(remaining)} 个尚待更新的区域，下次运行继续修正")
        print("普通样式已更新并读回确认。")
    if skipped:
        raise ScheduleError("部分场次比分异常或暂时缺失，相关行保持原样")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="实际写入样式；默认只读")
    args = parser.parse_args()
    file_url = os.getenv("HSC_STYLE_FILE_URL", "").strip()
    sheet_id = os.getenv("HSC_STYLE_SHEET_ID", "").strip()
    if not file_url.startswith("https://docs.qq.com/sheet/") or not sheet_id:
        print("请配置 HSC_STYLE_FILE_URL 和 HSC_STYLE_SHEET_ID", file=sys.stderr)
        return 1
    try:
        client = sync.TencentMcpClient(os.getenv("TENCENT_DOCS_TOKEN", ""))
        file_ref, _, _ = sync.build_tencent_file_ref(file_url)
        info = client.call_tool(sync.MCP_SHEET_URL, "sheet.get_sheet_info", file_ref)
        sheet = sync.pick_target_subsheet(info.get("sheets") or [], desired_id=sheet_id)
        if sheet.get("sheet_name") != SHEET_NAME:
            raise ScheduleError("目标分页名称不符，停止样式更新")
        reconcile_styles(client, {**file_ref, "sheet_id": sheet_id}, args.apply)
        return 0
    except ScheduleError as exc:
        print(f"样式维护停止：{exc}", file=sys.stderr)
    except Exception as exc:
        # 公共仓库的运行日志不输出原始 API 响应或表格内容。
        print(f"样式维护失败：{type(exc).__name__}，下次运行可继续重试。", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
