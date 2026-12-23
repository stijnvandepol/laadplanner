"""Jobs the dashboard asks the bridge to do, fetched with ``GET /api/v1/bridge/job`` between minute ticks.

* ``test``: build the driver with the given settings and call ``read()`` once. A test never writes to a device: it
  never calls ``set_power``.
* ``zoek``: call the driver's ``discover()`` classmethod (None = the driver cannot search).

Jobs run one at a time, never next to a tick (the loop waits for a job before it ticks): a custom driver's class slot
(shared by its constructor, ``validate`` and ``discover``) is then never busy because of a job when the tick needs it.
A custom driver is already guarded (each call at most ``custom.CALL_TIMEOUT_S``); a built-in one gets the same time
limit here for ``read()`` and ``discover()``. So a test job of a custom driver takes at most three guarded calls
(its own ``validate`` if it has one, constructor and read), a search one. A read that outlived its limit is not started
again for the same driver while its thread still runs: the test answers 'driver still busy' (one stuck thread per
driver, not per click).

Worst case for the bridge loop (see ``job_reserve_s``): job GET (``JOB_HTTP_TIMEOUT_S``) + the job (custom: 3 x
``custom.CALL_TIMEOUT_S``; built-in: ``JOB_TIMEOUT_S``) + result POST (``JOB_HTTP_TIMEOUT_S``), about 36 s. The loop
starts no poll when less than that is left before a quarter tick, so a step is never delayed by a job; a status tick in
between can be delayed by at most that much. The container gives a picked-up job more than that (``api.JOB_BUSY_S``).

The result holds no setting values: the reading is cut to the numbers of the role's read keys and every text is
scrubbed (URLs), bounded and has the values of settings that may be secret replaced by ``***`` (fail closed: only
values of keys the driver describes as non-password and that do not look secret stay).
"""

from __future__ import annotations

import re
import time
import weakref

from bridge.drivers import TIMEOUT_S, Driver, DriverError, clean_found, custom, scrub
from bridge.drivers.marstek_udp import QUIET_S

# time limit for read() and discover() of a built-in driver (custom ones have their guard): three network calls of
# TIMEOUT_S, each after the pause a Marstek needs, plus margin, so a slow but alive device reports its own error
# instead of 'driver timed out'
JOB_TIMEOUT_S = 3 * (TIMEOUT_S + QUIET_S) + 2
JOB_HTTP_TIMEOUT_S = 3.0  # timeout of the job GET and POST to the container (the minute cycle uses its own)
MAX_ERROR = 300
SLOT_ROLE = {'meter': 'meter', 'zon': 'solar', 'accus': 'battery'}
SECRET_KEY = re.compile(r'pass|secret|token|key|auth|pwd|psk|cred|pin|login|bearer', re.I)
MASK = '***'


def job_reserve_s() -> float:
    """The longest a poll with a job can take (read at call time, so patched timeouts count)."""
    return 2 * JOB_HTTP_TIMEOUT_S + max(3 * custom.CALL_TIMEOUT_S, JOB_TIMEOUT_S)


# per driver class: the slot of the last test read (custom: the instance's guard; built-in: one slot per class), so a
# read that hangs is not started again while its thread runs
_read_slots: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()
_builtin_slots: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _builtin_slot(cls) -> custom._Slot:
    slot = _builtin_slots.get(cls)
    if slot is None:
        slot = _builtin_slots[cls] = custom._Slot(f'job {cls.__name__}')
    return slot


def _fail(text: str) -> dict:
    return {'ok': False, 'fout': text}


def _error_text(e: BaseException) -> str:
    """Our readable DriverError text (scrubbed); for anything else only the type name (it may hold a password)."""
    if isinstance(e, DriverError):
        return scrub(str(e)) or 'driver error'
    return f'driver crashed: {type(e).__name__}'


def _hidden_values(cls: type[Driver], settings: dict) -> list[str]:
    """The setting values that may be secret, longest first: every value except those of keys the driver describes
    with a non-password kind and that do not look secret."""
    try:
        fields = {f['key']: f for f in cls.describe() if isinstance(f, dict) and isinstance(f.get('key'), str)}
    except Exception:  # noqa: BLE001 - then every value is hidden
        fields = {}
    hidden = set()
    for key, value in settings.items():
        shown = (
            isinstance(key, str)
            and key in fields
            and fields[key].get('kind') != 'password'
            and not SECRET_KEY.search(key)
        )
        if not shown and isinstance(value, (str, int, float)) and not isinstance(value, bool):
            text = str(value).strip()
            if text:
                hidden.add(text)
    return sorted(hidden, key=len, reverse=True)


def _redact(text: str, hidden: list[str]) -> str:
    """Hidden values replaced by '***'; also a cut-off start of one at the end (the text may have been cut)."""
    for value in hidden:
        text = text.replace(value, MASK)
    text = text[:MAX_ERROR]
    for value in hidden:
        for size in range(len(value) - 1, 2, -1):
            if text.endswith(value[:size]):
                return text[:-size] + MASK
    return text


def _call(cls: type[Driver], fn):
    """``fn()`` under a time limit: a custom (guarded) driver has its own, a built-in one gets JOB_TIMEOUT_S."""
    if getattr(cls, 'WRAPS', None) is not None:
        return fn()
    return _builtin_slot(cls).run(fn, timeout=JOB_TIMEOUT_S)


def _test(cls: type[Driver], job: dict, hidden: list[str]) -> dict:
    slot, settings = job.get('slot'), job.get('settings')
    if slot not in SLOT_ROLE:
        return _fail('unknown slot')
    guarded = getattr(cls, 'WRAPS', None) is not None
    earlier = _read_slots.get(cls) if guarded else _builtin_slot(cls)
    if earlier is not None and earlier.busy():
        return _fail('driver still busy')
    started = time.monotonic()
    try:
        if getattr(cls, 'VALIDATES', False):  # as when the bridge builds the device: its own checks, under its guard
            cls.validate(dict(settings))
        driver = cls(dict(settings))
        role = driver.ROLE
        if role != SLOT_ROLE[slot]:
            return _fail(f'this is not a {SLOT_ROLE[slot]} driver (role {role})')
        if guarded and isinstance(getattr(driver, '_slot', None), custom._Slot):
            _read_slots[cls] = driver._slot
        reading = _call(cls, lambda: custom._clean(driver.read(), role))
    except Exception as e:  # noqa: BLE001 - the driver's own code
        return _fail(_redact(_error_text(e), hidden))
    if reading is None:
        return _fail('device gave no reading')
    return {'ok': True, 'lezing': reading, 'ms': int((time.monotonic() - started) * 1000)}


def _search(cls: type[Driver], settings: dict) -> dict:
    started = time.monotonic()
    try:
        needs = getattr(cls, 'SEARCH_SETTINGS', ())
        found = _call(cls, lambda: clean_found(cls.discover(dict(settings)) if needs else cls.discover()))
    except Exception as e:  # noqa: BLE001
        return _fail(_redact(_error_text(e), _hidden_values(cls, settings)))
    if found is None:
        return _fail('this driver cannot search for devices')
    return {'ok': True, 'gevonden': found, 'ms': int((time.monotonic() - started) * 1000)}


def run(job, registry: dict) -> dict:
    """One job: ``{'ok': True, 'lezing': {...}, 'ms': int}`` (test), ``{'ok': True, 'gevonden': [...], 'ms': int}``
    (search) or ``{'ok': False, 'fout': text}``. Never raises and never calls ``set_power``."""
    try:
        if not isinstance(job, dict):
            return _fail('unknown job')
        name, kind = job.get('driver'), job.get('soort')
        cls = registry.get(name) if isinstance(name, str) else None
        if cls is None:
            return _fail(f'unknown driver: {str(name)[:40]}')
        if kind == 'zoek':
            settings = job.get('settings')
            return _search(cls, settings if isinstance(settings, dict) else {})
        if kind != 'test':
            return _fail('unknown job')
        settings = job.get('settings')
        if not isinstance(settings, dict):
            return _fail('settings must be an object')
        return _test(cls, job, _hidden_values(cls, settings))
    except Exception as e:  # noqa: BLE001 - a job never stops the bridge
        return _fail(f'job failed: {type(e).__name__}')
