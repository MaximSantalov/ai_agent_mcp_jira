"""Tests for the Jira Tempo Timesheets mixin."""

import pytest
from requests.exceptions import ConnectionError as RequestsConnectionError
from requests.exceptions import HTTPError

from mcp_atlassian.jira import tempo as tempo_module
from mcp_atlassian.jira.tempo import TempoMixin, summarize_tempo_worklogs

RAW_TEMPO_DAY = [
    {
        "timeSpentSeconds": 18000,
        "worker": "JIRAUSER10736",
        "started": "2026-10-05 00:00:00.000",
        "issue": {"key": "ZUP-210", "projectKey": "ZUP"},
    },
    {
        "timeSpentSeconds": 900,
        "worker": "JIRAUSER10736",
        "started": "2026-10-05 00:00:00.000",
        "issue": {"key": "KPICO-42", "projectKey": "KPICO"},
    },
    {
        "timeSpentSeconds": 10800,
        "worker": "JIRAUSER10736",
        "started": "2026-10-05 00:00:00.000",
        "issue": {"key": "DPU-1", "projectKey": "DPU"},
    },
]


def test_summarize_tempo_worklogs_builds_every_breakdown():
    """Three worklogs of one person on one day add up to 29700 s in every slice."""
    assert summarize_tempo_worklogs(RAW_TEMPO_DAY) == {
        "seconds": 29700,
        "seconds_by_worker": {"JIRAUSER10736": 29700},
        "seconds_by_issue": {"ZUP-210": 18000, "KPICO-42": 900, "DPU-1": 10800},
        "seconds_by_project": {"ZUP": 18000, "KPICO": 900, "DPU": 10800},
        "seconds_by_date": {"2026-10-05": 29700},
        "seconds_by_worker_project": {
            "JIRAUSER10736": {"ZUP": 18000, "KPICO": 900, "DPU": 10800}
        },
        "seconds_by_worker_issue": {
            "JIRAUSER10736": {"ZUP-210": 18000, "KPICO-42": 900, "DPU-1": 10800}
        },
        "seconds_by_worker_date": {"JIRAUSER10736": {"2026-10-05": 29700}},
    }


def test_summarize_tempo_worklogs_skips_entries_without_seconds():
    """Entries without numeric seconds do not break or inflate the totals."""
    worklogs = [
        {
            "timeSpentSeconds": 18000,
            "worker": "JIRAUSER10736",
            "started": "2026-10-05 00:00:00.000",
            "issue": {"key": "ZUP-210", "projectKey": "ZUP"},
        },
        {"timeSpentSeconds": "5h", "worker": "JIRAUSER10736"},
        {"timeSpentSeconds": True, "worker": "JIRAUSER10736"},
        {"worker": "JIRAUSER10736"},
        {"timeSpentSeconds": 900, "issue": "not-an-object"},
    ]

    totals = summarize_tempo_worklogs(worklogs)

    assert totals["seconds"] == 18900
    assert totals["seconds_by_worker"] == {"JIRAUSER10736": 18000}
    assert totals["seconds_by_issue"] == {"ZUP-210": 18000}
    assert totals["seconds_by_date"] == {"2026-10-05": 18000}
    assert totals["seconds_by_worker_date"] == {"JIRAUSER10736": {"2026-10-05": 18000}}


def test_summarize_tempo_worklogs_handles_empty_result():
    """An empty period yields zero seconds and empty breakdowns."""
    totals = summarize_tempo_worklogs([])

    assert totals["seconds"] == 0
    assert totals["seconds_by_worker_issue"] == {}
    assert totals["seconds_by_worker_project"] == {}


@pytest.fixture
def tempo_mixin(jira_client):
    """Create a TempoMixin instance with a mocked Jira transport."""
    mixin = TempoMixin(config=jira_client.config)
    mixin.jira = jira_client.jira
    return mixin


@pytest.mark.parametrize(
    ("date_from", "date_to", "message"),
    [
        ("2024-02-30", "2024-03-01", "YYYY-MM-DD"),
        ("20240101", "2024-01-02", "YYYY-MM-DD"),
        ("2024-01-02", "2024-01-01", "must not be later"),
    ],
)
def test_search_tempo_worklogs_rejects_invalid_date_ranges(
    tempo_mixin, date_from, date_to, message
):
    """Invalid or reversed date ranges fail before an HTTP request is made."""
    with pytest.raises(ValueError, match=message):
        tempo_mixin.search_tempo_worklogs(date_from, date_to)

    tempo_mixin.jira.post.assert_not_called()


def test_search_tempo_worklogs_posts_filters_and_normalizes_results(tempo_mixin):
    """Tempo filters are de-duplicated and the results envelope is normalized."""
    worklogs = [{"tempoWorklogId": 1}, {"tempoWorklogId": 2}]
    tempo_mixin.jira.post.return_value = {"results": worklogs}

    result = tempo_mixin.search_tempo_worklogs(
        "2024-01-01",
        "2024-01-31",
        project_keys=["PROJ", "PROJ"],
        issue_keys=["PROJ-1", "PROJ-2", "PROJ-1"],
        workers=["alice", "alice", "bob"],
    )

    assert result == worklogs
    tempo_mixin.jira.post.assert_called_once_with(
        "rest/tempo-timesheets/4/worklogs/search",
        data={
            "from": "2024-01-01",
            "to": "2024-01-31",
            "projectKey": ["PROJ"],
            "taskKey": ["PROJ-1", "PROJ-2"],
            "worker": ["alice", "bob"],
        },
    )


@pytest.mark.parametrize(
    "response",
    [
        [{"id": 1}],
        {"results": [{"id": 1}]},
        {"worklogs": [{"id": 1}]},
        {"values": [{"id": 1}]},
    ],
)
def test_extract_tempo_worklogs_accepts_supported_envelopes(response):
    """Known Tempo DC response shapes are accepted."""
    assert TempoMixin._extract_tempo_worklogs(response) == [{"id": 1}]


@pytest.mark.parametrize(
    "response",
    [None, {}, {"results": [1]}, ["invalid"]],
)
def test_extract_tempo_worklogs_rejects_unsupported_responses(response):
    """Malformed Tempo responses fail instead of silently losing worklogs."""
    with pytest.raises(ValueError, match="Tempo returned"):
        TempoMixin._extract_tempo_worklogs(response)


def test_search_tempo_worklogs_can_return_raw_response(tempo_mixin):
    """Diagnostic mode returns the original response without normalization."""
    response = {"metadata": {"count": 1}, "custom": [{"id": 1}]}
    tempo_mixin.jira.post.return_value = response

    result = tempo_mixin.search_tempo_worklogs(
        "2024-01-01", "2024-01-01", raw_response=True
    )

    assert result is response


@pytest.fixture
def clean_worker_name_cache(monkeypatch):
    """Isolate the per-process worker name cache between tests."""
    monkeypatch.setattr(tempo_module, "_WORKER_NAME_CACHE", {})


@pytest.fixture
def clean_project_name_cache(monkeypatch):
    """Isolate the per-process project name cache between tests."""
    monkeypatch.setattr(tempo_module, "_PROJECT_NAME_CACHE", {})


def test_resolve_tempo_worker_names_looks_up_by_key_and_caches(
    tempo_mixin, clean_worker_name_cache
):
    """Each key is fetched once by user key; repeated calls use the cache."""
    tempo_mixin.jira.user.side_effect = lambda key: {"displayName": f"Name {key}"}

    first = tempo_mixin.resolve_tempo_worker_names(
        ["JIRAUSER1", "JIRAUSER2", "JIRAUSER1"]
    )
    second = tempo_mixin.resolve_tempo_worker_names(["JIRAUSER1"])

    assert first == {"JIRAUSER1": "Name JIRAUSER1", "JIRAUSER2": "Name JIRAUSER2"}
    assert second == {"JIRAUSER1": "Name JIRAUSER1"}
    assert [call.kwargs for call in tempo_mixin.jira.user.call_args_list] == [
        {"key": "JIRAUSER1"},
        {"key": "JIRAUSER2"},
    ]


def test_resolve_tempo_worker_names_skips_failed_lookups(
    tempo_mixin, clean_worker_name_cache
):
    """A failed or empty lookup leaves the key unnamed without failing the rest."""

    def lookup(key):
        if key == "JIRAUSER404":
            raise HTTPError("404 Client Error")
        if key == "JIRAUSERDOWN":
            raise RequestsConnectionError("connection refused")
        if key == "JIRAUSEREMPTY":
            return {"displayName": ""}
        return {"displayName": "Test Worker"}

    tempo_mixin.jira.user.side_effect = lookup

    names = tempo_mixin.resolve_tempo_worker_names(
        ["JIRAUSER404", "JIRAUSERDOWN", "JIRAUSEREMPTY", "JIRAUSER10736"]
    )

    assert names == {"JIRAUSER10736": "Test Worker"}


def test_resolve_tempo_project_names_looks_up_by_key_and_caches(
    tempo_mixin, clean_project_name_cache
):
    """Each project key is fetched once; repeated calls use the cache."""
    tempo_mixin.jira.project.side_effect = lambda key: {"name": f"Project {key}"}

    first = tempo_mixin.resolve_tempo_project_names(["ZUP", "KPICO", "ZUP"])
    second = tempo_mixin.resolve_tempo_project_names(["ZUP"])

    assert first == {"ZUP": "Project ZUP", "KPICO": "Project KPICO"}
    assert second == {"ZUP": "Project ZUP"}
    assert [call.args for call in tempo_mixin.jira.project.call_args_list] == [
        ("ZUP",),
        ("KPICO",),
    ]


def test_resolve_tempo_project_names_skips_failed_lookups(
    tempo_mixin, clean_project_name_cache
):
    """A failed or empty lookup leaves the key unnamed without failing the rest."""

    def lookup(key):
        if key == "GONE":
            raise HTTPError("404 Client Error")
        if key == "DOWN":
            raise RequestsConnectionError("connection refused")
        if key == "EMPTY":
            return {"name": ""}
        return {"name": "Zarplata"}

    tempo_mixin.jira.project.side_effect = lookup

    names = tempo_mixin.resolve_tempo_project_names(["GONE", "DOWN", "EMPTY", "ZUP"])

    assert names == {"ZUP": "Zarplata"}
