"""Inject Content Security Policies into untrusted HTML documents.

The watcher renders documents exported by potentially untrusted virtual
machines, and a Content Security Policy only governs content that
follows it, so the policy must be the first element of the document.
This module splices the policy meta element into the document at the
byte level -- the surrounding bytes are copied verbatim, preserving
inline CSS, Unicode, and syntax highlighting -- and fails closed when
a safe insertion point cannot be proven.

Insertion requires that every token preceding the insertion point is
inert: a byte-order mark, whitespace, comments, processing
instructions, declarations, the first ``html`` start tag, and stray
end tags.  A document without a head gets a synthetic head at the end
of that inert preamble, so the policy precedes every element.  Tags
are scanned by a quote-aware tokenizer written for this module;
Python's permissive ``html.parser`` is deliberately not used because
Safari's parser disagrees with it about the shape of malformed tags.
Documents that are not valid UTF-8, or whose preamble cannot be
proven inert, raise ``CspInjectionError`` so the caller retains the
source and renders nothing.

"""
from __future__ import annotations
from dataclasses import dataclass, field
from html import escape
import logging
import re
from .domain import ConfigurationError, RenderFileError

logger = logging.getLogger(__name__)

_META_TEMPLATE = '<meta http-equiv="Content-Security-Policy" content="{}">'
_TAG_NAME_RE = re.compile(r'[a-zA-Z][^\s>/]*')
_BOM = '\ufeff'


class CspInjectionError(RenderFileError):
    """Raised when a policy cannot be provably safely injected.

    """
    pass


def _find_tag_end(text: str, start: int) -> tuple[int, bool]:
    """Find the ``>`` that ends the tag beginning at ``start``.

    Quotes are tracked so that a ``>`` inside an attribute value does
    not end the tag.  A nested ``<`` or an unterminated quote means
    the tolerant parsers disagree and the document is rejected.

    :return: the index of the closing ``>`` and whether the tag is
        self-closing

    """
    quote: str = ''
    i: int = start + 1
    while i < len(text):
        char = text[i]
        if quote:
            if char == quote:
                quote = ''
        elif char in ('"', "'"):
            quote = char
        elif char == '<':
            break
        elif char == '>':
            if i == start + 1:
                raise CspInjectionError(
                    f'Empty tag at {start}: {text[start:i + 1]!r}')
            return (i, text[i - 1] == '/')
        i += 1
    raise CspInjectionError(
        f'Malformed tag at {start}: {text[start:start + 60]!r}')


def _scan(text: str) -> tuple[int, bool]:
    """Return the insertion offset and whether a head start tag
    preceded it.

    Scans tokens from the start of the document, stopping at the
    first construct that is not inert.  Stopping at a head start tag
    inserts the policy inside it; stopping anywhere else inserts a
    synthetic head before the stop point, so the policy precedes
    every element in all cases.  Only the preamble is scanned; the
    rest of the document is never parsed.

    """
    offset: int = len(_BOM) if text.startswith(_BOM) else 0
    html_seen: bool = False
    while True:
        start = text.find('<', offset)
        if start < 0:
            return len(text), False
        if text[offset:start].strip():
            return offset, False
        if text.startswith('<!--', start):
            end = text.find('-->', start + 4)
            if end < 0:
                raise CspInjectionError(
                    f'Unterminated comment at {start}')
            offset = end + 3
            continue
        if text.startswith('<?', start):
            end = text.find('?>', start + 2)
            if end < 0:
                raise CspInjectionError(
                    f'Unterminated processing instruction at {start}')
            offset = end + 2
            continue
        if text.startswith('<![', start):
            end = text.find(']]>', start + 3)
            if end < 0:
                raise CspInjectionError(
                    f'Unterminated marked section at {start}')
            offset = end + 3
            continue
        if text.startswith('<!', start):
            end, _ = _find_tag_end(text, start)
            offset = end + 1
            continue
        endtag = text.startswith('</', start)
        name_start = start + 2 if endtag else start + 1
        match = _TAG_NAME_RE.match(text, name_start)
        if match is None:
            raise CspInjectionError(
                f'Malformed markup at {start}: {text[start:start + 60]!r}')
        name = match.group().lower()
        end, selfclosing = _find_tag_end(text, start)
        if name == 'head' and not endtag:
            return (end + 1, True)
        if name == 'html' and not endtag and not html_seen:
            html_seen = True
            offset = end + 1
            continue
        return start, False


@dataclass
class CspInjector(object):
    """Inject a Content Security Policy meta element into HTML
    documents.

    The policy is inserted as the first element inside the document
    head, immediately after the head start tag, before any
    document-supplied content.  A policy already declared by the
    document is kept: browsers enforce all policies, so the injected
    policy strictly constrains the document's own.  The document
    outside the inserted bytes is untouched.

    Limitations: CSP meta elements cannot express some directives
    such as ``frame-ancestors``, and CSP is a restriction on document
    behavior, not a full sandbox -- top-level navigation by user
    activation is not fully prevented.

    """
    policy: str = field()
    """Policy directive string, e.g. ``default-src 'none'``."""

    def __post_init__(self) -> None:
        if not isinstance(self.policy, str) or not self.policy.strip() or \
                any(ord(char) < 32 for char in self.policy):
            raise ConfigurationError(
                'Content security policy must be a non-empty single line: '
                f'{self.policy!r}')
        self.policy = self.policy.strip()

    def inject(self, data: bytes) -> bytes:
        """Return ``data`` with the policy injected before its content.

        :param data: the raw bytes of an HTML document

        :return: the document bytes with the policy meta element as
            the first element of the document head

        :raise CspInjectionError: when the document is not valid
            UTF-8, contains a malformed preamble tag, or no insertion
            point provably preceding all active content exists

        """
        try:
            text = data.decode('utf-8')
        except UnicodeDecodeError as e:
            raise CspInjectionError(f'Document is not valid UTF-8: {e}') \
                from e
        offset, in_head = _scan(text)
        prefix = text[:offset].encode('utf-8')
        if data[:len(prefix)] != prefix:
            raise CspInjectionError(
                f'Document preamble is not UTF-8 round-trip safe at {offset}')
        meta = _META_TEMPLATE.format(
            escape(self.policy, quote=True)).encode('ascii')
        if not in_head:
            meta = b'<head>' + meta + b'</head>'
        return prefix + meta + data[offset:]
