import os
import re
import sys
import subprocess
import psutil
import time

from lxml.etree import XMLParser, parse, XMLSyntaxError

TEST_OUTPUT_XML = "test_deduplicated.xml"
TEST_LOG_FILE = "test_deduplication.log"
TEST_OUTPUT_DIRECTORY = "tests" if os.path.basename(os.getcwd()) != "tests" else ""


def normalize_filepath(filepath):
    if filepath not in (TEST_OUTPUT_XML, TEST_LOG_FILE):
        filepath = os.path.join(TEST_OUTPUT_DIRECTORY, filepath)
    return filepath


def read_message_count(filepath):
    filepath = normalize_filepath(filepath)

    try:
        tree = parse(filepath, parser=XMLParser(encoding="UTF-8"))

        # make sure the message count in the XML file is accurate
        xml_count = int(tree.getroot().attrib["count"])
        child_count = len([x for x in tree.getroot()])
        if xml_count != child_count:
            raise ValueError(f"XML '{filepath}' has incorrect count in <smses ...>!")
    except XMLSyntaxError:
        # have to read count directly since this is an invalid XML file
        with open(filepath, 'r') as file:
            xml_count = int(re.search(r'count="(\d+)"', file.read()).group(1))

    return xml_count


def read_input_xml(filepath):
    p = XMLParser(huge_tree=True, encoding='UTF-8')
    with open(filepath, 'rb') as file:
        return parse(file, parser=p)


def check_all_elements_unedited(input_filepaths, output_filepath):
    """Verify that all output elements are taken directly from the input XML."""
    if isinstance(input_filepaths, str):
        input_filepaths = [input_filepaths]

    # the input filepath is quoted as from tests/, but pytest executes from the root directory
    input_filepaths = [normalize_filepath(fp) for fp in input_filepaths]

    for fp in (*input_filepaths, output_filepath):
        if not os.path.exists(fp):
            raise ValueError(f"File missing: '{fp}' from {os.getcwd()}")

    input_trees = [read_input_xml(fp) for fp in input_filepaths]
    output_tree = read_input_xml(output_filepath)

    input_elements = [(child.tag,) + tuple(sorted(child.items()))
                      for tree in input_trees for child in tree.getroot().iterchildren()]
    output_elements = [(child.tag,) + tuple(sorted(child.items())) for child in output_tree.getroot().iterchildren()]

    for child in output_tree.getroot().iterchildren():
        key = (child.tag,) + tuple(sorted(child.items()))
        if key not in input_elements:
            raise ValueError(f"Somehow missing? {key}")

    return all(element in input_elements for element in output_elements)


def check_sequential_ids(xml_filepath):
    """Verify that all "_id" values are sequential in the XML file."""
    tree = read_input_xml(xml_filepath)
    running_id = 0
    for child in tree.getroot().iterchildren():
        if "_id" in child.attrib:
            if child.attrib["_id"] != str(running_id):
                raise ValueError(f"Child IDs are not sequential in '{xml_filepath}'!")
            running_id += 1
    assert running_id > 0  # sanity check there was at least one ID
    return True


def check_headers_match(filepath1, filepath2):
    """Check that XML header and comment match in both files."""
    filepath1 = normalize_filepath(filepath1)
    filepath2 = normalize_filepath(filepath2)

    with open(filepath1, "r") as file1, open(filepath2, "r") as file2:
        for line1, line2 in zip(file1.readlines(), file2.readlines()):
            if line1.startswith("<?xml"):
                continue

            if line1 != line2:
                return False

            if line1.strip() == "-->":
                break
    return True


def clean_up_test_output(output_log_files=(TEST_OUTPUT_XML, TEST_LOG_FILE)):
    for fp in output_log_files:
        if os.path.exists(fp):
            os.unlink(fp)


def run_deduplication(filepaths, flags='', return_memory_usage=False):
    """
    Runs the deduplication script on the given filepaths and flags.

    A single filepath can be provided as a string, or multiple filepaths as a list of strings.

    Returns the largest observed memory usage in bytes if return_memory_usage=True.
    """
    if isinstance(filepaths, str):
        filepaths = [filepaths]

    clean_up_test_output()  # sanity check that any files generated are actually from this run

    script_location = "dedupe_texts.py"
    if os.path.basename(os.getcwd()) == "tests":
        script_location = os.path.join("..", script_location)

    cmd = [sys.executable, script_location]
    for fp in filepaths:
        cmd += ["-i", normalize_filepath(fp)]
    cmd += ["-o", TEST_OUTPUT_XML, "-l", TEST_LOG_FILE] + flags.split()

    proc = subprocess.Popen(cmd)
    ps_proc = psutil.Process(proc.pid)
    peak_rss = 0

    while proc.poll() is None:
        try:
            mem_bytes = ps_proc.memory_info().rss
            peak_rss = max(peak_rss, mem_bytes)
        except psutil.NoSuchProcess:
            break
        time.sleep(0.001)  # checking every 1ms
    proc.wait()

    if proc.returncode != 0:
        raise RuntimeError("Deduplication subprocess failed!")

    if return_memory_usage:
        return peak_rss
