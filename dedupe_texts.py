# /// script
# dependencies = [
#   "lxml",
# ]
# ///

import argparse
import os
import re
from collections import defaultdict
from time import time
from hashlib import sha512

from lxml.etree import XMLSyntaxError, xmlfile, XMLPullParser, indent, Comment, ProcessingInstruction

EXPECTED_XML_TAGS = {'sms', 'mms'}  # treat any direct child tags other than this as a fatal error
RELEVANT_FIELDS = ['date', 'address', 'body', 'text', 'subject', 'm_type', 'type', 'data']
AGGRESSIVE_RELEVANT_FIELDS = ['date', 'body', 'text', 'data']


def parse_arguments():
    """
    Reads CLI arguments and return set of arguments.

    By default,
      * the output filepath is the input filepath with "_deduplicated" appended to the filename
      * the log filepath is the input filepath with "_deduplication.log" appended to the filename
    """
    parser = argparse.ArgumentParser(description='Deduplicate text messages from XML backup.')
    parser.add_argument('-i', '--input', dest='input_file', action='append', required=True,
                        help='The input XML to deduplicate. May be provided multiple times.')
    parser.add_argument('-o', '--output', dest='output_file',
                        help='The output file to save deduplicated entries. '
                             'Defaults to the input filepath with "_deduplicated" appended to the filename.')
    parser.add_argument('-l', '--log', dest='log_file',
                        help='The log file to record details of each removed message. '
                             'Defaults to the input filepath with "_deduplication.log" appended to the filename.')
    parser.add_argument('--default-country-code', nargs='?', default="+1",
                        help='Default country code to assume if a phone number has no country code. '
                             'Treat phone numbers as identical if they include this country code or none at all. '
                             'Defaults to +1 (United States / Canada).')
    parser.add_argument('--ignore-date-milliseconds', action='store_true',
                        help='Ignore millisecond precision in dates if timestamps are slightly inconsistent. '
                             'Treat identical messages as duplicates if received in the same second.')
    parser.add_argument('--ignore-whitespace-differences', action='store_true',
                        help='Ignore whitespace differences in text messages. Treat identical messages as duplicates '
                             'if they differ only in the type of whitespace or leading/trailing spaces.')
    parser.add_argument('--aggressive', action='store_true',
                        help='Only consider timestamp and body/text/data in identifying duplicates. Treat any matching '
                             'messages as duplicates, regardless of address, messaging protocol (SMS, MMS, RCS, etc.), '
                             'or other fields.')
    parser.add_argument('--fix-utf16', action='store_true',
                        help='Preprocess input files to fix invalid UTF-16 surrogate pairs.')

    args = parser.parse_args()

    # make sure the user's input file(s) actually exists
    for fp in args.input_file:
        if not os.path.exists(fp):
            raise ValueError(f"Input file '{fp}' does not exist!")

    first_input_file = args.input_file[0]
    if not args.output_file:
        args.output_file = "_deduplicated".join(os.path.splitext(first_input_file))

    if not args.log_file:
        args.log_file = f"{os.path.splitext(first_input_file)[0]}_deduplication.log"

    if any(os.path.abspath(fp) == os.path.abspath(args.output_file) for fp in args.input_file):
        raise ValueError(f"Input file should not be the same as the output file '{args.output_file}'!")

    return args


def replace_surrogate_pair(match):
    """
    Python re.Pattern repl to repair invalid XMLs that contain surrogate pairs.

    From https://en.wikipedia.org/wiki/UTF-16,
        High surrogates are 0xD800-0xDBFF
        Low surrogates are 0xDC00-0xDFFF

    We need to combine these back into a single codepoint.
        U' = yyyyyyyyyyxxxxxxxxxx  // U - 0x10000
        W1 = 110110yyyyyyyyyy      // 0xD800 + yyyyyyyyyy
        W2 = 110111xxxxxxxxxx      // 0xDC00 + xxxxxxxxxx
    """
    high, low = int(match.group(1)), int(match.group(2))
    if 0xD800 <= high <= 0xDBFF and 0xDC00 <= low <= 0xDFFF:
        codepoint = 0x10000 + ((high - 0xD800) << 10) + (low - 0xDC00)
        return f'&#{codepoint};'.encode()
    return match.group(0)


def surrogate_pair_regex():
    """Compile regex to detect all UTF-16 surrogate pair sequences."""
    # high surrogate 0xD800 (55296) - 0xDBFF (56319)
    #   55296-55299 or 553**-559** or 560**-562** or 5630*-5631*
    high = r'(?:5529[6-9]|55[3-9]\d\d|56[0-2]\d\d|563[0-1]\d)'
    # low surrogate 0xDC00 (56320) - 0xDFFF (57343)
    #   5632*-5639* or 564**-569** or 570**-572** or 5730*-5733* or 57340-57343
    low = r'(?:563[2-9]\d|56[4-9]\d\d|57[0-2]\d\d|573[0-3]\d|5734[0-3])'
    return re.compile(rf'&#({high});&#({low});'.encode())


class IterativeXMLTree:
    """Class to abstract away iterative XML parsing details to keep other script logic cleaner."""

    def __init__(self, filepaths, fix_utf16):
        if not filepaths:
            raise ValueError("No input files provided to combine.")

        self.filepaths = filepaths
        self.pass_number = 0
        self.fix_utf16 = fix_utf16
        if fix_utf16:
            # one-character less than two UTF-16 code units: "&#65535;&#65535;"
            # have to keep this much safety margin to ensure we've seen the full (possible) surrogate pair
            self.UTF16_SAFETY_BUFFER = 15
            self.surrogate_re = surrogate_pair_regex()

    def _parser(self, filepath, events=None, chunk_size=2**16, print_interval_mask=2**26 - 1):
        """
        iterparse-like XML parser that optionally repairs UTF-16 surrogate pairs mid-stream.

        Chunk size of 2^16 = 64 KiB is chosen to match lxml's default for iterparse.

        The printing interval for the progress output is 2^26 bytes ~ 0.06 GiB.
        """

        # NOTE: lxml (and other Python XML parsing libraries) have issues with large XML files or element, usually
        # crashing with cryptic or misleading error messages. It's suspected that this is due to poor memory management.
        #
        # For unknown reasons, the issue is worse on Windows systems, which fail on smaller files.
        #
        # Regardless, opening the file here and passing it to lxml relieves memory requirements and helps avoid crashes.
        with open(filepath, 'rb') as file:
            # huge_tree is required for larger backups
            parser = XMLPullParser(huge_tree=True, encoding='UTF-8', events=events)
            chunk_carryover = b""

            chunk_total = 0
            while chunk := file.read(chunk_size):
                if self.fix_utf16:
                    repaired_chunk = self.surrogate_re.sub(replace_surrogate_pair, chunk_carryover + chunk)
                    chunk_to_feed, chunk_carryover = (repaired_chunk[:-self.UTF16_SAFETY_BUFFER],
                                                      repaired_chunk[-self.UTF16_SAFETY_BUFFER:])
                else:
                    chunk_to_feed = chunk

                if chunk_to_feed:
                    parser.feed(chunk_to_feed)
                    yield from parser.read_events()

                chunk_total += len(chunk)
                if chunk_total & print_interval_mask == 0:
                    pass_name = "Reading pass" if self.pass_number == 0 else "Writing pass"
                    print(f"\r{pass_name}: {chunk_total / 2**30:.1f} GiB", end='', flush=True)

            if chunk_carryover:
                parser.feed(chunk_carryover)
                yield from parser.read_events()
            parser.close()

            print("\r" + " "*40 + "\r", end='', flush=True)

    def root_header(self):
        """Returns the root tag and leading XML comment header."""
        # The first file acts as the base tree, and all files' children (<sms> / <mms>) are appended in __iter__().
        tree = self._parser(self.filepaths[0], events=('start', 'comment', 'pi'))
        header = []
        try:
            for event, element in tree:
                if event == 'start':
                    tag_attrib = (element.tag, dict(element.attrib))
                    element.clear()
                    return header, tag_attrib
                elif event == 'comment':
                    header.append(Comment(element.text))
                elif event == 'pi':
                    header.append(ProcessingInstruction(element.target, element.text))
        finally:
            tree.close()

    @staticmethod
    def is_depth_one(element, filepath):
        """Check that this element is at the depth intended for <sms> and <mms> elements, with some sanity checks."""
        parent = element.getparent()
        if parent is None:
            # root tag, no parents at all
            if element.tag != 'smses':
                raise ValueError(f"Unexpected root tag {repr(element.tag)} in '{filepath}' "
                                 f"(expected 'smses').")
            return False

        grandparent = parent.getparent()
        if grandparent is not None:
            # parent has another parent, so the parent must not be the root <smses> element
            return False

        if element.tag not in EXPECTED_XML_TAGS:
            raise ValueError(f"Encountered unexpected XML tag {repr(element.tag)} directly under root in '{filepath}'.")

        return True

    def __iter__(self):
        """Generator to combine children (<sms> / <mms>) elements from multiple XML backups under a single tree."""
        for filepath in self.filepaths:
            tree = self._parser(filepath)

            try:
                for event, element in tree:
                    if not self.is_depth_one(element, filepath):
                        continue

                    if event == 'end':
                        # NOTE: callers MUST NOT store these elements
                        yield element
                        element.clear()  # free(element)
                        parent = element.getparent()
                        while element.getprevious() is not None:
                            del parent[0]
                    else:
                        raise ValueError(f"{event} event in IterativeXMLTree?")
            except XMLSyntaxError as e:
                if not self.fix_utf16:
                    raise ValueError(f"Input file '{filepath}' is an illegal XML file! "
                                     f"You may want to try rerunning with the --fix-utf16 flag.") from e
                raise e
            finally:
                tree.close()

        self.pass_number += 1


def retrieve_message_properties(child, args, disable_ignores=False):
    """
    Returns message properties to use for uniqueness check.

    Note that this cannot be a shallow analysis, especially for MMS.
    """

    def contains_smil(s):
        """Strip out Synchronized Multimedia Integration Language data due to apparent differences in backup agents."""
        s = s.strip()
        if "<smil" in s and "</smil>" in s:
            # we've checked for the (probable) existence of the <smil...>...</smil> tag, so we try:
            if s.startswith("<?xml") and "?>" in s:
                s = s[s.index("?>") + len("?>"):].strip()  # strip leading XML declaration (and newline) if it exists
            if s.startswith("<!DOCTYPE") and ">" in s:
                s = s[s.index(">") + len(">"):].strip()  # strip leading DOCTYPE (and newline) if it exists
            for smil_element in ("par", "seq", "excl"):
                # strip out rare parallel timing elements as in https://www.w3.org/TR/SMIL3/smil-timing.html
                # these could probably come in any order, but we'll see if anyone reports issues
                if s.startswith(f"<{smil_element}") and f"/{smil_element}>" in s:
                    s = s[s.index(f"/{smil_element}>") + len(f"/{smil_element}>"):].strip()

        contains_smil = s.startswith("<smil") and s.endswith("</smil>")
        if "<" in s and ">" in s and "smil" in s and "/smil" in s:
            if not contains_smil:
                raise RuntimeError(f"This SMIL format is unique / previously unknown and "
                                   f"not captured by the existing check? Please report: {repr(s)}")
        return contains_smil

    def standardize_address(field_name, field_data):
        """Standardize the ordering of the address field."""
        if field_name == 'address':
            # some backup agents conflict on whether they assume a default country code or explicitly include it
            field_data = '~'.join(f'{args.default_country_code}{address}' if not address.startswith('+') else address
                                  for address in field_data.split('~'))
            # for some reason, this field has each number/email/etc. delimited
            # by '~', but the ordering differs by backup agent
            field_data = '~'.join(sorted(field_data.split('~')))
        return field_data

    def truncate_timestamp_precision(field_name, field_data):
        """
        If enabled, truncate timestamp precision to seconds.

        This is only for internal duplicate checking and does not affect the XML export.
        """
        if field_name == 'date' and args.ignore_date_milliseconds:
            # for some reason, some backup agents drop the millisecond precision here
            field_data = field_data[:-3] + "000"
        return field_data

    def normalize_whitespace(field_name, field_data):
        """
        If enabled, replace all whitespace in a text with a single space.

        This is only for internal duplicate checking and does not affect the XML export.
        """
        if field_name in ('text', 'body', 'subject') and args.ignore_whitespace_differences:
            # in rare cases, backup agents may tweak whitespace within text messages
            field_data = " ".join(field_data.strip().split())
        return field_data

    def normalize_field(field_name, field_data):
        """Perform our internal normalizations in sequence and return (field_name, normalized field_data)."""
        field_data = standardize_address(field_name, field_data)
        if not disable_ignores:
            field_data = truncate_timestamp_precision(field_name, field_data)
            field_data = normalize_whitespace(field_name, field_data)
        return field_name, field_data

    def compile_relevant_fields(element):
        relevant_deduplication_fields = RELEVANT_FIELDS
        if args.aggressive and not disable_ignores:
            relevant_deduplication_fields = AGGRESSIVE_RELEVANT_FIELDS

        return tuple(
            normalize_field(field, element.attrib[field])
            for field in relevant_deduplication_fields
            # for some reason, backup agents may either omit fields or fill with null
            if field in element.attrib and element.attrib[field] != 'null'
            and not contains_smil(element.attrib[field])
        )

    result = tuple(item for element in [child] + list(child.iter()) for item in compile_relevant_fields(element))
    if not result:
        raise RuntimeError(f"Encountered completely empty message? {result}")
    return result


def message_has_data(message_attributes):
    return any(field_name == 'data' for field_name, field_value in message_attributes)


def strip_data_from_message(message_attributes):
    return tuple(filter(lambda x: x[0] != 'data', message_attributes))


def hash_message_attributes(attributes):
    """
    Hash message attributes for future duplicate detection.

    SHA-512 was chosen as the fastest hashlib function with at least 256 bits of collision resistance.
        It also has no known attacks: https://en.wikipedia.org/wiki/Hash_function_security_summary
    """
    return sha512('\0'.join(f'{k}\x1f{v}' for k, v in attributes).encode('utf-8')).digest()


def removal_summary(element_to_remove, reason, args, field_length_limit=1000):
    """
    Returns a string of the removed message details for logging purposes.
    """
    tag_remove = element_to_remove.tag
    element_to_remove = retrieve_message_properties(element_to_remove, args, disable_ignores=True)

    def collect_unique_field_data(element_attributes, field):
        return " | ".join(sorted({field_data if len(field_data) < field_length_limit
                                  else f"<LENGTH {len(field_data)} OMISSION>"
                                  for field_name, field_data in element_attributes if field == field_name}))

    removal_log = [f"Removing {tag_remove} due to {reason}:"]
    for field in RELEVANT_FIELDS:
        combined_field_data = collect_unique_field_data(element_to_remove, field)
        if combined_field_data:
            removal_log.append(f"{field:>8}: {combined_field_data}")

    return "\n".join(removal_log) + "\n\n"


def deduplicate_messages_in_tree(tree, output_filepath, log_file, args):
    """
    Removes duplicate messages from XML tree, outputs tree to a file, and returns original/final message counts.

    :returns:
        1) a total_message_count_by_tag dict
        2) a unique_message_count_by_tag dict
    """
    message_count_by_tag, unique_message_count_by_tag = defaultdict(int), defaultdict(int)
    hashes_by_tag = defaultdict(set)  # tag -> message attribute hashes
    hashes_without_data_by_tag = defaultdict(set)  # tag -> message attribute hashes without data field
    removal_count = 0

    def retrieve_message_properties_and_tag(child, args):
        child_tag, child_attributes = child.tag, retrieve_message_properties(child, args)

        if args.aggressive:
            assert len(AGGRESSIVE_RELEVANT_FIELDS) == 4  # sanity check this is date plus text/body/data
            child_tag = ' or '.join(EXPECTED_XML_TAGS)  # ignore message type

            # treat text/body identically
            child_attributes = tuple(sorted({('text' if x[0] in ('text', 'body') else x[0],) + x[1:]
                                             for x in child_attributes}))

        return child_tag, child_attributes

    # first pass to hash all messages
    for child in tree:
        child_tag, child_attributes = retrieve_message_properties_and_tag(child, args)
        message_hash = hash_message_attributes(child_attributes)

        message_count_by_tag[child_tag] += 1
        hashes_by_tag[child_tag].add(message_hash)

        # for some reason, some backup agents create duplicates without MMS
        # attachments, so we have to check for that failure mode as well
        if message_has_data(child_attributes):  # only fill in the data stripping info for messages with data
            message_hash_without_data = hash_message_attributes(strip_data_from_message(child_attributes))
            hashes_without_data_by_tag[child_tag].add(message_hash_without_data)

    for tag in hashes_by_tag:
        # all unique messages AFTER removing the duplicates missing data/attachments.
        # Subtle! An element in hashes_by_tag that's also in hashes_without data is a duplicate missing the
        # attachment/data, so we will need to remove it in favor of the one with the attachment/data.
        hashes_by_tag[tag] -= hashes_without_data_by_tag.get(tag, set())
        unique_message_count_by_tag[tag] = len(hashes_by_tag[tag])
    final_message_count = sum(unique_message_count_by_tag.values())

    if final_message_count == sum(message_count_by_tag.values()):
        # no duplicates, skip output
        return message_count_by_tag, message_count_by_tag

    # second pass to remove duplicates and output
    # A few flags are required to match the SMS B&R format:
    #   1. encoding on xmlfile()
    #   2. write of xml_declaration with standalone tag
    #   3. manually perform pretty printing with indentation (lxml does not support pretty_print iteratively)
    # Open an output file rather than passing a filepath to help avoid crashes, see IterativeXMLTree._parser for details
    with open(output_filepath, "wb") as output_file, xmlfile(output_file, encoding='UTF-8') as xf:
        header, (root_tag, root_attrib) = tree.root_header()

        xf.write_declaration(standalone=True)
        for node in header:
            xf.write(node, pretty_print=True)

        # We also need to rewrite some message IDs and counts:
        #   1. Total message count on root <smses> element
        #   2. Incremental (MMS) message IDs
        # Otherwise, backup utilities may fail to restore the file (falsely believing that they have somehow skipped
        # over messages or that the file itself is corrupt).
        root_attrib["count"] = str(final_message_count)  # update to deduplicated message count
        running_message_id = 0
        with xf.element(root_tag, root_attrib):  # outer <smses> element
            xf.write("\n")
            for child in tree:
                child_tag, child_attributes = retrieve_message_properties_and_tag(child, args)
                message_hash = hash_message_attributes(child_attributes)

                if message_hash in hashes_by_tag[child_tag]:
                    hashes_by_tag[child_tag].remove(message_hash)

                    # rewrite incremental MMS IDs
                    for it in child.iter():
                        if "_id" in it.attrib:
                            it.attrib["_id"] = str(running_message_id)
                            running_message_id += 1

                    # manual pretty printing for B&R style
                    indent(child, space=" "*2, level=1)
                    xf.write(" "*2, child, "\n", with_tail=False)
                elif message_hash in hashes_without_data_by_tag[child_tag] and not message_has_data(child_attributes):
                    # duplicate without a data field, so we remove it in favor of the one with data
                    log_file.write(removal_summary(child, "duplicate without attachment", args))
                    removal_count += 1
                else:
                    # duplicate we've already included
                    log_file.write(removal_summary(child, "complete duplicate", args))
                    removal_count += 1

        # final trailing newline
        xf.flush()
        output_file.write(b"\n")

    # sanity checks that the bookkeeping is correctly keeping track of removed messages
    if any(hashes_by_tag.values()):
        raise RuntimeError("Finished deduplication but did not output all unique messages!")
    original_total_count = sum(v for v in message_count_by_tag.values())
    if original_total_count - removal_count != final_message_count:
        raise RuntimeError(f"Removed {removal_count} messages from set of {original_total_count}, but ended up with "
                           f"inconsistent number of messages {final_message_count}?")

    return message_count_by_tag, unique_message_count_by_tag


def print_summary(input_message_counts, output_message_counts):
    """Prints summary of deduplicated message counts to stdout."""
    if input_message_counts.keys() != output_message_counts.keys():
        raise RuntimeError("Message type (MMS/SMS) was completely lost in deduplication? This should never occur!")

    print("Deduplication Summary:")
    print("|".join(f"{x:^20}" for x in ["Message Type", "Original Count", "Removed", "Deduplicated Count"]))
    for message_tag in input_message_counts.keys() | output_message_counts:
        original_count, final_count = input_message_counts[message_tag], output_message_counts[message_tag]
        print("|".join(f"{x:^20}" for x in [message_tag, original_count, original_count - final_count, final_count]))


if __name__ == "__main__":
    # read in I/O filepaths from command line arguments
    args = parse_arguments()
    input_fps, output_fp, log_fp = args.input_file, args.output_file, args.log_file

    # read and optionally combine input XML file(s)
    print(f"Preparing {', '.join(repr(fp) for fp in input_fps)}.")
    input_tree = IterativeXMLTree(input_fps, fix_utf16=args.fix_utf16)

    # search for duplicate messages and remove them from the XML tree
    print(f"Preparing log file {repr(log_fp)}.")
    with open(log_fp, "w", encoding="utf-8") as log_file:
        print("Searching for duplicates... ")
        st = time()
        input_message_counts, output_message_counts = deduplicate_messages_in_tree(
            input_tree, output_fp, log_file, args
        )
    print(f"Done in {time() - st:.1f} s.")

    # print summary of original and final message counts
    print_summary(input_message_counts, output_message_counts)

    if input_message_counts == output_message_counts:
        print("No duplicate messages found. Skipped writing of output file.")
    else:
        print(f"Wrote to '{output_fp}'.")
