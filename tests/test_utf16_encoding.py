import unittest

from shared_testing_functions import (run_deduplication, read_message_count, TEST_OUTPUT_XML, clean_up_test_output,
                                      check_all_elements_unedited)
from dedupe_texts import surrogate_pair_regex


class TestUTF16Encoding(unittest.TestCase):
    def test_utf16_surrogate_pairs(self, filename='test_cases/utf16_encoding.xml',
                                   corrected_filename='test_cases/utf16_encoding_corrected.xml'):
        """Invalid XMLs with surrogate pairs should still run with --fix-utf16."""
        original_count = read_message_count(filename)
        run_deduplication(filename, flags="--fix-utf16")
        deduplicated_count = read_message_count(TEST_OUTPUT_XML)
        self.assertTrue(original_count - 1, deduplicated_count)  # 2 -> 1 SMS

        # we check against the corrected version of this input XML
        self.assertTrue(check_all_elements_unedited(corrected_filename, TEST_OUTPUT_XML))

    def test_surrogate_regex_true_positives(self):
        surrogate_re = surrogate_pair_regex()
        for high in range(0xD800, 0xDBFF+1):
            for low in range(0xDC00, 0xDFFF+1):
                self.assertTrue(surrogate_re.match(f"&#{high};&#{low};".encode()))

                self.assertEqual(surrogate_re.findall(f"&#{high};&#{low};".encode()),
                                 [(str(high).encode(), str(low).encode())])

    def test_surrogate_regex_true_negatives(self):
        surrogate_re = surrogate_pair_regex()

        high = 0xD800
        low = 0xDC00
        self.assertTrue(surrogate_re.match(f"&#{high};&#{low};".encode()))

        for not_high in [0xD800-1, 0xDBFF+1]:
            self.assertIsNone(surrogate_re.match(f"&#{not_high};&#{low};".encode()))

        for not_low in [0xDC00-1, 0xDFFF+1]:
            self.assertIsNone(surrogate_re.match(f"&#{high};&#{not_low};".encode()))

    def test_surrogate_regex_chains(self):
        surrogate_re = surrogate_pair_regex()

        one_pair = b"&#55296;&#56320;"
        self.assertEqual([x.group(0) for x in surrogate_re.finditer(one_pair)], [one_pair])

        # two surrogate pairs back to back get split correctly
        pair2 = b"&#55297;&#56321;"
        two_pair = one_pair + pair2
        self.assertEqual([x.group(0) for x in surrogate_re.finditer(two_pair)], [one_pair, pair2])

        # make sure a leading encoded newline doesn't get matched
        chain = b"&#10;" + one_pair
        self.assertEqual([x.group(0) for x in surrogate_re.finditer(chain)], [one_pair])

    def tearDown(self):
        clean_up_test_output()


if __name__ == '__main__':
    unittest.main()
