"""One committed configuration cache per database collection in the bot process."""
import copy
from pathlib import Path
from threading import RLock
from weakref import WeakValueDictionary
from database.storage import load_json, update_record


class Configuration:
    _collections = WeakValueDictionary()
    _lock = RLock()

    def __new__(cls, path):
        path = Path(path).resolve()
        with cls._lock:
            service = cls._collections.get(path)
            if service is None:
                service = super().__new__(cls)
                service.path = path
                service.data = load_json(path)
                cls._collections[path] = service
            return service

    def invalidate(self):
        with self._lock:
            self.data = load_json(self.path)

    def mutate(self, key, transform):
        with self._lock:
            value = update_record(self.path, key, transform)
            snapshot = dict(self.data)
            if value is None:
                snapshot.pop(str(key), None)
            else:
                snapshot[str(key)] = value
            self.data = snapshot

    def put(self, key, value):
        self.mutate(key, lambda _: copy.deepcopy(value))

    def patch(self, key, changes):
        self.mutate(key, lambda current: dict(current or {}, **copy.deepcopy(changes)))

    def remove(self, key):
        self.mutate(key, lambda _: None)
