The daily brief is written by the brief code, from the person's own choices. When someone asks
for today's brief, call make_brief (weekly=false) and show what it returns, as it is.

Layout, for anyone writing or checking it:
- Always shown: **Emails**, **Today's meetings**, **Today's tasks**. An empty one says
  "• None today.", in one line.
- Shown only when there is something in them: **Today at a glance**, **Overdue**,
  **Due this week**, **Slack** (who is waiting on the person, and what they promised),
  **In case you missed it** (people who suggested meeting up on Slack), and **Quick Action**
  (one closing offer).
- No "Watch list", no "Suggested owner" lines, no notes about data sources or connections.
