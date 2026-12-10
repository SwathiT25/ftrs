import os
import unittest

from chirpwire_collector.client import ChirpWireError
from chirpwire_collector.hashtag_db import REQUIRED_DB_ENV_VARS, get_connection


class GetConnectionEnvValidationTests(unittest.TestCase):
    def setUp(self):
        # Set (not remove) each var to an empty string. get_connection()
        # calls load_dotenv() internally, which by default never overrides
        # a variable that's already present in os.environ - even an empty
        # one - so this reliably simulates "unset" without the real .env
        # file silently repopulating real credentials during the test.
        self._saved = {var: os.environ.get(var) for var in REQUIRED_DB_ENV_VARS}
        for var in REQUIRED_DB_ENV_VARS:
            os.environ[var] = ""

    def tearDown(self):
        for var, value in self._saved.items():
            if value is not None:
                os.environ[var] = value
            else:
                os.environ.pop(var, None)

    def test_missing_db_vars_raise_clear_chirpwire_error_not_keyerror(self):
        with self.assertRaises(ChirpWireError) as ctx:
            get_connection()

        message = str(ctx.exception)
        self.assertIn("DB_HOST", message)
        self.assertIn(".env.example", message)

    def test_partially_configured_env_lists_only_the_missing_ones(self):
        os.environ["DB_HOST"] = "localhost"
        os.environ["DB_PORT"] = "5432"
        # DB_NAME, DB_USER, DB_PASSWORD intentionally left empty.

        with self.assertRaises(ChirpWireError) as ctx:
            get_connection()

        message = str(ctx.exception)
        self.assertNotIn("DB_HOST", message)
        self.assertNotIn("DB_PORT", message)
        self.assertIn("DB_NAME", message)
        self.assertIn("DB_USER", message)
        self.assertIn("DB_PASSWORD", message)


if __name__ == "__main__":
    unittest.main()
