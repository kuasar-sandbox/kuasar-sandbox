import importlib.util
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('check_docs', Path(__file__).with_name('check_docs.py'))
docs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(docs)


class DocumentationChecks(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def test_english(self):
        path = self.write('a.md', '# Guide\n\nEnglish only.\n')
        self.assertEqual(docs.check_file(self.root, path), [])

    def test_pair(self):
        header = '[English](a.md) | [简体中文](a_zh.md)\n\n'
        path = self.write('a.md', header + '# Guide\n')
        self.write('a_zh.md', header + '# 指南\n')
        self.assertEqual(docs.check_file(self.root, path), [])
        self.assertEqual(docs.check_file(self.root, self.root / 'a_zh.md'), [])

    def test_content_before_selector(self):
        header = '[English](a.md) | [简体中文](a_zh.md)\n\n'
        for prefix in ('# Introduction\n\n', 'Introduction.\n\n'):
            for misplaced, other in (('a.md', 'a_zh.md'), ('a_zh.md', 'a.md')):
                self.write('a.md', (prefix if misplaced == 'a.md' else '') + header + '# Guide\n')
                self.write('a_zh.md', (prefix if misplaced == 'a_zh.md' else '') + header + '# 指南\n')
                for checked in ('a.md', 'a_zh.md'):
                    with self.subTest(prefix=prefix, misplaced=misplaced, checked=checked):
                        result = docs.check_file(self.root, self.root / checked)
                        self.assertIn(
                            f'{misplaced}: missing reciprocal language link to {other} on first non-empty line',
                            result,
                        )

    def test_pair_with_leading_blank_lines(self):
        header = '[English](a.md) | [简体中文](a_zh.md)\n\n'
        for blanks in ('\n', '\n \t\n' * 3):
            self.write('a.md', blanks + header + '# Guide\n')
            self.write('a_zh.md', blanks + header + '# 指南\n')
            for checked in ('a.md', 'a_zh.md'):
                with self.subTest(blanks=blanks, checked=checked):
                    self.assertEqual(docs.check_file(self.root, self.root / checked), [])

    def test_selector_after_blanks_does_not_hide_chinese_prose(self):
        header = '\n' * 6 + '[English](a.md) | [简体中文](a_zh.md)\n\n'
        path = self.write('a.md', header + '未翻译\n')
        self.write('a_zh.md', header + '# 指南\n')
        self.assertEqual(docs.check_file(self.root, path), [
            'a.md:9: Chinese prose in English default (translate or justify this line)',
        ])

    def test_first_line_references_and_label_only_exemption(self):
        header = '[English][en] | [简体中文][zh]'
        definitions = '\n\n[en]: a.md\n[ZH]: a_zh.md\n'
        self.write('a_zh.md', header + definitions)
        path = self.write('a.md', header + definitions)
        self.assertEqual(docs.check_file(self.root, path), [])
        self.write('a.md', header + ' 未翻译' + definitions)
        self.assertTrue(any('Chinese prose' in issue for issue in docs.check_file(self.root, path)))
        self.write('a.md', '[English][en] | [简体中文][other]' + definitions)
        self.assertTrue(any('reciprocal' in issue for issue in docs.check_file(self.root, path)))

    def test_invalid_selector_does_not_abort_or_match_unrelated_links(self):
        self.write('a_zh.md', '[English](a.md)\n')
        for line in ('[bad](http://[broken)', '[a](//example.org/a_zh.md)', '[a](missing.md)',
                     '~~~\n[a](a_zh.md)\n~~~', chr(96) + '[a](a_zh.md)' + chr(96), '[zh]: a_zh.md'):
            with self.subTest(line=line):
                path = self.write('a.md', '\n' * 6 + line + '\n')
                issues = docs.check_file(self.root, path)
                self.assertTrue(any('reciprocal' in issue for issue in issues))
                if 'broken' in line:
                    self.assertIn('a.md:7: invalid link target', issues)
                if 'missing' in line:
                    self.assertIn('a.md:7: missing link target missing.md', issues)

    def test_missing_english(self):
        path = self.write('a_zh.md', '# 指南\n')
        self.assertTrue(any('missing English' in item for item in docs.check_file(self.root, path)))

    def test_missing_selector(self):
        path = self.write('a.md', '# Guide\n')
        self.write('a_zh.md', '# 指南\n')
        self.assertTrue(any('reciprocal' in item for item in docs.check_file(self.root, path)))

    def test_untranslated(self):
        path = self.write('a.md', '# Guide\n未翻译\n')
        self.assertTrue(any('Chinese prose' in item for item in docs.check_file(self.root, path)))

    def test_fixture_and_exact_line_exception(self):
        path = self.write('a.md', '# Guide\n```python\nvalue = "中文测试"\n```\n中文产品名 <!-- docs:allow-han -->\n')
        self.assertEqual(docs.check_file(self.root, path), [])

    def test_links_and_fragments(self):
        self.write('b.md', '# Section\n# Section\n<a id="legacy"></a>\n')
        path = self.write('a.md', '[one](b.md#section)\n[two](b.md#section-1)\n[old](b.md#legacy)\n[reference][ref]\n[ref]: b.md#section\n')
        self.assertEqual(docs.check_file(self.root, path), [])

    def test_invalid_link_and_anchor(self):
        path = self.write('a.md', '# Guide\n[broken](missing.md)\n[bad](#unknown)\n')
        result = docs.check_file(self.root, path)
        self.assertTrue(any('missing link' in item for item in result))
        self.assertTrue(any('missing heading' in item for item in result))

    def test_fenced_examples_not_links(self):
        path = self.write('a.md', '# Guide\n~~~text\n[example](missing.md)\n~~~\n`[inline](missing.md)`\n')
        self.assertEqual(docs.check_file(self.root, path), [])

    def test_inline_code_delimiters_and_multiline_literals(self):
        self.write('b.md', '# Section\n')
        examples = (
            '`^[a-z0-9](?:[a-z0-9-]{0,55}[a-z0-9])?$`',
            '`[literal](missing.md)`',
            '``literal ` [literal](missing.md) ``',
            '`literal `` [literal](missing.md) `',
            'text ```literal `` [literal](missing.md) ```',
            '`literal\n[literal](missing.md)`',
        )
        for code in examples:
            with self.subTest(code=code):
                text = code + ' [real](b.md#section)\n'
                path = self.write('a.md', text)
                self.assertEqual(docs.check_file(self.root, path), [])
                self.assertEqual(list(docs.destinations(text)),
                                 [(len(text.splitlines()), 'b.md#section')])

    def test_unmatched_and_escaped_ticks_do_not_hide_real_links(self):
        text = ('unmatched ` [one](missing-one.md)\n\n'
                '[two](missing-two.md) ` unmatched\n\n'
                '\\`[three](missing-three.md) ` unmatched\n\n'
                '[`label`](missing-four.md)\n\n'
                'unmatched ` [five](missing-five.md)\n'
                '~~~text\n[literal](missing-literal.md)\n~~~\n'
                '[six](missing-six.md) ` unmatched\n')
        self.assertEqual([target for _, target in docs.destinations(text)],
                         [f'missing-{name}.md' for name in ('one', 'two', 'three', 'four', 'five', 'six')])

    def test_code_does_not_cross_paragraph_interruptions(self):
        for prefix in ('# ', '- ', '1. ', '> ', '***\n', '---\n'):
            with self.subTest(prefix=prefix):
                text = 'unmatched `\n' + prefix + '[real](missing.md) `literal`\n'
                self.assertEqual([target for _, target in docs.destinations(text)], ['missing.md'])

    def test_external_and_escaped_path(self):
        path = self.write('a.md', '[public](https://example.org/docs)\n[escape](../outside.md)\n')
        result = docs.check_file(self.root, path)
        self.assertEqual(len(result), 1)
        self.assertIn('escapes repository', result[0])

    def test_setext_unicode_and_explicit_anchor(self):
        found = docs.anchors('标题\n====\n# A `code` heading\n<a id="stable-id"></a>\n')
        self.assertTrue({'标题', 'a-code-heading', 'stable-id'}.issubset(found))

    def test_upstream_scope(self):
        path = self.write('LICENSES/upstream.md', '上游文本\n')
        self.assertEqual(docs.check_file(self.root, path), [])


if __name__ == '__main__':
    unittest.main()
