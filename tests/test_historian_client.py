"""Paging and retries, tested against a scripted fake server."""

import httpx
import pytest

from plantgraph.extract_historian import HistorianClient

SETTINGS = {"max_attempts": 4, "backoff_seconds": 0.5}


def client_for(answers):
    """A client whose server gives these answers in order. Also returns the waits."""
    answers = iter(answers)

    def handle(request):
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    waits = []
    http = httpx.Client(transport=httpx.MockTransport(handle), base_url="http://historian")
    return HistorianClient(http, SETTINGS, sleep=waits.append), waits


def ok(items, next_cursor=None):
    return httpx.Response(200, json={"items": items, "next_cursor": next_cursor})


def test_reads_every_page_in_order():
    client, _ = client_for([ok([1, 2], 2), ok([3, 4], 4), ok([5])])
    assert list(client.pages("/readings", {})) == [1, 2, 3, 4, 5]


def test_no_rows_is_not_an_error():
    client, _ = client_for([ok([])])
    assert list(client.pages("/readings", {})) == []


@pytest.mark.parametrize(
    "problem",
    [
        httpx.Response(503),
        httpx.Response(500),
        httpx.Response(429),
        httpx.ConnectError("down"),
        httpx.ReadTimeout("slow"),
    ],
    ids=["503", "500", "429", "connection", "timeout"],
)
def test_temporary_problem_is_retried(problem):
    client, waits = client_for([problem, ok([1])])
    assert list(client.pages("/readings", {})) == [1]
    assert waits == [0.5]


def test_waiting_time_doubles():
    client, waits = client_for([httpx.Response(503)] * 3 + [ok([1])])
    list(client.pages("/readings", {}))
    assert waits == [0.5, 1.0, 2.0]


def test_gives_up_after_the_last_attempt():
    client, waits = client_for([httpx.Response(503)] * 4)
    with pytest.raises(RuntimeError, match="failed 4 times"):
        list(client.pages("/readings", {}))
    assert len(waits) == 3, "no pointless wait after the last attempt"


def test_our_own_mistake_is_not_retried():
    client, waits = client_for([httpx.Response(422)])
    with pytest.raises(httpx.HTTPStatusError):
        list(client.pages("/readings", {}))
    assert waits == []


def test_failure_on_a_later_page_does_not_repeat_earlier_rows():
    client, _ = client_for([ok([1, 2], 2), httpx.Response(503), ok([3])])
    assert list(client.pages("/readings", {})) == [1, 2, 3]
