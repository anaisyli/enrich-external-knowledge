"""research_run.py, offline parts: the next batch skips answered items; progress counts; search filters noise."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import research_run  # noqa: E402


class ResearchRunTests(unittest.TestCase):
    def test_next_skips_items_that_already_have_an_answer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            state = vault / research_run.STATE
            state.mkdir(parents=True)
            todo = [{"gap_key": f"TOP-{i}", "question": f"q{i}", "budget": {"searches": 3, "pages": 5},
                     "covered_topics": ["a", "b", "c", "d", "e"]} for i in range(6)]
            (state / "todo.jsonl").write_text("".join(json.dumps(t) + "\n" for t in todo), encoding="utf-8")
            (state / "context.json").write_text(json.dumps({"products": ["真空带式干燥机"]}, ensure_ascii=False), encoding="utf-8")
            (state / "answer-TOP-0.jsonl").write_text(json.dumps({"gap_key": "TOP-0", "status": "done"}) + "\n", encoding="utf-8")
            batch = research_run.next_items(vault, 3)
            self.assertEqual(batch["left"], 5)
            self.assertEqual([b["gap_key"] for b in batch["batch"]], ["TOP-1", "TOP-2", "TOP-3"])
            self.assertEqual(len(batch["batch"][0]["covered_topics"]), 4)
            self.assertEqual(batch["context"]["products"], ["真空带式干燥机"])
            self.assertEqual(research_run.progress(vault)["answers_waiting_collect"], 1)

    def test_web_results_unrelated_to_the_query_are_dropped(self) -> None:
        rows = [{"title": "阿凡达 火与烬 在线观看", "url": "https://v.qq.com/x"},
                {"title": "Vacuum belt drying of fruit extracts", "url": "https://doi.org/x"}]
        self.assertEqual(research_run.relevant(rows, "vacuum belt dryer principle"), rows[1:])


if __name__ == "__main__":
    unittest.main()
