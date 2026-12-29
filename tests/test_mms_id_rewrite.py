import unittest

from shared_testing_functions import (run_deduplication, TEST_OUTPUT_XML, clean_up_test_output,
                                      check_sequential_ids)


class TestMMSIDRewrite(unittest.TestCase):
    def test_sequential_ids(self, filename='test_cases/multiple_duplicates.xml'):
        """Check that deduplication rewrites message IDs to be sequential."""
        run_deduplication(filename)
        check_sequential_ids(TEST_OUTPUT_XML)

    def tearDown(self):
        clean_up_test_output()


if __name__ == '__main__':
    unittest.main()
