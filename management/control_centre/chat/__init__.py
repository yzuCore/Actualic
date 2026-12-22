"""Chat for the Control Centre: a small room people join from their own Control Centres.

One Control Centre (or a server) hosts a room with `chat serve`; everyone else joins it with the room's
address and key. Messages are plain text, kept in memory by the host, and never touch the bots.
"""
