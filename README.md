# Leedback

Leedback is a local terminal journal for tracking LeetCode weaknesses and reviewing problems over time. From the project folder, run `python3 app.py` with Python 3.7 or later.

For the interactive paste preview, install `python3 -m pip install -r requirements.txt`.

## Import a weakness

1. In Leedback, choose **Import from ChatGPT**. Copy the printed request into the ChatGPT conversation where you discussed your attempt.
2. Copy ChatGPT's entire JSON reply and paste with **Command‑V** (or your terminal's paste shortcut). Leedback displays a preview like `[Pasted 2,000 characters]`. Press **Enter** to import it, or paste again to replace it.
3. Leedback saves the original task, your attempt, the diagnosis, and an intended solution with its complexity in SQLite. If the diagnosis includes a follow-up, answer it from the saved attempt before reviewing the problem in the scheduled queue.

An identical import opens the existing attempt, including any progress saved since the original import. Changed notes, reasoning, diagnosis, or solution details create a new attempt.

The paste preview requires a terminal that supports bracketed paste. Type `c` then Enter to read directly from the clipboard, or `t` then Enter for line-by-line paste. The preview and direct clipboard import both preserve multiline Python code and bypass the line-by-line paste limit. Clipboard import uses `pbpaste` on macOS, PowerShell on Windows, or `wl-paste`, `xclip`, or `xsel` in Linux desktop sessions.

### JSON fields

| Field | Contents |
| --- | --- |
| `problem.leetcode_id` | Original LeetCode number as an integer, or `null` if unknown. |
| `problem.statement` | **Original problem statement**, including inputs, required output, and important constraints. Use `null` when the statement is unavailable. |
| `problem.topics` | Array of general topic labels, such as `["Arrays", "Binary Search"]`. Use `[]` when the topics are unknown. Leedback deduplicates labels regardless of capitalization. |
| `attempt.notes`, `attempt.reasoning` | Your code or notes and your explanation of the attempt. |
| `diagnosis.skill`, `diagnosis.evidence`, `diagnosis.explanation`, `diagnosis.confidence` | The suspected skill gap, an exact quote from your notes or reasoning, the rationale, and `"low"`, `"medium"`, or `"high"` confidence. |
| `diagnosis.question` | Follow-up about your reasoning. Use `""` if no follow-up is needed. |
| `solution.approach` | The intended algorithm for the original problem, with steps and a correctness explanation. |
| `solution.python_code` | Complete Python 3 implementation in a JSON string with escaped newlines. Leedback checks its syntax and displays the source when you reveal the solution. |
| `solution.time_complexity` | Big-O runtime of the Python implementation with input sizes and an explanation of the bound. |
| `solution.space_complexity` | Big-O auxiliary space with an explanation of the bound and whether it excludes the returned output. |

Use `null` for `solution` when the original task is unavailable. For an older JSON reply, copy the current import prompt and generate a new reply. Existing solutions without Python code stay available, and **Edit saved attempt** can fill their `solution.python_code` field. When opening an older database, Leedback saves a `*.pre-solutions-*.sqlite3` backup before migrating the records. The migration retains review history and clears generated exercises and their responses from the active journal.

## Browse and edit attempts

Choose **Open saved attempt or submission history** to browse saved attempts. **Read original problem** shows the statement and topics. **Read full submission** also shows your notes, reasoning, diagnosis, and the intended solution with its complexity. Inside an attempt with a LeetCode ID, use **Submission history for this problem** to switch between its saved entries.

Choose **Edit saved attempt**, copy the displayed JSON, change the fields you want, and paste the full object back. Leedback updates the same attempt and retains its saved responses and review history. **Delete attempt** asks for confirmation before permanently removing the selected attempt and its reviews.

Choose **Skill evidence** to see dated observations grouped by skill. You can also start from scratch with **New attempt** and enter an optional problem statement and comma-separated topics. Topics are included in the prompts you copy into your AI chat. Once the diagnosis is complete and a problem statement is saved, choose **Get the intended solution and complexity** to generate the solution JSON. Use `:end` on its own line to finish pasting multiline text, or `:back` to cancel.

## Practice by topic

Choose **Practice by topic** from the main menu, then pick a topic to see a random original problem linked to it. Reveal the intended solution when ready, or draw another problem if the topic has more than one. Topic practice leaves your scheduled reviews as they are.

## Review due questions

Choose **Review due questions** to revisit saved original problems that have an intended solution. Try to solve each problem before revealing its solution and complexity. Rate it **Again** for a review tomorrow or **Got it** for a longer interval. The first **Got it** schedules a review in three days, and subsequent successes double the interval up to 90 days.

The database is `leedback.sqlite3` next to `app.py`. Set `LEEDBACK_DB` to use a different database file. Copy the database while the app is closed to back up your journal.
