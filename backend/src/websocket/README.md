# `src/websocket`

The connection of an agent. `hub.py` accepts one after checking its certificate and its token, delivers signed commands to it,
and passes on what it answers. `routes.py` is the one WebSocket route.

The agent connects out, so nothing on the user's computer has to be reachable. A command whose agent has gone away is ended as
failed instead of staying "in progress" for ever.
