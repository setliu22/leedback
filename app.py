import json
import os
import random
import re
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

from tutor import (TutorError, import_instructions, instructions, migrate_submission,
                   normalize_import_paste, parse_edit, parse_import, parse_reply,
                   reply_object, validate_problem)


ROOT = Path(__file__).resolve().parent


def db():
    path = os.environ.get("LEEDBACK_DB", str(ROOT / "leedback.sqlite3"))
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("""CREATE TABLE IF NOT EXISTS attempts (
        id INTEGER PRIMARY KEY, problem TEXT NOT NULL, created TEXT NOT NULL
        DEFAULT CURRENT_TIMESTAMP, version INTEGER NOT NULL DEFAULT 0, data TEXT NOT NULL
    )""")
    conn.execute("""CREATE TABLE IF NOT EXISTS reviews (
        id INTEGER PRIMARY KEY, attempt_id INTEGER NOT NULL REFERENCES attempts(id),
        reviewed TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP, rating TEXT NOT NULL,
        interval_days INTEGER NOT NULL, due TEXT NOT NULL
    )""")
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        for row in records(conn):
            data = row["data"]
            migrated = migrate_submission(int(row["problem"]) if row["problem"] else None, data)
            if migrated != data:
                conn.execute("UPDATE attempts SET data=?, version=version+1 WHERE id=?",
                             (json.dumps(migrated), row["id"]))
    return conn


def records(conn, where="", args=()):
    return [dict(row, data=json.loads(row["data"])) for row in conn.execute(
        "SELECT * FROM attempts " + where + " ORDER BY id DESC", args)]


def next_stage(data):
    diagnosis = data.get("revision", data.get("diagnosis"))
    if not diagnosis:
        expected = "diagnose"
    elif diagnosis["question"]:
        expected = "probe"
    else:
        expected = next((candidate for candidate in
                         ("practice", "practice_answer", "retest", "assessment")
                         if candidate not in data), None)
        if expected == "assessment":
            expected = "assess"
    return expected


def advance(conn, row, stage, response):
    data = row["data"].copy()
    expected = next_stage(data)
    if stage != expected or stage is None:
        raise TutorError("This step has already changed. Reload the attempt.")
    if stage in ("probe", "practice_answer", "assess") and not response:
        raise TutorError("Enter a response before continuing.")
    if stage in ("diagnose", "probe"):
        previous = []
        for prior in records(conn, "WHERE id < ?", (row["id"],)):
            prior_data = prior["data"]
            if "diagnosis" in prior_data:
                hypothesis = prior_data.get("revision", prior_data["diagnosis"])
                item = {"skill": hypothesis["skill"]}
                if row["problem"] and row["problem"] == prior["problem"]:
                    item["same_problem"] = True
                    item["confidence"] = hypothesis["confidence"]
                previous.append(item)
        previous.sort(key=lambda item: not item.get("same_problem"))
        context = dict(data, prior_skills=previous[:30])
        if stage == "probe":
            context["probe_answer"] = response
            revision = paste_tutor_reply("diagnose", context)
            if revision is None:
                return
            data.update(revision=revision, probe_answer=response)
        else:
            data["diagnosis"] = paste_tutor_reply(stage, context)
    elif stage == "practice_answer":
        data[stage] = response
    elif stage == "assess":
        context = {"problem": data["problem"], "exercise": data["retest"], "response": response}
        data["assessment"] = paste_tutor_reply(stage, context)
        data["retest_answer"] = response
        data["retest_at"] = conn.execute("SELECT CURRENT_TIMESTAMP").fetchone()[0]
    else:
        context = {"problem": data["problem"], "diagnosis": active_diagnosis(data)}
        if stage == "retest":
            context["practice_question"] = data["practice"]["question"]
        data[stage] = paste_tutor_reply(stage, context)
    if any(value is None for value in data.values()):
        return
    with conn:
        updated = conn.execute("UPDATE attempts SET data=?, version=version+1 WHERE id=? AND version=?",
                               (json.dumps(data), row["id"], row["version"]))
        if not updated.rowcount:
            raise TutorError("This attempt changed. Reload to see the saved step.")


def show(text):
    # Keep pasted code and model responses from emitting terminal control sequences.
    print("".join(char if char in "\n\t" or char.isprintable() else repr(char)[1:-1]
                  for char in text))


def read_block(label, optional=False):
    print(label + " (finish with :end on its own line, or cancel with :back)")
    lines = []
    while True:
        line = input()
        if line == ":back":
            return None
        if line == ":end":
            result = "\n".join(lines).strip()
            if len(result) <= 16000 and (result or optional):
                return result
            print("Enter between 1 and 16,000 characters, or use :back.")
            lines.clear()
        else:
            lines.append(line)


def read_response():
    print("\nType your answer and press Enter. Use :back to cancel.")
    while True:
        response = input("> ").strip()
        if response == ":back":
            return None
        if 0 < len(response) <= 16000:
            return response
        print("Enter an answer between 1 and 16,000 characters, or use :back.")


def get_attempt(conn, attempt_id):
    return next(iter(records(conn, "WHERE id = ?", (attempt_id,))), None)


def create_attempt(conn):
    problem = input("LeetCode ID (optional, Enter to skip): ").strip()
    if problem and (not re.fullmatch(r"[0-9]{1,9}", problem) or not int(problem)):
        print("Enter a positive numeric LeetCode ID.")
        return None
    notes = read_block("Paste code or notes")
    if notes is None:
        return None
    reasoning = read_block("Explain your reasoning and where you got stuck")
    if reasoning is None:
        return None
    statement = read_block("Paste the original problem statement (optional)", optional=True)
    if statement is None:
        return None
    tags = input("Problem topics, separated by commas (optional): ").strip()
    if tags == ":back":
        return None
    metadata = validate_problem(dict(leetcode_id=int(problem) if problem else None,
                                     statement=statement or None,
                                     topics=[tag for tag in tags.split(",") if tag.strip()]))
    return save_attempt(conn, str(metadata["leetcode_id"] or ""),
                        dict(problem=metadata, attempt=dict(notes=notes, reasoning=reasoning)))


def save_attempt(conn, problem, data):
    with conn:
        cursor = conn.execute("INSERT INTO attempts (problem, data) VALUES (?, ?)",
                              (problem, json.dumps(data)))
    return cursor.lastrowid


def save_import(conn, problem, data):
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        for row in records(conn, "WHERE problem = ?", (problem,)):
            saved = row["data"]
            # Older imports may lack metadata that was later added to the saved attempt.
            if (all(saved.get(key) == value for key, value in data.items() if key != "problem")
                    and all(not value or saved["problem"][key] == value
                            for key, value in data["problem"].items())):
                print("Already saved. Opening " + title(row) + ".")
                return row["id"]
        cursor = conn.execute("INSERT INTO attempts (problem, data) VALUES (?, ?)",
                              (problem, json.dumps(data)))
        return cursor.lastrowid


def edit_attempt(conn, row):
    data = row["data"]
    editable = {key: data[key] for key in ("problem", "attempt", "diagnosis", "revision", "practice", "retest")
                if key in data}
    print("\nCopy the saved JSON below, revise the fields you want, then paste the full object.")
    print("Your saved responses and review history carry over.")
    print(json.dumps(editable, indent=2, ensure_ascii=True))
    while True:
        content = read_json_paste("Paste the edited JSON and press Enter.", max_length=None)
        if content is None:
            return
        try:
            edited = parse_edit(content, editable, data)
        except TutorError as error:
            show(str(error))
            continue
        break
    if edited == editable:
        print("No changes to save.")
        return
    with conn:
        updated = conn.execute("UPDATE attempts SET problem=?, data=?, version=version+1 "
                               "WHERE id=? AND version=?",
                               (str(edited["problem"]["leetcode_id"] or ""),
                                json.dumps(dict(data, **edited)), row["id"], row["version"]))
    print("Saved changes." if updated.rowcount else "This attempt changed. Reopen it to edit the latest copy.")


def delete_attempt(conn, row):
    print("Delete {} and its review history?".format(title(row)))
    if choose({"d": "Delete permanently", "b": "Keep attempt"}) == "b":
        return False
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if get_attempt(conn, row["id"]) != row:
            print("The attempt changed. Reopen it before deleting.")
            return False
        conn.execute("DELETE FROM reviews WHERE attempt_id = ?", (row["id"],))
        conn.execute("DELETE FROM attempts WHERE id = ?", (row["id"],))
    print("Deleted " + title(row) + ".")
    return True


def title(row):
    if row["problem"]:
        return "Attempt {} · LeetCode #{}".format(row["id"], row["problem"])
    return "Attempt {}".format(row["id"])


def show_hypothesis(diagnosis):
    show("{} · {} confidence".format(diagnosis["skill"], diagnosis["confidence"]))
    show("Evidence: " + diagnosis["evidence"])
    show(diagnosis["explanation"])


def active_diagnosis(data):
    return data.get("revision", data.get("diagnosis"))


def select_attempt(rows):
    if not rows:
        print("No saved attempts yet.")
        return None
    options = {}
    for row in rows:
        data = row["data"]
        diagnosis = active_diagnosis(data)
        problem = "LeetCode #{}".format(row["problem"]) if row["problem"] else "Unnumbered problem"
        summary = diagnosis["skill"] if diagnosis else data["attempt"]["notes"].splitlines()[0]
        if len(summary) > 80:
            summary = summary[:77] + "..."
        options[str(row["id"])] = "{} · {} · {} UTC".format(
            problem, " ".join(summary.split()), row["created"])
    options["b"] = "Back"
    selected = choose(options)
    return int(selected) if selected != "b" else None


def show_assessment(data):
    assessment = data["assessment"]
    show("Retest on {} UTC · {} (provisional)".format(data["retest_at"], assessment["outcome"]))
    show(assessment["feedback"])


def show_key(exercise):
    show("Reference answer\n" + exercise["answer_key"])
    print("Validation cases")
    for number, case in enumerate(exercise["validation_cases"], start=1):
        show("  Case {}\n    Input: {}\n    Expected output: {}".format(
            number, case["input"], case["expected_output"]))
    if "legacy_cases" in exercise:
        show(exercise["legacy_cases"])


def show_problem(problem):
    show("\nOriginal problem statement\n" + (problem["statement"] or "No statement saved."))
    show("Topics: " + (", ".join(problem["topics"]) or "No topics saved."))


def show_submission(row):
    data = row["data"]
    show("\n" + title(row) + " · Saved " + row["created"] + " UTC")
    show_problem(data["problem"])
    show("\nCode or notes\n" + data["attempt"]["notes"])
    show("\nReasoning\n" + data["attempt"]["reasoning"])
    if "diagnosis" in data:
        print("\nDiagnosis hypothesis")
        diagnosis = data["diagnosis"]
        show_hypothesis(diagnosis)
        if diagnosis["question"]:
            show("Follow-up: " + diagnosis["question"])
    for field in ("practice", "retest"):
        if field in data:
            print("\n{} · Unverified exercise".format(field.capitalize()))
            show(data[field]["question"])
            show_key(data[field])


ACTIONS = {
    "diagnose": "Diagnose this attempt",
    "probe": "Answer the follow-up",
    "practice": "Generate a practice exercise",
    "practice_answer": "Save a practice response",
    "retest": "Generate a fresh retest",
    "assess": "Save and assess a retest response",
}


def view_attempt(conn, attempt_id):
    displayed = None
    while True:
        row = get_attempt(conn, attempt_id)
        if row is None:
            print("This attempt is no longer available.")
            return
        data = row["data"]
        stage = next_stage(data)
        if row != displayed:
            show_attempt_summary(row, stage)
            displayed = row
        options = {}
        if stage:
            options["1"] = ACTIONS[stage]
        if "practice" in data:
            options["p"] = "Reveal practice answer key and cases"
        if "retest" in data:
            options["r"] = "Reveal retest answer key and cases"
        options["n"] = "Read attempt notes"
        options["v"] = "Read full submission (includes practice answers)"
        options["e"] = "Edit saved attempt"
        if row["problem"]:
            options["h"] = "Submission history for this problem"
        options.update(d="Delete attempt", b="Back to menu")
        selection = choose(options)
        if selection == "b":
            return
        if selection == "d":
            if delete_attempt(conn, row):
                return
        elif selection == "h":
            selected = select_attempt(records(conn, "WHERE problem = ?", (row["problem"],)))
            if selected is not None:
                attempt_id = selected
        elif selection == "n":
            show("Code or notes\n" + data["attempt"]["notes"])
            show("Reasoning\n" + data["attempt"]["reasoning"])
        elif selection == "v":
            show_submission(row)
        elif selection == "e":
            edit_attempt(conn, row)
        elif selection == "p":
            show_key(data["practice"])
        elif selection == "r":
            show_key(data["retest"])
        else:
            response = ""
            if stage in ("probe", "practice_answer", "assess"):
                response = read_response()
                if response is None:
                    continue
            while True:
                try:
                    advance(conn, row, stage, response)
                    break
                except TutorError as error:
                    show(str(error))
                    if choose({"r": "Retry this step", "b": "Back to attempt"}) == "b":
                        break


def show_attempt_summary(row, stage):
    data = row["data"]
    print("\n" + title(row))
    if data["problem"]["topics"]:
        show("Topics: " + ", ".join(data["problem"]["topics"]))
    if "diagnosis" in data:
        print("\nDiagnosis hypothesis")
        show_hypothesis(data["diagnosis"])
    if "probe_answer" in data:
        show("Follow-up: " + data["diagnosis"]["question"])
        show("Your answer: " + data["probe_answer"])
        print("\nUpdated hypothesis")
        show_hypothesis(data["revision"])
    elif stage == "probe":
        show("Follow-up: " + data["diagnosis"]["question"])
    for key in ("practice", "retest"):
        if key in data:
            print("\n{} · Unverified exercise".format(key.capitalize()))
            show(data[key]["question"])
    if "practice_answer" in data:
        show("Your practice response:\n" + data["practice_answer"])
    if "assessment" in data:
        show("Your retest response:\n" + data["retest_answer"])
        show_assessment(data)


def show_skills(conn):
    skills = {}
    for row in records(conn):
        diagnosis = active_diagnosis(row["data"])
        if diagnosis:
            skill = diagnosis["skill"]
            skills.setdefault(skill.casefold(), (skill, []))[1].append((row, diagnosis))
    if not skills:
        print("No skill evidence yet. Diagnose an attempt to record an observation.")
    for label, observations in sorted(skills.values()):
        show("\n" + label)
        for row, diagnosis in reversed(observations):
            print("  {} · {} UTC · {} confidence".format(
                title(row), row["created"], diagnosis["confidence"]))
            show("  Evidence: " + diagnosis["evidence"])
            if "assessment" in row["data"]:
                show_assessment(row["data"])


def choose(options):
    print()
    for key, label in options.items():
        show("  {}  {}".format(key, label))
    while True:
        selection = input("> ").strip().lower()
        if selection in options:
            return selection
        print("Choose one of the listed options.")


def paste_tutor_reply(stage, context):
    print("\nCopy the prompt below into your AI chat.")
    print("\n" + instructions(stage) + "\n")
    print(json.dumps(context, indent=2, ensure_ascii=True))
    reply = read_json_paste()
    if reply is None:
        return None
    return parse_reply(stage, context, reply)


def import_attempt(conn):
    print("Paste this request into the ChatGPT conversation about your attempt:\n")
    print(import_instructions())
    while True:
        reply = read_json_paste()
        if reply is None:
            return None
        try:
            problem, data = parse_import(reply)
        except TutorError as error:
            show(str(error))
            continue
        return save_import(conn, problem, data)


def read_json_paste(label="Paste ChatGPT's JSON reply and press Enter.", max_length=16000):
    print("\n" + label + " Use :back to cancel.")
    print("If the paste is incomplete, type :end on its own line to check it.")
    lines = []
    length = 0
    while True:
        line = input()
        if line == ":back":
            return None
        submit = line == ":end"
        if not submit:
            length += len(line) + bool(lines)
            if max_length is not None and length > max_length:
                print("The paste exceeds 16,000 characters. Finish with :end or cancel with :back.")
                while line not in (":end", ":back"):
                    line = input()
                return "" if line == ":end" else None
            lines.append(line)
            if not line.rstrip().endswith(("}", "]", "```")):
                continue
        reply = normalize_import_paste("\n".join(lines).strip())
        if submit:
            return reply
        try:
            reply_object(reply)
        except (ValueError, IndexError, RecursionError):
            if reply.startswith("```"):
                if "\n" not in reply or not reply.endswith("```"):
                    continue
            else:
                # Ignore delimiters inside strings when checking whether a malformed
                # reply has reached its outer closing delimiter.
                delimiters = re.findall(r'"(?:\\.|[^"\\])*"|[{}\[\]]', reply)
                depth = sum(1 if token in ("{", "[") else -1
                            for token in delimiters if len(token) == 1)
                if depth > 0:
                    continue
        return reply


def due_cards(conn, today):
    latest = {row["attempt_id"]: row for row in conn.execute("""
        SELECT * FROM reviews WHERE id IN (SELECT MAX(id) FROM reviews GROUP BY attempt_id)
    """)}
    cards = []
    for row in reversed(records(conn)):
        if "practice" not in row["data"] or active_diagnosis(row["data"])["question"]:
            continue
        review = latest.get(row["id"])
        due = review["due"] if review else row["created"][:10]
        if due <= today.isoformat():
            cards.append((due, row, review))
    return sorted(cards, key=lambda card: (card[0], card[1]["id"]))


def review_due(conn):
    today = date.today()
    cards = due_cards(conn, today)
    if not cards:
        print("No questions due today.")
        for row in records(conn):
            if "practice" in row["data"] and next_stage(row["data"]) == "probe":
                print("Complete the follow-up in {} to make its practice question available for review."
                      .format(title(row)))
        return
    print("{} due".format(len(cards)))
    for _, row, previous in cards:
        exercise = row["data"]["practice"]
        print("\n" + title(row) + " · Unverified exercise")
        show(exercise["question"])
        if choose({"1": "Reveal answer", "b": "Back to menu"}) == "b":
            return
        show_key(exercise)
        rating = choose({"1": "Again · review tomorrow", "2": "Got it · increase interval",
                         "s": "Skip", "b": "Back to menu"})
        if rating == "b":
            return
        if rating == "s":
            continue
        prior_days = previous["interval_days"] if previous else 0
        interval = 1 if rating == "1" else min(90, max(3, 2 * prior_days))
        due = (today + timedelta(days=interval)).isoformat()
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if get_attempt(conn, row["id"]) != row:
                print("This attempt changed. Reopen reviews to continue.")
                return
            conn.execute("INSERT INTO reviews (attempt_id, rating, interval_days, due) VALUES (?, ?, ?, ?)",
                         (row["id"], "again" if rating == "1" else "got it", interval, due))
        print("Next review: " + due)


def practice_by_topic(conn):
    topics = {}
    for row in records(conn):
        data = row["data"]
        questions = [(row, field) for field in ("practice", "retest") if field in data]
        if questions:
            for label in data["problem"]["topics"]:
                topics.setdefault(label.casefold(), (label, []))[1].extend(questions)
    if not topics:
        print("No saved questions with topics yet. Add topics to a saved attempt or import one with topics.")
        return
    entries = sorted(topics.values(), key=lambda item: item[0].casefold())
    options = {str(index): "{} ({})".format(label, len(questions))
               for index, (label, questions) in enumerate(entries, start=1)}
    options["b"] = "Back to menu"
    while True:
        selection = choose(options)
        if selection == "b":
            return
        label, questions = entries[int(selection) - 1]
        show_random_question(label, questions)


def show_random_question(label, questions):
    selected = random.choice(questions)
    while True:
        row, field = selected
        exercise = row["data"][field]
        show("\n{} · {} · {} · Unverified exercise".format(label, title(row), field.capitalize()))
        show(exercise["question"])
        options = {"1": "Reveal answer", "o": "Read original problem"}
        if len(questions) > 1:
            options["2"] = "Another question on this topic"
        options["b"] = "Back to topics"
        while True:
            selection = choose(options)
            if selection == "b":
                return
            if selection == "1":
                show_key(exercise)
            elif selection == "o":
                show_problem(row["data"]["problem"])
            else:
                selected = random.choice([question for question in questions if question != selected])
                break


def main():
    print("Leedback · LeetCode learning journal")
    with closing(db()) as conn:
        while True:
            selection = choose({"1": "Review due questions", "2": "Skill evidence",
                                "3": "Import from ChatGPT", "4": "Open saved attempt or submission history",
                                "5": "New attempt", "6": "Practice by topic", "q": "Quit"})
            if selection == "q":
                return
            if selection == "1":
                review_due(conn)
                continue
            if selection == "2":
                show_skills(conn)
                continue
            if selection == "6":
                practice_by_topic(conn)
                continue
            if selection == "3":
                attempt_id = import_attempt(conn)
            elif selection == "5":
                attempt_id = create_attempt(conn)
            else:
                attempt_id = select_attempt(records(conn))
            if attempt_id is not None:
                view_attempt(conn, attempt_id)


if __name__ == "__main__":
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        print()
