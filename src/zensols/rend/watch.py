"""Watch dedicated document inboxes for the rend application."""
from __future__ import annotations
from typing import TYPE_CHECKING
from collections.abc import Callable
from dataclasses import dataclass, field
import atexit
import logging
import os
from pathlib import Path
import platform
import signal
import stat
from threading import Event, Lock, Thread, current_thread, main_thread
from time import monotonic, sleep
from zensols.config import ConfigFactory
from zensols.util.tempfile import TemporaryFileName
from .browser import BrowserManager
from .csp import CspInjector
from .domain import ConfigurationError

if TYPE_CHECKING:
    from watchdog.events import FileSystemEvent
    from watchdog.observers import Observer

logger = logging.getLogger(__name__)

_HTML_SUFFIXES = frozenset(('htm', 'html', 'xhtml'))


class PollingSource(object):
    """Portable fallback, including network volumes."""

    def listen(self, directory: Path, changed: Event) -> None:
        return None


class NativeSource(object):
    """Watchdog uses FSEvents on Darwin and inotify on Linux."""

    def listen(self, directory: Path, changed: Event) -> Observer:
        from watchdog.events import FileSystemEventHandler
        from watchdog.observers import Observer

        class Handler(FileSystemEventHandler):
            def on_any_event(self, event: FileSystemEvent) -> None:
                if event.event_type in ('created', 'moved', 'modified',
                                        'deleted'):
                    changed.set()

        observer = Observer()
        observer.schedule(Handler(), str(directory))
        observer.start()
        return observer


def _version(st: os.stat_result) -> tuple[int, int, int, int, int]:
    return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


class _TempFiles(object):
    """Bounded cleanup of rendered temporary copies.

    File-name generation, tracking and exit deletion delegate to
    :class:`zensols.util.tempfile.TemporaryFileName` (its ``clean`` runs
    via ``atexit``, which also covers copies abandoned mid-render); this
    class adds only the retain-seconds expiry sweep.  One daemon thread
    per watcher expires copies.  A timer thread per rendered document
    was rejected: it is unbounded in a busy inbox.

    """
    def __init__(self, interval: float) -> None:
        self._interval = interval
        self._lock = Lock()
        self._factories: dict[str, TemporaryFileName] = {}
        self._expiry: dict[Path, float] = {}
        self._thread: Thread | None = None

    def create(self, suffix: str) -> Path:
        """Return a new tracked, temporary path ending in ``suffix``."""
        with self._lock:
            key = suffix.lower()
            if key not in self._factories:
                factory = TemporaryFileName(file_fmt=f'{{name}}{key}')
                atexit.register(factory.clean)
                self._factories[key] = factory
            return self._factories[key]()

    def register(self, path: Path, retain_seconds: float) -> None:
        """Schedule ``path`` for deletion after ``retain_seconds``."""
        with self._lock:
            self._expiry[path] = monotonic() + retain_seconds
            if self._thread is None:
                self._thread = Thread(target=self._sweep, daemon=True)
                self._thread.start()

    def _sweep(self) -> None:
        while True:
            sleep(self._interval)
            self._expire()

    def _expire(self) -> None:
        with self._lock:
            now = monotonic()
            for path in [p for p, expiry in self._expiry.items()
                         if expiry <= now]:
                self._expiry.pop(path)
                path.unlink(missing_ok=True)


@dataclass
class DirectoryWatcher(object):
    """Watch one document inbox and render each arrived document.

    The polling source drives the same top-level snapshot the watcher
    uses for deduplication.  watchdog's ``PollingObserver`` was evaluated
    and rejected: it recursively scans the whole tree on a background
    thread, emits an initial burst of ``added`` events for pre-existing
    files, and duplicates the snapshot and version deduplication
    implemented here (startup behavior stays governed by
    ``process_existing``, and one snapshot method serves both sources).
    The native source is event-driven; its health (``observer.is_alive``
    and its emitter threads) is checked every ``retry_interval`` seconds
    without listing the directory.

    Publish complete documents by renaming within the same directory.
    Failures are isolated: a document that fails to render is recorded
    and its current version is never retried, so a permanently failing
    document cannot spin; republish it under a fresh name to retry.  A
    directory that is unavailable is retried every ``retry_interval``
    seconds and never created automatically.

    When ``content_security_policy`` is set, HTML documents are
    injected with the policy as the first element of the head before
    the browser sees them; only the private local copy is modified.  A
    document for which no injection point provably preceding all
    active content exists fails closed: the failure is logged and the
    source document is retained, like any other render failure.

    """
    directory: str | Path = field()
    """Inbox to watch; expanded (``~``) and made absolute at startup."""

    observer_name: str | None = field(default=None)
    """Config section supplying the source; platform-selected when not set."""

    extensions: tuple[str, ...] = field(default=('html', 'pdf'))
    """Case-insensitive filename extensions eligible for rendering."""

    poll_interval: float = field(default=1.)
    """Seconds between snapshots in polling mode."""

    retry_interval: float = field(default=15.)
    """Seconds between availability retries and native health checks."""

    settle_interval: float = field(default=.5)
    """Seconds a document must remain unchanged before rendering."""

    delete_after_render: bool = field(default=False)
    """Delete the source document after a successful render."""

    process_existing: bool = field(default=False)
    """Render documents already in the directory at first attachment."""

    retain_seconds: float = field(default=3600.)
    """Seconds to keep the rendered local temporary copy."""

    content_security_policy: str | None = field(default=None)
    """Policy injected into HTML documents before rendering; disabled
    when not set."""

    switch_back_app: str | None = field(default=None)
    """Application to activate (focus) after each render; disabled
    when not set."""

    def __post_init__(self) -> None:
        if not isinstance(self.directory, (str, os.PathLike)) or \
                str(self.directory).strip() == '':
            raise ConfigurationError(
                'Watcher directory must be a non-empty string: '
                f'{self.directory}')
        self.directory = Path(self.directory).expanduser().absolute()
        if not self.extensions:
            raise ConfigurationError(
                f'Watcher must configure at least one extension: '
                f'{self.directory}')
        self.extensions = tuple(
            sorted(set(e.lower().lstrip('.') for e in self.extensions)))
        if min(self.poll_interval, self.retry_interval, self.settle_interval,
               self.retain_seconds) <= 0:
            raise ConfigurationError('Watch intervals must be positive')
        if self.content_security_policy is not None:
            self._csp: CspInjector | None = CspInjector(
                policy=self.content_security_policy)
        else:
            self._csp = None
        self._temp_files = _TempFiles(min(1., self.retain_seconds))

    def _snapshot(self) -> dict[Path, tuple[int, int, int, int, int]]:
        directory = Path(self.directory)
        files: dict[Path, tuple[int, int, int, int, int]] = {}
        for path in directory.iterdir():
            if path.name.startswith('.') or \
                    path.suffix.lower()[1:] not in self.extensions:
                continue
            try:
                st = path.lstat()
            except FileNotFoundError:
                continue
            if stat.S_ISREG(st.st_mode) and st.st_size:
                files[path] = _version(st)
        return files

    def _switch_back(self) -> None:
        """Activate :attr:`switch_back_app` after rendering, if set.

        """
        if self.switch_back_app is not None:
            import applescript
            ret = applescript.run(
                f'tell application "{self.switch_back_app}" to activate')
            if ret.code != 0:
                logger.warning(
                    f'Could not activate: {self.switch_back_app}: '
                    f'{ret.err} ({ret.code})')

    def _render(self, path: Path, version: tuple[int, int, int, int, int],
                show: Callable[[Path], None], lock: Lock) -> None:
        # Never interpolate a remote filename into an AppleScript.
        with open(path, 'rb', opener=lambda p, f: os.open(
                p, f | os.O_NOFOLLOW | os.O_NONBLOCK)) as src:
            if _version(os.fstat(src.fileno())) != version:
                return
            data = src.read()
            if self._csp is not None and \
                    path.suffix.lower()[1:] in _HTML_SUFFIXES:
                # Inject into the bytes destined for the local copy
                # only; the source document is opened read-only and
                # never rewritten.  A document that fails injection
                # raises before any temporary file is created, so the
                # caller retains the source and renders nothing.
                data = self._csp.inject(data)
            local = self._temp_files.create(path.suffix.lower())
            with open(local, 'wb', opener=lambda p, f: os.open(
                    p, f | os.O_EXCL, 0o600)) as out:
                try:
                    out.write(data)
                except BaseException:
                    local.unlink(missing_ok=True)
                    raise
        try:
            if _version(path.lstat()) != version:
                return
            with lock:
                show(local)
                self._switch_back()
            if self.delete_after_render and _version(path.lstat()) == version:
                path.unlink()
        finally:
            self._temp_files.register(local, self.retain_seconds)

    def run(self, source: PollingSource | NativeSource,
            show: Callable[[Path], None], lock: Lock, stop: Event,
            changed: Event) -> None:
        seen: dict[Path, tuple[int, int, int, int, int]] | None = None
        available: bool | None = None
        directory = Path(self.directory)
        while not stop.is_set():
            observer: Observer | None = None
            try:
                root = directory.lstat()
                if not stat.S_ISDIR(root.st_mode):
                    raise NotADirectoryError(self.directory)
                observer = source.listen(directory, changed)
                if seen is None:
                    seen = {} if self.process_existing else self._snapshot()
                if not available:
                    logger.info('Watching %s', self.directory)
                    available = True
                changed.set()
                while not stop.is_set():
                    if not os.path.samestat(root, directory.lstat()):
                        raise OSError('Directory replaced')
                    if changed.is_set() or observer is None:
                        changed.clear()
                        current = self._snapshot()
                        if current.items() - seen.items():
                            if stop.wait(self.settle_interval):
                                return
                            stable = self._snapshot()
                            for path, version in current.items():
                                if stable.get(path) != version:
                                    changed.set()
                                elif seen.get(path) != version:
                                    if stop.is_set():
                                        return
                                    try:
                                        self._render(path, version, show, lock)
                                    except Exception:
                                        logger.exception(
                                            'Could not process %s', path)
                        seen = current
                    if observer is None:
                        stop.wait(self.poll_interval)
                    elif not changed.wait(self.retry_interval):
                        # Check the watch itself without listing the directory.
                        if not observer.is_alive() or not all(
                                e.is_alive() for e in observer.emitters):
                            raise OSError('Watch lost')
            except Exception as e:
                if available is not False:
                    logger.warning(
                        'Watch unavailable: %s: %s', self.directory, e)
                available = False
            finally:
                if observer is not None:
                    observer.stop()
                    observer.join(timeout=2)
            stop.wait(self.retry_interval)


@dataclass
class WatchManager(object):
    """Run all configured watchers, selecting observers independently of
    the browser.

    Each watcher supplies its own ``observer_name``; otherwise the
    platform section (``rend_darwin_observer`` on macOS, falling back to
    ``default_observer_name``, e.g. polling on Linux) provides it, so one
    process can watch one directory with FSEvents and another by
    polling.  Rendering requests are serialized on a shared lock.
    Watchers fail independently; a thread dying surfaces to the
    application, which then stops the rest.

    """
    config_factory: ConfigFactory = field()
    """Factory supplying the observer configuration sections."""

    default_observer_name: str = field()
    """Section used when the platform section is not configured."""

    watchers: tuple[DirectoryWatcher, ...] = field(default=())
    """Independently configured inboxes to watch."""

    def _source(self, watcher: DirectoryWatcher) -> \
            PollingSource | NativeSource:
        name = watcher.observer_name
        if name is None:
            name = f'rend_{platform.system().lower()}_observer'
            if name not in self.config_factory.config.sections:
                name = self.default_observer_name
        return self.config_factory(name)

    def run(self, browser_manager: BrowserManager) -> None:
        stop, lock = Event(), Lock()
        workers: list[tuple[Thread, Event]] = []
        main: bool = current_thread() is main_thread()
        if main:
            previous = signal.signal(signal.SIGTERM, lambda *_: stop.set())
        try:
            for watcher in self.watchers:
                changed = Event()
                args = (self._source(watcher), browser_manager.show, lock,
                        stop, changed)
                thread = Thread(target=watcher.run, args=args, daemon=True)
                thread.start()
                workers.append((thread, changed))
            while not stop.wait(1):
                if any(not t.is_alive() for t, _ in workers):
                    raise RuntimeError('Directory watcher stopped')
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            for thread, changed in workers:
                changed.set()
                thread.join(timeout=3)
            if main:
                signal.signal(signal.SIGTERM, previous)
