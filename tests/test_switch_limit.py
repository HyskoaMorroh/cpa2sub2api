import os
import unittest
from unittest.mock import patch

import build_sub2api_release as release


class SwitchLimitNoteTests(unittest.TestCase):
    def test_reads_deployment_limits_and_suppresses_satisfied_warning(self):
        with patch.dict(os.environ, {
            "SUB2API_MAX_ACCOUNT_SWITCHES": "110",
            "SUB2API_MAX_ACCOUNT_SWITCHES_GEMINI": "40",
        }, clear=True):
            self.assertIsNone(release._switch_limit_note(96, 29))
        with patch.dict(os.environ, {}, clear=True):
            note = release._switch_limit_note(96, 29)
        self.assertIn("同一个分组最多有 96 个启用账号", note)
        self.assertIn("加 2 是 98", note)
        self.assertIn("Gemini 分组最多有 29 个启用账号", note)
        self.assertIn("加 2 是 31", note)

    def test_reports_when_configured_limits_are_too_small(self):
        with patch.dict(os.environ, {
            "SUB2API_MAX_ACCOUNT_SWITCHES": "24",
            "SUB2API_MAX_ACCOUNT_SWITCHES_GEMINI": "8",
        }, clear=True):
            note = release._switch_limit_note(96, 29)
        self.assertIn("当前环境变量值 24 仍不足", note)
        self.assertIn("当前环境变量值 8 仍不足", note)


if __name__ == "__main__":
    unittest.main()
