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

"""Technician-facing diagnostics written to stdout, never rendered in the UI."""

from __future__ import annotations

import json
import logging
import sys
from typing import Any

LOGGER_NAME = "bikescout.technician"


class _StdoutHandler(logging.Handler):
    """Write log records to the current stdout so technicians can follow them."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            sys.stdout.write(f"{self.format(record)}\n")
            sys.stdout.flush()
        except Exception:
            self.handleError(record)


logger = logging.getLogger(LOGGER_NAME)
if not any(isinstance(handler, _StdoutHandler) for handler in logger.handlers):
    _handler = _StdoutHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    logger.addHandler(_handler)
logger.setLevel(logging.INFO)
logger.propagate = False


def log_payload(label: str, payload: Any) -> None:
    """Emit a JSON payload to stdout for technical inspection."""
    try:
        text = json.dumps(payload, default=str, ensure_ascii=False)
    except (TypeError, ValueError):
        text = repr(payload)
    logger.info("%s %s", label, text)


def log_advisories(warnings: Any) -> None:
    """Emit structured orchestration warnings to stdout, not to Streamlit."""
    structured = [
        warning
        for warning in (warnings or [])
        if isinstance(warning, dict) and str(warning.get("message") or "").strip()
    ]
    if structured:
        log_payload("ANALYSIS_ADVISORIES", structured)
