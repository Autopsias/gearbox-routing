"""pytest plugin of keep_proof: where the AssertionError of a test was raised, as data in the junit report.

The place is the last frame of the real traceback object, never read from printed text."""
import json

import pytest


@pytest.hookimpl(tryfirst=True)  # before the report of the call is built
def pytest_runtest_makereport(item, call):
    if call.when == "call" and call.excinfo is not None and isinstance(call.excinfo.value, AssertionError):
        frame = call.excinfo.value.__traceback__
        while frame.tb_next:
            frame = frame.tb_next
        item.user_properties.append(("keep_raised", json.dumps([frame.tb_frame.f_code.co_filename, frame.tb_lineno])))
