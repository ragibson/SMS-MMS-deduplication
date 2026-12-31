import unittest

from shared_testing_functions import (run_deduplication, clean_up_test_output, check_headers_match,
                                      read_message_count, check_all_elements_unedited, TEST_OUTPUT_XML)


class TestXMLComments(unittest.TestCase):
    def test_comment_is_maintained(self, filename="test_cases/xml_comments.xml"):
        """Check that XML comment is kept in the deduplicated output."""
        run_deduplication(filename)
        self.assertTrue(check_headers_match(filename, TEST_OUTPUT_XML))

        deduplicated_count = read_message_count(TEST_OUTPUT_XML)
        self.assertEqual(1, deduplicated_count)  # all messages are duplicates
        self.assertTrue(check_all_elements_unedited(filename, TEST_OUTPUT_XML))

    def tearDown(self):
        clean_up_test_output()


if __name__ == '__main__':
    unittest.main()
