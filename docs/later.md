# Snooze and send later

## Snooze

Snoozing hides a conversation until a time you choose, then puts it back at the top of
your inbox, unread.

- Open a conversation and choose **Snooze**, or press <kbd>b</kbd>. To snooze several,
  tick them and choose **Snooze** in the selection bar.
- Pick **Later today**, **Tomorrow**, **This weekend**, **Next week**, or a date and time
  of your own. Times are in your browser's time zone; mornings are 8:00.
- Snoozed conversations wait in the **Snoozed** folder, which shows when each comes
  back. Open one and choose **Unsnooze** to bring it back now.
- A reply in a snoozed conversation brings it back straight away.
- Moving a snoozed conversation out of Snoozed yourself (for example to the inbox or
  Archive) cancels the snooze.

Snoozed is a real folder on the mail server, so other mail apps see snoozed mail
there. Ailabox's worker returns conversations to the inbox, checking every
`stalwart.sync_poll_seconds` (15 seconds by default).

## Send later

In the composer, choose **Send later…** next to **Send**, and pick a time up to 30 days
ahead. The mail server holds the message until then (SMTP FUTURERELEASE), so it's sent
on time even if Ailabox is down.

- Waiting messages are in the **Scheduled** folder, showing when each will go.
- Open one and choose **Cancel and edit** to stop it. It comes back as a draft.
- Deleting a scheduled message before its time cancels it.
- Once it has been sent, it moves to **Sent**.

## Undo send

Every message waits on the server for a few seconds before it's sent, so **Undo** can
still stop it. Choose how long in **Settings → Mail → Sending**: off, 5, 10 (the
default), 20 or 30 seconds.
