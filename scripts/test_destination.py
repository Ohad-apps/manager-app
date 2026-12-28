#!/usr/bin/env python3
"""Dry tests: destination parsing/validation. No network, no quota."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from destination import parse_destination, valid_repo_name, site_url, describe

def block(mode, repo):
    return f'<!-- manager-destination\n{{"mode":"{mode}","repo":"{repo}"}}\n-->\n\n## Request\nx'

assert parse_destination(block("new", "my-app")) == \
    {"mode": "new", "repo": "my-app", "explicit": True}
assert parse_destination(block("existing", "ai-city"))["mode"] == "existing"
assert parse_destination("", "[manager] Cool Game!") == \
    {"mode": "new", "repo": "cool-game", "explicit": False}
for bad in ["", "-x", "a b", "a/b", "..", "x.git", "a..b", "שם"]:
    assert not valid_repo_name(bad), bad
for good in ["a", "my-app", "App_2.0", "a" * 100]:
    assert valid_repo_name(good), good
for bad_body in [block("folder", "x"), block("new", "bad name"),
                 "<!-- manager-destination\n{nope}\n-->"]:
    try:
        parse_destination(bad_body)
        raise AssertionError("should have raised: " + bad_body)
    except ValueError:
        pass
assert site_url({"repo": "x"}) == "https://ohad-apps.github.io/x/"
assert "קיים" in describe({"mode": "existing", "repo": "ai-city"})
print("destination tests OK")
