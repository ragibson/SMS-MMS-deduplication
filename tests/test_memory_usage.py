import unittest
from random import choice, seed
import string
import os
import sys

from shared_testing_functions import (run_deduplication, clean_up_test_output, check_all_elements_unedited,
                                      read_message_count, TEST_OUTPUT_DIRECTORY, TEST_OUTPUT_XML)


class TestMemoryUsage(unittest.TestCase):
    MEMORY_TEST_CASE = 'test_cases/large_input_file_gitignore.xml'
    MEMORY_TEST_CASE_FP = os.path.join(TEST_OUTPUT_DIRECTORY, MEMORY_TEST_CASE)
    MEMORY_SMS_COUNT = 10000
    MEMORY_MMS_COUNT = 1000
    MEMORY_MMS_KB = 1024

    def test_memory_usage(self, filename=MEMORY_TEST_CASE):
        """Check that deduplication memory usage does not scale with the input file size."""
        peak_rss = run_deduplication(filename, return_memory_usage=True)
        if sys.platform == "darwin":  # Mac uses more memory
            memory_allowed = 100*1024*1024  # 100 MiB
        else:
            memory_allowed = 50*1024*1024  # 50 MiB
        self.assertLess(peak_rss, memory_allowed, f"Deduplication used too much memory: {peak_rss/2**20:.1f} MB!")

        deduplicated_count = read_message_count(TEST_OUTPUT_XML)
        self.assertEqual((self.MEMORY_SMS_COUNT + self.MEMORY_MMS_COUNT)//2, deduplicated_count)
        self.assertTrue(check_all_elements_unedited(filename, TEST_OUTPUT_XML))

    def setUp(self):
        """
        Create ~1.1 GB test case of:
          - 10k SMS messages with 1 KiB bodies
          - 1k MMS messages with 1 MiB bodies
          - 50% of all messages are duplicates
        """
        with open(self.MEMORY_TEST_CASE_FP, "w") as file:
            file.write("<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>\n"
                       '<smses count="11000" type="full">\n')
            for sms_id in list(range(self.MEMORY_SMS_COUNT//2)) + list(range(self.MEMORY_SMS_COUNT//2)):
                seed(sms_id)
                sms_body = ''.join(choice(string.hexdigits) for _ in range(1024))
                file.write(f'<sms protocol="0" address="+11111111111" date="1600000000000" type="1" '
                           f'subject="null" body="{sms_body}"/>\n')
            for mms_id in list(range(self.MEMORY_MMS_COUNT//2)) + list(range(self.MEMORY_MMS_COUNT//2)):
                seed(mms_id + self.MEMORY_SMS_COUNT)
                mms_body = ''.join(choice(string.hexdigits) for _ in range(1024))*self.MEMORY_MMS_KB
                file.write(f'<mms date="1700000000000" address="+11111111111">\n'
                           f'<parts>\n<part seq="0" ct="text/plain" chset="106" text="{mms_body}"/>\n</parts>\n'
                           f'<addrs>\n<addr address="+11111111110" type="137" charset="106"/>\n'
                           f'<addr address="1111111111" type="151" charset="106"/>\n</addrs>\n'
                           f'</mms>')
            file.write("</smses>\n")

    def tearDown(self):
        if os.path.exists(self.MEMORY_TEST_CASE_FP):
            os.remove(self.MEMORY_TEST_CASE_FP)
        clean_up_test_output()


if __name__ == '__main__':
    unittest.main()
