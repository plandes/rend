from __future__ import annotations
import unittest
from zensols.rend.csp import (
    CspInjectionError,
    CspInjector,
)
from zensols.rend.domain import ConfigurationError

POLICY = "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; " \
    "form-action 'none'"
META = '<meta http-equiv="Content-Security-Policy" content="' + \
    POLICY.replace('&', '&amp;').replace('"', '&quot;').replace("'", '&#x27;') \
    + '">'
META_BYTES = META.encode('utf-8')

ORG_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<!-- begin title -->
<meta charset="utf-8">
<meta name="generator" content="Org mode">
<title>gptel: na\\u00efve r\\u00e9sum\\u00e9 \\u2014 \\u65e5\\u672c\\u8a9e</title>
<style type="text/css">
<!--
h1 {font-size: 2em;}
h2 {font-size: 1.5em;}
.org-keyword {color: #205070;}
-->
</style>
<link rel="stylesheet" type="text/css" href="style.css"/>
</head>
<body>
<div id="content">
<h1 class="title">na\\u00efve</h1>
<table border="2" cellspacing="0" cellpadding="6">
<tr><td>\\u65e5\\u672c\\u8a9e</td></tr>
</table>
<div class="org-src-container">
<pre class="src src-python"><span class="org-keyword">def</span> greet(name):
    <span class="org-keyword">return</span> f<span class="org-string">"hi"</span>
</pre>
</div>
<a href="https://example.com/a?b=1&amp;c=2">link</a>
</div>
</body>
</html>
"""

XHTML = """<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Strict//EN"
 "http://www.w3.org/TR/xhtml1/DTD/xhtml1-strict.dtd">
<html xmlns="http://www.w3.org/1999/xhtml" lang="en" xml:lang="en">
<head>
<meta http-equiv="Content-Type" content="text/html; charset=utf-8"/>
<meta name="generator" content="Org-mode"/>
<title>na\\u00efve</title>
<style type="text/css">
/*<![CDATA[*/
body {font-family: monospace;}
/*]]>*/
</style>
</head>
<body>
<p>na\\u00efve \\u2014 \\u65e5\\u672c\\u8a9e</p>
</body>
</html>
"""


def _injector() -> CspInjector:
    return CspInjector(policy=POLICY)


def _head_tail(data: str) -> tuple[bytes, int]:
    """Return the document bytes and the offset just past the head
    start tag.

    """
    lower = data.lower()
    start = lower.index('<head')
    return data.encode('utf-8'), data.index('>', start) + 1


class TestCspInjector(unittest.TestCase):
    def setUp(self) -> None:
        self.injector = _injector()

    def _assert_first_in_head(self, data: str) -> bytes:
        """Assert the policy meta is the first element inside the
        head of the injected document, and that the rest of the
        document is byte-identical.

        """
        source, head_end = _head_tail(data)
        result = self.injector.inject(source)
        self.assertEqual(META_BYTES, result[head_end:head_end +
                                            len(META_BYTES)])
        self.assertEqual(source[:head_end], result[:head_end])
        self.assertEqual(source[head_end:], result[head_end +
                                                   len(META_BYTES):])
        return result

    def test_policy_validation(self):
        for policy in ('', '   ', None, 'default-src\nnone', 'a\tb'):
            with self.subTest(policy=policy):
                self.assertRaises(ConfigurationError, CspInjector,
                                  policy=policy)

    def test_strip(self):
        self.assertEqual('default-src \'none\'',
                         CspInjector(policy="  default-src 'none'  ")
                         .policy)

    def test_org_html(self):
        self._assert_first_in_head(ORG_HTML)

    def test_xhtml(self):
        self._assert_first_in_head(XHTML)

    def test_head_with_attributes(self):
        self._assert_first_in_head(
            '<!DOCTYPE html><html lang=en><head id="c" lang="es">'
            '<title>t</title></head><body>b</body></html>')

    def test_mixed_case(self):
        data = '<!DOCTYPE html>\n<HTML LANG="EN">\n<HEAD ID=x>' \
            '<TITLE>T</TITLE></HEAD><BODY>b</BODY></HTML>'
        source = data.encode('utf-8')
        result = self.injector.inject(source)
        head_end = data.lower().index('<head')
        head_end = data.index('>', head_end) + 1
        self.assertEqual(META_BYTES, result[head_end:head_end +
                                            len(META_BYTES)])
        self.assertIn(b'<HEAD ID=x>', result)

    def test_self_closing_head(self):
        source = '<head/>'.encode('utf-8')
        result = self.injector.inject(source)
        self.assertEqual(META_BYTES, result[len('<head/>'):])

    def test_existing_csp_follows(self):
        data = '<!DOCTYPE html><html><head>' \
            '<meta http-equiv="Content-Security-Policy" ' \
            'content="default-src *"><title>t</title></head>' \
            '<body>b</body></html>'
        source, head_end = _head_tail(data)
        result = self.injector.inject(source)
        self.assertEqual(META_BYTES, result[head_end:head_end +
                                            len(META_BYTES)])
        self.assertLess(result.index(b'default-src &#x27;none&#x27;'),
                        result.index(b'default-src *'))

    def test_script_inside_head(self):
        data = '<html><head><script>evil()</script><title>t</title>' \
            '</head><body>b</body></html>'
        source, head_end = _head_tail(data)
        result = self.injector.inject(source)
        self.assertEqual(META_BYTES, result[head_end:head_end +
                                            len(META_BYTES)])
        self.assertLess(result.index(META_BYTES),
                        result.index(b'<script>evil'))

    def test_script_before_head(self):
        data = '<!DOCTYPE html><html><script>evil()</script>' \
            '<head><title>t</title></head><body>b</body></html>'
        source = data.encode('utf-8')
        result = self.injector.inject(source)
        self.assertIn(b'<head>' + META_BYTES + b'</head><script>evil',
                      result)

    def test_text_before_head(self):
        source = 'hi<html><head><title>t</title></head></html>' \
            .encode('utf-8')
        result = self.injector.inject(source)
        self.assertEqual(b'<head>' + META_BYTES + b'</head>',
                         result[:len('<head>') + len(META_BYTES) +
                                len('</head>')])

    def test_missing_head(self):
        source = '<!DOCTYPE html>\n<html lang=en><body>hi</body></html>' \
            .encode('utf-8')
        result = self.injector.inject(source)
        self.assertIn(b'<head>' + META_BYTES + b'</head><body>', result)

    def test_no_html_tag(self):
        source = '<title>t</title>'.encode('utf-8')
        result = self.injector.inject(source)
        self.assertEqual(b'<head>' + META_BYTES + b'</head>',
                         result[:len('<head>') + len(META_BYTES) +
                                len('</head>')])

    def test_inert_preamble(self):
        self._assert_first_in_head(
            '<!DOCTYPE html><?xml:stylesheet href=x?>\n'
            '<!-- <script>evil()</script> -->\n<html>\n<head>'
            '<title>t</title></head><body>b</body></html>')

    def test_second_html_tag_stops_run(self):
        source = '<html><html><head><title>t</title></head></html>' \
            .encode('utf-8')
        result = self.injector.inject(source)
        self.assertIn(b'<html><head>' + META_BYTES + b'</head><html>',
                      result)

    def test_unicode_preserved(self):
        source = ('<html><head><title>naïve — 日本語 ✅</title></head>'
                  '<body>héllo ✓</body></html>').encode('utf-8')
        result = self.injector.inject(source)
        self.assertEqual(source[:len('<html><head>')],
                         result[:len('<html><head>')])
        self.assertTrue(result.endswith(
            source[len('<html><head>'):]))
        self.assertIn('naïve — 日本語 ✅'.encode('utf-8'), result)

    def test_bom_preserved(self):
        source = '\ufeff<html><head><title>t</title></head></html>' \
            .encode('utf-8')
        result = self.injector.inject(source)
        self.assertTrue(result.startswith(b'\xef\xbb\xbf<html><head>'))
        self.assertEqual(META_BYTES,
                         result[len('<html><head>'.encode()) + 3:
                                len('<html><head>'.encode()) + 3 +
                                len(META_BYTES)])

    def test_empty_document(self):
        self.assertIn(META_BYTES, self.injector.inject(b''))

    def test_escaping(self):
        injector = CspInjector(
            policy='default-src "a" <b> & \'c\';')
        result = injector.inject(b'<html><head><title>t</title>'
                                 b'</head></html>')
        self.assertIn(b'content="default-src &quot;a&quot; &lt;b&gt; '
                      b'&amp; &#x27;c&#x27;;"', result)

    def test_invalid_utf8_rejected(self):
        with self.assertRaises(CspInjectionError) as cm:
            self.injector.inject(
                b'<html><head><title>\xff\xfe\xfd</title></head></html>')
        self.assertIn('not valid UTF-8', str(cm.exception))

    def test_malformed_markup_rejected(self):
        cases = (
            b'<html lang="x><title>t</title></html>',
            b'<html <head><title>t</title></head></html>',
            b'<html "a><title>t</title></html>',
            b'<!-- <html><head>',
            b'<!DOCTYPE html',
            b'<?php echo',
            b'<3html><head><title>t</title></head></html>',
            b'<><head><title>t</title></head></html>',
        )
        for source in cases:
            with self.subTest(source=source):
                self.assertRaises(CspInjectionError,
                                  self.injector.inject, source)

    def test_source_untouched(self):
        source, head_end = _head_tail(ORG_HTML)
        result = self.injector.inject(source)
        self.assertNotEqual(source, result)
        self.assertIn(source[:head_end], result)
        self.assertIn(source[head_end:], result)
