"""Invoke Preview.pp on macOS and set extents of based on screen profiles.

"""
__author__ = 'Paul Landes'

from typing import Tuple, Optional
from dataclasses import dataclass, field
import logging
from zensols.cli import ApplicationError
from .watch import WatchManager
from . import (
    RenderFileError, ConfigurationError, LocationType, Extent, Location,
    Presentation, BrowserManager
)

logger = logging.getLogger(__name__)


@dataclass
class Application(object):
    """Probe screen, open and set the viewing application extends.

    """
    browser_manager: BrowserManager = field()
    """Detects and controls the screen."""

    width: int = field(default=None)
    """The width to set, or use the configuraiton if not set."""

    height: int = field(default=None)
    """The height to set, or use the configuraiton if not set."""

    watch_manager: WatchManager = field(default=None)
    """Watch manager for the watch action."""

    def watch(self) -> None:
        """Render documents arriving in configured directories."""
        if not self.watch_manager or not self.watch_manager.watchers:
            raise ApplicationError("Configure rend_watch_manager.watchers")
        self.watch_manager.run(self.browser_manager)

    def config(self) -> None:
        """Print the display configurations."""
        dsps = sorted(self.browser_manager.displays.items(), key=lambda x: x[0])
        for n, dsp in dsps:
            print(f'{n}:')
            dsp.write(1)
        print('current:')
        self.browser_manager.browser.screen_size.write(depth=1)

    def _get_extent(self) -> Optional[Extent]:
        extent: Extent
        if self.width is None and self.height is None:
            extent = None
        elif self.width is None or self.height is None:
            raise ConfigurationError(
                'Both width and height are expected when either is given')
        else:
            extent = Extent(self.width, self.height, 0, 0)
        return extent

    def show(self, locations: Tuple[str, ...],
             location_type: LocationType = None) -> None:
        """Open and display a file with the application's extents set for the
        display.

        :param location: the file(s) or URL(s) to display

        :param location_type: specify either a URL or file; determined by
                              default

        """
        extent: Optional[Extent] = self._get_extent()
        pres: Presentation = Presentation(
            locations=tuple(map(Location, locations)),
            extent=extent)
        if location_type is not None:
            loc: Location
            for loc in pres.locations:
                loc.coerce_type(location_type)
        try:
            self.browser_manager.show(pres)
        except RenderFileError as e:
            raise ApplicationError(str(e)) from e

    def __call__(self, *args, **kwargs) -> None:
        """See :meth:`show`."""
        return self.show(*args, **kwargs)
