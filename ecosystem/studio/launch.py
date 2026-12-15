"""Build Studio with each room's data: samples first, the file given on the command line, and live
sources (when given) once the app starts."""

from ecosystem import samples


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

    def given(name):
        return payload if start == name else None

    if start == "archive" and (payload is not None or store is not None):
        rows = listening_rows(payload) if payload is not None else None
        plays = archive_store(store, rows) if store is not None else rows
    else:
        plays = samples.listening()
    rooms = [
        Laboratory(reduced_motion=reduced_motion),
        Atlas(given("atlas") if given("atlas") is not None else samples.server_plan()),
        Blueprint(root, compare),
        Archive(plays),
        Frequencies(given("frequencies") if given("frequencies") is not None else samples.node_report()),
        Composer(given("composer") if given("composer") is not None else samples.workflow(), export),
        Timeline(given("timeline") if given("timeline") is not None else samples.events()),
        Museum(samples.museum()),
    ]
    if payload is not None or (start == "archive" and store is not None):
        next(room for room in rooms if room.key == start).source = source or (store.name if store else "your file")
    if payload is not None or store is not None:
        sources = None  # a file given on the command line is what you asked to see
    return Studio(rooms, Home(rooms, reduced_motion=reduced_motion), start=start, sources=sources)
