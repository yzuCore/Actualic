import os
from pathlib import Path

from .kit_names import NAMES
from .prefs import Prefs


def make(
    key,
    *,
    root=None,
    sample=False,
    payload=None,
    source=None,
    store=None,
    compare=None,
    export=None,
    still=False,
    sources=None,
    prefs_home=None,
):
    from ecosystem import samples

    root = Path(root or Path.cwd())
    given = payload is not None or store is not None
    live = not sample and not given and sources is not None
    settings = {
        "prefs": Prefs(prefs_home),
        "still": still,
        "home": root / "runtime" / "studio",
        "sources": sources if live else None,
        "source": source or (store.name if store else "your file") if given else "sample data",
    }
    if key == "studio":
        from .launcher import Launcher

        return Launcher(root, **settings)
    if key == "laboratory":
        from .laboratory import Laboratory

        return Laboratory(**settings)
    if key == "atlas":
        from .atlas import Atlas

        return Atlas(payload if given else None if live else samples.server_plan(), **settings)
    if key == "blueprint":
        from .blueprint import Blueprint

        return Blueprint(root, compare, **settings)
    if key == "archive":
        from ecosystem.history import archive_store, listening_rows

        from .archive import Archive

        rows = listening_rows(payload) if payload is not None else None
        rows = archive_store(store, rows) if store is not None else rows
        return Archive(rows if given else () if live else samples.listening(), **settings)
    if key == "frequencies":
        from .frequencies import Frequencies

        return Frequencies(
            payload if given else None if live else samples.node_report(),
            () if live or given else samples.node_history(),
            **settings,
        )
    if key == "composer":
        from .composer import Composer

        app = Composer(payload if given else None if live else samples.workflow(), export=export, **settings)
        return app
    if key == "timeline":
        from .timeline import Timeline

        return Timeline(payload if given else () if live else samples.events(), **settings)
    if key == "museum":
        from .museum import Museum

        return Museum(() if live else samples.museum(), root, **settings)
    raise ValueError(f"There's no app called {key}.")


def name_window(key):
    if os.name == "nt":
        import ctypes

        ctypes.windll.kernel32.SetConsoleTitleW(f"Actualic {NAMES.get(key, 'Studio')}")
