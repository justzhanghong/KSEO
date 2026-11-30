"""PDF metadata checks using standard-library fixtures; no browser or inference."""
import importlib.util
from pathlib import Path
import re
import unittest

SPEC = importlib.util.spec_from_file_location('pdf_sidebar_renderer', Path(__file__).resolve().parents[1] / 'tools/serving_render_pdf.py')
mod = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(mod)


def fixture(mode=b'', outlines=True):
    objects = [b'<< /Type /Catalog /Pages 2 0 R ' + (b'/Outlines 3 0 R ' if outlines else b'') + mode + b'>>',
               b'<< /Type /Pages /Kids [5 0 R] /Count 1 >>',
               b'<< /Type /Outlines /First 4 0 R /Last 4 0 R /Count 1 >>',
               b'<< /Title (Section) /Parent 3 0 R /Dest [5 0 R /Fit] >>',
               b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 100 100] >>',
               b'<< /Title (Fixture) >>']
    content, positions = b'%PDF-1.4\n', []
    for number, obj in enumerate(objects, 1):
        positions.append(len(content))
        content += f'{number} 0 obj\n'.encode() + obj + b'\nendobj\n'
    xref = len(content)
    content += b'xref\n0 7\n0000000000 65535 f \n'
    content += b''.join(f'{position:010d} 00000 n \n'.encode() for position in positions)
    content += f'trailer\n<</Root 1 0 R /Size 7 /Info 6 0 R>>\nstartxref\n{xref}\n%%EOF\n'.encode()
    return content


class PDFSidebarTests(unittest.TestCase):
    def test_append_only_update_preserves_pages_links_outline_and_info(self):
        original = fixture()
        result = mod.open_outline_sidebar(original)
        self.assertTrue(result.startswith(original))
        appended = result[len(original):]
        self.assertIn(b'/PageMode /UseOutlines', appended)
        self.assertIn(b'/Outlines 3 0 R', appended)
        self.assertIn(b'/Info 6 0 R', appended)
        previous = re.search(rb'startxref\s+(\d+)', original)[1]
        self.assertIn(b'/Prev ' + previous, appended)
        xref = int(re.search(rb'startxref\s+(\d+)\s+%%EOF\s*$', result)[1])
        self.assertTrue(result[xref:].startswith(b'xref\n1 1\n'))
        self.assertEqual(mod.open_outline_sidebar(result), result)

    def test_existing_page_mode_is_replaced_without_duplicate_keys(self):
        original = fixture(b'/PageMode /FullScreen ')
        result = mod.open_outline_sidebar(original)
        appended = result[len(original):]
        self.assertEqual(appended.count(b'/PageMode'), 1)
        self.assertNotIn(b'/FullScreen', appended)
        self.assertIn(b'/PageMode /UseOutlines', appended)

    def test_missing_outline_unknown_xref_and_corrupt_catalog_fail_closed(self):
        original = fixture()
        for bad in [b'not PDF', original[:-12], fixture(outlines=False),
                    original.replace(b'xref\n0 7', b'XRef\n0 7'),
                    original.replace(b'/Root 1 0 R', b'/Root 2 0 R'),
                    original.replace(b'/Info 6 0 R', b'/Encrypt 6 0 R')]:
            with self.assertRaises(ValueError):
                mod.open_outline_sidebar(bad)


if __name__ == '__main__':
    unittest.main()
