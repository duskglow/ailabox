# On your phone (the app)

Ailabox works in any phone browser, and you can install it as an app: it then opens
from your home screen in its own window, starts even when you're offline, shows new
mail as notifications, and carries the unread count on its icon.

## Installing

- **Android (Chrome, Edge, Samsung Internet):** open Ailabox, then choose **Install app**
  (or **Add to Home screen**) from the browser menu. Ailabox also offers an **Install
  Ailabox as an app** button in **Settings → Mail** when the browser allows it.
- **iPhone and iPad (Safari):** tap **Share**, then **Add to Home Screen**, and open
  Ailabox from there.
- **Computers (Chrome, Edge):** the install button sits at the end of the address bar.

Long-press the icon for shortcuts to **New message** and **Calendar**.

The installed app stores only itself (its page, scripts and icons), so it can open
without a connection. Your mail isn't stored on the device: while you're offline,
Ailabox says so and catches up when you're back.

## Notifications

In **Settings → Mail → Notifications and the app**, turn on **Notify me about new mail on
this device**, and allow notifications when the browser asks. Do this on each phone or
computer you want notified; the list underneath shows them, and **Send a test
notification** checks they work.

- Notifications come for new mail in your inbox once your rules have run, so mail a rule
  archives or marks read stays quiet. Several messages at once make one notification.
- Tapping a notification opens the conversation.
- **Show the sender and subject** is on by default. Turn it off to see just "New mail",
  for example on a phone's lock screen.
- On iPhone and iPad, notifications need iOS 16.4 or later, and Ailabox installed to
  the Home Screen.

Notifications need Ailabox to be served over https (as it is with the bundled Caddy and
a real host name).

### How they travel

Browsers receive notifications through their maker's push service: Google's for Chrome
and Android, Mozilla's for Firefox, Apple's for Safari. Ailabox encrypts each
notification to your device's key (RFC 8291) and signs it with the server's own key
(VAPID), so the push service can't read it and nobody else can send to your devices.
The push service does see that a notification was sent, and when. Ailabox identifies
itself to push services by its web address, never by your email address.
