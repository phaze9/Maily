"""Private, atomic metadata cache. Message bodies are never cached."""
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time


class Cache:
    def __init__(self, directory=None, ttl=300):
        self.directory = Path(directory or Path.home() / ".cache/maily")
        self.ttl = ttl

    def _path(self, key):
        return self.directory / (hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest() + ".json")

    def get(self, key):
        try:
            data = json.loads(self._path(key).read_text())
            if 0 <= time.time() - data["time"] < self.ttl:
                return data["value"]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        return None

    def put(self, key, value):
        # The cache is an optimization; an unavailable disk must not fail reads.
        try:
            self._put(key, value)
        except OSError:
            pass

    def _put(self, key, value):
        self.directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, name = tempfile.mkstemp(dir=self.directory)
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump({"time": time.time(), "value": value}, stream)
            os.replace(name, self._path(key))
        finally:
            if os.path.exists(name):
                os.unlink(name)

    def clear(self):
        if self.directory.exists():
            for path in self.directory.glob("*.json"):
                path.unlink(missing_ok=True)
