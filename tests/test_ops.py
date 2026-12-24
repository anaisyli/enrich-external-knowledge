"""Tests for reading and normalising ops files. Each test builds its own files in a temp folder."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import ops_common  # noqa: E402
import ops_normalize  # noqa: E402
import ops_read  # noqa: E402


def decisions(ops: Path, data: dict) -> None:
    (ops / "识别" / "识别决定.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def unit_ids(ops: Path) -> dict[str, str]:
    units = json.loads((ops / "识别" / "units.json").read_text(encoding="utf-8"))
    return {u["name"]: u["id"] for f in units["files"] for u in f["units"]}


class OpsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.ops = self.root / "SEO-Runs" / "示例项目" / "03_运营策划"
        self.originals = self.ops / "原件" / "2026-05-13"
        self.originals.mkdir(parents=True)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def workbook(self) -> Path:
        import openpyxl
        from openpyxl.styles import Font, PatternFill
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "说明"
        ws["B3"] = "红色部分都是要删除的，标黄的替换成我们的设备就行。"
        topics = wb.create_sheet("总表")
        topics.append(["中", "Keyword", "标题", "标题", "搜索量"])
        topics.append(["真空感应熔炼", "vacuum induction melting", "How VIM Works", "真空感应熔炼如何工作", 500])
        topics.append([None, None, "Benefits of VIM", "真空感应熔炼的好处", None])
        topics.append(["真空干燥机", "vacuum dryer", "Vacuum Dryer Guide", "真空干燥机指南", "#N/A"])
        topics.append(["旋转蒸发器", "rotary evaporator", "Rotary Evaporator Uses", "旋转蒸发器用途", 50])
        topics.append(["真空泵", "vacuum pump", "Vacuum Pump Basics", "真空泵基础", 50])
        topics.merge_cells("A2:A3")
        topics.merge_cells("B2:B3")
        red, yellow, green = (PatternFill("solid", fgColor=c) for c in ("FFFF0000", "FFFFFF00", "FF92D050"))
        topics["A1"].fill = yellow  # a coloured header is decoration
        for c in ("A2", "C2", "C3"):
            topics[c].fill = red
        topics["A5"].fill = yellow
        topics["C6"].fill = green
        topics["C4"].font = Font(color="FF404040")  # near-black text is pasted styling
        links = wb.create_sheet("标杆")
        links.append(["产品", "网址"])
        links.append(["dryer", "https://www.rival-dryer.com/products/a"])
        links.append(["own", "https://www.client.com/x"])
        path = self.originals / "话题库.xlsx"
        wb.save(path)
        return path

    def test_workbook_is_read_with_colours_and_expanded_by_decisions(self) -> None:
        self.workbook()
        result = ops_read.run(None, self.ops, [])
        self.assertEqual((result["files"], result["units"]), (1, 3))
        units = json.loads((self.ops / "识别" / "units.json").read_text(encoding="utf-8"))
        table = next(u for u in units["files"][0]["units"] if u["name"] == "总表")
        self.assertEqual({c["colour"] for c in table["colours"]}, {"底色:FFFF0000", "底色:FFFFFF00", "底色:FF92D050"})
        self.assertEqual(units["files"][0]["batch"], "2026-05-13")
        legend = next(u for u in units["files"][0]["units"] if u["name"] == "说明")
        self.assertTrue(legend["legend_lines"])
        ids = unit_ids(self.ops)
        decisions(self.ops, {"units": {
            ids["说明"]: {"category": "legend"},
            ids["总表"]: {"category": "mixed", "header_row": 1, "fill_down": ["A", "B"],
                         "columns": {"A": "keyword_zh", "B": "keyword_en", "C": "topic_en", "D": "topic_zh", "E": "ignore"},
                         "colors": {"底色:FFFF0000": "delete", "底色:FFFFFF00": "replace_device"}},
            ids["标杆"]: {"category": "competitor", "header_row": 1, "columns": {"A": "note", "B": "competitor_url"}}}})
        vault = self.root / "P-099_示例"
        (vault / ops_common.CONFIG).parent.mkdir(parents=True)
        (vault / ops_common.CONFIG).write_text(json.dumps({"own_domains": ["client.com"], "deny_terms": []}), encoding="utf-8")
        out = ops_normalize.run(self.ops, vault)
        items = [json.loads(x) for x in (self.ops / "运营输入.jsonl").read_text(encoding="utf-8").splitlines()]
        topics = {i["en"]: i["action"] for i in items if i["type"] == "topic"}
        self.assertEqual(topics["How VIM Works"], "delete")
        self.assertEqual(topics["Benefits of VIM"], "delete")  # merged keyword carried down, row itself is red
        self.assertEqual(topics["Rotary Evaporator Uses"], "replace_device")
        self.assertEqual(topics["Vacuum Dryer Guide"], "keep")
        self.assertEqual(topics["Vacuum Pump Basics"], "pending")  # green was never explained
        carried = next(i for i in items if i["type"] == "keyword" and i.get("zh") == "真空感应熔炼")
        self.assertEqual(carried["en"], "vacuum induction melting")
        self.assertFalse(any("#N/A" in json.dumps(i, ensure_ascii=False) for i in items))
        self.assertTrue(out["needs_review"])
        self.assertTrue(any("FF92D050" in s for s in out["stops"]))
        rivals = json.loads((self.ops / "识别" / "竞品候选.json").read_text(encoding="utf-8"))
        self.assertEqual(rivals["domains"], ["rival-dryer.com"])
        self.assertEqual(rivals["own_excluded"], ["client.com"])
        config = json.loads((vault / ops_common.CONFIG).read_text(encoding="utf-8"))
        self.assertEqual(config["deny_terms"], [])  # never written by this skill

    def test_text_lists_split_keywords_and_sections_change_category(self) -> None:
        (self.originals / "关键词.txt").write_text(
            "# SEO关键词库\n\n一级关键词：\ngeotextile fabric | geomembrane | geogrid\n\n产品对比类：\n- geotextile vs geomembrane\n",
            encoding="utf-8")
        (self.originals / "选题.txt").write_text(
            "选题库（3个）\n\n一、产品指南类\n1. How to Choose Geotextile\n\n四、项目案例类\n2. Our Project in Kenya\n\n五、写作要求\n每篇 1500 字\n",
            encoding="gb18030")
        ops_read.run(None, self.ops, [])
        ids = unit_ids(self.ops)
        decisions(self.ops, {"units": {ids["关键词"]: {"category": "keyword"},
                                       ids["选题"]: {"category": "topic", "skip_values": ["选题库（3个）"],
                                                    "sections": {"五、写作要求": "writing_rule"}}}})
        out = ops_normalize.run(self.ops)
        items = [json.loads(x) for x in (self.ops / "运营输入.jsonl").read_text(encoding="utf-8").splitlines()]
        keywords = sorted(i["en"] for i in items if i["type"] == "keyword")
        self.assertEqual(keywords, ["geogrid", "geomembrane", "geotextile fabric", "geotextile vs geomembrane"])
        topics = sorted(i["en"] for i in items if i["type"] == "topic")
        self.assertEqual(topics, ["How to Choose Geotextile", "Our Project in Kenya"])
        self.assertFalse(out["needs_review"])

    def test_undecided_parts_knowledge_and_bad_decisions_are_caught(self) -> None:
        self.workbook()
        (self.originals / "截图.png").write_bytes(b"\x89PNG\r\n")
        (self.originals / "旧表.xls").write_bytes(b"x")
        ops_read.run(None, self.ops, [])
        ids = unit_ids(self.ops)
        decisions(self.ops, {"units": {ids["说明"]: {"category": "knowledge"}, ids["总表"]: {"category": "nonsense"}}})
        with self.assertRaises(ops_common.OpsError):
            ops_normalize.run(self.ops)
        decisions(self.ops, {"units": {ids["说明"]: {"category": "knowledge"}}})
        out = ops_normalize.run(self.ops)
        stops = "\n".join(out["stops"])
        self.assertIn("还没有判断", stops)
        self.assertIn("退回建库", stops)
        self.assertIn("needs_vision", stops)
        self.assertIn("另存为", stops)
        page = (self.ops / "识别结果.md").read_text(encoding="utf-8")
        self.assertIn("不会写进 kb-config.json", page)

    def test_ops_folder_is_found_from_the_knowledge_base(self) -> None:
        screen = self.root / "SEO-Runs" / "示例项目" / "02_初筛记录"
        screen.mkdir(parents=True)
        vault = self.root / "知识库" / "P-099_完全不同的名字"
        (vault / ops_common.CONFIG).parent.mkdir(parents=True)
        (vault / ops_common.CONFIG).write_text(json.dumps({"stage_authorization": {"packages": {str(screen): "x"}}}), encoding="utf-8")
        ops_dir, screens = ops_common.resolve_dirs(vault, None, [])
        self.assertEqual((ops_dir, screens), (self.ops, [screen]))
        bare = self.root / "知识库" / "P-100_没有记录"
        bare.mkdir(parents=True)
        with self.assertRaises(ops_common.OpsError):
            ops_common.resolve_dirs(bare, None, [])

    def test_screened_ops_files_in_the_raw_folder_and_archives_are_picked_up(self) -> None:
        raw = self.root / "原始资料" / "示例"
        (raw / "9月素材库").mkdir(parents=True)
        (raw / "9月素材库" / "选题.txt").write_text("1. Topic A\n", encoding="utf-8")
        screen = self.root / "SEO-Runs" / "示例项目" / "02_初筛记录"
        (screen / "解压" / "zip-1" / "11月").mkdir(parents=True)
        (screen / "解压" / "zip-1" / "11月" / "热点.txt").write_text("话题一：\nhttps://www.reddit.com/r/x\n", encoding="utf-8")
        (screen / "初筛设置.json").write_text(json.dumps({"roots": {"R1": str(raw)}}), encoding="utf-8")
        (screen / "初筛清单.csv").write_text(
            "编号,根目录,相对位置,原因代码,所属压缩包\n"
            "s1,R1,9月素材库/选题.txt,seo_ops,\n"
            "s2,解压,11月/热点.txt,seo_ops,zip-1\n"
            "s3,R1,产品/画册.pdf,default,\n", encoding="utf-8-sig")
        result = ops_read.run(None, self.ops, [screen])
        units = json.loads((self.ops / "识别" / "units.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(Path(f["path"]).name for f in units["files"]), sorted(["选题.txt", "热点.txt"]))
        self.assertEqual({f["origin"] for f in units["files"]}, {"初筛"})
        self.assertEqual(result["status"], {"ok": 2})


if __name__ == "__main__":
    unittest.main()
