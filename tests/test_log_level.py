"""Log level option tests; run with python -m unittest discover -s tests."""

import io
import logging
import os
import unittest
from contextlib import redirect_stderr
from unittest.mock import patch

# sync.py parses sys.argv at import time (module-level ARGS).
with patch("sys.argv", ["withings-sync"]):
    from withings_sync import sync


def parse(*argv, env=None):
    with patch.dict(os.environ, env or {}, clear=False):
        if env is None:
            os.environ.pop("LOG_LEVEL", None)
        return sync.get_args(list(argv))


class LogLevelTest(unittest.TestCase):
    def test_default_is_info(self):
        self.assertEqual(sync.resolve_log_level(parse()), logging.INFO)

    def test_log_level_option_is_case_insensitive(self):
        self.assertEqual(sync.resolve_log_level(parse("--log-level", "warning")), logging.WARNING)
        self.assertEqual(sync.resolve_log_level(parse("-l", "Error")), logging.ERROR)

    def test_environment_variable(self):
        args = parse(env={"LOG_LEVEL": "debug"})
        self.assertEqual(sync.resolve_log_level(args), logging.DEBUG)

    def test_option_overrides_environment_variable(self):
        args = parse("--log-level", "ERROR", env={"LOG_LEVEL": "DEBUG"})
        self.assertEqual(sync.resolve_log_level(args), logging.ERROR)

    def test_verbose_and_silent_shortcuts(self):
        self.assertEqual(sync.resolve_log_level(parse("-v")), logging.DEBUG)
        self.assertEqual(sync.resolve_log_level(parse("-s")), logging.WARNING)
        args = parse("--silent", env={"LOG_LEVEL": "DEBUG"})
        self.assertEqual(sync.resolve_log_level(args), logging.WARNING)

    def test_invalid_level_is_rejected(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parse("--log-level", "LOUD")
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parse(env={"LOG_LEVEL": "LOUD"})

    def test_log_level_and_verbose_are_exclusive(self):
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parse("--log-level", "INFO", "--verbose")


class RedactedArgsTest(unittest.TestCase):
    def test_passwords_are_masked(self):
        args = parse("--tu", "rider", "--tp", "secret", "--gp", "other-secret")
        logged = sync.redacted_args(args)
        self.assertEqual(logged["trainerroad_username"], "rider")
        self.assertEqual(logged["trainerroad_password"], "********")
        self.assertEqual(logged["garmin_password"], "********")
        self.assertNotIn("secret", repr(logged))

    def test_empty_password_stays_empty(self):
        args = parse("--tp", "")
        self.assertEqual(sync.redacted_args(args)["trainerroad_password"], "")


if __name__ == "__main__":
    unittest.main()
