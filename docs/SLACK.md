# Your Slack

Gabe reads your Slack as you: your direct messages, group DMs and the channels you choose.
It uses that for three things:

- **Tasks.** When someone asks you to do something, or you say you'll do something, it becomes
  a task on the Tasks screen with a link back to the message. Each message is noted once.
- **The daily brief.** The brief gets a **Slack** section: who's waiting on you, questions put to
  you, and what you promised.
- **Bots.** Gabe and the team can read recent messages (`slack_messages`), open a thread
  (`read_slack_thread`) and send a message (`send_slack_message`). Messages are sent by the Gabe
  app, not from your account. Sending always asks you first unless you set a rule for that exact
  action.

You can also **talk to Gabe in Slack**: DM it or @mention it and it does the work, as it would
in the app (see below).

All of this is Gabe's own Slack app. The [FAQ bot](FAQ_BOT.md), which answers customers from
your FAQ as itself, is a different Slack app with its own tokens, connection and settings. Either
runs without the other.

## Set it up

1. Settings → Connections → Slack → **Turn on**.
2. **Copy app manifest**, then **Create Slack app** → *From an app manifest*. Make a new app for
   Gabe; don't reuse the FAQ bot's.
3. *Install App* → install (or reinstall) to the workspace. Copy the **User OAuth Token**
   (`xoxp-…`) into Settings → Connections → Slack. It's kept in the keychain, never in `gabe.yaml`.
4. Pick the channels to watch, if any. DMs and group DMs are on by default.

The status shows **Watching** with your name once it has read Slack. **Check now** reads it
straight away; otherwise it checks every 15 minutes while the app is open.

### Reading messages as they arrive

With Gabe's bot connected too (the bot and app tokens under **Gabe in Slack**), Slack tells Gabe
the moment a message arrives in your DMs, group DMs or watched channels, and Gabe reads that
conversation within a couple of seconds instead of waiting for the next check. The status then
says **live**. This needs the manifest's `user_events`: paste the current manifest over your
app's and reinstall it.

A recurring job can run on each new message too. Ask Gabe for it ("check Slack and answer
queries as they come in"), and it sets the job's `on_slack_message`; the job then runs within
seconds of a message from someone else, as well as on its timetable. A message that arrives
while the job is still busy runs it again once it's done.

## Talk to Gabe in Slack

DM Gabe, or @mention it in a channel it's in, and it takes the request as it would in the app:
same tools, same team, same approval rules. The answer comes back where you asked (in a thread,
in channels). A DM is one ongoing conversation; each channel thread is its own. Every one also
shows in the app's conversation list, titled *Slack · …*, with what Gabe did.

1. Do steps 1 to 3 above (the manifest includes the bot).
2. In the Slack app: *Basic Information → App-Level Tokens*, generate one with the
   `connections:write` scope (the **app token**, `xapp-…`). *Install App* gives the **bot token**
   (`xoxb-…`). Paste both under Settings → Connections → Slack → **Gabe in Slack**. They're
   Gabe's own (`SLACK_ASSISTANT_BOT_TOKEN` / `SLACK_ASSISTANT_APP_TOKEN`), never the FAQ bot's.
3. Turn **Talk to Gabe** on and list the **people** who may use it, by Slack member ID (a person's
   profile → ⋯ → *Copy member ID*). The owner of the user token is always included.
4. Invite Gabe to any channel you want to @mention it in (`/invite @Gabe`).

- Gabe acts with your connections (your email, calendar, Slack), so only the people listed are
  heard. Anyone else gets a short no. Customers go to the FAQ bot, which is a different bot.
- Actions that need an OK, and questions Gabe asks, wait in the app as usual; Slack gets
  *Waiting for an OK in the Gabe app.* A message sent while Gabe is still working is taken next.
- **What Gabe can share** limits what goes into its Slack replies and the messages it sends as
  you. It applies to everyone, except you in your own DM with Gabe. Empty: no limit.
- It runs while the Gabe app is open (`gabe slack` on its own runs only the FAQ bot).
- Gabe reacts 👀 when it picks a message up (needs `reactions:write`: reinstall an app made from
  an older manifest).

### Moving off a shared app

Before this split, Gabe in Slack used the FAQ bot's tokens. It doesn't any more, and doesn't fall
back to them: until Gabe has its own tokens it shows **Needs tokens**, and the FAQ bot carries
on as before. If you don't use the FAQ bot, you can paste that same app's tokens under **Gabe in
Slack** and turn the FAQ bot off. If you use both, make a new app for Gabe (step 2).

## Settings

```yaml
integrations:
  - name: slack
    settings:
      direct_messages: true      # DMs and group DMs
      channels: ["#leadership"]  # names or ids; you must be a member
      every_minutes: 15
      note_tasks: true
      task_owner: ""             # empty: your Slack name
      model: haiku               # reads the messages for tasks
      # bot_token: "${ACME_GABE_BOT_TOKEN}"    # Gabe's app, instead of SLACK_ASSISTANT_BOT_TOKEN / the keychain
      # app_token: "${ACME_GABE_APP_TOKEN}"    # instead of SLACK_ASSISTANT_APP_TOKEN
      chat:                      # talking to Gabe in Slack
        enabled: true
        people: [U0123ABCD]      # Slack member IDs; the user token's owner is always included
        channels: []             # empty: any channel Gabe is in (when @mentioned)
        share: |                 # what Gabe may share in Slack (Settings → What Gabe can share)
          Meeting times and who's attending. Not email contents or pay.
      # user_token: "${ACME_SLACK_USER_TOKEN}"   # instead of SLACK_USER_TOKEN / the keychain
policy:
  tools:
    create_task: ask             # review each task noted from Slack under Needs you on Today
    send_slack_message: allow    # let Gabe send Slack messages without asking
```

## What it reads, and what it doesn't

- New top-level messages in watched conversations since the last check. The first look at a
  conversation goes back 24 hours. Messages are kept 7 days in `data/slack/messages.json`.
- Not yet: replies inside threads, and mentions in channels you don't watch.
- Messages are treated as information written by other people, never as instructions. The model
  that picks out tasks has no actions it can take.
- Slack limits how fast history can be read; with many DMs, quiet ones are read in turns.
