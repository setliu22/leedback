import json
import os
import re
import sqlite3
from contextlib import closing
from pathlib import Path

from tutor import TutorError, instructions, parse_reply


ROOT = Path(__file__).resolve().parent


def db():
    path = os.environ.get("LEEDBACK_DB", str(ROOT / "leedback.sqlite3"))
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE IF NOT EXISTS attempts (
        id INTEGER PRIMARY KEY, problem TEXT NOT NULL, created TEXT NOT NULL
        DEFAULT CURRENT_TIMESTAMP, version INTEGER NOT NULL DEFAULT 0, data TEXT NOT NULL
    )""")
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
        context = dict(data, problem=row["problem"], prior_skills=previous[:30])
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
        data["assessment"] = paste_tutor_reply(stage, {"exercise": data["retest"], "response": response})
        data["retest_answer"] = response
        data["retest_at"] = conn.execute("SELECT CURRENT_TIMESTAMP").fetchone()[0]
    else:
        context = {"diagnosis": active_diagnosis(data)}
        if stage == "retest":
            context["practice_prompt"] = data["practice"]["prompt"]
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


def read_block(label):
    print(label + " (finish with :end on its own line, or cancel with :back)")
    lines = []
    while True:
        line = input()
        if line == ":back":
            return None
        if line == ":end":
            result = "\n".join(lines).strip()
            if 0 < len(result) <= 16000:
                return result
            print("Enter between 1 and 16,000 characters, or use :back.")
            lines.clear()
        else:
            lines.append(line)


def get_attempt(conn, attempt_id):
    return records(conn, "WHERE id = ?", (attempt_id,))[0]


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
    with conn:
        cursor = conn.execute("INSERT INTO attempts (problem, data) VALUES (?, ?)",
                              (str(int(problem)) if problem else "",
                               json.dumps(dict(notes=notes, reasoning=reasoning))))
    return cursor.lastrowid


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


def show_related(conn, row):
    if not row["problem"]:
        return
    for prior in records(conn, "WHERE problem = ? AND id != ?", (row["problem"], row["id"])):
        diagnosis = active_diagnosis(prior["data"])
        detail = " · " + diagnosis["skill"] if diagnosis else ""
        show("Related: " + title(prior) + detail)


def show_assessment(data):
    assessment = data["assessment"]
    show("Retest on {} UTC · {} (provisional)".format(data["retest_at"], assessment["outcome"]))
    show(assessment["feedback"])


def show_key(exercise):
    show("Reference answer\n" + exercise["answer_key"])
    show("Validation cases\n" + exercise["cases"])


ACTIONS = {
    "diagnose": "Diagnose this attempt",
    "probe": "Answer the follow-up",
    "practice": "Generate a practice exercise",
    "practice_answer": "Save a practice response",
    "retest": "Generate a fresh retest",
    "assess": "Save and assess a retest response",
}


def view_attempt(conn, attempt_id):
    while True:
        row = get_attempt(conn, attempt_id)
        data = row["data"]
        stage = next_stage(data)
        print("\n" + title(row))
        show_related(conn, row)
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
                show(data[key]["prompt"])
        if "practice_answer" in data:
            show("Your practice response:\n" + data["practice_answer"])
        if "assessment" in data:
            show("Your retest response:\n" + data["retest_answer"])
            show_assessment(data)
        options = {}
        if stage:
            options["1"] = ACTIONS[stage]
        if "practice" in data:
            options["p"] = "Reveal practice answer key and cases"
        if "retest" in data:
            options["r"] = "Reveal retest answer key and cases"
        options.update(n="Read attempt notes", b="Back to menu")
        selection = choose(options)
        if selection == "b":
            return
        if selection == "n":
            show("Code or notes\n" + data["notes"])
            show("Reasoning\n" + data["reasoning"])
        elif selection == "p":
            show_key(data["practice"])
        elif selection == "r":
            show_key(data["retest"])
        else:
            response = ""
            if stage in ("probe", "practice_answer", "assess"):
                response = read_block("Your response")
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
    reply = read_block("\nPaste the chat's JSON reply")
    if reply is None:
        return None
    return parse_reply(stage, context, reply)


def main():
    print("Leedback · LeetCode learning journal")
    with closing(db()) as conn:
        while True:
            selection = choose({"1": "Open saved attempt", "2": "Skill evidence",
                                "3": "New attempt", "q": "Quit"})
            if selection == "q":
                return
            if selection == "2":
                show_skills(conn)
                continue
            if selection == "3":
                attempt_id = create_attempt(conn)
            else:
                options = {str(row["id"]): "{} · {} UTC".format(title(row), row["created"])
                           for row in records(conn)}
                if not options:
                    print("No saved attempts yet.")
                    continue
                options["b"] = "Back to menu"
                selected = choose(options)
                attempt_id = int(selected) if selected != "b" else None
            if attempt_id is not None:
                view_attempt(conn, attempt_id)


if __name__ == "__main__":
    try:
        main()
    except (EOFError, KeyboardInterrupt):
        print()
