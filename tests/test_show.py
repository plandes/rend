import unittest
from pathlib import Path
from typing import Union
from zensols.cli import ApplicationFailure
from zensols.rend import BrowserManager, Display, Application, Extent
from zensols.rend.darwin import DarwinBrowser
from util import TestApplicationBase


RESOURCES: Path = Path(__file__).parent.parent / 'resources'


class TestApplication(TestApplicationBase):
    def test_monitor_config(self):
        app: Application = self.app
        browser_manager: BrowserManager = app.browser_manager
        self.assertEqual(['laptop', 'external'], browser_manager.display_names)
        display: Display = browser_manager.displays['laptop']
        self.assertEqual('1024 X 760 (laptop)', str(display))
        self.assertEqual('2560 X 1440 (external)', str(browser_manager.displays['external']))

    def test_preview_script(self):
        app: Union[ApplicationFailure, Application] = self.app
        browser_manager: BrowserManager = app.browser_manager
        if isinstance(browser_manager.browser, DarwinBrowser):
            show_script = browser_manager.browser.get_show_script('preview')
            self.assertTrue(len(show_script) > 100)


class TestDarwinShow(unittest.TestCase):
    """Tests the command assembly of the macOS show scripts, which is plain
    Python string handling; the applescript module is never invoked.

    """
    def _make_browser(self, resize_window: bool = True) \
            -> tuple[DarwinBrowser, list[str]]:
        """Return a DarwinBrowser, bypassing __init__, whose _exec records its
        commands instead of running them, and the list of recorded commands.

        """
        inst: DarwinBrowser = object.__new__(DarwinBrowser)
        inst.script_paths = {
            'safari': RESOURCES / 'show-safari.scpt',
            'preview': RESOURCES / 'show-preview.scpt',
        }
        inst.web_extensions = {'html'}
        inst.update_page = False
        inst.switch_back_app = None
        inst.mangle_url = False
        inst.safari_always_reposition = True
        inst.safari_refresh = False
        inst.resize_window = resize_window
        cmds: list[str] = []

        def record(cmd: str, app: str = None) -> str:
            cmds.append(cmd)
            return ''

        inst._exec = record
        return inst, cmds

    def test_resize_window_default(self) -> None:
        self.assertTrue(
            getattr(object.__new__(DarwinBrowser), 'resize_window'))

    def test_show_url_resize_enabled(self) -> None:
        inst, cmds = self._make_browser()
        inst._show_url('http://localhost', Extent(1024, 760))
        self.assertEqual(1, len(cmds))
        self.assertEqual('showSafari("http://localhost", 0, 0, 1024, 760, ' +
                         'true, false, true)', cmds[0].splitlines()[-1])

    def test_show_url_resize_disabled(self) -> None:
        inst, cmds = self._make_browser(resize_window=False)
        inst._show_url('http://localhost', Extent(1024, 760))
        self.assertEqual(1, len(cmds))
        self.assertEqual('showSafari("http://localhost", 0, 0, 1024, 760, ' +
                         'true, false, false)', cmds[0].splitlines()[-1])

    def test_show_file_resize_disabled(self) -> None:
        inst, cmds = self._make_browser(resize_window=False)
        inst._show_file(Path('test-resources/document.html'),
                        Extent(1024, 760))
        self.assertEqual(1, len(cmds))
        self.assertTrue(cmds[0].splitlines()[-1].endswith(', false)'))
        self.assertEqual('false', cmds[0].splitlines()[-1].rsplit(
            ', ', 1)[1].rstrip(')'))
