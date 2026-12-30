"""topic_plan.py: merging across sheets, setting aside, checking the AI's questions, and handing them to research.py."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import topic_plan  # noqa: E402
from ops_common import OpsError  # noqa: E402


def row(kind: str, zh: str = "", en: str = "", action: str = "keep", sheet: str = "总表", line: int = 2, **extra) -> dict:
    return {"type": kind, "zh": zh, "en": en, "action": action, "batch": "2026-05-13",
            "source": {"file": "话题库.xlsx", "sheet": sheet, "row": line}, **extra}


class TopicPlanTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.vault = root / "P-099_测试知识库"
        (self.vault / "01_工作台").mkdir(parents=True)
        config = self.vault / "05_数据与审核/70_构建状态/kb-config.json"
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({"own_terms": ["示例机械"], "own_domains": ["example-machinery.com"], "deny_terms": ["RivalCo"]}), encoding="utf-8")
        self.ops = root / "SEO-Runs/测试/03_运营策划"
        (self.ops / "识别").mkdir(parents=True)
        items = [
            row("topic", "真空干燥机的工作原理", "How a Vacuum Dryer Works"),
            row("topic", "", "How a Vacuum Dryer Works", sheet="产品线表", line=5, product_line="真空带式干燥机"),
            row("topic", "真空镀膜材料", "Vacuum Coating Materials", action="delete"),
            row("topic", "", "Vacuum Coating Materials", sheet="产品线表", line=6),  # deleted in 总表: stays deleted
            row("topic", "示例机械的工厂有多大", "How big is Example Machinery's factory"),
            row("topic", "带式干燥对食品工厂的好处", "Belt drying for food factories"),
            row("topic", "绿色标记的题", "Green one", action="pending"),
            row("keyword", "真空干燥机", "vacuum dryer"),
        ]
        (self.ops / "运营输入.jsonl").write_text("".join(json.dumps(i, ensure_ascii=False) + "\n" for i in items), encoding="utf-8")
        (self.ops / "识别/识别摘要.json").write_text(json.dumps({"files": 1, "items": 8, "blocking": [], "stops": []}), encoding="utf-8")
        (self.ops / "识别/竞品候选.json").write_text(json.dumps({"domains": ["rival.com"], "names": []}), encoding="utf-8")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def material(self) -> dict:
        return json.loads((self.ops / "识别/出题素材.json").read_text(encoding="utf-8"))

    def decide(self, questions: list[dict], dropped: dict | None = None) -> None:
        (self.ops / "识别/出题决定.json").write_text(json.dumps({"schema": "topic-decisions.v1", "questions": questions,
                                                                "dropped": dropped or {}}, ensure_ascii=False), encoding="utf-8")

    def test_prepare_merges_sheets_strictest_wins_and_sets_aside(self) -> None:
        result = topic_plan.prepare(self.ops, self.vault)
        self.assertEqual(result["candidates"], 2)
        self.assertEqual(result["set_aside"], {"deleted": 1, "out_of_scope": 0, "pending": 1, "client_only": 1})
        cands = {c["en"]: c for c in self.material()["candidates"]}
        self.assertEqual(cands["How a Vacuum Dryer Works"]["product_lines"], ["真空带式干燥机"])
        self.assertEqual(cands["How a Vacuum Dryer Works"]["sources"], 2)
        # Marketing words do not set a title aside; they are flagged for the AI.
        self.assertIn("工厂", cands["Belt drying for food factories"]["client_words"])

    def test_blocking_recognition_stops_prepare(self) -> None:
        (self.ops / "识别/识别摘要.json").write_text(json.dumps({"blocking": ["表 S2 还没有判断"]}, ensure_ascii=False), encoding="utf-8")
        with self.assertRaises(OpsError):
            topic_plan.prepare(self.ops, self.vault)

    def test_build_refuses_uncovered_candidates_and_client_questions(self) -> None:
        topic_plan.prepare(self.ops, self.vault)
        self.decide([{"id": "Q1", "question": "真空干燥机的产能有多大", "covers": ["T001"], "likely_source": "media"}])
        with self.assertRaises(OpsError) as caught:
            topic_plan.build(self.ops, self.vault, dry_run=True)
        message = str(caught.exception)
        self.assertIn("在问客户自己的事", message)
        self.assertIn("T002", message)  # neither covered nor dropped
        self.decide([{"id": "Q1", "question": "真空干燥机的工作原理", "covers": ["T009"], "likely_source": "media"}], {"T001": "x", "T002": "y"})
        with self.assertRaises(OpsError):
            topic_plan.build(self.ops, self.vault, dry_run=True)

    def test_build_refuses_named_products_and_missing_source_kind(self) -> None:
        topic_plan.prepare(self.ops, self.vault)
        self.decide([{"id": "Q1", "question": "BPC-157 和 TB-500 的名称怎么核对", "covers": ["T001"], "likely_source": "academic"},
                     {"id": "Q2", "question": "带式干燥在食品加工中的应用", "covers": ["T002"]}])
        with self.assertRaises(OpsError) as caught:
            topic_plan.build(self.ops, self.vault, dry_run=True)
        message = str(caught.exception)
        self.assertIn("BPC-157", message)
        self.assertIn("Q2：likely_source", message)
        # A standard number is not a product name; a named item with a stated reason passes.
        self.decide([{"id": "Q1", "question": "ISO 9001 与 ISO-14001 的区别", "covers": ["T001"], "likely_source": "standard"},
                     {"id": "Q2", "question": "SUS304 在食品设备中的应用", "covers": ["T002"], "likely_source": "association",
                      "name_reason": "材料牌号，标准里有"}])
        self.assertEqual(topic_plan.build(self.ops, self.vault, dry_run=True)["questions"], 2)

    def test_named_items_skips_standards_and_specs_but_catches_codes(self) -> None:
        for text in ["ASTM A312 与 ASME B16.5 的区别", "ICH Q11 和 GB/T 1234 讲什么", "ISO 9001 与 ISO-14001",
                     "DN50 PN16 法兰", "IP67 防护等级", "C18 色谱柱与 UV214 检测", "SS316L 与 Q235B", "AC220V DC24V 电源", "N95 口罩"]:
            self.assertEqual(topic_plan.named_items(text), [], text)
        for text, name in [("BPC-157 是什么", "BPC-157"), ("GLP-1 类多肽", "GLP-1"), ("CJC1295 的结构", "CJC1295"),
                           ("5-AMINO 的用途", "5-AMINO"), ("GHK-Cu 的铜配位", "GHK-Cu"), ("MOTS-c 的序列", "MOTS-c"),
                           ("SS-31 的命名", "SS-31")]:
            self.assertIn(name, topic_plan.named_items(text), text)

    def test_build_refuses_identity_questions_and_bad_source_kind(self) -> None:
        topic_plan.prepare(self.ops, self.vault)
        self.decide([{"id": "Q1", "question": "这两种多肽简称指什么", "covers": ["T001"], "likely_source": "academic"},
                     {"id": "Q2", "question": "两种干燥机怎么区分", "covers": ["T002"], "likely_source": "vendor"}])
        with self.assertRaises(OpsError) as caught:
            topic_plan.build(self.ops, self.vault, dry_run=True)
        message = str(caught.exception)
        self.assertIn("Q1：「这两种多肽简称指什么」在问具体物料的身份", message)
        self.assertIn("Q2：「两种干燥机怎么区分」在问具体物料的身份", message)
        self.assertIn("Q2：likely_source", message)
        self.decide([{"id": "Q1", "question": "真空干燥机的工作原理", "covers": ["T001"], "likely_source": "handbook"},
                     {"id": "Q2", "question": "带式与箱式干燥机的区别", "covers": ["T002"], "likely_source": "association"}])
        dry = topic_plan.build(self.ops, self.vault, dry_run=True)
        items = json.loads(Path(dry["input"]).read_text(encoding="utf-8"))["items"]
        self.assertEqual(sorted(i["likely_source"] for i in items), ["association", "handbook"])

    def test_overview_lines_reads_the_first_table_of_the_overview_page(self) -> None:
        page = self.vault / "03_正式知识/10_客户知识/20_产品资料/产品-总览.md"
        page.parent.mkdir(parents=True)
        page.write_text("# 产品-总览\n\n## 产品目录\n\n| 中文类别 | 分类页 |\n| --- | --- |\n"
                        "| [[02_源资料/产品分类/化妆品\\|化妆品多肽]] | [[a\\|b]] |\n| **GLP 多肽系列** | x |\n\n说明文字\n\n"
                        "| 名称 | 编码 |\n| --- | --- |\n| 别的表 | 1 |\n\n## 参数\n\n| 名称 | 编码 |\n| --- | --- |\n| 型号 | 2 |\n",
                        encoding="utf-8")
        self.assertEqual(topic_plan.overview_lines(self.vault), ["化妆品多肽", "GLP 多肽系列"])
        page.write_text("# 产品-总览\n\n## 参数\n\n| 名称 |\n| --- |\n| 型号 |\n\n## 产品介绍\n\n| 类别 |\n| --- |\n| 序列类多肽 |\n",
                        encoding="utf-8")
        self.assertEqual(topic_plan.overview_lines(self.vault), ["序列类多肽"])

    def test_build_cuts_rounds_and_research_writes_the_plan(self) -> None:
        topic_plan.prepare(self.ops, self.vault)
        self.decide([{"id": "Q1", "question": "真空干燥机的工作原理", "covers": ["T001"], "keywords": ["K001"],
                      "aliases": ["vacuum dryer principle"], "priority": "high", "likely_source": "media"},
                     {"id": "Q2", "question": "带式干燥在食品加工中的应用", "covers": ["T002"], "likely_source": "association"}])
        dry = topic_plan.build(self.ops, self.vault, round_size=1, dry_run=True)
        self.assertEqual((dry["questions"], dry["rounds"], dry["this_round"]), (2, 2, 1))
        data = json.loads(Path(dry["input"]).read_text(encoding="utf-8"))
        first = data["items"][0]
        self.assertEqual(first["question"], "真空干燥机的工作原理")
        self.assertTrue(first["key"].startswith("TOP-"))
        self.assertEqual(first["aliases"], ["vacuum dryer principle", "真空干燥机", "vacuum dryer"])
        self.assertEqual(data["exclusions"]["domains"], ["rival.com"])
        result = topic_plan.build(self.ops, self.vault, round_size=1)
        self.assertEqual(result["research"]["imported"], 1)
        state = self.vault / "05_数据与审核/70_构建状态/research"
        page = (state / "plan.md").read_text(encoding="utf-8")
        self.assertIn("| 话题库 |", page)
        self.assertIn("真空干燥机的工作原理", page)
        self.assertIn("示例机械的工厂有多大", page)  # set-aside client title listed for the client
        config = json.loads((self.vault / "05_数据与审核/70_构建状态/kb-config.json").read_text(encoding="utf-8"))
        self.assertEqual(config["deny_terms"], ["RivalCo"])
        # This skill wrote nothing in the knowledge base itself: only research.py's files are there.
        self.assertEqual(sorted(p.name for p in state.iterdir()), ["plan.json", "plan.md", "research-exclusions.json"])


if __name__ == "__main__":
    unittest.main()
