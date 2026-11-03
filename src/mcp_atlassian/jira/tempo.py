"""Tempo Timesheets Data Center operations for Jira."""

from __future__ import annotations

import logging
from datetime import date
from typing import Any

from requests.exceptions import RequestException

from .client import JiraClient

logger = logging.getLogger("mcp-jira")

_WORKER_NAME_CACHE: dict[tuple[str, str], str] = {}
_PROJECT_NAME_CACHE: dict[tuple[str, str], str] = {}


def _add_seconds(bucket: dict[str, int], key: str, seconds: int) -> None:
    bucket[key] = bucket.get(key, 0) + seconds


def _add_nested_seconds(
    bucket: dict[str, dict[str, int]], outer: str, inner: str, seconds: int
) -> None:
    _add_seconds(bucket.setdefault(outer, {}), inner, seconds)


def _non_empty_str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def summarize_tempo_worklogs(worklogs: list[dict[str, Any]]) -> dict[str, Any]:
    """Sum spent seconds over every worklog, by worker, issue, project and date.

    Totals must be computed from the full Tempo result, before the listed worklogs
    are cut to ``limit``, so they stay complete when the list is truncated.

    Args:
        worklogs: Normalized Tempo worklogs.

    Returns:
        Total seconds plus breakdowns by worker, issue, project, work date
        (``started[:10]``), worker x project, worker x issue and worker x date.
        Entries without
        numeric ``timeSpentSeconds`` are skipped.
    """
    by_worker: dict[str, int] = {}
    by_issue: dict[str, int] = {}
    by_project: dict[str, int] = {}
    by_date: dict[str, int] = {}
    by_worker_project: dict[str, dict[str, int]] = {}
    by_worker_issue: dict[str, dict[str, int]] = {}
    by_worker_date: dict[str, dict[str, int]] = {}
    total = 0
    for worklog in worklogs:
        seconds = worklog.get("timeSpentSeconds")
        if isinstance(seconds, bool) or not isinstance(seconds, int | float):
            continue
        spent = int(seconds)
        total += spent

        worker = _non_empty_str(worklog.get("worker"))
        started = _non_empty_str(worklog.get("started"))
        work_date = started[:10] if started else None
        issue = worklog.get("issue")
        issue_key = project_key = None
        if isinstance(issue, dict):
            issue_key = _non_empty_str(issue.get("key"))
            project_key = _non_empty_str(issue.get("projectKey"))

        if worker:
            _add_seconds(by_worker, worker, spent)
        if issue_key:
            _add_seconds(by_issue, issue_key, spent)
        if project_key:
            _add_seconds(by_project, project_key, spent)
        if work_date:
            _add_seconds(by_date, work_date, spent)
        if worker and project_key:
            _add_nested_seconds(by_worker_project, worker, project_key, spent)
        if worker and issue_key:
            _add_nested_seconds(by_worker_issue, worker, issue_key, spent)
        if worker and work_date:
            _add_nested_seconds(by_worker_date, worker, work_date, spent)

    return {
        "seconds": total,
        "seconds_by_worker": by_worker,
        "seconds_by_issue": by_issue,
        "seconds_by_project": by_project,
        "seconds_by_date": by_date,
        "seconds_by_worker_project": by_worker_project,
        "seconds_by_worker_issue": by_worker_issue,
        "seconds_by_worker_date": by_worker_date,
    }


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

    def resolve_tempo_worker_names(self, worker_keys: list[str]) -> dict[str, str]:
        """Map Tempo worker keys (``JIRAUSER...``) to Jira display names.

        Names are cached per process and Jira URL. A key whose lookup fails is
        left out of the result, so the caller keeps the bare key.

        Args:
            worker_keys: Jira user keys as returned in Tempo ``worker`` fields.

        Returns:
            Mapping of user key to display name for every key that resolved.
        """
        base_url = str(getattr(self.config, "url", ""))
        names: dict[str, str] = {}
        for key in dict.fromkeys(worker_keys):
            cache_key = (base_url, key)
            cached = _WORKER_NAME_CACHE.get(cache_key)
            if cached is not None:
                names[key] = cached
                continue
            try:
                user_data = self.jira.user(key=key)
            except RequestException as exc:
                logger.warning("Tempo worker name lookup failed for %s: %s", key, exc)
                continue
            display_name = (
                _non_empty_str(user_data.get("displayName"))
                if isinstance(user_data, dict)
                else None
            )
            if display_name is None:
                continue
            _WORKER_NAME_CACHE[cache_key] = display_name
            names[key] = display_name
        return names

    def resolve_tempo_project_names(self, project_keys: list[str]) -> dict[str, str]:
        """Map Jira project keys to project names.

        Names are cached per process and Jira URL. A key whose lookup fails is
        left out of the result, so the caller keeps the bare key.

        Args:
            project_keys: Jira project keys as returned in Tempo ``projectKey``.

        Returns:
            Mapping of project key to project name for every key that resolved.
        """
        base_url = str(getattr(self.config, "url", ""))
        names: dict[str, str] = {}
        for key in dict.fromkeys(project_keys):
            cache_key = (base_url, key)
            cached = _PROJECT_NAME_CACHE.get(cache_key)
            if cached is not None:
                names[key] = cached
                continue
            try:
                project_data = self.jira.project(key)
            except RequestException as exc:
                logger.warning("Tempo project name lookup failed for %s: %s", key, exc)
                continue
            name = (
                _non_empty_str(project_data.get("name"))
                if isinstance(project_data, dict)
                else None
            )
            if name is None:
                continue
            _PROJECT_NAME_CACHE[cache_key] = name
            names[key] = name
        return names
