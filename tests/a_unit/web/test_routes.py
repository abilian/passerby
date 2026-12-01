"""Unit tests for the pure helpers behind the controllers."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from litestar.exceptions import ClientException

from passerby.accounts.models import User
from passerby.accounts.roles import Role
from passerby.filtering.models import ExcludedReason
from passerby.projects.models import HostPattern, Project, StatusEnum
from passerby.tracking.models import Event, EventType, Visit
from passerby.web.forms import (
    FormError,
    parse_countries,
    parse_domain,
    parse_networks,
    parse_patterns,
    parse_retention,
)
from passerby.web.routes.api import _parse_datetime
from passerby.web.routes.dto import (
    EventRead,
    Pagination,
    ProjectRead,
    UserRead,
    VisitRead,
)
from passerby.web.routes.projects import suggested_patterns

WHEN = datetime(2026, 6, 15, 12, 30, tzinfo=UTC)


class TestParseDatetime:
    def test_absent_value_is_none(self) -> None:
        assert _parse_datetime("", "start") is None

    def test_date_without_offset_is_utc(self) -> None:
        """Regression: a naive result made the stats window raise TypeError."""
        assert _parse_datetime("2026-06-15", "start") == datetime(
            2026, 6, 15, tzinfo=UTC
        )

    def test_explicit_offset_is_kept(self) -> None:
        parsed = _parse_datetime("2026-06-15T10:00:00+02:00", "start")

        assert parsed is not None
        assert parsed.utcoffset() == timedelta(hours=2)

    def test_invalid_value_is_a_400_naming_the_field(self) -> None:
        with pytest.raises(ClientException) as excinfo:
            _parse_datetime("15/06/2026", "end")

        assert excinfo.value.status_code == 400
        assert "end" in excinfo.value.detail


class TestProjectForm:
    def test_patterns_are_normalized_deduplicated_and_sorted(self) -> None:
        text = "WWW.Example.com\n*.lab.example.com, example.com\n\n"
        assert parse_patterns(text) == ["*.lab.example.com", "example.com"]

    @pytest.mark.parametrize("text", ["", "  \n", "not a host!", "*.com"])
    def test_invalid_patterns(self, text: str) -> None:
        with pytest.raises(FormError):
            parse_patterns(text)

    def test_countries_are_upper_cased(self) -> None:
        assert parse_countries("cn, ru") == "CN, RU"

    def test_unknown_country(self) -> None:
        with pytest.raises(FormError, match="XX"):
            parse_countries("FR, XX")

    @pytest.mark.parametrize("text", ["https://www.aocr.org/x?y", "AOCR.org"])
    def test_domain(self, text: str) -> None:
        assert parse_domain(text) == "aocr.org"

    @pytest.mark.parametrize("text", ["localhost", "http://[x/", "https:///x"])
    def test_not_a_domain(self, text: str) -> None:
        with pytest.raises(FormError, match="Not a domain"):
            parse_domain(text)

    def test_suggested_patterns_skip_top_level_wildcards(self) -> None:
        assert suggested_patterns("a.lab.example.com") == [
            "a.lab.example.com",
            "*.lab.example.com",
            "*.example.com",
        ]
        assert suggested_patterns("example.com") == ["example.com"]

    def test_retention(self) -> None:
        assert parse_retention(" ") is None
        assert parse_retention("90") == 90
        for bad in ("0", "-3", "a year"):
            with pytest.raises(FormError):
                parse_retention(bad)

    def test_networks(self) -> None:
        assert parse_networks(" 10.0.0.0/8 ") == "10.0.0.0/8"
        with pytest.raises(FormError):
            parse_networks("10.0.0.0/33")


class TestPagination:
    @pytest.mark.parametrize(
        ("limit", "offset", "total", "has_next"),
        [
            (10, 0, 25, True),
            (10, 20, 25, False),
            (10, 10, 20, False),  # exactly at the end
            (10, 0, 0, False),
        ],
    )
    def test_has_next(
        self, limit: int, offset: int, total: int, has_next: bool
    ) -> None:
        assert Pagination.build(limit, offset, total).has_next is has_next


class TestResponseDTOs:
    def test_user_read_exposes_no_secrets(self) -> None:
        user = User.new("u@example.com", "u", "pw", roles=(Role.STAFF,))
        user.generate_api_token()

        dto = UserRead.from_model(user)

        assert dto.id == str(user.id)
        assert dto.is_staff is True
        assert not {"hashed_password", "subject", "api_token_hash"} & set(vars(dto))

    def test_project_read(self) -> None:
        project = Project(
            name="Lab",
            status=StatusEnum.ARCHIVED,
            host_patterns=[HostPattern(pattern="*.lab.example.com")],
        )
        project.id = uuid4()

        dto = ProjectRead.from_model(project)

        assert (dto.status, dto.host_patterns) == ("AR", ["*.lab.example.com"])

    def test_visit_and_event_timestamps_are_iso(self) -> None:
        visit = Visit(
            started_at=WHEN,
            last_seen_at=WHEN,
            country="FR",
            browser="Firefox",
            os="Linux",
            device_type="DESKTOP",
            is_bounce=True,
            excluded_reason=ExcludedReason.DATACENTER,
        )
        visit.id = uuid4()
        event = Event(
            visit_id=visit.id,
            type=EventType.PAGEVIEW,
            occurred_at=WHEN,
            path="/a",
            referrer="",
            load_time=1.5,
        )
        event.id = uuid4()

        assert VisitRead.from_model(visit).started_at == WHEN.isoformat()
        assert VisitRead.from_model(visit).excluded_reason == "datacenter"
        assert EventRead.from_model(event).occurred_at == WHEN.isoformat()
        assert EventRead.from_model(event).type == "pageview"
