import importlib.util
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import app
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
        },
        "solution": {
            "approach": "Start a traversal in each unseen group.",
            "python_code": "def count_groups(groups):\n    return len(groups)\n",
            "time_complexity": "O(V + E) for V vertices and E edges.",
            "space_complexity": "O(V) for visited vertices and the stack.",
        },
    }


class ImportTests(unittest.TestCase):
    def test_import_saves_original_problem_and_its_solution(self):
        problem, data = parse_import(json.dumps(submission()))
        self.assertEqual(problem, "42")
        self.assertEqual(data["problem"]["statement"], "Return the number of connected components.")
        self.assertEqual(data["problem"]["topics"], ["Graphs", "Depth-First Search"])
        self.assertEqual(data["solution"], submission()["solution"])

    def test_older_imports_drop_the_removed_diagnosis_question(self):
        old = submission()
        old["diagnosis"]["question"] = "What about an isolated node?"
        _, saved = parse_import(json.dumps(old))
        self.assertEqual(saved["diagnosis"], submission()["diagnosis"])

    def test_invalid_python_code_reports_the_field_and_line(self):
        data = submission()
        data["solution"]["python_code"] = "def count_groups(groups):\nreturn len(groups)"
        with self.assertRaisesRegex(TutorError, r"solution\.python_code.*line 2"):
            parse_import(json.dumps(data))

    def test_missing_complexity_identifies_the_nested_field(self):
        data = submission()
        del data["solution"]["space_complexity"]
        with self.assertRaisesRegex(TutorError, r"solution\.space_complexity"):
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

    def test_topic_menu_draws_only_matching_original_problems_and_keeps_solutions_hidden(self):
        other = submission()
        other["problem"].update(leetcode_id=43, topics=["Strings"], statement="Find a repeating substring.")
        output = self.run_app("3", "t", json.dumps(submission()), "b", "3", "t", json.dumps(other), "b",
                              "6", "2", "b", "b", "q")
        topic_output = output.split("Graphs · Attempt")[1]
        self.assertIn("Return the number of connected components.", topic_output)
        self.assertNotIn("Start a traversal in each unseen group.", topic_output)
        self.assertNotIn("Find a repeating substring.", topic_output)

    def test_saved_edit_updates_solution_in_place_and_preserves_reviews(self):
        edited = submission()
        edited["problem"].update(leetcode_id=84, topics=["Graph Traversal"])
        edited["solution"]["space_complexity"] = "O(V) auxiliary memory."
        self.run_app("3", "t", json.dumps(submission()), "b", "q")
        with sqlite3.connect(self.path) as conn:
            conn.execute("INSERT INTO reviews (attempt_id, rating, interval_days, due) "
                         "VALUES (1, 'got it', 3, '2030-01-01')")
        output = self.run_app("4", "1", "e", json.dumps(edited), "p", "b", "q")
        self.assertIn("Space complexity\nO(V) auxiliary memory.", output)
        with sqlite3.connect(self.path) as conn:
            attempt_id, problem, raw = conn.execute("SELECT id, problem, data FROM attempts").fetchone()
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 1)
            self.assertEqual(conn.execute("SELECT attempt_id, due FROM reviews").fetchone(), (1, "2030-01-01"))
        self.assertEqual(attempt_id, 1)
        self.assertEqual(problem, "84")
        self.assertEqual(json.loads(raw)["solution"], edited["solution"])
        self.assertEqual(json.loads(raw)["problem"]["topics"], ["Graph Traversal"])

    def test_manual_attempt_uses_topics_in_diagnosis_and_solution_prompts(self):
        output = self.run_app(
            "5", "42", "I only visited node zero.", ":end", "I assumed connectivity.", ":end",
            "Return the number of connected components.", ":end", "Graphs, Graphs", "1",
            json.dumps(submission()["diagnosis"]), "1", json.dumps(submission()["solution"]), "b", "q",
        )
        prompts = output.split("Input context follows.")[1:]
        self.assertEqual(len(prompts), 2)
        for prompt in prompts:
            context = json.JSONDecoder().raw_decode(prompt.strip())[0]
            self.assertEqual(context["problem"]["topics"], ["Graphs"])
        with sqlite3.connect(self.path) as conn:
            data = json.loads(conn.execute("SELECT data FROM attempts").fetchone()[0])
        self.assertEqual(data["solution"], submission()["solution"])

    def test_review_shows_original_problem_then_solution_and_records_rating(self):
        data = submission()
        data["diagnosis"]["question"] = "What if there is an isolated node?"
        self.run_app("3", "t", json.dumps(data), "b", "q")
        output = self.run_app("1", "1", "2", "q")
        statement = output.index("Return the number of connected components.")
        self.assertGreater(output.index("Start a traversal in each unseen group."), statement)
        self.assertIn("Python code\ndef count_groups(groups):\n    return len(groups)", output)
        self.assertIn("Time complexity\nO(V + E) for V vertices and E edges.", output)
        with sqlite3.connect(self.path) as conn:
            self.assertEqual(conn.execute("SELECT rating, interval_days FROM reviews").fetchone(), ("got it", 3))

    def test_review_does_not_add_a_rating_if_another_session_already_reviewed_it(self):
        self.run_app("3", "t", json.dumps(submission()), "b", "q")

        def choose_rating(options):
            if "s" not in options:
                return "1"
            with closing(sqlite3.connect(self.path)) as other, other:
                other.execute("INSERT INTO reviews (attempt_id, rating, interval_days, due) "
                              "VALUES (1, 'again', 1, '2030-01-01')")
            return "2"

        with patch.dict(os.environ, LEEDBACK_DB=str(self.path)), closing(app.db()) as conn, \
                patch.object(app, "choose", side_effect=choose_rating), redirect_stdout(io.StringIO()):
            app.review_due(conn)
            self.assertEqual([row[0] for row in conn.execute("SELECT rating FROM reviews")], ["again"])

    def test_existing_attempts_drop_follow_up_data_from_storage_and_views(self):
        self.run_app("q")
        data = submission()
        question = "What if there is an isolated node?"
        answer = "It counts as a component."
        data["diagnosis"]["question"] = question
        data.update(follow_up={"question": question, "answer": answer}, probe_answer=answer,
                    revision=dict(data["diagnosis"], question=""))
        with sqlite3.connect(self.path) as conn:
            conn.execute("INSERT INTO attempts (id, problem, data) VALUES (1, '42', ?)", (json.dumps(data),))
        output = self.run_app("4", "1", "v", "b", "q")
        self.assertNotIn(question, output)
        self.assertNotIn(answer, output)
        self.assertNotIn("  f  ", output)
        with sqlite3.connect(self.path) as conn:
            saved = json.loads(conn.execute("SELECT data FROM attempts").fetchone()[0])
        self.assertEqual(saved, submission())

    def test_topic_practice_uses_a_saved_solution_when_newer_attempt_lacks_one(self):
        self.run_app("3", "t", json.dumps(submission()), "b", "q")
        self.run_app("5", "42", "Another attempt.", ":end", "Testing a different idea.", ":end",
                     "Return the number of connected components.", ":end", "Graphs", "b", "q")
        output = self.run_app("6", "2", "1", "b", "b", "q")
        self.assertIn("Graphs (1)", output)
        self.assertIn("Start a traversal in each unseen group.", output)

    def test_solution_saved_before_python_code_can_still_be_revealed_and_edited(self):
        self.run_app("q")
        data = submission()
        del data["solution"]["python_code"]
        with sqlite3.connect(self.path) as conn:
            conn.execute("INSERT INTO attempts (id, problem, data) VALUES (1, '42', ?)",
                         (json.dumps(data),))
        output = self.run_app("4", "1", "p", "e", json.dumps(submission()), "p", "b", "q")
        self.assertIn("No Python code saved yet.", output)
        self.assertIn("Python code\ndef count_groups(groups):", output)
        with sqlite3.connect(self.path) as conn:
            saved = json.loads(conn.execute("SELECT data FROM attempts").fetchone()[0])
        self.assertEqual(saved["solution"], submission()["solution"])

    @unittest.skipUnless(os.name == "posix" and importlib.util.find_spec("prompt_toolkit"),
                         "requires a POSIX terminal and prompt-toolkit")
    def test_terminal_paste_previews_full_json_and_waits_for_enter(self):
        import pty
        import select

        data = submission()
        data["attempt"]["notes"] += "\n" + "pasted content résumé π.\n" * 900
        payload = "```json\n" + json.dumps(data, ensure_ascii=False, indent=2) + "\n```\n"
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        output = bytearray()

        def read_until(marker):
            deadline = time.monotonic() + 4
            while marker not in output:
                remaining = deadline - time.monotonic()
                if remaining <= 0 or not select.select([master], [], [], remaining)[0]:
                    self.fail("Terminal output did not include {!r}.".format(marker))
                output.extend(os.read(master, 65536))

        with subprocess.Popen([sys.executable, str(ROOT / "app.py")], stdin=slave, stdout=slave, stderr=slave,
                              env=dict(os.environ, LEEDBACK_DB=str(self.path), TERM="xterm-256color",
                                       PROMPT_TOOLKIT_NO_CPR="1")) as process:
            os.close(slave)
            try:
                read_until(b"Quit")
                os.write(master, b"3\r")
                read_until(b"\x1b[?2004h")
                paste = b"\x1b[200~" + payload.encode("utf-8") + b"\x1b[201~"
                while paste:
                    paste = paste[os.write(master, paste):]
                read_until("[Pasted {:,} characters]".format(len(payload)).encode())
                self.assertNotIn(b"pasted content", output)
                with sqlite3.connect(self.path) as conn:
                    self.assertEqual(conn.execute("SELECT COUNT(*) FROM attempts").fetchone(), (0,))
                os.write(master, b"\r")
                read_until(b"Back to menu")
                os.write(master, b"b\rq\r")
                self.assertEqual(process.wait(timeout=4), 0)
            finally:
                if process.poll() is None:
                    process.kill()

        with sqlite3.connect(self.path) as conn:
            saved = json.loads(conn.execute("SELECT data FROM attempts").fetchone()[0])
        self.assertEqual(saved["attempt"]["notes"], data["attempt"]["notes"].strip())
        self.assertEqual(saved["solution"], data["solution"])

    def test_legacy_database_removes_exercises_after_backing_up_and_preserves_reviews(self):
        self.run_app("q")
        modern = submission()
        with sqlite3.connect(self.path) as conn:
            legacy = dict(modern["attempt"], diagnosis=modern["diagnosis"], practice={
                "prompt": "Old question",
                "answer_key": "Old answer",
                "cases": "Think about an empty list and a list with duplicates.",
            }, practice_answer="An earlier response", probe_answer="My follow-up response")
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
        self.assertNotIn("practice", data)
        self.assertNotIn("practice_answer", data)
        self.assertIsNone(data["solution"])
        self.assertNotIn("probe_answer", data)
        backups = list(self.path.parent.glob("*.pre-solutions-*.sqlite3"))
        self.assertEqual(len(backups), 1)
        with sqlite3.connect(backups[0]) as backup:
            original = backup.execute("SELECT data FROM attempts WHERE id=1").fetchone()[0]
        self.assertEqual(json.loads(original), legacy)


if __name__ == "__main__":
    unittest.main()
