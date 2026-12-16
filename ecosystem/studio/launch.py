"""Build Studio with each room's data: live sources when given, otherwise samples or the file given on the
command line. With live sources a room starts empty, so made-up data is never mistaken for yours."""

from ecosystem import samples

EMPTY_PLAN = [{"name": "Not connected", "roles": {"@everyone": []}, "channels": []}]
EMPTY_WORKFLOW = {"rules": [], "trigger": "keyword", "content": "hello", "accountDays": 30}


def build(start="home", payload=None, *, root, store=None, compare=None, export=None, reduced_motion=False,
          source=None, sources=None):
    from ecosystem.history import archive_store, listening_rows

    from .app import Studio
    from .rooms.archive import Archive
    from .rooms.atlas import Atlas
    from .rooms.blueprint import Blueprint
    from .rooms.composer import Composer
    from .rooms.frequencies import Frequencies
    from .rooms.home import Home
    from .rooms.laboratory import Laboratory
    from .rooms.museum import Museum
    from .rooms.timeline import Timeline

    if payload is not None or store is not None:
        sources = None  # a file given on the command line is what you asked to see
    live = sources is not None

    def given(name, sample, empty):
        if payload is not None and start == name:
            return payload
        return empty if live else sample()

    if start == "archive" and (payload is not None or store is not None):
        rows = listening_rows(payload) if payload is not None else None
        plays = archive_store(store, rows) if store is not None else rows
    else:
        plays = [] if live else samples.listening()
    rooms = [
        Laboratory(reduced_motion=reduced_motion),
        Atlas(given("atlas", samples.server_plan, EMPTY_PLAN)),
        Blueprint(root, compare),
        Archive(plays),
        Frequencies(given("frequencies", samples.node_report, {}), [] if live else samples.node_history()),
        Composer(given("composer", samples.workflow, EMPTY_WORKFLOW), export),
        Timeline(given("timeline", samples.events, [])),
        Museum([] if live else samples.museum()),
    ]
    if live:
        for room in rooms:
            if room.source == "sample data":
                room.wait_for_data()
    if payload is not None or (start == "archive" and store is not None):
        next(room for room in rooms if room.key == start).source = source or (store.name if store else "your file")
    return Studio(rooms, Home(rooms, reduced_motion=reduced_motion), start=start, sources=sources)
