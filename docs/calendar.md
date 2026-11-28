# Calendar

Ailabox's calendar lives on the mail server, so the events you see in Ailabox are the
same ones your phone and desktop apps sync over CalDAV. Invitations travel by email in
the standard format (iCalendar), so they work with people on Gmail, Outlook, Proton
and everyone else.

Open **Calendar** in the sidebar, or from the command bar (<kbd>Ctrl</kbd>+<kbd>K</kbd>).

## Views

- **Week:** a time grid, with all-day events along the top.
- **Month:** six weeks at a glance. Choose an empty day to add an event on it.
- **Agenda:** a list of the next 30 days. Phones start here.

In the calendar, <kbd>t</kbd> goes to today, <kbd>←</kbd> and <kbd>→</kbd> step back and
forward, and <kbd>m</kbd>, <kbd>w</kbd> and <kbd>a</kbd> switch views. The checkboxes on
the left show and hide calendars, and **+ Add calendar** makes a new one.

Times are shown in your browser's time zone. An event keeps the time zone it was made
in: a 9:00 meeting set in Lisbon stays at 9:00 Lisbon time when the clocks change,
wherever you are.

## Events

**New event**, or a click on an empty time or day, opens the editor:

- Title, start and end, or **All day**.
- Time zone: your own by default.
- Repeat: every day, week, month or year, with an end date or a number of times.
- Location, description and calendar.
- **Guests:** add email addresses, with suggestions from your contacts. When you save,
  each guest gets an invitation by email. Their answers come back by email and show
  next to their names. Changing or deleting the event sends them an update or a
  cancellation.

For a repeating event, choose **Edit this event** to change one occurrence (its time,
title, place or description), or **Edit all events** to change the series. Deleting
asks the same question.

Repeats that Ailabox can't edit, like "the last Friday of every month" made in another
app, are shown as **Custom** and kept as they are when you save other changes.

## Invitations

When an invitation arrives, the message shows a card with the event, its time in your
time zone, and **Yes**, **Maybe** and **No**. Your answer is emailed to the organizer,
and the event appears in your calendar. Invitations from people using the same Ailabox
server are already in your calendar when they arrive. For others, choose **Add to
calendar** first, then answer.

Answers to your own invitations, and cancellations, also show as cards. A cancelled
event can be removed from your calendar from its card.

Only the organizer can change an event. As a guest you can answer, or remove it from
your own calendar.

## Phone and desktop apps (CalDAV)

Calendars sync to any CalDAV app: iOS and macOS Calendar, DAVx⁵ on Android, Thunderbird,
Evolution. CalDAV goes through the same setup as contacts. The administrator turns it
on once (see [Contacts](contacts.md#phone-and-desktop-apps-carddav)). Then add a CalDAV
account in the app:

- **Server:** your Ailabox address, for example `mail.example.com`. Apps that ask for a
  full URL can use `https://mail.example.com/dav/cal/`.
- **User name and password:** your mailbox's sign-in, the same as for IMAP.

## Moving your calendar from Proton

Export your calendar from Proton as an `.ics` file. Then import that file into the
calendar with a CalDAV app on your computer (Thunderbird or Apple Calendar), connected
as described above.
