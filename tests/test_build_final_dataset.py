import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(__file__))
sys.path.insert(0, ROOT)

from build_final_dataset import clean_text, generate_summary, norm_url  # noqa: E402


class BuildFinalDatasetTests(unittest.TestCase):
    def test_norm_url_normalizes_scheme_host_fragment_default_port(self):
        self.assertEqual(
            norm_url('HTTP://Example.COM:80/Path/?utm_source=x#frag'),
            'http://example.com/Path?utm_source=x',
        )
        self.assertEqual(norm_url('https://example.com/'), 'https://example.com/')

    def test_clean_text_strips_tags_and_whitespace(self):
        self.assertEqual(clean_text('<b>Hello</b>\n\t world'), 'Hello world')

    def test_generate_summary_prefers_title_and_description(self):
        row = {
            'title': '<b>Example</b>',
            'description': 'A useful site. More details here.',
            'body': 'Body text',
            'url': 'https://example.com',
            'final_url': 'https://example.com',
        }
        self.assertEqual(generate_summary(row), 'Example — A useful site.')


if __name__ == '__main__':
    unittest.main()
