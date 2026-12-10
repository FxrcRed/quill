"""Offline checks for cleanup, correction routing and glossary replacement."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from fix_test import TIDY_CASES
from tools.test_env import isolate, load_app


class RuleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = load_app()
        isolate(cls.app)
        cls.app.WORDS_FILE.write_text('GitHub\nClaude: cloud\n', encoding='utf-8')

    def test_tidy(self):
        expected = [
            '我们研究研究这个方案。', '一步一步来，别着急。', '谢谢，太好了。',
            '那个人是谁？', '就是这个意思。', '我想想，明天再说吧。',
            '我想去北京。', '这个金额太大了。', '我去北京，去上海，然后回家。',
            '慢慢来，看看再说。', '这个窗口的位置不对。',
            '我把文件拖过去，它就打不开了，就很麻烦。', '我们可以用这个，这个是免费的。',
        ]
        for text, want in zip(TIDY_CASES, expected, strict=True):
            with self.subTest(text=text):
                self.assertEqual(self.app.zh_tidy(text), want)

    def test_model_routing(self):
        for text, want in [('明天下午三点，哦不，四点开会。', True),
                           ('我昨天去那个，去超市。', True),
                           ('这个窗口的位置不对。', False),
                           ('我把文件拖过去，它就打不开了，就很麻烦。', False)]:
            with self.subTest(text=text):
                self.assertEqual(self.app.zh_needs_llm(self.app.zh_tidy(text)), want)

    def test_glossary(self):
        m = self.app
        with patch.object(m, 'is_term', side_effect=AssertionError('unexpected term query')):
            self.assertEqual(m.apply_glossary('GITHUB and github on mygithub2, iCloud.'),
                             'GitHub and GitHub on mygithub2, iCloud.')
        for decision, expected in [(True, 'Ask Claude.'), (False, 'Ask cloud.')]:
            with self.subTest(decision=decision), patch.object(m, 'is_term', return_value=decision) as ask:
                self.assertEqual(m.apply_glossary('Ask cloud.'), expected)
                ask.assert_called_once()


if __name__ == '__main__':
    unittest.main()
