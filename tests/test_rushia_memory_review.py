from __future__ import annotations

import unittest
import io
from contextlib import redirect_stderr

from rushia_memory.cli import build_root_arg_parser


class RushiaMemoryReviewDashboardTests(unittest.TestCase):
    def test_public_cli_does_not_expose_legacy_review_workflow(self) -> None:
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            build_root_arg_parser().parse_args(["review", "status"])


if __name__ == "__main__":
    unittest.main()
