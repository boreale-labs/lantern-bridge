"""Small things of the pages' look that a test can hold: moments, the folded server block."""

from __future__ import annotations

import time

from lantern_bridge.admin.words import when


def test_a_moment_keeps_its_exact_time_and_gives_the_script_something_to_read() -> None:
    assert when(None) == "–" and when(0) == "–"  # noqa: RUF001
    html = str(when(time.time() - 90))
    assert 'class="ago"' in html and 'datetime="' in html
    exact = time.strftime("%Y-%m-%d %H:%M", time.localtime(time.time() - 90))
    assert exact in html and "UTC" in html  # without the script, the server's time is read, with its zone
