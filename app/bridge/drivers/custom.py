"""Custom drivers: ``*.py`` files in the bridge's drivers folder (``BRIDGE_DRIVERS``, default ``/data/drivers``).

A file defines one driver: the module attribute ``DRIVER`` (a class that extends :class:`bridge.drivers.Driver`) and
an optional ``NAME`` (default: the file stem), matching ``^[a-z][a-z0-9_]{0,39}$``. Files whose name does not end in
``.py`` or starts with ``_`` or ``.`` are skipped. A file that resolves outside the folder (symlink) or is larger
than 256 KB is refused, a name that equals a built-in driver is refused (the built-in wins), and of two files with
one name the first by sorted file name wins. Every problem is returned as data (:class:`LoadResult` ``errors``);
loading never raises. A missing folder is the normal case and gives no error. A file whose content (sha256) did not
change since the last load is not executed again: its driver class is reused as it was.

There is no sandbox: a custom driver is code the user chose to run. The guard only keeps a bad driver from taking
the bridge down: module code, ``ROLE``, ``describe()``, the constructor, ``validate``, ``read`` and ``set_power``
(and the text of their errors) run in a daemon worker thread with a time limit. After a timeout the instance (or,
for the constructor, ``validate`` and ``discover``, the class) refuses new calls with 'driver still busy' until the
stuck thread ends. Exceptions other than :class:`DriverError` are reported by their type name only (a driver may
put a password in a message). Readings are cut to the keys of the role: plain ints and floats within bounds, phases
at most 3. A custom driver is never marked tested; a battery that does not say ``HOLDS_LAST_POWER`` is treated as
holding its last power (the bridge then sends 0 W holds, the safe side). One scan of the folder takes at most
``SCAN_BUDGET_S``; files left over are reported and tried again at the next change.

Known limits:

* a ``set_power`` that overruns the time limit can still reach the device later, after the bridge moved on;
* a stuck thread cannot be killed: each one stays until it ends by itself or the bridge restarts;
* a hung constructor keeps every device on that driver broken ('driver still busy') until it ends, and a device that
  failed to build stays broken until its configuration or driver file changes (connect in ``read()``, not in the
  constructor);
* a driver runs with the bridge's rights and can change anything in the process at import (monkeypatching
  included): there is no sandbox, only run drivers you trust;
* driver files cannot import each other (each is loaded on its own, under a private module name).
"""

from __future__ import annotations

import errno
import hashlib
import itertools
import math
import os
import re
import stat
import sys
import threading
import time
import types
from dataclasses import dataclass, field
from pathlib import Path

from . import READ_KEYS, REGISTRY, ROLES, Driver, DriverError, clean_found, scrub, to_watt

CALL_TIMEOUT_S = 10.0
LOAD_TIMEOUT_S = 10.0
SCAN_BUDGET_S = 30.0  # all files of one scan together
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
MODULE_NAME = re.compile(r'[A-Za-z0-9_.]{1,60}')
MODULE_PREFIX = 'laadplanner_driver_'
BUDGET_USED = 'not loaded, scan time budget used'


class LoadError(DriverError):
    """A driver file or class cannot be used; the message is readable and holds no text from the driver."""


@dataclass
class LoadResult:
    registry: dict[str, type[Driver]] = field(default_factory=dict)
    errors: list[dict] = field(default_factory=list)

    def error(self, file: str, text: str) -> None:
        self.errors.append({'bestand': str(file)[:100], 'fout': _short(text)})


def _short(text: str) -> str:
    return scrub(text)[:MAX_ERROR]


# ---------- the guard ----------


def _error_text(e: BaseException) -> str:
    """Runs in the worker: our readable DriverError text (scrubbed, bounded) or, for anything else, only the type
    name. A ``__str__`` that raises falls back to the type name; one that hangs is caught by the time limit."""
    try:
        if isinstance(e, DriverError):
            text = str(e)
            if type(text) is not str:
                raise TypeError
            return _short(text) or 'driver error'
        return f'driver crashed: {type(e).__name__}'
    except BaseException:  # noqa: BLE001 - whatever the driver's exception does
        return 'driver crashed'


class _Slot:
    """Runs one call at a time in a daemon worker thread. A call that outlives the time limit keeps the slot until its
    thread ends, so a hanging driver costs at most one thread here."""

    def __init__(self, what: str):
        self.what = what
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None

    def busy(self) -> bool:
        """True while a call (one that timed out included) still runs."""
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def run(self, fn, *args, timeout: float | None = None):
        box = {}

        def work():
            try:
                box['value'] = fn(*args)
            except BaseException as e:  # noqa: BLE001 - also SystemExit or KeyboardInterrupt raised by a driver
                box['error'] = (isinstance(e, LoadError), _error_text(e))

        worker = threading.Thread(target=work, name=f'driver {self.what}', daemon=True)
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                raise DriverError('driver still busy')
            self._thread = worker
        worker.start()
        worker.join(CALL_TIMEOUT_S if timeout is None else timeout)
        if worker.is_alive():
            raise DriverError('driver timed out')
        with self._lock:
            if self._thread is worker:
                self._thread = None
        if 'error' in box:
            ours, text = box['error']
            raise (LoadError if ours else DriverError)(text)
        return box.get('value')


def _bounded(value):
    """A plain int or float within +-MAX_READING, else None (no subclasses with dunder methods of their own)."""
    if type(value) is float:
        return value if math.isfinite(value) and abs(value) <= MAX_READING else None
    if type(value) is int:
        return value if -MAX_READING <= value <= MAX_READING else None
    return None


def _clean(raw, role: str) -> dict | None:
    """The reading cut to the keys of the role: bounded numbers or None, ``phases_a`` at most three. A result that is
    not a dict gives None (the runner reports 'device gave no reading')."""
    if not isinstance(raw, dict):
        return None
    out = {}
    for key in READ_KEYS[role]:
        value = dict.get(raw, key)
        if key == 'phases_a':
            out[key] = [_bounded(x) for x in value[:3]] if type(value) in (list, tuple) else None
        else:
            out[key] = _bounded(value)
    return out


def _role(value) -> str:
    if type(value) is not str or value not in ROLES:
        raise LoadError(f'ROLE must be one of {", ".join(ROLES)}')
    return value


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
    if type(raw) is not list:
        raise LoadError('describe() must return a list of fields')
    if len(raw) > MAX_FIELDS:
        raise LoadError(f'describe() returns more than {MAX_FIELDS} fields')
    out, seen = [], set()
    for i, item in enumerate(raw, 1):
        if type(item) is not dict:
            raise LoadError(f'describe() field {i} is not a dict')
        key, label = item.get('key'), item.get('label')
        if type(key) is not str or not FIELD_KEY.fullmatch(key):
            raise LoadError(f'describe() field {i}: key must be letters, digits and _ (at most 40)')
        if key in seen:
            raise LoadError(f'describe() field {i}: key {key} appears twice')
        seen.add(key)
        if type(label) is not str or not 0 < len(label) <= MAX_LABEL:
            raise LoadError(f'describe() field {key}: label must be text of 1 to {MAX_LABEL} characters')
        kind = item.get('kind', 'text')
        if type(kind) is not str or kind not in KINDS:
            raise LoadError(f'describe() field {key}: kind must be one of {", ".join(KINDS)}')
        default = item.get('default')
        if type(default) is str:
            if len(default) > MAX_DEFAULT:
                raise LoadError(f'describe() field {key}: default longer than {MAX_DEFAULT} characters')
        elif default is not None and _bounded(default) is None:
            raise LoadError(f'describe() field {key}: default must be text, a number or None')
        required = item.get('required', True)
        if type(required) is not bool:
            raise LoadError(f'describe() field {key}: required must be True or False')
        out.append({'key': key, 'label': label, 'kind': kind, 'default': default, 'required': required})
    return out


def inspect(cls) -> dict:
    """What the guard needs to know of a driver class, read from the class (so: call it under a time limit):
    role, checked fields, explicit ``HOLDS_LAST_POWER`` and whether it can search. LoadError when unusable."""
    if not (isinstance(cls, type) and issubclass(cls, Driver)) or cls is Driver:
        raise LoadError('DRIVER must be a class that extends bridge.drivers.Driver')
    role = _role(cls.ROLE)
    try:
        raw = cls.describe()
    except BaseException as e:  # noqa: BLE001 - the driver's own code
        raise LoadError(f'describe() failed: {type(e).__name__}') from None
    return {
        'role': role,
        'fields': check_fields(raw),
        'holds': _explicit_holds(cls),
        'searches': getattr(cls.discover, '__func__', None) is not Driver.discover.__func__,
    }


def guarded(cls: type[Driver], info: dict | None = None) -> type[Driver]:
    """A Driver class that wraps ``cls``: every call into the driver's code runs under the guard (see module doc).
    ``info`` is the :func:`inspect` result when the loader already has it."""
    if not isinstance(cls, type) or not issubclass(cls, Driver):
        raise LoadError('DRIVER must be a class that extends bridge.drivers.Driver')
    class_slot = _Slot(cls.__name__)
    if info is None:
        info = class_slot.run(inspect, cls)
    role, holds, searches = info['role'], info['holds'], info['searches']
    # an own validate is worth a call before a build; the default one only builds the driver, as the build does
    own_validate = getattr(cls.validate, '__func__', None) is not Driver.validate.__func__
    fields = [dict(f) for f in info['fields']]

    def build(settings):
        inner = cls(settings)
        return inner, _role(getattr(inner, 'ROLE', role)), bool(getattr(inner, 'own_auto', False))

    class Guarded(Driver):
        ROLE = role
        TESTED = False
        HOLDS_LAST_POWER = (role == 'battery') if holds is None else holds
        SEARCHES = searches
        WRAPS = cls
        VALIDATES = own_validate

        def __init__(self, settings: dict):
            super().__init__(settings)
            self._slot = _Slot(cls.__name__)
            self._inner, self.ROLE, self.own_auto = class_slot.run(build, dict(self.settings))
            if holds is None:  # a role chosen by the settings (as generic_http) decides the safe default too
                self.HOLDS_LAST_POWER = self.ROLE == 'battery'

        @classmethod
        def describe(klass) -> list[dict]:
            return [dict(f) for f in fields]

        @classmethod
        def validate(klass, settings: dict) -> None:
            class_slot.run(cls.validate, dict(settings or {}))

        @classmethod
        def discover(klass):  # the result is cleaned in the worker too: no driver object reaches the caller
            return class_slot.run(lambda: clean_found(cls.discover())) if searches else None

        def read(self) -> dict | None:
            inner, own = self._inner, self.ROLE
            return self._slot.run(lambda: _clean(inner.read(), own))

        def set_power(self, watt: int) -> None:
            self._slot.run(self._inner.set_power, to_watt(watt))

        def set_auto(self) -> None:
            self._slot.run(self._inner.set_auto)

        def release(self) -> None:
            self._slot.run(self._inner.release)

    Guarded.__name__ = Guarded.__qualname__ = f'Guarded{cls.__name__}'
    return Guarded


# ---------- the loader ----------

_counter = itertools.count()
_stuck: dict[str, threading.Thread] = {}  # resolved path -> a load that outlived its time limit and still runs
_cache: dict[str, tuple[str, str, type[Driver]]] = {}  # resolved path -> (sha256, name, guarded class)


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
    """A cheap fingerprint of the candidate files (name, mtime, size), to notice a possible change without reading."""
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


def _read(path: Path) -> bytes:
    """At most MAX_FILE_BYTES + 1 bytes of a regular file. Opened non-blocking and checked on the open descriptor,
    so a FIFO, socket or device named like a driver never blocks the scan; anything but a regular file is an OSError."""
    fd = os.open(path, os.O_RDONLY | getattr(os, 'O_NONBLOCK', 0) | getattr(os, 'O_CLOEXEC', 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, 'not a regular file')
        with os.fdopen(fd, 'rb') as f:
            fd = None
            return f.read(MAX_FILE_BYTES + 1)
    finally:
        if fd is not None:
            os.close(fd)


def content(directory) -> tuple:
    """(name, sha256 of the content) of the candidate files: a touch or an editor save without a change is no change."""
    if not directory:
        return ()
    try:
        names = _candidates(Path(directory))
    except OSError as e:
        return (('', type(e).__name__),)
    out = []
    for name in names:
        try:
            out.append((name, hashlib.sha256(_read(Path(directory) / name)).hexdigest()))
        except OSError as e:
            out.append((name, type(e).__name__))
    return tuple(out)


def _load_text(e: BaseException) -> str:
    """A readable load error without text from the driver or its file."""
    if isinstance(e, LoadError):
        return str(e)
    if isinstance(e, ImportError):
        name = e.name if type(e.name) is str and MODULE_NAME.fullmatch(e.name) else None
        return f'{type(e).__name__}: module {name} cannot be imported' if name else f'{type(e).__name__}'
    return f'{type(e).__name__} while loading the file'


def _run_module(data: bytes, real: Path, stem: str, modname: str):
    """Execute the file and check what it defines; returns (name, class, inspect info). Runs in the load worker."""
    try:
        code = compile(data, str(real), 'exec', dont_inherit=True)
    except SyntaxError as e:  # position only: the parser's message may quote the file
        column = f', column {e.offset}' if type(e.offset) is int else ''
        raise LoadError(f'syntax error at line {e.lineno}{column}') from None
    except ValueError:  # e.g. a null byte
        raise LoadError('the file is not valid Python source') from None
    module = types.ModuleType(modname)
    module.__file__ = str(real)
    sys.modules[modname] = module  # only while it runs (dataclasses and the like look it up)
    try:
        exec(code, module.__dict__)
    finally:
        sys.modules.pop(modname, None)
    if 'DRIVER' not in module.__dict__:
        raise LoadError('no DRIVER defined (DRIVER = YourDriverClass)')
    name = module.__dict__.get('NAME', stem)
    if type(name) is not str or not NAME.fullmatch(name):
        raise LoadError('invalid driver name: lowercase letters, digits and _, starting with a letter, at most 40')
    cls = module.__dict__['DRIVER']
    return name, cls, inspect(cls)


def _load_one(path: Path, root: Path, timeout: float, use_cache: bool):
    """(name, guarded class) for one file, None for a directory; LoadError for every problem."""
    real = path.resolve()
    if not real.is_relative_to(root):
        raise LoadError('the file points outside the drivers folder; refused')
    if real.is_dir():
        return None
    if not real.is_file():
        raise LoadError('not a regular file')
    try:
        data = _read(real)
    except OSError as e:
        raise LoadError(f'file not readable ({type(e).__name__})') from None
    if len(data) > MAX_FILE_BYTES:
        raise LoadError(f'file larger than {MAX_FILE_BYTES // 1024} KB; refused')
    key, digest = str(real), hashlib.sha256(data).hexdigest()
    cached = _cache.get(key)
    if use_cache and cached is not None and cached[0] == digest:
        return cached[1], cached[2]
    earlier = _stuck.get(key)
    if earlier is not None and earlier.is_alive():
        raise LoadError('an earlier load of this file timed out and still runs; fix it and restart the bridge')
    _stuck.pop(key, None)
    if timeout <= 0:
        raise LoadError(BUDGET_USED)
    modname = f'{MODULE_PREFIX}{next(_counter)}'
    box = {}

    def work():
        try:
            box['value'] = _run_module(data, real, path.stem, modname)
        except BaseException as e:  # noqa: BLE001 - also SystemExit from module code
            box['error'] = _load_text(e)

    worker = threading.Thread(target=work, name=f'load {path.name}', daemon=True)
    worker.start()
    worker.join(timeout)
    if worker.is_alive():
        _stuck[key] = worker
        sys.modules.pop(modname, None)
        raise LoadError(f'loading timed out after {timeout:.3g} s (code at module level that does not end)')
    if 'error' in box:
        raise LoadError(box['error'])
    name, cls, info = box['value']
    result = (name, guarded(cls, info))
    if use_cache:
        _cache[key] = (digest, *result)
    return result


def load_file(path) -> tuple[str, type[Driver]]:
    """One driver file with the rules of :func:`load` (except the skip rules), always executed; raises LoadError."""
    path = Path(path)
    if not path.exists():
        raise LoadError('file not found')
    if not _wanted(path.name):
        raise LoadError('the bridge skips this file: a driver file ends in .py and does not start with _ or .')
    loaded = _load_one(path, path.parent.resolve(), LOAD_TIMEOUT_S, use_cache=False)
    if loaded is None:
        raise LoadError('not a file')
    if loaded[0] in REGISTRY:
        raise LoadError(f'name {loaded[0]} is a built-in driver; the built-in one is used')
    return loaded


def load(directory: str | os.PathLike | None) -> LoadResult:
    """The custom drivers in ``directory``, guarded, and an error per file that could not be used. Never raises.
    A file with the same content as at the previous load keeps its driver class (it is not executed again)."""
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
    deadline = time.monotonic() + SCAN_BUDGET_S
    origin: dict[str, str] = {}
    seen = set()
    for file in names:
        if len(result.registry) >= MAX_DRIVERS:
            result.error(file, f'more than {MAX_DRIVERS} custom drivers; this file is skipped')
            continue
        try:
            seen.add(str((root / file).resolve()))
            timeout = min(LOAD_TIMEOUT_S, deadline - time.monotonic())
            loaded = _load_one(root / file, real_root, timeout, use_cache=True)
            if loaded is None:
                continue
            name, cls = loaded
            if name in REGISTRY:
                raise LoadError(f'name {name} is a built-in driver; the built-in one is used')
            if name in result.registry:
                raise LoadError(f'name {name} is already used by {origin[name]}')
            result.registry[name] = cls
            origin[name] = file
        except DriverError as e:
            result.error(file, str(e))
        except Exception as e:  # noqa: BLE001 - one bad file never stops the others
            result.error(file, f'{type(e).__name__} while loading the file')
    for key in [k for k in _cache if k.startswith(str(real_root) + os.sep) and k not in seen]:
        del _cache[key]  # a file that is gone
    return result
