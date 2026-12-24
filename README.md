# Invoke native applications to view files

[![PyPI][pypi-badge]][pypi-link]
[![Python 3.13][python313-badge]][python313-link]
[![Python 3.12][python312-badge]][python312-link]
[![Build Status][build-badge]][build-link]

Invoke native applications to view and render data from files.

Features:
- Uses [Dash] to render Excel, CSV and TSV files.
- Render PDF and HTML in the default web browser.

Features on macOS:
- Default web browser used for HTML, [Preview.app] used for PDF files.
- Resize the window and a per display basis.
- Go to a specified page in [Preview.app].
- Multiple file rendering in browser tabs.

The features on macOS are [needed for other operating systems](#contributing).


## Installing

The easiest way to install the command line program is via the `pip` installer:
```bash
pip3 install zensols.rend
```
For macOS systems, also install AppleScript: `pip install applescript`.


## Usage

Create a [configuration file] with the dimensions of each of the screens you
work with and where you want [Preview.app] to be displayed.  You can validate
these configurations by having the application echo them back at you:

```bash
$ rend config
```


### Command Line

Invoke the application to show the file and display it:

```bash
$ rend example.pdf
```

See the [configuration file] example.


### Watching document inboxes

Run `rend watch -c test-resources/watch.conf` in the foreground under your
desktop user's supervisor. Adapt [the sample](test-resources/watch.conf)
to dedicated inboxes. Install `watchdog>=6,<8` when running from source.
Each inbox is independent. Darwin selects `rend_darwin_observer` (watchdog
FSEvents), while Linux and other platforms select `rend_default_observer`
(polling). Set `observer_name = rend_default_observer` for SMB, or if a
VirtioFS guest write does not trigger a host notification. Native mode
checks watch health every `retry_interval` seconds (15 by default) without
periodically listing the directory. Missing directories are never created.

#### Configuring the watcher

Each inbox is a `zensols.rend.watch.DirectoryWatcher` section listed in
the `rend_watch_manager` section:

```ini
[rend_watch_downloads]
class_name = zensols.rend.watch.DirectoryWatcher
directory = ~/Downloads/inbox
extensions = list: html, pdf

[rend_watch_manager]
watchers = instance: list: rend_watch_downloads
```

Fields of a watcher section:

- `directory` (required): inbox to watch, expanded (`~`) and made
  absolute; never created automatically.
- `observer_name`: observer section for this inbox, one of
  `rend_darwin_observer` (watchdog FSEvents) or `rend_default_observer`
  (polling; use for SMB or VirtioFS mounts). When not set, the platform
  selects it, falling back to the manager's `default_observer_name`.
- `extensions`: case-insensitive filename suffixes to render (default
  `html, pdf`).
- `settle_interval`: seconds a document must remain unchanged before it
  renders (default 0.5).
- `poll_interval`: seconds between directory snapshots in polling mode
  (default 1).
- `retry_interval`: seconds between availability retries and, in native
  mode, watch health checks (default 15).
- `process_existing`: render documents already present at first
  attachment (default `False`).
- `delete_after_render`: delete the source document once the viewer
  accepts the launch request (default `False`).
- `retain_seconds`: how long the private local rendered copy is kept
  (default 3600).
- `content_security_policy`: when set, a Content Security Policy meta
  element is injected as the first element of the document head of
  the private local copy of every HTML document, before it is handed
  to the browser; the source document is never modified (see
  [Content Security Policy](#content-security-policy)). When not set,
  documents render verbatim. PDF documents are never modified.
- `switch_back_app`: macOS application activated (focused) via
  AppleScript after each render is handed to the browser, so focus
  returns to it from whatever the launch raised; for example, set it
  to `Emacs` to raise the Emacs.app window. When not set, focus is
  left with the viewer.

Publish a complete self-contained HTML or PDF by renaming a temporary file
within the inbox to a unique final name. Relative assets are not copied.
Hidden files, symlinks and empty files are ignored. The default
`process_existing = False` skips files present at first attachment.
Set it to True to process a backlog. Failed launches leave the document
in place. Republish under a fresh name to retry.

Deletion is off by default. **The sample enables deletion** of an unchanged
source after the viewer accepts the launch request. This does not confirm
that the page finished loading. Use disposable exports only. The private
local copy expires after `retain_seconds` (3600 by default) or normal exit.
Only use trusted inboxes, or set `content_security_policy` on every watcher
(see below), since HTML can run scripts and fetch remote assets.

#### Content Security Policy

Set `content_security_policy` on each watcher when documents come from
untrusted virtual machines. The watcher splices the policy into the
private local copy of each HTML document as
`<meta http-equiv="Content-Security-Policy" content="...">`, as the first
element inside the head, before any document-supplied content, and hands
only that copy to the browser. The sample policy permits the inline CSS
that Org mode exports require while blocking scripts, images, remote
assets and forms:

```ini
content_security_policy = default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'
```

Guarantees:

- The source document is never modified; only the private temporary
  copy carries the policy, and it is injected before the browser ever
  sees the document.
- The policy precedes every element. Everything before the insertion
  point is proven inert (a byte-order mark, whitespace, doctypes,
  comments, processing instructions, and the `html` start tag) by a
  quote-aware scanner; a document without a head gets a synthetic
  head, and active content appearing before the head (scripts, for
  example) gets the policy inserted before it.
- Injection splices bytes: inline CSS, Unicode text, syntax
  highlighting, tables and links outside the inserted element are
  preserved verbatim.
- A document-supplied CSP never substitutes for the configured
  policy: browsers enforce all declared policies, so the injected
  policy strictly constrains the document's own.
- Documents that are not valid UTF-8, or whose preamble contains
  malformed markup the scanner cannot prove inert, are rejected
  fail-closed: the failure is logged, nothing is rendered, and the
  source document is left in place.
- The existing filesystem protections (no symlink following,
  exclusive temporary file creation, restricted permissions, file
  identity checks) are unchanged.

Limitations:

- Meta-element CSP cannot express some directives, such as
  `frame-ancestors`, `sandbox` or `report-uri`.
- CSP is a constraint on document behavior, not a browser sandbox.
  It does not fully prevent top-level navigation: a user clicking a
  link in a rendered document is followed. Treat rendered documents
  as untrusted and inboxes as disposable.
- PDF documents bypass CSP entirely; CSP is an HTML mechanism.


### From Python

The package is designed to be easy invoke from Python as well (note the
parenthesis needed to make the instance):
```python
from zensols.rend import ApplicationFactory

if (__name__ == '__main__'):
    app = ApplicationFactory().get_instance()
    app('test-resources/sample.pdf')
```

Pandas `DataFrame`s can be rendered using the browser API (note the lack of
parenthesis as it is called as a class method):
```python
from zensols.rend import BrowserManager, ApplicationFactory
import pandas as pd

if (__name__ == '__main__'):
    mng: BrowserManager = ApplicationFactory.get_browser_manager()
    url = 'https://raw.githubusercontent.com/scpike/us-state-county-zip/master/geo-data.csv'
    df = pd.read_csv(url)
    mng.show(df)
```


## Documentation

See the [full documentation](https://plandes.github.io/rend/index.html).
The [API reference](https://plandes.github.io/rend/api.html) is also
available.


## Contributing

Currently the more advanced features are only available on macOS.  However, the
API is written to easily add other operating systems as plugins.  If you would
like to write one for other operating systems, please contact and/or submit a
pull request.


## Changelog

An extensive changelog is available [here](CHANGELOG.md).


## Community

Please star this repository and let me know how and where you use this API.
[Contributions](CONTRIBUTING.md) as pull requests, feedback, and any input is
welcome.


## License

[MIT License](LICENSE.md)

Copyright (c) 2022 - 2026 Paul Landes


<!-- links -->
[pypi]: https://pypi.org/project/zensols.rend/
[pypi-link]: https://pypi.python.org/pypi/zensols.rend
[pypi-badge]: https://img.shields.io/pypi/v/zensols.rend.svg
[python313-badge]: https://img.shields.io/badge/python-3.13-blue.svg
[python313-link]: https://www.python.org/downloads/release/python-3130
[python312-badge]: https://img.shields.io/badge/python-3.12-blue.svg
[python312-link]: https://www.python.org/downloads/release/python-3120
[build-badge]: https://github.com/plandes/rend/workflows/CI/badge.svg
[build-link]: https://github.com/plandes/rend/actions

[configuration file]: test-resources/rend.conf
[Dash]: https://plotly.com/dash/
[Preview.app]: https://en.wikipedia.org/wiki/Preview_(macOS)
