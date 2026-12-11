# Leedback

Leedback is a local terminal journal for tracking LeetCode weaknesses and reviewing questions over time. From the project folder, run `python3 app.py`.

## Import a weakness

1. In Leedback, choose **Import from ChatGPT**. Copy the printed request into the ChatGPT conversation where you discussed your attempt.
2. Paste ChatGPT's JSON reply into Leedback and press Enter. A complete JSON reply submits as soon as its final line is entered.
3. Leedback saves the original task, your attempt, the diagnosis, and the practice question in SQLite. If the diagnosis includes a follow-up, answer it from the saved attempt before reviewing the question in the scheduled queue.

An identical import opens the existing attempt, including any progress saved since the original import. Changed notes, reasoning, diagnosis, or practice material create a new attempt.

### JSON fields

| Field | Contents |
| --- | --- |
| `problem.leetcode_id` | Original LeetCode number as an integer, or `null` if unknown. |
| `problem.statement` | **Original problem statement**, including inputs, required output, and important constraints. Use `null` when the statement is unavailable. |
| `problem.topics` | Array of general topic labels, such as `["Arrays", "Binary Search"]`. Use `[]` when the topics are unknown. Leedback deduplicates labels regardless of capitalization. |
| `attempt.notes`, `attempt.reasoning` | Your code or notes and your explanation of the attempt. |
| `diagnosis.skill`, `diagnosis.evidence`, `diagnosis.explanation`, `diagnosis.confidence` | The suspected skill gap, an exact quote from your notes or reasoning, the rationale, and `"low"`, `"medium"`, or `"high"` confidence. |
| `diagnosis.question` | Follow-up about your reasoning. Use `""` if no follow-up is needed. |
| `practice.question`, `practice.answer_key` | The generated practice question and its worked answer. |
| `practice.validation_cases` | At least two objects with string fields `input` and `expected_output`. Retests use the same structure. |

Older imports are still accepted. Older validation cases that cannot be split reliably are displayed as saved text.

## Browse and edit attempts

Choose **Open saved attempt or submission history** to browse saved attempts. **Read full submission** shows the original problem, topics, notes, reasoning, diagnosis, and saved exercises with their answers and cases. Inside an attempt with a LeetCode ID, use **Submission history for this problem** to switch between its saved entries.

Choose **Edit saved attempt**, copy the displayed JSON, change the fields you want, and paste the full object back. Leedback updates the same attempt and retains its saved responses and review history. **Delete attempt** asks for confirmation before permanently removing the selected attempt and its reviews.

Choose **Skill evidence** to see dated observations grouped by skill. You can also start from scratch with **New attempt** and enter an optional problem statement and comma-separated topics. Topics are included in the prompts you copy into your AI chat. Submit a practice, follow-up, or retest answer with Enter. Use `:end` on its own line to finish pasting multiline text, or `:back` to cancel.

## Practice by topic

Choose **Practice by topic** from the main menu, then pick a topic to see a random saved practice or retest question linked to it. Reveal the answer when ready, or draw another question if the topic has more than one. Topic practice leaves your scheduled reviews as they are.

## Review due questions

Choose **Review due questions** each time you open the app. Try to answer each question before revealing its key. Rate it **Again** for a review tomorrow or **Got it** for a longer interval. The first **Got it** schedules a review in three days, and subsequent successes double the interval up to 90 days. Reviews reuse your saved questions. Generated answers and validation cases are marked unverified.

The database is `leedback.sqlite3` next to `app.py`. Set `LEEDBACK_DB` to use a different database file. Copy the database while the app is closed to back up your journal.
