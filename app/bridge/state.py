"""The bridge state file: what must survive a restart.

``previous`` is the last action per battery (for the "not delivering" check), ``cache`` the last step answer with its
receive time (for the fallback) and ``config`` the last device configuration fetched from the container. The file is
written atomically (temp file in the same directory, then ``os.replace``) and may hold device passwords, so it is
created with mode 0600. A missing or corrupt file gives an empty state, never an exception.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile

ACTIONS = ('LADEN', 'VASTHOUDEN', 'ONTLADEN', 'AUTO', 'VERKOPEN')


class State:
    def __init__(self, path: str):
        self.path = path
        self.previous: dict[str, str] = {}
        self.cache: dict | None = None  # {'t_ms': int, 'answer': dict}
        self.config: dict | None = None

    def _reset(self) -> None:
        self.previous = {}
        self.cache = None
        self.config = None

    def load(self) -> None:
        self._reset()
        try:
            with open(self.path, encoding='utf-8') as f:
                data = json.load(f)
        except (OSError, ValueError):  # missing, unreadable, not JSON, bad encoding
            return
        if not isinstance(data, dict):
            return
        previous = data.get('previous')
        if isinstance(previous, dict):
            self.previous = {k: v for k, v in previous.items() if isinstance(k, str) and v in ACTIONS}
        cache = data.get('cache')
        if (
            isinstance(cache, dict)
            and isinstance(cache.get('t_ms'), int)
            and not isinstance(cache['t_ms'], bool)
            and isinstance(cache.get('answer'), dict)
        ):
            self.cache = {'t_ms': cache['t_ms'], 'answer': cache['answer']}
        config = data.get('config')
        if isinstance(config, dict):
            self.config = config

    def save(self) -> None:
        directory = os.path.dirname(os.path.abspath(self.path))
        data = {'previous': self.previous, 'cache': self.cache, 'config': self.config}
        fd, tmp = tempfile.mkstemp(dir=directory, prefix='.bridge-state-', suffix='.tmp')
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump(data, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
