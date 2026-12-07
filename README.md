# Leedback

Leedback is a local learning journal for LeetCode attempts. It saves your reasoning, skill-gap hypotheses, practice exercises, and retest results in SQLite so you can revisit your work and see which gaps recur.

## Run

From the project folder, run `python3 app.py`. The app uses the Python standard library.

- Choose **Open saved attempt** to review or resume a previous attempt. Attempts with the same LeetCode ID appear together as related attempts.
- Choose **Skill evidence** to review dated observations and provisional retest results grouped by skill.
- Choose **New attempt** to save your code or notes and explain where you got stuck. End each multiline entry with `:end` on its own line or cancel with `:back`.

## Tutor steps

Copy the printed prompt into an AI chat of your choice. Paste the JSON reply into Leedback and finish with `:end`. Do this for diagnosis, any follow-up, practice and retest generation, and retest assessment. Generated exercises are labeled **Unverified** and include an answer key and validation cases for review.

The app stores its database in `leedback.sqlite3` next to `app.py`. Set `LEEDBACK_DB` to use a different database file. Copy the database file while the app is closed to back up your journal.
