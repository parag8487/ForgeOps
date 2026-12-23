# `src/notifications`

Tells people what happened: in the app, and in Slack, Discord or by e-mail where somebody has set that up.

`service.py` has the wording of each kind and each person's preferences, and `channels.py` the ways it is sent. A channel that
does not answer is recorded and never holds up what the notification is about.
