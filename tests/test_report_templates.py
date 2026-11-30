"""Template document checks; no model requests, Docker or real GPU use."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / 'tools'
sys.path.insert(0, str(TOOLS))
import report_template as mod


class ReportTemplateTests(unittest.TestCase):
    def templates(self):
        return list((TOOLS.parent / 'templates').glob('*/report-template.md'))

    def test_delivered_triples_keep_columns_blank_data_and_general_model_scope(self):
        self.assertTrue(self.templates())
        for path in self.templates():
            text = path.read_text()
            self.assertNotIn('Qwen3.5', text)
            self.assertNotIn('Kimi-K3.1', text)
            self.assertIn('0. 上线结论', text)
            self.assertIn('0.3 数据合理性核查', text)
            headers = [mod.table_cells(line) for line in text.splitlines() if line.startswith('| 输入长度 |')]
            self.assertEqual(headers, mod.EXPECTED_HEADERS * 3)
            self.assertEqual(headers[2][-1], '每GPU总吞吐（tok/s）')
            for suffix in ['.html', '.pdf']:
                self.assertTrue(path.with_suffix(suffix).is_file())
            self.assertTrue(path.with_suffix('.pdf').read_bytes().startswith(b'%PDF-'))
            rendered = mod.document_from_markdown(text)
            self.assertIn('id="report-sidebar"', rendered)
            self.assertIn('id="report-toc"', rendered)
            self.assertIn('本版实测', rendered)
            self.assertLess(rendered.index('本文件为空白报告模板'), rendered.index('<nav id="report-toc">'))

    def test_copy_isolated_triples_and_refuses_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            workflow = self.templates()[0].parent.name
            source = mod.copy_template(workflow, root, 'current')
            before = {p.name: p.read_bytes() for p in source.parent.iterdir() if p.is_file()}
            with self.assertRaisesRegex(ValueError, '覆盖'):
                mod.copy_template(workflow, root, 'current')
            self.assertEqual(before, {p.name: p.read_bytes() for p in source.parent.iterdir() if p.is_file()})
            self.assertEqual({p.suffix for p in source.parent.iterdir() if p.is_file()}, {'.md', '.html', '.pdf'})

    def test_renderer_preserves_code_and_escapes_content_and_rejects_wrong_columns(self):
        source = '# Report\n\n## 0. 上线结论\n\n<script>alert(1)</script>\n\n```bash\nvllm serve <model> --max-model-len 123\n```\n'
        rendered = mod.document_from_markdown(source)
        self.assertNotIn('<script>alert(1)</script>', rendered)
        self.assertIn('&lt;script&gt;alert(1)&lt;/script&gt;', rendered)
        self.assertIn('<pre><code>vllm serve &lt;model&gt; --max-model-len 123</code></pre>', rendered)
        for invalid in [source + '| 输入长度 | 自定义速度 |\n|---|---|\n| 1 | 2 |\n',
                        source + '| a | b |\n|---|---|\n| only-one |\n',
                        source + '```\nunclosed', '# No conclusion\n## 1. 测试说明\n']:
            with self.assertRaises(ValueError):
                mod.document_from_markdown(invalid)

    def test_failed_pdf_keeps_previous_pair_and_cannot_claim_acceptance(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = mod.copy_template(self.templates()[0].parent.name, root, 'current')
            before = {suffix: source.with_suffix(suffix).read_bytes() for suffix in ['.md', '.html', '.pdf']}
            with patch.object(mod, 'render', side_effect=RuntimeError('CPU fixture renderer failure')):
                with self.assertRaises(RuntimeError):
                    mod.render_filled(source, root, Path('/CPU-fixture-chrome'), root / 'tmp')
            self.assertEqual(before, {suffix: source.with_suffix(suffix).read_bytes() for suffix in before})
            with self.assertRaisesRegex(ValueError, 'IPC'):
                mod.render_filled(source, root, Path('/CPU-fixture-chrome'), root.parent)


if __name__ == '__main__':
    unittest.main()
