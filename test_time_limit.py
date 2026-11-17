"""Tests for the /scout time_limit option (validation only)."""

import unittest

from validation import (
    DEFAULT_TIME_LIMIT,
    TIME_LIMITS,
    ValidationError,
    time_limit_seconds,
    validate_request,
    validate_time_limit,
)


class TestValidateTimeLimit(unittest.TestCase):
    def test_fixed_choices(self):
        self.assertEqual(list(TIME_LIMITS), ["15 min (default)", "30 min", "1 hour", "2 hours", "4 hours", "Until done"])

    def test_every_label_is_accepted_as_is(self):
        for label in TIME_LIMITS:
            self.assertEqual(validate_time_limit(label), label)

    def test_blank_and_none_mean_default(self):
        for raw in (None, "", "   "):
            self.assertEqual(validate_time_limit(raw), DEFAULT_TIME_LIMIT)

    def test_case_and_spacing_are_forgiven(self):
        self.assertEqual(validate_time_limit("  UNTIL   done "), "Until done")
        self.assertEqual(validate_time_limit("1 HOUR"), "1 hour")

    def test_anything_else_is_rejected(self):
        for raw in ("15", "15 min", "3 hours", "forever", "1 hour; rm -rf", "-1", "0", "Until done!"):
            with self.assertRaises(ValidationError, msg=raw):
                validate_time_limit(raw)

    def test_seconds(self):
        self.assertEqual(time_limit_seconds("15 min (default)"), 900)
        self.assertEqual(time_limit_seconds("4 hours"), 4 * 3600)
        self.assertIsNone(time_limit_seconds("Until done"))

    def test_validate_request_carries_it(self):
        self.assertEqual(validate_request("Alice").time_limit, DEFAULT_TIME_LIMIT)
        self.assertEqual(validate_request("Alice", time_limit="2 hours").time_limit, "2 hours")
        with self.assertRaises(ValidationError):
            validate_request("Alice", time_limit="9 days")


if __name__ == "__main__":
    unittest.main()
