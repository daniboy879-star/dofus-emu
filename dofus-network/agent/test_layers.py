"""Layering contract: permanent verification/legality vs. heuristic decision layer.

The harness splits in two:

PERMANENT (verification + legality; nothing here may depend on the decision
layer, so it stays usable to audit any model):

* ``agent.schema``            tool schemas / protocol contract
* ``agent.predicates``        hard legality mask (no soft ranking inside)
* ``agent.verifier``          ground-truth transition verification + labels
* ``agent.measured_logger``   measured trajectory logging
* ``agent.feature_schema``    stable feature order / hash contract

DECISION (gradually retireable; depends on the permanent layer, never the
reverse):

* ``agent.policy_loop``           ranker scoring + conformal + fallback
* ``agent.state_seeker``          heuristic steering + livelock breaker
* ``agent.relational_features``   hand-crafted relational flags
* ``agent.symbolic_planner``      heuristic candidate generation
* ``agent.ranker_loader``         learned artifact loading
* ``agent.conformal``             automatic confidence gating

Nothing is deleted from the decision layer until an ablation on held-out
measured data shows the learned policy matches or beats it (see
``tools/ranker_ablation.py``); these tests only pin the *boundary*.
"""
import ast
from pathlib import Path

from agent.predicates import mask_candidates

AGENT_DIR = Path(__file__).resolve().parent

PERMANENT = (
    "schema",
    "predicates",
    "verifier",
    "measured_logger",
    "feature_schema",
)

DECISION = (
    "policy_loop",
    "state_seeker",
    "relational_features",
    "symbolic_planner",
    "ranker_loader",
    "conformal",
    "autopilot",
    "planner",
)


def _agent_imports(module: str) -> set[str]:
    """Return agent.* submodule names imported by dofus-network/agent/<module>.py."""
    tree = ast.parse((AGENT_DIR / f"{module}.py").read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("agent."):
                    imported.add(alias.name.split(".")[1])
                elif alias.name == "agent":
                    imported.add("<package>")
        elif isinstance(node, ast.ImportFrom):
            if node.module == "agent":
                imported.update(alias.name for alias in node.names)
            elif node.module and node.module.startswith("agent."):
                imported.add(node.module.split(".")[1])
    return imported


def test_permanent_layer_does_not_import_decision_layer():
    for module in PERMANENT:
        bad = _agent_imports(module) & set(DECISION)
        assert not bad, f"permanent module agent.{module} imports decision modules {sorted(bad)}"


def test_legality_layer_emits_no_soft_ranking_score():
    """mask-only baseline scoring belongs to the decision layer, not predicates."""
    candidates = [
        {"tool": "state.snapshot", "args": {}},
        {"tool": "nav.goto", "args": {"map_id": 1}},
    ]
    legal, annotated = mask_candidates(candidates, {})
    for entry in annotated + legal:
        assert "mask_only_score" not in entry
        assert {"is_legal", "blocked", "pre_vector"} <= set(entry)


def test_mask_only_baseline_moved_to_decision_layer():
    """Same formula, now computed by policy_loop from pre_vector + blocked."""
    import agent.policy_loop as policy_loop

    score = policy_loop._mask_only_score(
        {"pre_vector": {"a": True, "b": False, "c": True}, "blocked": "b"}
    )
    assert score == 2 / 3
    assert policy_loop._mask_only_score({"pre_vector": {}, "blocked": None}) == 1.0
    assert policy_loop._mask_only_score({"pre_vector": {}, "blocked": "x"}) == 0.0
