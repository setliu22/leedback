import json
import os
import random
import re
import sqlite3
import subprocess
import sys
import tempfile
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
        changes = []
        for row in records(conn):
            data = row["data"]
            migrated = migrate_submission(int(row["problem"]) if row["problem"] else None, data)
            if migrated != data:
                changes.append((json.dumps(migrated), row["id"]))
        if changes:
            backup_path = back_up_database(Path(path).resolve())
            conn.executemany("UPDATE attempts SET data=?, version=version+1 WHERE id=?", changes)
    if changes:
        show("Saved a pre-migration database backup at " + str(backup_path))
    return conn


def back_up_database(path):
    fd, backup = tempfile.mkstemp(prefix=path.name + ".pre-solutions-", suffix=".sqlite3", dir=path.parent)
    os.close(fd)
    try:
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as source, \
                closing(sqlite3.connect(backup)) as target:
            source.backup(target)
    except (OSError, sqlite3.Error):
        os.unlink(backup)
        raise
    return Path(backup)


def records(conn, where="", args=()):
    return [dict(row, data=json.loads(row["data"])) for row in conn.execute(
        "SELECT * FROM attempts " + where + " ORDER BY id DESC", args)]


def next_stage(data):
    diagnosis = active_diagnosis(data)
    if not diagnosis:
        return "diagnose"
    if diagnosis["question"]:
        return "probe"
    if data["solution"] is None and data["problem"]["statement"]:
        return "solve"
    return None


def advance(conn, row, stage, response):
    data = row["data"].copy()
    expected = next_stage(data)
    if stage != expected or stage is None:
        raise TutorError("This step has already changed. Reload the attempt.")
    if stage == "probe" and not response:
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
            diagnosis = paste_tutor_reply(stage, context)
            if diagnosis is None:
                return
            data["diagnosis"] = diagnosis
    else:
        context = {"problem": data["problem"], "diagnosis": active_diagnosis(data)}
        solution = paste_tutor_reply(stage, context)
        if solution is None:
            return
        data["solution"] = solution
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
                        dict(problem=metadata, attempt=dict(notes=notes, reasoning=reasoning), solution=None))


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
    editable = {key: data[key] for key in ("problem", "attempt", "diagnosis", "revision", "solution")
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


def show_solution(solution):
    if solution is None:
        print("No intended solution saved.")
        return
    show("\nIntended solution\n" + solution["approach"])
    show("\nPython code\n" + (solution["python_code"] or "No Python code saved yet."))
    show("\nTime complexity\n" + solution["time_complexity"])
    show("\nSpace complexity\n" + solution["space_complexity"])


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
    show_solution(data["solution"])


ACTIONS = {
    "diagnose": "Diagnose this attempt",
    "probe": "Answer the follow-up",
    "solve": "Get the intended solution and complexity",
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
        if data["solution"] is not None:
            options["p"] = "Reveal intended solution and complexity"
        options["o"] = "Read original problem"
        options["n"] = "Read attempt notes"
        options["v"] = "Read full submission (includes the intended solution)"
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
            show_solution(data["solution"])
        elif selection == "o":
            show_problem(data["problem"])
        else:
            response = ""
            if stage == "probe":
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
    read_prompt = make_import_prompt()
    if read_prompt is not None:
        print("\nPaste the full JSON here (Command-V or your terminal's paste shortcut), then press Enter.")
        print("Type c to read from the clipboard, t for line-by-line paste, or b to cancel.")
    else:
        print("\nCopy the JSON reply, then choose how to import it.")
    while True:
        pasted = None
        if read_prompt is None:
            typed = choose({"c": "Read JSON from clipboard", "t": "Paste JSON in the terminal",
                            "b": "Cancel import"})
        else:
            try:
                typed, pasted = read_prompt()
            except KeyboardInterrupt:
                return None
        source = typed.lower()
        if source in ("b", ":back"):
            return None
        try:
            if source == "c":
                reply = read_clipboard()
            elif source == "t":
                reply = read_json_paste()
                if reply is None:
                    return None
            elif typed or pasted is not None:
                reply = normalize_import_paste((typed or pasted).strip())
            else:
                continue
            problem, data = parse_import(reply)
        except TutorError as error:
            show(str(error))
            continue
        return save_import(conn, problem, data)


def make_import_prompt():
    if not (sys.stdin.isatty() and sys.stdout.isatty()) or os.environ.get("TERM") == "dumb":
        return None
    try:
        from prompt_toolkit import PromptSession
        from prompt_toolkit.key_binding import KeyBindings
        from prompt_toolkit.keys import Keys
    except ImportError:
        return None

    bindings = KeyBindings()
    pasted = None

    @bindings.add(Keys.BracketedPaste)
    def capture_paste(event):
        nonlocal pasted
        pasted = event.data
        event.current_buffer.reset()

    def message():
        return "> " if pasted is None else "> [Pasted {:,} characters] ".format(len(pasted))

    session = PromptSession(key_bindings=bindings)

    def read():
        nonlocal pasted
        pasted = None
        typed = session.prompt(message)
        return typed.strip(), pasted

    return read


def read_clipboard():
    env = None
    if sys.platform == "darwin":
        commands = [("pbpaste", "-Prefer", "txt")]
        env = dict(os.environ, LC_ALL="en_US.UTF-8")
    elif sys.platform == "win32":
        commands = [("powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                     "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); Get-Clipboard -Raw")]
    else:
        commands = [("wl-paste", "--no-newline", "--type", "text"),
                    ("xclip", "-selection", "clipboard", "-o"), ("xsel", "--clipboard", "--output")]
    for command in commands:
        try:
            result = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.DEVNULL, encoding="utf-8-sig", env=env,
                                    timeout=5, check=True)
        except (OSError, subprocess.SubprocessError, UnicodeDecodeError):
            continue
        if not result.stdout.strip():
            raise TutorError("The clipboard has no text. Copy the JSON reply and try again.")
        return normalize_import_paste(result.stdout.strip())
    raise TutorError("Could not read the clipboard. Try again or choose terminal paste.")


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
        data = row["data"]
        if not data["problem"]["statement"] or not data["solution"] or next_stage(data) == "probe":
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
            data = row["data"]
            if data["solution"] and data["problem"]["statement"] and next_stage(data) == "probe":
                print("Complete the follow-up in {} to make its original problem available for review."
                      .format(title(row)))
        return
    print("{} due".format(len(cards)))
    for _, row, previous in cards:
        data = row["data"]
        print("\n" + title(row))
        show(data["problem"]["statement"])
        if choose({"1": "Reveal intended solution", "b": "Back to menu"}) == "b":
            return
        show_solution(data["solution"])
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
        problem = row["data"]["problem"]
        if problem["statement"]:
            for label in problem["topics"]:
                topics.setdefault(label.casefold(), (label, {}))[1].setdefault(row["problem"] or row["id"], row)
    if not topics:
        print("No saved problems with topics yet. Add a statement and topics to an attempt or import them.")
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
        show_random_problem(label, list(questions.values()))


def show_random_problem(label, problems):
    row = random.choice(problems)
    while True:
        data = row["data"]
        show("\n{} · {}".format(label, title(row)))
        show(data["problem"]["statement"])
        options = {}
        if data["solution"] is not None:
            options["1"] = "Reveal intended solution"
        if len(problems) > 1:
            options["2"] = "Another problem on this topic"
        options["b"] = "Back to topics"
        while True:
            selection = choose(options)
            if selection == "b":
                return
            if selection == "1":
                show_solution(data["solution"])
            else:
                row = random.choice([problem for problem in problems if problem != row])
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
