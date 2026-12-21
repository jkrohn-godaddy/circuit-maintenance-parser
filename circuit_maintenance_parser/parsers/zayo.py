"""Zayo parser."""

import logging
import re
from copy import deepcopy
from datetime import datetime
from typing import Dict

import bs4  # type: ignore
from bs4.element import ResultSet  # type: ignore
from dateutil import parser

from circuit_maintenance_parser.errors import ParserError
from circuit_maintenance_parser.parser import CircuitImpact, EmailSubjectParser, Html, Impact, Status

# pylint: disable=too-many-nested-blocks,no-member, too-many-branches


logger = logging.getLogger(__name__)


class SubjectParserZayo1(EmailSubjectParser):
    """Parser for Zayo subject string, email type 1.

    Subject: {MESSAGE TYPE}?***{ACCOUNT NAME}***ZAYO {MAINTENANCE_ID} {URGENCY}...***
             END OF WINDOW NOTIFICATION***Customer Inc.***ZAYO TTN-0000123456 Planned***
             ***Customer Inc***ZAYO TTN-0001234567 Emergency MAINTENANCE NOTIFICATION***
             RESCHEDULE NOTIFICATION***Customer Inc***ZAYO TTN-0005423873 Planned***

    Some degenerate examples have been seen as well:
            [notices] CANCELLED NOTIFICATION***Customer,inc***ZAYO TTN-0005432100 Planned**
            [notices] Rescheduled  Maintenance***ZAYO TTN-0005471719 MAINTENANCE NOTIFICATION***
    """

    def parse_subject(self, subject):
        """Parse subject of email message."""
        data = {}
        tokens = re.split(r"\*+", subject)
        if len(tokens) == 4:
            data["account"] = tokens[1]
        data["maintenance_id"] = tokens[-2].split(" ")[1]
        return [data]


class HtmlParserZayo1(Html):
    """Notifications Parser for Zayo notifications."""

    def parse_html(self, soup):
        """Execute parsing."""
        maintenances = []
        data = {}
        self.parse_bs(soup.find_all("b"), data)
        self.parse_tables(soup.find_all("table"), data)

        if not data:
            return [{}]

        if "status" not in data:
            text = soup.get_text()
            if "will be commencing momentarily" in text:
                data["status"] = Status("IN-PROCESS")
            elif "has been completed" in text or "has closed" in text:
                data["status"] = Status("COMPLETED")
            elif "has rescheduled" in text:
                data["status"] = Status("RE-SCHEDULED")

        for maintenance_window in data.get("windows", []):
            maintenance = deepcopy(data)
            maintenance["start"], maintenance["end"] = maintenance_window
            del maintenance["windows"]
            maintenances.append(maintenance)

        return maintenances

    def parse_bs(self, btags: ResultSet, data: dict):
        """Parse B tag."""
        for line in btags:
            if isinstance(line, bs4.element.Tag):
                if line.text.lower().strip().startswith("maintenance ticket #:"):
                    data["maintenance_id"] = self.clean_line(line.next_sibling)
                elif "serves as official notification" in line.text.lower():
                    if "will be performing maintenance" in line.text.lower():
                        data["status"] = Status("CONFIRMED")
                    elif "has cancelled" in line.text.lower():
                        data["status"] = Status("CANCELLED")
                elif "activity date" in line.text.lower():
                    logger.info("Found 'activity date': %s", line.text)

                    if "windows" not in data:
                        data["windows"] = []

                    for sibling in line.next_siblings:
                        text = sibling.text if isinstance(sibling, bs4.element.Tag) else sibling
                        logger.debug("Checking for GMT date/timestamp in sibling: %s", text)

                        if "( GMT )" in text:
                            window = self.clean_line(sibling).strip("( GMT )").split(" to ")
                            start = parser.parse(window.pop(0))
                            end = parser.parse(window.pop(0))
                            start_ts = self.dt2ts(start)
                            end_ts = self.dt2ts(end)
                            data["windows"].append((start_ts, end_ts))
                            break
                elif line.text.lower().strip().startswith("reason for maintenance:"):
                    data["summary"] = self.clean_line(line.next_sibling)
                elif line.text.lower().strip().startswith("date notice sent:"):
                    stamp = parser.parse(self.clean_line(line.next_sibling))
                    data["stamp"] = self.dt2ts(stamp)
                elif line.text.lower().strip().startswith("customer:"):
                    data["account"] = self.clean_line(line.next_sibling)

    def parse_tables(self, tables: ResultSet, data: Dict):
        """Parse Table tag."""
        circuits = []
        for table in tables:
            head_row = table.find_all("th")
            if len(head_row) < 5:
                logger.warning("Less table headers than expected: %s", head_row)
                continue

            table_headers = [self.clean_line(line) for line in head_row[:5]]
            expected_headers_ref = (
                [
                    "Circuit Id",
                    "Expected Impact",
                    "A Location CLLI",
                    "Z Location CLLI",
                    "Legacy Circuit Id",
                ],
                [
                    "Circuit Id",
                    "Expected Impact",
                    "A Location Address",
                    "Z Location Address",
                    "Legacy Circuit Id",
                ],
                [
                    "Circuit Id",
                    "Expected Impact",
                    "A Location Address",
                    "Z Location Address",
                    "Customer Circuit ID",
                ],
            )

            if all(table_headers != expected_headers for expected_headers in expected_headers_ref):
                logger.warning("Table headers are not as expected: %s", head_row)
                continue

            data_rows = table.find_all("td")
            if len(data_rows) % 5 != 0:
                raise AssertionError("Table format is not correct")

            number_of_circuits = int(len(data_rows) / 5)
            for idx in range(number_of_circuits):
                data_circuit = {}
                data_circuit["circuit_id"] = self.clean_line(data_rows[0 + 5 * idx])
                impact = self.clean_line(data_rows[1 + 5 * idx])
                if "hard down" in impact.lower():
                    data_circuit["impact"] = Impact("OUTAGE")
                elif "no expected impact" in impact.lower():
                    data_circuit["impact"] = Impact("NO-IMPACT")
                circuits.append(CircuitImpact(**data_circuit))

        if circuits:
            data["circuits"] = circuits


# Zayo change-request notifications (CHG/CTASK numbers), seen since late 2026:
#   SCHEDULED CHANGE - CHG0035835, 01/12/2027 05:00:00 GMT - 01/12/2027 10:00:00 GMT
#   STARTED - CTASK0010449 for CHG0032235, 12/10/2026 05:00:00 UTC - 12/10/2026 12:00:00 UTC
_CHG_SUBJECT = re.compile(
    r"(?P<kind>[A-Z][A-Z ]*?)\s*[-\u2013]\s*(?:CTASK\d+\s+for\s+)?(?P<maintenance_id>CHG\d+),\s*"
    r"(?P<start>\d{2}/\d{2}/\d{4} \d{2}:\d{2}:\d{2})\s*(?:GMT|UTC)\s*[-\u2013]\s*"
    r"(?P<end>\d{2}/\d{2}/\d{4} \d{2}:\d{2}:\d{2})\s*(?:GMT|UTC)"
)
_CHG_STATUS = {
    "SCHEDULED CHANGE": Status.CONFIRMED,
    "RESCHEDULED": Status.RE_SCHEDULED,
    "STARTED": Status.IN_PROCESS,
    "CANCELLED": Status.CANCELLED,
    "CANCELED": Status.CANCELLED,
    "COMPLETED": Status.COMPLETED,
}


class SubjectParserZayo2(EmailSubjectParser):
    """Parser for the subject of Zayo change-request notifications.

    Subject: {KIND} - [CTASK... for ]CHG..., MM/DD/YYYY HH:MM:SS GMT - MM/DD/YYYY HH:MM:SS GMT

    The maintenance ID is always the change (CHG), also for per-task (CTASK) notifications, so all
    notifications of one change refer to the same maintenance. The window is the one of the subject
    (the task's window for CTASK notifications).
    """

    def parse_subject(self, subject):
        """Parse subject of email message."""
        match = _CHG_SUBJECT.search(subject)
        if not match:
            raise ParserError(f"Not a Zayo change notification subject: {subject!r}")
        kind = match.group("kind").strip().upper()
        if kind not in _CHG_STATUS:
            raise ParserError(f"Unknown Zayo change notification type {kind!r}: {subject!r}")
        return [
            {
                "maintenance_id": match.group("maintenance_id"),
                "status": _CHG_STATUS[kind],
                "start": self.dt2ts(datetime.strptime(match.group("start"), "%m/%d/%Y %H:%M:%S")),
                "end": self.dt2ts(datetime.strptime(match.group("end"), "%m/%d/%Y %H:%M:%S")),
            }
        ]


class HtmlParserZayo2(Html):
    """Parser for the HTML of Zayo change-request notifications.

    Circuits come from the table with the headers "Circuit Identifier" and "Expected Impact".
    Cancellations have no such table and return no circuits (allowed for CANCELLED).
    """

    def parse_html(self, soup):
        """Execute parsing."""
        # Only change-request notifications; anything else (e.g. the TTN format) is left to
        # HtmlParserZayo1, so this parser must not return partial data for it.
        if "Change Request CHG" not in soup.get_text(" "):
            return [{}]
        data = {
            "account": self._label_value(soup, "Customer:") or "UNKNOWN",
            "circuits": self._circuits(soup),
        }
        summary = self._label_value(soup, "Reason for Maintenance:")
        if summary:
            data["summary"] = summary
        return [data]

    @staticmethod
    def _label_value(soup, label):
        """Return the text after a bold label up to the next bold label.

        Args:
            soup: The parsed HTML.
            label (str): Label text, e.g. "Customer:".

        Returns:
            str: The value, or an empty string if the label is missing.
        """
        for tag in soup.find_all(["strong", "b"]):
            if tag.get_text(" ", strip=True) != label:
                continue
            parts = []
            for sibling in tag.next_siblings:
                if isinstance(sibling, bs4.element.Tag) and sibling.name in ("strong", "b"):
                    break
                parts.append(sibling.get_text(" ") if isinstance(sibling, bs4.element.Tag) else str(sibling))
            return " ".join(" ".join(parts).split())
        return ""

    @staticmethod
    def _circuits(soup):
        """Return the circuits of the "Circuit Identifier" table.

        Args:
            soup: The parsed HTML.

        Returns:
            list: CircuitImpact objects.
        """
        circuits = []
        for table in soup.find_all("table"):
            rows = table.find_all("tr", recursive=False) or table.find_all("tr")
            if not rows:
                continue
            headers = [th.get_text(" ", strip=True) for th in rows[0].find_all("th")]
            if headers[:2] != ["Circuit Identifier", "Expected Impact"]:
                continue
            for row in rows[1:]:
                cells = [td.get_text(" ", strip=True) for td in row.find_all("td")]
                if len(cells) >= 2 and cells[0]:
                    circuits.append(CircuitImpact(circuit_id=cells[0], impact=_chg_impact(cells[1])))
        return circuits


def _chg_impact(text):
    """Map Zayo's "Expected Impact" text to an Impact.

    Args:
        text (str): E.g. "No Impact Expected", "Hard Down".

    Returns:
        Impact: The impact; OUTAGE if the text is not known.
    """
    lowered = text.lower()
    if "no impact" in lowered:
        return Impact.NO_IMPACT
    if "redundan" in lowered:
        return Impact.REDUCED_REDUNDANCY
    if "switch" in lowered or "hit" in lowered or "degrad" in lowered:
        return Impact.DEGRADED
    return Impact.OUTAGE
