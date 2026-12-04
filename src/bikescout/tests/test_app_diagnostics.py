# BikeScout - Tactical Intelligence for Cyclists
# Copyright (C) 2026 hifly81 (https://github.com/hifly81/bikescout)
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU Affero General Public License as
# published by the Free Software Foundation, either version 3 of the
# License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU Affero General Public License for more details.
#
# You should have received a copy of the GNU Affero General Public License
# along with this program. If not, see <https://www.gnu.org/licenses/>.

from __future__ import annotations

from bikescout import app_diagnostics


def test_log_payload_writes_json_to_stdout(capsys):
    app_diagnostics.log_payload("ENGINE_REQUEST", {"latitude": 47.26, "total_length_km": 50})

    output = capsys.readouterr().out
    assert "ENGINE_REQUEST" in output
    assert '"latitude": 47.26' in output
    assert '"total_length_km": 50' in output


def test_log_advisories_writes_structured_warnings_to_stdout(capsys):
    app_diagnostics.log_advisories(
        [
            {
                "code": "weather_unavailable",
                "message": "Weather provider did not return a usable forecast.",
                "source": "weather",
                "severity": "warning",
            },
            {"code": "empty", "message": "", "source": "scouting"},
        ]
    )

    output = capsys.readouterr().out
    assert "ANALYSIS_ADVISORIES" in output
    assert "weather_unavailable" in output
    assert "Weather provider did not return a usable forecast." in output
    assert "empty" not in output


def test_log_advisories_is_silent_without_warnings(capsys):
    app_diagnostics.log_advisories([])
    app_diagnostics.log_advisories(None)

    assert capsys.readouterr().out == ""
