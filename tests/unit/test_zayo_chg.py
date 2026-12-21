"""Tests for Zayo's change-request notifications (CHG/CTASK numbers).

Since late 2026 Zayo sends maintenance notifications from a change system:

    SCHEDULED CHANGE - CHG0035835, 01/12/2027 05:00:00 GMT - 01/12/2027 10:00:00 GMT
    STARTED - CTASK0010449 for CHG0032235, 12/10/2026 05:00:00 UTC - 12/10/2026 12:00:00 UTC
    CANCELLED - CHG0034804,  12/09/2026 03:00:00 GMT - 12/09/2026 13:00:00 GMT

SubjectParserZayo1/HtmlParserZayo1 only know the "***ZAYO TTN-... Planned***" format. The fixtures are
anonymized copies of real notifications (customer, circuits, locations replaced; image dropped).
"""

from datetime import datetime, timezone
from pathlib import Path

import pytest

from circuit_maintenance_parser.data import NotificationData
from circuit_maintenance_parser.output import Impact, Status
from circuit_maintenance_parser.parsers.zayo import SubjectParserZayo2
from circuit_maintenance_parser.provider import Zayo

DATA = Path(__file__).parent / "data" / "zayo"


def _ts(text):
    """Return the UTC timestamp of a "MM/DD/YYYY HH:MM:SS" string.

    Args:
        text (str): Date and time.

    Returns:
        int: Seconds since the epoch.
    """
    return int(datetime.strptime(text, "%m/%d/%Y %H:%M:%S").replace(tzinfo=timezone.utc).timestamp())


def _maintenances(name):
    """Run the Zayo provider on a fixture.

    Args:
        name (str): Fixture name without .eml.

    Returns:
        list: The Maintenance objects.
    """
    data = NotificationData.init_from_email_bytes((DATA / f"{name}.eml").read_bytes())
    return Zayo().get_maintenances(data)


def test_scheduled_change():
    (maintenance,) = _maintenances("zayo_chg_scheduled")
    assert maintenance.maintenance_id == "CHG0035835"
    assert maintenance.status == Status.CONFIRMED
    assert maintenance.start == _ts("01/12/2027 05:00:00")
    assert maintenance.end == _ts("01/12/2027 10:00:00")
    assert maintenance.account == "Customer Inc"
    assert [(c.circuit_id, c.impact) for c in maintenance.circuits] == [("ABCD/123456//ZYO", Impact.NO_IMPACT)]
    assert maintenance.summary.startswith("Routine Fiber splice")
    assert maintenance.organizer == "mr@zayo.com"


def test_started_ctask_uses_the_parent_change_and_the_task_window():
    """STARTED is per child task (CTASK); the maintenance ID stays the change (CHG) so updates match."""
    (maintenance,) = _maintenances("zayo_chg_started")
    assert maintenance.maintenance_id == "CHG0032235"
    assert maintenance.status == Status.IN_PROCESS
    assert maintenance.start == _ts("12/10/2026 05:00:00")
    assert maintenance.end == _ts("12/10/2026 12:00:00")
    assert [(c.circuit_id, c.impact) for c in maintenance.circuits] == [("EFGH/654321//ZFS", Impact.OUTAGE)]


def test_cancelled_has_no_circuits():
    """The cancellation has no circuit table; the model allows that for CANCELLED."""
    (maintenance,) = _maintenances("zayo_chg_cancelled")
    assert maintenance.maintenance_id == "CHG0034804"
    assert maintenance.status == Status.CANCELLED
    assert maintenance.start == _ts("12/09/2026 03:00:00")
    assert maintenance.circuits == []


def test_case_update_is_not_a_maintenance():
    """Case comment updates ("Case CS... - Change Ticket CHG...") carry no window: ignored as before."""
    assert _maintenances("zayo_chg_case_update") == []


@pytest.mark.parametrize(
    "subject, status",
    [
        ("SCHEDULED CHANGE - CHG0000001, 01/02/2027 03:00:00 GMT - 01/02/2027 04:00:00 GMT", Status.CONFIRMED),
        ("RESCHEDULED – CHG0000001, 01/02/2027 03:00:00 GMT - 01/02/2027 04:00:00 GMT", Status.RE_SCHEDULED),
        ("STARTED - CTASK0000002 for CHG0000001, 01/02/2027 03:00:00 UTC - 01/02/2027 04:00:00 UTC", Status.IN_PROCESS),
        ("CANCELLED - CHG0000001,  01/02/2027 03:00:00 GMT - 01/02/2027 04:00:00 GMT", Status.CANCELLED),
        ("COMPLETED - CHG0000001, 01/02/2027 03:00:00 GMT - 01/02/2027 04:00:00 GMT", Status.COMPLETED),
    ],
)
def test_subject_status(subject, status):
    (data,) = SubjectParserZayo2().parse_subject(subject)
    assert data["maintenance_id"] == "CHG0000001"
    assert data["status"] == status
    assert data["start"] == _ts("01/02/2027 03:00:00")
    assert data["end"] == _ts("01/02/2027 04:00:00")


def test_subject_other_format_raises():
    """Not a change notification: the parser fails, so the old format's processor result is used."""
    with pytest.raises(Exception):
        SubjectParserZayo2().parse_subject("***Customer Inc***ZAYO TTN-0001234567 Planned***")


def test_old_format_still_parsed():
    """The TTN format still goes through SubjectParserZayo1/HtmlParserZayo1 (existing fixture)."""
    data = NotificationData.init_from_email_bytes((DATA / "zayo3.eml").read_bytes())
    assert Zayo().get_maintenances(data)


def test_html_parser_ignores_other_html():
    """Non-change HTML gives no partial result (the provider then reports a normal parser error)."""
    from circuit_maintenance_parser.errors import ParserError
    from circuit_maintenance_parser.parsers.zayo import HtmlParserZayo2

    with pytest.raises(ParserError):
        HtmlParserZayo2().parse(b"<p><b>Maintenance Ticket #:</b> TTN-0001234567</p>", "text/html")
