"""Tempo Timesheets Data Center operations for Jira."""

from __future__ import annotations

from datetime import date
from typing import Any

from .client import JiraClient


class TempoMixin(JiraClient):
    """Operations provided by Tempo Timesheets for Jira Data Center."""

    @staticmethod
    def _validate_tempo_date_range(date_from: str, date_to: str) -> None:
        """Validate an inclusive Tempo worklog date range."""
        try:
            parsed_from = date.fromisoformat(date_from)
            parsed_to = date.fromisoformat(date_to)
        except ValueError as exc:
            raise ValueError("Dates must use the YYYY-MM-DD format") from exc

        if parsed_from.isoformat() != date_from or parsed_to.isoformat() != date_to:
            raise ValueError("Dates must use the YYYY-MM-DD format")
        if parsed_from > parsed_to:
            raise ValueError("date_from must not be later than date_to")

    @staticmethod
    def _extract_tempo_worklogs(response: Any) -> list[dict[str, Any]]:
        """Normalize response envelopes used by Tempo Timesheets DC."""
        if isinstance(response, list):
            if all(isinstance(item, dict) for item in response):
                return response
            raise ValueError("Tempo returned non-object values in the result array")

        if isinstance(response, dict):
            for key in ("results", "worklogs", "values"):
                value = response.get(key)
                if isinstance(value, list) and all(
                    isinstance(item, dict) for item in value
                ):
                    return value

        raise ValueError("Tempo returned an unsupported JSON response structure")

    def search_tempo_worklogs(
        self,
        date_from: str,
        date_to: str,
        project_keys: list[str] | None = None,
        issue_keys: list[str] | None = None,
        workers: list[str] | None = None,
        *,
        raw_response: bool = False,
    ) -> Any:
        """Search Tempo worklogs by an inclusive work-date range.

        Args:
            date_from: First worklog date, inclusive, in YYYY-MM-DD format.
            date_to: Last worklog date, inclusive, in YYYY-MM-DD format.
            project_keys: Optional Jira project keys to include.
            issue_keys: Optional Jira issue keys to include.
            workers: Optional Jira or Tempo user keys to include.
            raw_response: Return the original Tempo response when true.

        Returns:
            A normalized list of worklogs, or the original response when
            ``raw_response`` is true.

        Raises:
            ValueError: If the date range or response structure is invalid.
        """
        self._validate_tempo_date_range(date_from, date_to)
        payload: dict[str, Any] = {"from": date_from, "to": date_to}
        if project_keys:
            payload["projectKey"] = list(dict.fromkeys(project_keys))
        if issue_keys:
            payload["taskKey"] = list(dict.fromkeys(issue_keys))
        if workers:
            payload["worker"] = list(dict.fromkeys(workers))

        response = self.jira.post(
            "rest/tempo-timesheets/4/worklogs/search",
            data=payload,
        )
        if raw_response:
            return response
        return self._extract_tempo_worklogs(response)
