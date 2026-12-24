"""The Schedules page says a cron expression in words (frontend/schedules.js scheduleWords).
Run under node when it is installed: the function is pure, so it is lifted out of the page."""

import json
import pathlib
import re
import shutil
import subprocess

import pytest

# Shared with the Apple app's own copy of the function (BeaconTests), so the two say the same.
CASES = json.loads(pathlib.Path(__file__).parent.parent.joinpath("apps/contract/schedule-words.json").read_text())


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_schedules_read_in_words():
    source = pathlib.Path(__file__).parent.parent.joinpath("frontend/schedules.js").read_text()
    function = re.search(r"^function scheduleWords\(expr\) \{.*?^\}", source, re.S | re.M).group(0)
    script = f"{function}\nconsole.log(JSON.stringify({json.dumps(list(CASES))}.map(scheduleWords)));"
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout
    assert dict(zip(CASES, json.loads(out))) == CASES
