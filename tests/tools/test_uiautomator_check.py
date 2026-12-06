"""UIAutomator check over a fake transport (canned hierarchy, no device)."""

from tools.uiautomator_check import dump_hierarchy, find_node

XML = (
    "<?xml version='1.0' ?><hierarchy>"
    '<node text="Phone" content-desc="Phone" bounds="[38,1854][285,2094]" />'
    '<node text="" content-desc="" bounds="[0,0][1080,2220]" />'
    "</hierarchy>"
)


class FakeTransport:
    def __init__(self):
        self.sent = []

    def run(self, argv, timeout_s):
        self.sent.append(list(argv))
        if argv[-2:] == ["dump", "/sdcard/farm-ui.xml"]:
            return 0, b"", b""
        return 0, XML.encode(), b""


def test_dump_reads_through_temp_file():
    xml_text = dump_hierarchy(FakeTransport())
    assert xml_text.startswith("<hierarchy")


def test_find_node_by_text_or_content_desc():
    assert find_node(XML, "Phone") == (38, 1854, 285, 2094)
    assert find_node(XML, "Missing") is None
