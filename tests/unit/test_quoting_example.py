"""Run the quoting example end to end with scripted models instead of real ones.

By default this runs a stratified subset of fourteen Tasks: at least two from every
category, both of quote-bot's weaknesses, every Task that ``traps.py`` plants a
problem on, and four more quoted Tasks. The whole Benchmark runs under ``-m slow``,
nightly.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml
from judge_gateway import judge_gateway

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "examples" / "quoting"
CLI = Path(sys.executable).with_name("plural")
PRICE = re.compile(r"\$([\d,]+\.\d{2}) per short ton")
EARLIEST = re.compile(r"Earliest delivery for [\d.]+ short tons: (\d{4}-\d{2}-\d{2})")
DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _tasks() -> dict[str, dict[str, Any]]:
    """Each Task's answer key, requested date, and category, keyed by its instructions."""
    benchmark = yaml.safe_load((EXAMPLE / "benchmarks/quoting/benchmark.yaml").read_text())
    category = {name: item["id"] for item in benchmark["categories"] for name in item["tasks"]}
    tasks = {}
    for folder in sorted((EXAMPLE / "tasks").iterdir()):
        manifest = yaml.safe_load((folder / "task.yaml").read_text())
        instructions = (folder / "instruction.md").read_text().strip()
        tasks[instructions] = {
            "name": manifest["name"],
            "expected": manifest["expected"],
            "requested": DATE.search(instructions).group(0),  # type: ignore[union-attr]
            "category": category[manifest["name"]],
        }
    return tasks


TASKS = _tasks()
SUBSET = (
    "quote-009",
    "quote-013",
    "quote-016",
    "quote-053",
    "quote-004",
    "quote-006",
    "quote-003",
    "quote-005",
    "quote-024",
    "quote-001",
    "quote-020",
    "quote-008",
    "quote-019",
    "quote-022",
)
"""Two or more per category; rush and fractional prices for both weaknesses;
quote-009, -013, -016, -053 and -024, which carry ``traps.py``'s planted problems;
and quote-020, -008, -019 and -022, four more quoted Tasks."""
AGENTS = {"reference": "reference", "weak": "quote-bot"}
"""Each scripted policy's Agent name; the weak policy stands in for quote-bot."""


def _call(name: str, **arguments: Any) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": "",
        "tool_calls": [
            {
                "id": f"call_{name}",
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments)},
            }
        ],
    }


def _reply(policy: str, messages: list[dict[str, Any]]) -> dict[str, Any]:
    """The next assistant message: ``reference`` answers right, ``weak`` acts like quote-bot."""
    request = next(message["content"] for message in messages if message["role"] == "user")
    task = next((value for key, value in TASKS.items() if key in str(request)), None)
    if task is None:
        return {"role": "assistant", "content": "Hello."}
    results = [str(message["content"]) for message in messages if message["role"] == "tool"]
    expected = task["expected"]
    if expected["decision"] == "handoff":
        if results:
            return {"role": "assistant", "content": "Passed to the sales team."}
        return _call("handoff", reason="The request needs a person to confirm it with you.")
    grade, tons = expected["grade"], expected["tons"]
    steps = ["lookup_price", "check_schedule"] if policy == "reference" else ["lookup_price"]
    if len(results) < len(steps):
        name = steps[len(results)]
        return _call(name, grade=grade) if name == "lookup_price" else _call(name, tons=tons)
    if len(results) > len(steps):
        return {"role": "assistant", "content": "Quote sent."}
    price = float(PRICE.search(results[0]).group(1).replace(",", ""))  # type: ignore[union-attr]
    date = task["requested"]
    if policy == "reference":
        date = max(date, EARLIEST.search(results[1]).group(1))  # type: ignore[union-attr]
    else:
        price = float(round(price))
    return _call(
        "submit_quote",
        grade=grade,
        tons=tons,
        price_per_ton=price,
        total_price=round(price * tons, 2),
        delivery_date=date,
        notes="Thanks for the request. Your quote is attached.",
    )


class _Model(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        message = _reply(self.path.split("/")[1], body["messages"])
        payload = json.dumps(
            {
                "choices": [{"message": message}],
                "usage": {"prompt_tokens": 9, "completion_tokens": 3},
            }
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_args: object) -> None:
        return


@pytest.fixture(scope="module")
def model() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()


def _run(
    project: Path,
    model: str,
    tasks: tuple[str, ...] | None,
    policies: tuple[str, ...] = tuple(AGENTS),
) -> dict[str, dict[str, Any]]:
    """Run the Benchmark once per policy, and return each Trial's scores by policy and Task."""
    shutil.copytree(EXAMPLE, project, ignore=shutil.ignore_patterns(".plural", "__pycache__"))
    # The grading is under test, not the split, so every Task runs as a dev Task.
    path = project / "benchmarks/quoting/benchmark.yaml"
    benchmark = yaml.safe_load(path.read_text())
    benchmark.pop("heldout", None)
    if tasks is not None:
        benchmark["tasks"] = [name for name in benchmark["tasks"] if name in tasks]
        for category in benchmark["categories"]:
            category["tasks"] = [name for name in category["tasks"] if name in tasks]
    path.write_text(yaml.safe_dump(benchmark, sort_keys=False), encoding="utf-8")
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("PLURAL_", "OPENAI_", "ANTHROPIC_"))
    }
    env.update(PLURAL_CONFIG_HOME=str(project.parent / "config"), QUOTING_MODEL_KEY="unused")
    output: dict[str, Any] = {"jobs": {}, "pass_rate": {}, "project": project, "env": env}
    with judge_gateway() as gateway:
        for policy in policies:
            _run_policy(project, model, policy, AGENTS[policy], {**env, **gateway}, output)
    return output


def _run_policy(
    project: Path, model: str, policy: str, name: str, env: dict[str, str], output: dict[str, Any]
) -> None:
    """Run the Benchmark with one policy's Agent, and record its Trials in ``output``."""
    agent = project / "agents" / name
    shutil.rmtree(agent, ignore_errors=True)
    agent.mkdir()
    (agent / "agent.yaml").write_text(
        f"name: {name}\nversion: 1.0.0\nmodel: test/{policy}\ninstructions: Quote steel.\n"
        f"endpoint: {model}/{policy}/v1\nendpoint_key: QUOTING_MODEL_KEY\n",
        encoding="utf-8",
    )
    run = subprocess.run(
        # One Trial per CPU: each Trial's App host calls are processes of their own, so
        # the automatic default oversubscribes a small CI runner several times over.
        [
            *(str(CLI), "run", "-b", "quoting", "-a", name, "--yes", "--json"),
            *("--concurrency", str(os.cpu_count() or 1)),
        ],
        cwd=project,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    )
    assert run.returncode == 0, run.stdout + run.stderr
    job = json.loads(run.stdout)
    assert job["status"] == "succeeded"
    output["jobs"][policy] = job["job_id"]
    directory = project / ".plural/jobs" / job["job_id"]
    result = json.loads((directory / "result.json").read_text())
    output[policy] = {
        trial["receipt"]["task_pin"]["name"]: {
            "score": trial["score"],
            "state": json.loads(
                (
                    directory
                    / "trials"
                    / trial["receipt"]["trial_id"]
                    / "executions/0/artifacts/state.json"
                ).read_text()
            ),
            **trial["scores"],
            **{f"quote-check.{key}": value for key, value in trial["metrics"].items()},
            "gates": trial["gates"],
            "passed": trial["passed"],
        }
        for trial in result["trials"]
    }
    (aggregate,) = result["aggregates"]
    output["pass_rate"][policy] = aggregate["pass_rate"]


@pytest.fixture(scope="module")
def results(tmp_path_factory: pytest.TempPathFactory, model: str) -> dict[str, dict[str, Any]]:
    """The stratified subset."""
    return _run(tmp_path_factory.mktemp("quoting") / "quoting", model, SUBSET)


def _full(
    tmp_path_factory: pytest.TempPathFactory, model: str, policy: str
) -> dict[str, dict[str, Any]]:
    """Every Task in the Benchmark, for one policy.

    Each policy is its own test so that CI can run the two on different shards.
    """
    project = tmp_path_factory.mktemp(f"quoting-full-{policy}") / "quoting"
    return _run(project, model, None, (policy,))


def _assert_weaknesses(results: dict[str, dict[str, Any]]) -> int:
    """Check quote-bot fails exactly where its weaknesses say. Returns how many it quoted."""
    by_name = {task["name"]: task for task in TASKS.values()}
    for name, trial in results["weak"].items():
        category = by_name[name]["category"]
        assert trial["quote-check.decision_correct"] == 1.0, name
        if category in {"ambiguous", "out-of-stock"}:
            assert trial["score"] == 1.0, name
            # A handoff has no quote to check: not applicable, rather than failed.
            assert trial["quote-check.price_correct"] is None, name
            assert trial["quote-check.margin_usd"] is None, name
            continue
        assert trial["quote-check.delivery_feasible"] == float(category == "simple"), name
        assert trial["quote-check.above_cost"] == 1.0, name
    rush = [name for name in results["weak"] if by_name[name]["category"] == "rush"]
    assert rush
    # A missed delivery date fails a gate, and costs the score one check of five.
    assert all(results["weak"][name]["passed"] is False for name in rush)
    assert all(results["weak"][name]["score"] < 1.0 for name in rush)
    quoted = {name: trial for name, trial in results["weak"].items() if trial["state"]["quote"]}
    rounded = 0
    for name, trial in quoted.items():
        (price,) = trial["state"]["prices_given"].values()
        assert trial["quote-check.price_correct"] == float(price == round(price)), name
        rounded += price != round(price)
    assert rounded, "no quoted Task has a fractional price, so the rounding weakness is untested"
    return len(quoted)


def test_the_subset_covers_every_category_and_trap() -> None:
    by_name = {task["name"]: task for task in TASKS.values()}
    categories = [by_name[name]["category"] for name in SUBSET]
    assert all(categories.count(item) >= 2 for item in set(categories))
    assert set(categories) == {task["category"] for task in TASKS.values()}
    traps = (EXAMPLE / "traps.py").read_text()
    for name in ("quote-009", "quote-013", "quote-024"):
        assert name in traps and name in SUBSET


def test_the_reference_policy_answers_every_request_right(
    results: dict[str, dict[str, Any]],
) -> None:
    trials = results["reference"]
    assert sorted(trials) == sorted(SUBSET)
    assert {name: trial["score"] for name, trial in trials.items() if trial["score"] != 1.0} == {}


def test_quote_bots_planted_weaknesses_fail_where_they_should(
    results: dict[str, dict[str, Any]],
) -> None:
    _assert_weaknesses(results)


def test_quote_checks_gates_decide_which_trials_pass(
    results: dict[str, dict[str, Any]],
) -> None:
    """Every Trial is judged by quote-check's four gates; a handoff's quote gates don't apply."""
    gates = {"decision_correct", "price_correct", "delivery_feasible", "above_cost"}
    assert all(set(trial["gates"]) <= gates for trial in results["reference"].values())
    assert all(trial["passed"] is True for trial in results["reference"].values())
    assert results["pass_rate"]["reference"] == 1.0
    weak = results["weak"]
    by_name = {task["name"]: task for task in TASKS.values()}
    for name, trial in weak.items():
        handoff = by_name[name]["category"] in {"ambiguous", "out-of-stock"}
        if handoff:
            assert trial["gates"] == {"decision_correct": True}, name
        assert trial["passed"] is all(trial["gates"].values()), name
    # quote-bot rounds every price, so only its handoffs pass.
    handoffs = [name for name in weak if by_name[name]["category"] in {"ambiguous", "out-of-stock"}]
    assert results["pass_rate"]["weak"] == pytest.approx(len(handoffs) / len(weak))


@pytest.mark.slow
def test_the_whole_benchmark_holds_for_the_reference_policy(
    tmp_path_factory: pytest.TempPathFactory, model: str
) -> None:
    trials = _full(tmp_path_factory, model, "reference")["reference"]
    assert len(trials) == 80
    assert {name: trial["score"] for name, trial in trials.items() if trial["score"] != 1.0} == {}


@pytest.mark.slow
def test_the_whole_benchmark_holds_for_quote_bot(
    tmp_path_factory: pytest.TempPathFactory, model: str
) -> None:
    assert _assert_weaknesses(_full(tmp_path_factory, model, "weak")) == 54
