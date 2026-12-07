# Leedback

Leedback is a local terminal journal for tracking LeetCode weaknesses and reviewing questions over time. From the project folder, run `python3 app.py`.

## Import a weakness

1. In Leedback, choose **Import from ChatGPT**. Copy the printed request into the ChatGPT conversation where you discussed your attempt.
2. Paste ChatGPT's JSON reply into Leedback and type `:end` on its own line.
3. Leedback files the LeetCode ID, reasoning, diagnosis, confidence, evidence, and practice question in SQLite. If the diagnosis includes a follow-up, answer it from the saved attempt before reviewing the question.

Choose **Skill evidence** to see dated observations grouped by skill. **Open saved attempt** shows related attempts with the same LeetCode ID. You can also start from scratch with **New attempt** and copy each tutor prompt into an AI chat as you go. Use `:back` to cancel a multiline entry.

## Review due questions

Choose **Review due questions** each time you open the app. Try to answer each question before revealing its key. Rate it **Again** for a review tomorrow or **Got it** for a longer interval. The first **Got it** schedules a review in three days, and subsequent successes double the interval up to 90 days. Reviews reuse your saved questions. Generated answers and validation cases are marked unverified.

The database is `leedback.sqlite3` next to `app.py`. Set `LEEDBACK_DB` to use a different database file. Copy the database while the app is closed to back up your journal.
