"""Tests for the Jira Tempo Timesheets mixin."""

import pytest

from mcp_atlassian.jira.tempo import TempoMixin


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
