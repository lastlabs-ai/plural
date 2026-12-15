from __future__ import annotations

import io
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from test_episode_contract import _action, _call, _envelope, _request, _text

from plural import budget
from plural.benchmarks.results import AttemptEvidence, classify_attempt
from plural.budget import Budget, BudgetExhausted, LocalBudget, catalog_cost
from plural.harness import HarnessAgent, class_runner, native_runner
from plural.verifiers import STOP_REASONS

COST = 0.02


class _BudgetGateway(BaseHTTPRequestHandler):
    """A gateway with key budgets: each call costs ``COST`` and counts up the tree."""

    limits: dict[str, float | None] = {}
    parents: dict[str, str | None] = {}
    spent: dict[str, float] = {}
    minted = 0

    @classmethod
    def reset(cls, limit: float | None) -> None:
        cls.limits = {"sk-agent": limit}
        cls.parents = {"sk-agent": None}
        cls.spent = {"sk-agent": 0.0}
        cls.minted = 0

    def _key(self) -> str:
        return self.headers["Authorization"].removeprefix("Bearer ")

    @classmethod
    def _chain(cls, key: str) -> list[str]:
        chain = [key]
        while cls.parents.get(chain[-1]):
            chain.append(str(cls.parents[chain[-1]]))
        return chain

    @classmethod
    def budget(cls, key: str) -> dict[str, float | None]:
        best: dict[str, float | None] | None = None
        for node in cls._chain(key):
            limit = cls.limits.get(node)
            if limit is None:
                continue
            remaining = max(limit - cls.spent[node], 0.0)
            if best is None or remaining < (best["remaining_usd"] or 0.0):
                best = {
                    "spent_usd": cls.spent[node],
                    "limit_usd": limit,
                    "remaining_usd": remaining,
                }
        return best or {"spent_usd": cls.spent[key], "limit_usd": None, "remaining_usd": None}

    def _send(self, status: int, body: dict[str, Any]) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:  # noqa: N802
        self._send(200, self.budget(self._key()))

    def do_POST(self) -> None:  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        key = self._key()
        cls = type(self)
        if self.path.endswith("/budget/child-keys"):
            cls.minted += 1
            child = f"sk-child-{cls.minted}"
            cls.limits[child], cls.parents[child], cls.spent[child] = None, key, 0.0
            self._send(201, {"key": child, "budget": self.budget(child)})
            return
        state = self.budget(key)
        if state["remaining_usd"] is not None and state["remaining_usd"] <= 0:
            error = {"type": "budget_exhausted", "code": "402", "plural_budget": state}
            self._send(402, {"error": {"message": "Budget exhausted", **error}})
            return
        for node in self._chain(key):
            cls.spent[node] += COST
        reply = {"role": "assistant", "content": f"ok {body['model']}"}
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "cost": COST}
        self._send(
            200,
            {
                "choices": [{"message": reply}],
                "usage": {**usage, "plural_budget": self.budget(key)},
            },
        )

    def log_message(self, *_args: object) -> None:
        return


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> Iterator[type[_BudgetGateway]]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _BudgetGateway)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("PLURAL_GATEWAY_URL", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setenv("PLURAL_API_KEY", "sk-agent")
    for name in ("PLURAL_AGENT_ENDPOINT", budget.BUDGET_LIMIT_VARIABLE):
        monkeypatch.delenv(name, raising=False)
    _BudgetGateway.reset(0.05)
    yield _BudgetGateway
    server.shutdown()


def _agent() -> HarnessAgent:
    return HarnessAgent({"name": "agent", "model": "openai/gpt-5.6-luna"})


def _hi(agent: HarnessAgent) -> Any:
    return agent.complete([{"role": "user", "content": "hi"}])


def test_the_line_reads_spend_against_the_limit() -> None:
    assert Budget(1.82, 5.0, 3.18).line() == "Budget: $1.82 of $5.00 used today."
    assert Budget(0.4).line() == "Budget: $0.40 used today."
    assert Budget(1.0, 1.5, 0.5).plus(0.75) == Budget(1.75, 1.5, 0.0)
    assert Budget.from_payload({"spent_usd": 1, "limit_usd": None}) == Budget(1.0)
    assert Budget.from_payload({"cost": 1}) is None


def test_an_agent_with_a_five_cent_cap_runs_out_on_the_gateway(
    gateway: type[_BudgetGateway],
) -> None:
    agent = _agent()
    costs = []
    with pytest.raises(BudgetExhausted) as refused:
        for _ in range(10):
            completion = _hi(agent)
            costs.append(completion.cost_usd)
            assert completion.budget is not None and completion.budget.limit_usd == 0.05
    assert costs == [COST] * 3
    assert refused.value.budget is not None and refused.value.budget.exhausted
    assert refused.value.status_code == 402
    reported = agent.budget()
    assert reported is not None and reported.spent_usd == pytest.approx(0.06)


def test_a_sub_agents_spend_counts_toward_its_parents_cap(
    gateway: type[_BudgetGateway],
) -> None:
    parent = _agent()
    sub = parent.child("researcher")
    assert sub._key == "sk-child-1"
    _hi(sub)
    _hi(sub)
    _hi(parent)
    with pytest.raises(BudgetExhausted):
        _hi(parent)
    with pytest.raises(BudgetExhausted):
        _hi(sub)
    reported = parent.budget()
    assert reported is not None and reported.spent_usd == pytest.approx(0.06)


def test_offline_the_budget_counts_catalog_prices(monkeypatch: pytest.MonkeyPatch) -> None:
    priced = catalog_cost("openai/gpt-5.6-luna", {"prompt_tokens": 1000, "completion_tokens": 0})
    assert priced is not None and priced > 0
    monkeypatch.setenv(
        budget.BUDGET_PRICES_VARIABLE, json.dumps({"prompt": 0.001, "completion": 0.002})
    )
    assert budget.call_cost({"usage": {"prompt_tokens": 10, "completion_tokens": 5}}, "x") == (
        pytest.approx(0.02)
    )
    assert budget.call_cost({"usage": {"cost": 0.5}}, "x") == 0.5


def test_offline_an_agent_stops_at_its_local_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(budget.BUDGET_LIMIT_VARIABLE, "0.05")
    monkeypatch.setenv(budget.BUDGET_SPENT_VARIABLE, "0.01")
    monkeypatch.setenv(
        budget.BUDGET_PRICES_VARIABLE, json.dumps({"prompt": 0.001, "completion": 0.002})
    )
    reply = {
        "choices": [{"message": {"role": "assistant", "content": "ok"}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }
    monkeypatch.setattr("plural.harness.interface._gateway_request", lambda *_a, **_k: reply)
    agent = _agent()
    first = _hi(agent)
    assert first.cost_usd == pytest.approx(0.02)
    assert first.budget == Budget(pytest.approx(0.03), 0.05, pytest.approx(0.02))  # type: ignore[arg-type]
    sub = agent.child("helper")
    _hi(sub)
    with pytest.raises(BudgetExhausted):
        _hi(agent)
    with pytest.raises(BudgetExhausted):
        _hi(sub)


def test_a_local_childs_spend_counts_upward() -> None:
    parent = LocalBudget(1.0)
    child = parent.child(0.5)
    child.charge(0.4)
    assert child.snapshot() == Budget(0.4, 0.5, pytest.approx(0.1))  # type: ignore[arg-type]
    parent.charge(0.55)
    assert child.snapshot().limit_usd == 1.0
    assert child.snapshot().remaining_usd == pytest.approx(0.05)
    child.charge(0.1)
    with pytest.raises(BudgetExhausted):
        child.check()


def _budgeted(content: str, spent: float, limit: float = 0.05) -> dict[str, Any]:
    response = _call(content)
    response["usage"] = {
        "cost": COST,
        "plural_budget": {
            "spent_usd": spent,
            "limit_usd": limit,
            "remaining_usd": max(limit - spent, 0.0),
        },
    }
    return response


def test_the_native_loop_shows_spend_in_each_observation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = _request(tmp_path)
    request["environment"]["actions"] = [_action(tmp_path, _envelope())]
    calls = iter([_budgeted("act", 0.02), _budgeted("act", 0.04)])

    def model_call(**_kwargs: object) -> tuple[dict[str, object], float]:
        try:
            return next(calls), 0.0
        except StopIteration:
            raise native_runner.BudgetStop("model gateway returned HTTP 402") from None

    monkeypatch.setattr(native_runner, "_model_call", model_call)
    monkeypatch.delenv(budget.BUDGET_LIMIT_VARIABLE, raising=False)

    result, episode, _ = native_runner._run("native.actions.v1", request)

    tools = [item["content"] for item in episode.messages if item.get("role") == "tool"]
    assert tools[0].startswith("Budget: $0.02 of $0.05 used today.\n\n")
    assert tools[1].startswith("Budget: $0.04 of $0.05 used today.\n\n")
    assert result["stop_reason"] == "budget_exhausted"
    assert result["truncated"] is True
    assert result["budget"]["spent_usd"] == pytest.approx(0.04)
    assert "reward" not in tools[0]


def test_the_native_loop_counts_offline_and_stops_before_overspending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = _request(tmp_path, max_turns=10)
    request["environment"]["actions"] = [_action(tmp_path, _envelope())]
    monkeypatch.setenv(budget.BUDGET_LIMIT_VARIABLE, "0.05")
    consumed = 0

    def model_call(**_kwargs: object) -> tuple[dict[str, object], float]:
        nonlocal consumed
        consumed += 1
        response = _call("act")
        response["usage"] = {"cost_usd": COST}
        return response, 0.0

    monkeypatch.setattr(native_runner, "_model_call", model_call)

    result, episode, _ = native_runner._run("native.actions.v1", request)

    assert result["stop_reason"] == "budget_exhausted"
    assert consumed == 3
    tool = next(item for item in episode.messages if item.get("role") == "tool")
    assert tool["content"].startswith("Budget: $0.02 of $0.05 used today.")


def test_no_line_without_a_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    request = _request(tmp_path)
    request["environment"]["actions"] = [_action(tmp_path, _envelope())]
    monkeypatch.delenv(budget.BUDGET_LIMIT_VARIABLE, raising=False)
    responses = iter([_call("act"), _text("done")])
    monkeypatch.setattr(native_runner, "_model_call", lambda **_k: (next(responses), 0.0))

    result, episode, _ = native_runner._run("native.actions.v1", request)

    tool = next(item for item in episode.messages if item.get("role") == "tool")
    assert "Budget:" not in tool["content"]
    assert "budget" not in result


def test_a_402_budget_exhausted_never_waits_for_credits(
    gateway: type[_BudgetGateway], monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway.spent["sk-agent"] = 0.05
    waits: list[float] = []
    monkeypatch.setattr(native_runner.time, "sleep", waits.append)
    with pytest.raises(native_runner.BudgetStop):
        native_runner._model_call(
            model="openai/gpt-5.6-luna", routing={}, messages=[], tools=[], timeout=5
        )
    assert waits == []


def test_a_priced_tool_kit_records_and_charges_its_cost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    script = tmp_path / "kit.py"
    script.write_text(
        "import json, sys\nsys.stdin.read()\nprint(json.dumps({'text': 'quote: 101.2'}))\n",
        encoding="utf-8",
    )
    request = _request(tmp_path)
    request["agent"]["toolkits"] = [
        {"name": "quotes", "command": ["python", str(script)], "cost_usd": 0.01}
    ]
    request["environment"]["actions"] = [_action(tmp_path, _envelope())]
    monkeypatch.setenv(budget.BUDGET_LIMIT_VARIABLE, "1")
    responses = iter([_call("quotes"), _text("done")])
    monkeypatch.setattr(native_runner, "_model_call", lambda **_k: (next(responses), 0.0))

    result, episode, _ = native_runner._run("native.actions.v1", request)

    assert result["tool_cost_usd"] == pytest.approx(0.01)
    tool = next(item for item in episode.messages if item.get("role") == "tool")
    assert tool["content"].startswith("Budget: $0.01 of $1.00 used today.")
    kit = native_runner._Toolkits(request["agent"]["toolkits"], request["environment"])
    outcome = kit.dispatch(_call("quotes")["choices"][0]["message"]["tool_calls"][0], 1e12, 1)
    assert outcome.cost_usd == 0.01


def test_budget_exhausted_is_a_stop_reason_and_never_the_agents_failure() -> None:
    assert "budget_exhausted" in STOP_REASONS
    stopped = AttemptEvidence(
        task="t", status="failed", error_code="harness_failed", stop_reason="budget_exhausted"
    )
    assert classify_attempt(stopped.model_copy(update={"error_code": None})) == (
        "infrastructure_error"
    )
    assert native_runner.BUDGET_LIMIT_VARIABLE == budget.BUDGET_LIMIT_VARIABLE
    assert native_runner.BUDGET_SPENT_VARIABLE == budget.BUDGET_SPENT_VARIABLE
    assert native_runner.BUDGET_PRICES_VARIABLE == budget.BUDGET_PRICES_VARIABLE
    assert native_runner.BUDGET_EXHAUSTED == budget.BUDGET_EXHAUSTED


def test_a_class_harness_out_of_budget_ends_cleanly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = tmp_path / "spender.py"
    module.write_text(
        "from plural import Harness\n"
        "from plural.budget import BudgetExhausted\n\n"
        "class Spender(Harness):\n"
        "    name = 'spender'\n"
        "    version = '1.0.0'\n\n"
        "    def run(self, task, agent, environment):\n"
        "        raise BudgetExhausted('Budget exhausted')\n",
        encoding="utf-8",
    )
    execution = tmp_path / "execution"
    execution.mkdir()
    monkeypatch.chdir(execution)
    request = {
        "task": {"task_id": "t", "instructions": "x"},
        "agent": {"name": "a", "model": "openai/gpt-5.6-luna"},
        "environment": {"name": "e", "workspace": str(tmp_path)},
    }
    monkeypatch.setattr(class_runner.sys, "stdin", io.StringIO(json.dumps(request) + "\n"))

    class_runner.main([f"{module}:Spender"])

    result = json.loads((execution / "result.json").read_text(encoding="utf-8"))
    assert result["stop_reason"] == "budget_exhausted"
    assert result["truncated"] is True
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["status"] == "succeeded"
