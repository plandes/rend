import logging
import platform
import sys
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import MagicMock, patch
from zensols.rend import ApplicationFactory
from zensols.rend.csp import CspInjectionError
from zensols.rend.domain import ConfigurationError
from zensols.rend.watch import DirectoryWatcher, NativeSource, PollingSource

_IS_DARWIN: bool = platform.system() == 'Darwin'
_BROWSER_NAME: str = 'DarwinBrowser' if _IS_DARWIN else 'WebBrowser'
_POLICY: str = ("default-src 'none'; style-src 'unsafe-inline'; "
                "base-uri 'none'; form-action 'none'")


class _Collector(logging.Handler):
    """Keep log records out of suite output for explicit assertion."""
    def __init__(self, records: list[logging.LogRecord]) -> None:
        super().__init__()
        self._records = records

    def emit(self, record: logging.LogRecord) -> None:
        self._records.append(record)


class TestWatch(TestCase):
    """The watcher logs expected recovery events (missing and replaced
    directories, failed launches); capture them so the suite output
    stays clean and the events become explicit assertions.

    """
    def setUp(self) -> None:
        self._records: list[logging.LogRecord] = []
        handler = _Collector(self._records)
        logger = logging.getLogger('zensols.rend.watch')
        logger.addHandler(handler)
        self._logger = logger
        self._propagate = logger.propagate
        logger.propagate = False
        self._handler = handler

    def tearDown(self) -> None:
        self._logger.removeHandler(self._handler)
        self._logger.propagate = self._propagate

    def _messages(self, level: int) -> list[str]:
        return [r.getMessage() for r in self._records if r.levelno >= level]

    def test_configuration(self) -> None:
        app = ApplicationFactory().get_instance(
            'watch -c test-resources/watch.conf')
        manager = app.watch_manager
        dev, locdev = manager.watchers
        with patch('platform.system', return_value='Darwin'):
            self.assertIsInstance(manager._source(dev), PollingSource)
            self.assertIsInstance(manager._source(locdev), NativeSource)
        with patch('platform.system', return_value='Linux'):
            self.assertIsInstance(manager._source(locdev), PollingSource)

    def test_watch_configuration(self) -> None:
        app = ApplicationFactory().get_instance(
            'watch -c test-resources/watch.conf')
        self.assertEqual(
            _BROWSER_NAME, type(app.browser_manager.browser).__name__)
        self.assertEqual(2, len(app.watch_manager.watchers))
        for watcher in app.watch_manager.watchers:
            self.assertEqual(_POLICY, watcher.content_security_policy)

    def test_invalid_configuration(self) -> None:
        for kwargs in ({'directory': ''}, {'directory': None},
                       {'directory': 'x', 'extensions': ()},
                       {'directory': 'x', 'poll_interval': 0},
                       {'directory': 'x', 'content_security_policy': ''}):
            with self.assertRaises(ConfigurationError):
                DirectoryWatcher(**kwargs)

    def test_snapshot_filters(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp, 'inbox')
            root.mkdir()
            target = Path(tmp, 'outside.html')
            target.write_text('outside')
            (root / '.hidden.html').write_text('h')
            (root / 'UPPER.HTML').write_text('u')
            (root / 'two words-ñî.pdf').write_text('w')
            (root / 'link.html').symlink_to(target)
            (root / 'sub').mkdir()
            watcher = DirectoryWatcher(root)
            names = sorted(p.name for p in watcher._snapshot())
            self.assertEqual(['UPPER.HTML', 'two words-ñî.pdf'], names)
            self.assertTrue(target.exists())

    def test_failed_launch(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp, 'doc.html')
            path.write_text('original')
            watcher = DirectoryWatcher(tmp, delete_after_render=True,
                                       retain_seconds=.1)

            def fail(local: Path) -> None:
                raise OSError('launch failed')

            with self.assertRaises(OSError):
                watcher._render(path, watcher._snapshot()[path], fail, Lock())
            self.assertEqual('original', path.read_text())

    def test_switch_back_default(self) -> None:
        with TemporaryDirectory() as tmp:
            watcher = DirectoryWatcher(tmp)
            self.assertIsNone(watcher.switch_back_app)

    def test_switch_back_after_show(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp, 'doc.html')
            path.write_text('x')
            watcher = DirectoryWatcher(tmp, retain_seconds=.1,
                                       switch_back_app='Emacs')
            shown: list[Path] = []

            def show(local: Path) -> None:
                shown.append(local)

            applescript = MagicMock()
            applescript.run.return_value = MagicMock(code=0, err='', out='')
            with patch.dict(sys.modules, {'applescript': applescript}):
                watcher._render(path, watcher._snapshot()[path], show,
                                Lock())
            self.assertEqual(1, len(shown))
            applescript.run.assert_called_once_with(
                'tell application "Emacs" to activate')

    def test_switch_back_skipped_on_show_failure(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp, 'doc.html')
            path.write_text('x')
            watcher = DirectoryWatcher(tmp, retain_seconds=.1,
                                       switch_back_app='Emacs')

            def fail(local: Path) -> None:
                raise OSError('launch failed')

            applescript = MagicMock()
            with patch.dict(sys.modules, {'applescript': applescript}):
                with self.assertRaises(OSError):
                    watcher._render(path, watcher._snapshot()[path], fail,
                                    Lock())
            applescript.run.assert_not_called()
            self.assertEqual('x', path.read_text())

    def test_csp_disabled_passthrough(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp, 'doc.html')
            path.write_text('<html><head><title>t</title></head></html>')
            watcher = DirectoryWatcher(tmp, retain_seconds=.1)
            shown: list[bytes] = []

            def show(local: Path) -> None:
                shown.append(local.read_bytes())

            watcher._render(path, watcher._snapshot()[path], show, Lock())
            self.assertEqual(path.read_bytes(), shown[0])
            self.assertNotIn(b'Content-Security-Policy', shown[0])

    def test_csp_injected_before_show(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp, 'doc.html')
            doc = ('<html><head><script>evil()</script>'
                   '<title>naïve</title></head><body>x</body></html>')
            path.write_text(doc, encoding='utf-8')
            watcher = DirectoryWatcher(tmp, retain_seconds=.1,
                                       content_security_policy=_POLICY)
            shown: list[bytes] = []

            def show(local: Path) -> None:
                shown.append(local.read_bytes())

            watcher._render(path, watcher._snapshot()[path], show, Lock())
            local = shown[0]
            self.assertEqual(b'<head><meta http-equiv="Content-Security-Policy"',
                             local[local.index(b'<head>'):local.index(
                                 b'<head>') +
                                 len(b'<head><meta http-equiv="Content-Security-Policy"')])
            self.assertLess(local.index(b'Content-Security-Policy'),
                            local.index(b'<script>evil'))
            self.assertIn('naïve'.encode('utf-8'), local)
            self.assertEqual(doc.encode('utf-8'), path.read_bytes())
            self.assertNotIn(b'Content-Security-Policy', path.read_bytes())

    def test_csp_failure_retains_source(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp, 'doc.html')
            data = b'<html><head><title>\xff\xfe</title></head></html>'
            path.write_bytes(data)
            watcher = DirectoryWatcher(tmp, retain_seconds=.1,
                                       content_security_policy=_POLICY)
            shown: list[Path] = []

            def show(local: Path) -> None:
                shown.append(local)

            with self.assertRaises(CspInjectionError):
                watcher._render(path, watcher._snapshot()[path], show, Lock())
            self.assertEqual(data, path.read_bytes())
            self.assertEqual([], shown)
            for factory in watcher._temp_files._factories.values():
                self.assertEqual([], [p for p in factory.files
                                      if p.exists()])

    def test_csp_pdf_passthrough(self) -> None:
        with TemporaryDirectory() as tmp:
            path = Path(tmp, 'doc.pdf')
            data = b'%PDF-1.7 \xff\xfe not utf8'
            path.write_bytes(data)
            watcher = DirectoryWatcher(tmp, retain_seconds=.1,
                                       content_security_policy=_POLICY)
            shown: list[bytes] = []

            def show(local: Path) -> None:
                shown.append(local.read_bytes())

            watcher._render(path, watcher._snapshot()[path], show, Lock())
            self.assertEqual(data, shown[0])

    def test_csp_render_loop(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp, 'inbox')
            root.mkdir()
            watcher = DirectoryWatcher(
                root, poll_interval=.03, retry_interval=.1,
                settle_interval=.04, process_existing=True,
                delete_after_render=True, retain_seconds=.2,
                content_security_policy=_POLICY)
            stop, changed = Event(), Event()
            received: list[bytes] = []

            def show(local: Path) -> None:
                received.append(local.read_bytes())

            (root / 'doc.html').write_text(
                '<html><head><title>t</title></head></html>')
            thread = Thread(target=watcher.run,
                            args=(PollingSource(), show, Lock(), stop,
                                  changed), daemon=True)
            thread.start()
            try:
                self._wait(lambda: len(received) == 1)
                local = received[0]
                self.assertLess(local.index(b'Content-Security-Policy'),
                                local.index(b'<title>'))
                self._wait(lambda: not (root / 'doc.html').exists())
            finally:
                stop.set()
                changed.set()
                thread.join(2)

    def _wait(self, condition: Callable[[], bool]) -> None:
        deadline = monotonic() + 4
        while not condition():
            self.assertLess(monotonic(), deadline)
            sleep(.02)

    def test_render_failures_are_isolated(self) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp, 'inbox')
            root.mkdir()
            watcher = DirectoryWatcher(
                root, poll_interval=.03, retry_interval=.1,
                settle_interval=.04, process_existing=True,
                delete_after_render=True, retain_seconds=.2)
            stop, changed = Event(), Event()
            received = []

            def show(local: Path) -> None:
                if b'boom' in local.read_bytes():
                    raise OSError('render boom')
                received.append(local.read_text())

            (root / 'bad.html').write_text('boom')
            (root / 'doc.html').write_text('good')
            thread = Thread(target=watcher.run,
                            args=(PollingSource(), show, Lock(), stop,
                                  changed), daemon=True)
            thread.start()
            try:
                self._wait(lambda: 'good' in received)
                sleep(.4)
                self.assertEqual(['good'], received)
                self.assertTrue((root / 'bad.html').exists())
                self.assertTrue(
                    any('Could not process' in m and 'bad.html' in m
                        for m in self._messages(logging.ERROR)),
                    self._messages(logging.ERROR))
            finally:
                stop.set()
                changed.set()
                thread.join(2)

    def _exercise(self, source: PollingSource | NativeSource) -> None:
        with TemporaryDirectory() as tmp:
            root = Path(tmp, 'inbox')
            watcher = DirectoryWatcher(
                root, poll_interval=.03, retry_interval=.1,
                settle_interval=.04, process_existing=True,
                delete_after_render=True, retain_seconds=.2)
            stop, changed = Event(), Event()
            received = []

            def show(local: Path) -> None:
                received.append((local.read_text(), local))

            args = source, show, Lock(), stop, changed
            thread = Thread(target=watcher.run, args=args, daemon=True)
            thread.start()
            try:
                sleep(.15)
                self.assertFalse(root.exists())
                for i in range(2):
                    root.mkdir()
                    sleep(.25)
                    temp = root / 'pending.part'
                    temp.write_text(str(i))
                    link = root / 'link.html'
                    link.symlink_to(temp)
                    sleep(.1)
                    self.assertEqual(i, len(received))
                    final = temp.rename(root / f'doc {i} ñî.html')
                    self._wait(lambda: not final.exists())
                    self.assertEqual(str(i), received[i][0])
                    self._wait(lambda: not received[i][1].exists())
                    link.unlink()
                    root.rmdir()
                    sleep(.25)
                self.assertEqual(2, len(received))
                self.assertTrue(
                    any(m.startswith('Watching')
                        for m in self._messages(logging.INFO)))
                self.assertTrue(
                    any(m.startswith('Watch unavailable')
                        for m in self._messages(logging.WARNING)))
            finally:
                stop.set()
                changed.set()
                thread.join(2)
                self.assertFalse(thread.is_alive())

    def test_poll(self) -> None:
        self._exercise(PollingSource())

    def test_native(self) -> None:
        self._exercise(NativeSource())
