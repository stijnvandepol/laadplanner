"""Custom drivers: ``*.py`` files in the bridge's drivers folder (``BRIDGE_DRIVERS``, default ``/data/drivers``).

A file defines one driver: the module attribute ``DRIVER`` (a class that extends :class:`bridge.drivers.Driver`) and
an optional ``NAME`` (default: the file stem), matching ``^[a-z][a-z0-9_]{0,39}$``. Files whose name does not end in
``.py`` or starts with ``_`` or ``.`` are skipped. A file that resolves outside the folder (symlink) or is larger
than 256 KB is refused, a name that equals a built-in driver is refused (the built-in wins), and of two files with
one name the first by sorted file name wins. Every problem is returned as data (:class:`LoadResult` ``errors``);
loading never raises. A missing folder is the normal case and gives no error.

There is no sandbox: a custom driver is code the user chose to run. The guard only keeps a bad driver from taking
the bridge down: module code, ``describe()``, the constructor, ``validate``, ``read`` and ``set_power`` run in a
daemon worker thread with a time limit. After a timeout the instance (or, for the constructor and ``validate``, the
class) refuses new calls with 'driver still busy' until the stuck thread ends, so at most one thread per instance and
one per class can hang. Exceptions other than :class:`DriverError` are reported by their type name only (a driver may
put a password in a message). Readings are cut to the keys of the role, with numbers bounded and phases at most 3.
A custom driver is never marked tested; a battery that does not say ``HOLDS_LAST_POWER`` is treated as holding its
last power (the bridge then sends 0 W holds, the safe side).
"""

from __future__ import annotations

import itertools
import os
import re
import sys
import threading
import types
from dataclasses import dataclass, field
from pathlib import Path

from . import READ_KEYS, REGISTRY, ROLES, Driver, DriverError, number, scrub, to_watt

CALL_TIMEOUT_S = 10.0
LOAD_TIMEOUT_S = 10.0
MAX_FILE_BYTES = 256 * 1024
MAX_DRIVERS = 20
MAX_FIELDS = 40
MAX_LABEL = 200
MAX_DEFAULT = 200
MAX_ERROR = 300
MAX_READING = 1e9  # far above any meter, inverter or battery value; beyond it a reading is nonsense
KINDS = ('text', 'number', 'password')
NAME = re.compile(r'[a-z][a-z0-9_]{0,39}')
FIELD_KEY = re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,39}')
MODULE_PREFIX = 'laadplanner_driver_'


class LoadError(DriverError):
    """A driver file or class cannot be used; the message is readable and holds no text from the driver."""


@dataclass
class LoadResult:
    registry: dict[str, type[Driver]] = field(default_factory=dict)
    errors: list[dict] = field(default_factory=list)

    def error(self, file: str, text: str) -> None:
        self.errors.append({'bestand': str(file)[:100], 'fout': _short(text)})


def _short(text) -> str:
    return scrub(str(text))[:MAX_ERROR]


# ---------- the guard ----------


def _safe(e: BaseException) -> DriverError:
    """Our readable DriverError (scrubbed, bounded) or, for anything else, only the type name."""
    if isinstance(e, DriverError):
        return DriverError(_short(e) or 'driver error')
    return DriverError(f'driver crashed: {type(e).__name__}')


class _Slot:
    """Runs one call at a time in a daemon worker thread. A call that outlives the time limit keeps the slot until its
    thread ends, so a hanging driver costs at most one thread here."""

    def __init__(self, what: str):
        self.what = what
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def run(self, fn, *args):
        box = {}

        def work():
            try:
                box['value'] = fn(*args)
            except BaseException as e:  # noqa: BLE001 - also SystemExit or KeyboardInterrupt raised by a driver
                box['error'] = e

        worker = threading.Thread(target=work, name=f'driver {self.what}', daemon=True)
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise DriverError('driver still busy')
            self._thread = worker
        worker.start()
        worker.join(CALL_TIMEOUT_S)
        if worker.is_alive():
            raise DriverError('driver timed out')
        with self._lock:
            if self._thread is worker:
                self._thread = None
        if 'error' in box:
            raise _safe(box['error']) from None
        return box.get('value')


def _bounded(value):
    value = number(value)
    return value if value is not None and abs(value) <= MAX_READING else None


def _clean(raw, role: str) -> dict | None:
    """The reading cut to the keys of the role: bounded numbers or None, ``phases_a`` at most three. A result that is
    not a dict gives None (the runner reports 'device gave no reading')."""
    if not isinstance(raw, dict):
        return None
    out = {}
    for key in READ_KEYS.get(role, ()):
        value = dict.get(raw, key)
        if key == 'phases_a':
            out[key] = [_bounded(x) for x in value[:3]] if isinstance(value, (list, tuple)) else None
        else:
            out[key] = _bounded(value)
    return out


def _explicit_holds(cls: type[Driver]):
    """``HOLDS_LAST_POWER`` as set by the driver class or one of its own bases (not by Driver), else None."""
    for klass in cls.__mro__:
        if klass is Driver:
            break
        if 'HOLDS_LAST_POWER' in vars(klass):
            return bool(vars(klass)['HOLDS_LAST_POWER'])
    return None


def check_fields(raw) -> list[dict]:
    """The ``describe()`` output normalised to ``{key, label, kind, default, required}``; LoadError when invalid."""
    if not isinstance(raw, list):
        raise LoadError('describe() must return a list of fields')
    if len(raw) > MAX_FIELDS:
        raise LoadError(f'describe() returns more than {MAX_FIELDS} fields')
    out, seen = [], set()
    for i, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            raise LoadError(f'describe() field {i} is not a dict')
        key, label = item.get('key'), item.get('label')
        if not isinstance(key, str) or not FIELD_KEY.fullmatch(key):
            raise LoadError(f'describe() field {i}: key must be letters, digits and _ (at most 40)')
        if key in seen:
            raise LoadError(f'describe() field {i}: key {key} appears twice')
        seen.add(key)
        if not isinstance(label, str) or not 0 < len(label) <= MAX_LABEL:
            raise LoadError(f'describe() field {key}: label must be text of 1 to {MAX_LABEL} characters')
        kind = item.get('kind', 'text')
        if not isinstance(kind, str) or kind not in KINDS:
            raise LoadError(f'describe() field {key}: kind must be one of {", ".join(KINDS)}')
        default = item.get('default')
        if isinstance(default, str):
            if len(default) > MAX_DEFAULT:
                raise LoadError(f'describe() field {key}: default longer than {MAX_DEFAULT} characters')
            default = str(default)
        elif default is not None and _bounded(default) is None:
            raise LoadError(f'describe() field {key}: default must be text, a number or None')
        required = item.get('required', True)
        if not isinstance(required, bool):
            raise LoadError(f'describe() field {key}: required must be True or False')
        out.append({'key': str(key), 'label': str(label), 'kind': str(kind), 'default': default, 'required': required})
    return out


def guarded(cls: type[Driver], fields: list[dict] | None = None) -> type[Driver]:
    """A Driver class that wraps ``cls``: every call into the driver's code runs under the guard (see module doc).
    ``fields`` is the checked ``describe()`` output when the loader already has it."""
    if not (isinstance(cls, type) and issubclass(cls, Driver)):
        raise LoadError('DRIVER must be a class that extends bridge.drivers.Driver')
    role = cls.ROLE
    if role not in ROLES:
        raise LoadError(f'ROLE must be one of {", ".join(ROLES)}')
    class_slot = _Slot(cls.__name__)
    if fields is None:
        fields = check_fields(class_slot.run(cls.describe))
    fields = [dict(f) for f in fields]
    holds = _explicit_holds(cls)
    searches = getattr(cls.discover, '__func__', None) is not Driver.discover.__func__

    class Guarded(Driver):
        ROLE = role
        TESTED = False
        HOLDS_LAST_POWER = (role == 'battery') if holds is None else holds
        SEARCHES = searches
        WRAPS = cls

        def __init__(self, settings: dict):
            super().__init__(settings)
            self._slot = _Slot(cls.__name__)
            self._inner = class_slot.run(cls, dict(self.settings))
            own = getattr(self._inner, 'ROLE', role)
            if own not in ROLES:
                raise LoadError(f'ROLE must be one of {", ".join(ROLES)}')
            self.ROLE = own
            if holds is None:  # a role chosen by the settings (as generic_http) decides the safe default too
                self.HOLDS_LAST_POWER = own == 'battery'

        @classmethod
        def describe(klass) -> list[dict]:
            return [dict(f) for f in fields]

        @classmethod
        def validate(klass, settings: dict) -> None:
            class_slot.run(cls.validate, dict(settings or {}))

        @classmethod
        def discover(klass):
            return class_slot.run(cls.discover) if searches else None

        def read(self) -> dict | None:
            return _clean(self._slot.run(self._inner.read), self.ROLE)

        def set_power(self, watt: int) -> None:
            self._slot.run(self._inner.set_power, to_watt(watt))

    Guarded.__name__ = Guarded.__qualname__ = f'Guarded{cls.__name__}'
    return Guarded


# ---------- the loader ----------

_counter = itertools.count()
_stuck: dict[str, threading.Thread] = {}  # resolved path -> a load that outlived its time limit and still runs


def _wanted(name: str) -> bool:
    return name.endswith('.py') and not name.startswith(('_', '.'))


def _candidates(root: Path) -> list[str]:
    """Sorted file names that may be drivers; [] for a missing folder. Other OSErrors are raised."""
    try:
        with os.scandir(root) as entries:
            return sorted(e.name for e in entries if _wanted(e.name))
    except FileNotFoundError:
        return []


def signature(directory) -> tuple:
    """A cheap fingerprint of the candidate files (name, mtime, size), to notice a change without loading."""
    if not directory:
        return ()
    try:
        names = _candidates(Path(directory))
    except OSError as e:
        return (('', type(e).__name__, None),)
    out = []
    for name in names:
        try:
            st = os.stat(Path(directory) / name)
            out.append((name, st.st_mtime_ns, st.st_size))
        except OSError:
            out.append((name, None, None))
    return tuple(out)


def _load_text(e: BaseException) -> str:
    """A readable load error without text from the driver (no message of an arbitrary exception)."""
    if isinstance(e, LoadError):
        return str(e)
    if isinstance(e, ImportError):
        return f'{type(e).__name__}: module {str(e.name or "?")[:80]!r} cannot be imported'
    return f'{type(e).__name__} while loading the file'


def _run_module(data: bytes, real: Path, stem: str, modname: str):
    """Execute the file and check what it defines; returns (name, class, fields)."""
    try:
        code = compile(data, str(real), 'exec', dont_inherit=True)
    except SyntaxError as e:  # the parser's own words about the file, never text from running code
        raise LoadError(f'{type(e).__name__} on line {e.lineno}: {str(e.msg)[:100]}') from None
    module = types.ModuleType(modname)
    module.__file__ = str(real)
    sys.modules[modname] = module  # only while it runs (dataclasses and the like look it up)
    try:
        exec(code, module.__dict__)
    finally:
        sys.modules.pop(modname, None)
    cls = module.__dict__.get('DRIVER')
    if cls is None:
        raise LoadError('no DRIVER defined (DRIVER = YourDriverClass)')
    if not (isinstance(cls, type) and issubclass(cls, Driver)) or cls is Driver:
        raise LoadError('DRIVER must be a class that extends bridge.drivers.Driver')
    name = module.__dict__.get('NAME', stem)
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise LoadError(f'invalid driver name {str(name)[:50]!r}: lowercase letters, digits and _, at most 40')
    if cls.ROLE not in ROLES:
        raise LoadError(f'ROLE must be one of {", ".join(ROLES)}')
    try:
        raw = cls.describe()
    except BaseException as e:  # noqa: BLE001 - the driver's own code
        raise LoadError(f'describe() failed: {type(e).__name__}') from None
    return str(name), cls, check_fields(raw)


def _load_one(path: Path, root: Path):
    """(name, class, fields) for one file, None for a directory; LoadError for every problem."""
    real = path.resolve()
    if not real.is_relative_to(root):
        raise LoadError('the file points outside the drivers folder; refused')
    if real.is_dir():
        return None
    if not real.is_file():
        raise LoadError('not a regular file')
    try:
        with open(real, 'rb') as f:
            data = f.read(MAX_FILE_BYTES + 1)
    except OSError as e:
        raise LoadError(f'file not readable ({type(e).__name__})') from None
    if len(data) > MAX_FILE_BYTES:
        raise LoadError(f'file larger than {MAX_FILE_BYTES // 1024} KB; refused')
    key = str(real)
    earlier = _stuck.get(key)
    if earlier is not None and earlier.is_alive():
        raise LoadError('an earlier load of this file timed out and still runs; fix it and restart the bridge')
    _stuck.pop(key, None)
    modname = f'{MODULE_PREFIX}{next(_counter)}'
    box = {}

    def work():
        try:
            box['value'] = _run_module(data, real, path.stem, modname)
        except BaseException as e:  # noqa: BLE001 - also SystemExit from module code
            box['error'] = e

    worker = threading.Thread(target=work, name=f'load {path.name}', daemon=True)
    worker.start()
    worker.join(LOAD_TIMEOUT_S)
    if worker.is_alive():
        _stuck[key] = worker
        sys.modules.pop(modname, None)
        raise LoadError(f'loading timed out after {LOAD_TIMEOUT_S:g} s (code at module level that does not end)')
    if 'error' in box:
        raise LoadError(_load_text(box['error']))
    return box['value']


def load_file(path) -> tuple[str, type[Driver]]:
    """One driver file with the rules of :func:`load` (except the skip rules); raises LoadError."""
    path = Path(path)
    if not path.exists():
        raise LoadError('file not found')
    if not _wanted(path.name):
        raise LoadError('the bridge skips this file: a driver file ends in .py and does not start with _ or .')
    loaded = _load_one(path, path.parent.resolve())
    if loaded is None:
        raise LoadError('not a file')
    name, cls, fields = loaded
    if name in REGISTRY:
        raise LoadError(f'name {name} is a built-in driver; the built-in one is used')
    return name, guarded(cls, fields)


def load(directory: str | os.PathLike | None) -> LoadResult:
    """The custom drivers in ``directory``, guarded, and an error per file that could not be used. Never raises."""
    result = LoadResult()
    if not directory:
        return result
    root = Path(directory)
    try:
        names = _candidates(root)
        real_root = root.resolve()
    except OSError as e:
        result.error(root.name, f'drivers folder not readable ({type(e).__name__})')
        return result
    origin: dict[str, str] = {}
    for file in names:
        if len(result.registry) >= MAX_DRIVERS:
            result.error(file, f'more than {MAX_DRIVERS} custom drivers; this file is skipped')
            continue
        try:
            loaded = _load_one(root / file, real_root)
            if loaded is None:
                continue
            name, cls, fields = loaded
            if name in REGISTRY:
                raise LoadError(f'name {name} is a built-in driver; the built-in one is used')
            if name in result.registry:
                raise LoadError(f'name {name} is already used by {origin[name]}')
            result.registry[name] = guarded(cls, fields)
            origin[name] = file
        except LoadError as e:
            result.error(file, str(e))
        except Exception as e:  # noqa: BLE001 - one bad file never stops the others
            result.error(file, f'{type(e).__name__} while loading the file')
    return result
