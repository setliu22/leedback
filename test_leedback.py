import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tutor import TutorError, parse_import


ROOT = Path(__file__).resolve().parent


def submission():
    return {
        "problem": {
            "leetcode_id": 42,
            "statement": "Return the number of connected components.",
            "topics": ["Graphs", " graphs ", "Depth-First Search"],
        },
        "attempt": {"notes": "I only visited node zero.", "reasoning": "I assumed connectivity."},
        "diagnosis": {
            "skill": "Visiting disconnected components",
            "evidence": "I only visited node zero.",
            "explanation": "The loop must consider every node.",
            "confidence": "high",
            "question": "",
        },
        "practice": {
            "question": "How many groups are there?",
            "answer_key": "Start a traversal in each unseen group.",
            "validation_cases": [
                {"input": "No nodes", "expected_output": "0"},
                {"input": "One isolated node", "expected_output": "1"},
            ],
        },
    }


class ImportTests(unittest.TestCase):
    def test_structured_import_keeps_original_and_practice_questions_separate(self):
        problem, data = parse_import(json.dumps(submission()))
        self.assertEqual(problem, "42")
        self.assertEqual(data["problem"]["statement"], "Return the number of connected components.")
        self.assertEqual(data["problem"]["topics"], ["Graphs", "Depth-First Search"])
        self.assertEqual(data["practice"]["question"], "How many groups are there?")

    def test_invalid_case_identifies_the_nested_field(self):
        data = submission()
        del data["practice"]["validation_cases"][1]["expected_output"]
        with self.assertRaisesRegex(TutorError, r"practice\.validation_cases\[1\]\.expected_output"):
            parse_import(json.dumps(data))

    def test_duplicate_json_field_is_rejected(self):
        content = json.dumps(submission()).replace('"leetcode_id": 42', '"leetcode_id": 42, "leetcode_id": 43')
        with self.assertRaisesRegex(TutorError, "Duplicate JSON field leetcode_id"):
            parse_import(content)


class TerminalTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "test.sqlite3"

    def run_app(self, *lines):
        result = subprocess.run(
            [sys.executable, str(ROOT / "app.py")], input="\n".join((*lines, "")),
            text=True, capture_output=True, env=dict(os.environ, LEEDBACK_DB=str(self.path)),
            check=True, timeout=10,
        )
        return result.stdout

    def test_topic_menu_draws_only_matching_questions_and_keeps_answers_hidden(self):
        other = submission()
        other["problem"].update(leetcode_id=43, topics=["Strings"])
        other["practice"]["question"] = "Find a repeating substring."
        output = self.run_app("3", json.dumps(submission()), "b", "3", json.dumps(other), "b",
                              "6", "2", "b", "b", "q")
        self.assertEqual(output.count("How many groups are there?"), 2)
        self.assertNotIn("Start a traversal in each unseen group.", output)
        self.assertEqual(output.count("Find a repeating substring."), 1)

    def test_saved_edit_updates_record_in_place_and_uses_topics_in_retest_prompt(self):
        edited = submission()
        edited["problem"].update(leetcode_id=84, topics=["Graph Traversal"])
        self.run_app("3", json.dumps(submission()), "1", "My answer", "b", "q")
        with sqlite3.connect(self.path) as conn:
            conn.execute("INSERT INTO reviews (attempt_id, rating, interval_days, due) "
                         "VALUES (1, 'got it', 3, '2030-01-01')")
        output = self.run_app("4", "1", "e", json.dumps(edited), "1", ":back", "b", "q")
        context = json.JSONDecoder().raw_decode(output.split("Input context follows.")[1].strip())[0]
        self.assertEqual(context["problem"]["topics"], ["Graph Traversal"])
        with sqlite3.connect(self.path) as conn:
            attempt_id, problem, raw = conn.execute("SELECT id, problem, data FROM attempts").fetchone()
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT attempt_id, due FROM reviews").fetchone(), (1, "2030-01-01"))
        self.assertEqual(attempt_id, 1)
        self.assertEqual(problem, "84")
        self.assertEqual(json.loads(raw)["practice_answer"], "My answer")
        self.assertEqual(json.loads(raw)["problem"]["topics"], ["Graph Traversal"])

    def test_manual_attempt_uses_topics_in_diagnosis_and_practice_prompts(self):
        output = self.run_app(
            "5", "42", "I only visited node zero.", ":end", "I assumed connectivity.", ":end",
            "Return the number of connected components.", ":end", "Graphs, Graphs", "1",
            json.dumps(submission()["diagnosis"]), "1", json.dumps(submission()["practice"]), "b", "q",
        )
        prompts = output.split("Input context follows.")[1:]
        self.assertEqual(len(prompts), 2)
        for prompt in prompts:
            context = json.JSONDecoder().raw_decode(prompt.strip())[0]
            self.assertEqual(context["problem"]["topics"], ["Graphs"])
        with sqlite3.connect(self.path) as conn:
            data = json.loads(conn.execute("SELECT data FROM attempts").fetchone()[0])
        self.assertEqual(data["practice"]["question"], "How many groups are there?")

    def test_legacy_database_migrates_without_losing_reviews_or_unstructured_cases(self):
        self.run_app("q")
        modern = submission()
        with sqlite3.connect(self.path) as conn:
            legacy = dict(modern["attempt"], diagnosis=modern["diagnosis"], practice={
                "prompt": "Old question",
                "answer_key": "Old answer",
                "cases": "Think about an empty list and a list with duplicates.",
            }, practice_answer="An earlier response")
            conn.execute("INSERT INTO attempts (id, problem, data) VALUES (1, '42', ?)",
                         (json.dumps(legacy),))
            conn.execute("INSERT INTO reviews (attempt_id, rating, interval_days, due) "
                         "VALUES (1, 'got it', 3, '2030-01-01')")
        self.run_app("q")
        self.run_app("q")
        with sqlite3.connect(self.path) as conn:
            version, raw = conn.execute("SELECT version, data FROM attempts WHERE id=1").fetchone()
            self.assertEqual(conn.execute("SELECT attempt_id, due FROM reviews").fetchone(),
                             (1, "2030-01-01"))
        data = json.loads(raw)
        self.assertEqual(version, 1)
        self.assertEqual(data["problem"], {"leetcode_id": 42, "statement": None, "topics": []})
        self.assertEqual(data["practice"]["question"], "Old question")
        self.assertEqual(data["practice"]["legacy_cases"], legacy["practice"]["cases"])
        self.assertEqual(data["practice_answer"], "An earlier response")


if __name__ == "__main__":
    unittest.main()
