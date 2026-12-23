"""The bridge state file: what must survive a restart.

``previous`` is the last action per battery (for the "not delivering" check), ``cache`` the last step answer with its
receive time (for the fallback), ``config`` the last device configuration fetched from the container, ``releasing`` the
batteries that still have to be released and ``orphans`` the same for devices that left the configuration (their
items), ``steer`` the last ``sturen`` flag of the dashboard (None = not set), ``reported`` the reports already shown
with their time in ms (each text at most once per 6 hours) and ``last_report`` the most recent report
``{'t', 'text'}``. The file is written atomically (temp file in the same directory, then ``os.replace``) and may hold
device passwords, so it is created with mode 0600. A missing or corrupt file gives an empty state, never an exception.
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
        self.steer: bool | None = None
        self.reported: dict[str, int] = {}
        self.last_report: dict | None = None
        self.releasing: set[str] = set()  # batteries that still have to be released, tried again every minute
        self.orphans: list[dict] = []  # devices that left the configuration and are not released yet: their items
        # not in the file: a restarted bridge begins with a step
        self.orders: dict | None = None  # {'names': [...], 'answer': {...}}: what the refresh every minute applies
        self.sent: dict[str, int] = {}  # battery -> the power it was told last
        self.measured: dict[str, float] = {}  # battery -> the power that was read last
        self.native: set[str] = set()  # batteries handed to their own zero on the meter
        self.missed: dict[str, int] = {}  # device -> minutes in a row it could not be read
        self.meter_seen: dict | None = None  # the last different meter reading, see runner._frozen

    def _reset(self) -> None:
        self.previous = {}
        self.cache = None
        self.config = None
        self.steer = None
        self.reported = {}
        self.last_report = None
        self.releasing = set()
        self.orphans = []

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
        # a file without 'releasing' is from an older bridge, which did not forget what it had let go of
        if isinstance(previous, dict) and 'releasing' in data:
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
        if isinstance(data.get('steer'), bool):
            self.steer = data['steer']
        reported = data.get('reported')
        if isinstance(reported, dict):
            self.reported = {
                k: v
                for k, v in reported.items()
                if isinstance(k, str) and isinstance(v, int) and not isinstance(v, bool)
            }
        releasing = data.get('releasing')
        if isinstance(releasing, list):
            self.releasing = {x for x in releasing if isinstance(x, str)}
        orphans = data.get('orphans')
        if isinstance(orphans, list):
            self.orphans = [x for x in orphans if isinstance(x, dict) and isinstance(x.get('naam'), str)]
        last = data.get('last_report')
        if isinstance(last, dict) and isinstance(last.get('t'), str) and isinstance(last.get('text'), str):
            self.last_report = {'t': last['t'], 'text': last['text']}

    def save(self) -> None:
        directory = os.path.dirname(os.path.abspath(self.path))
        data = {
            'previous': self.previous,
            'cache': self.cache,
            'config': self.config,
            'steer': self.steer,
            'reported': self.reported,
            'last_report': self.last_report,
            'releasing': sorted(self.releasing),
            'orphans': self.orphans,
        }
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
