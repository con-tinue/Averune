"""Architecture budget tests for runtime module boundaries."""

from pathlib import Path


def test_core_modules_stay_below_entropy_budget():
    root = Path(__file__).resolve().parents[1]
    budgets = {
        "averune/core/runtime.py": 950,
        "averune/core/before_final_hooks.py": 140,
        "averune/core/evidence_summaries.py": 90,
        "averune/core/final_readiness.py": 120,
        "averune/core/final_readiness_artifacts.py": 160,
        "averune/core/final_readiness_context.py": 60,
        "averune/core/final_readiness_reasons.py": 60,
        "averune/core/final_readiness_tools.py": 100,
        "averune/core/governance.py": 80,
        "averune/core/runtime_events.py": 90,
        "averune/core/runtime_consumers.py": 90,
        "averune/core/artifacts.py": 130,
        "averune/core/task_state.py": 140,
        "averune/core/todo_ledger.py": 120,
        "averune/core/worker_manager.py": 220,
        "averune/core/context_manager.py": 420,
        "averune/core/context_budget_summary.py": 130,
        "averune/core/context_handoff.py": 240,
        "averune/core/context_orchestrator.py": 210,
        "averune/core/context_pressure.py": 140,
        "averune/core/context_report.py": 140,
        "averune/core/context_retention.py": 90,
        "averune/core/context_replacements.py": 160,
        "averune/core/context_sections.py": 170,
        "averune/core/context_usage.py": 130,
        "averune/core/compact.py": 250,
        "averune/core/compact_summary.py": 130,
        "averune/core/completion_governance.py": 240,
        "averune/core/engine.py": 470,
        "averune/core/model_errors.py": 100,
        "averune/core/model_router.py": 40,
        "averune/core/permissions.py": 140,
        "averune/core/tool_policy.py": 90,
        "averune/core/plan_mode.py": 140,
        "averune/core/tool_executor.py": 181,
        "averune/core/tool_profiles.py": 80,
        "averune/core/tool_result_artifacts.py": 60,
        "averune/core/turn_transitions.py": 90,
        "averune/core/verification.py": 80,
        "averune/core/turn_history.py": 280,
        "averune/core/media_history.py": 20,
        "averune/features/skills.py": 220,
        "averune/features/skills_bundled.py": 120,
        "averune/features/skills_runtime.py": 140,
        "averune/tools/registry.py": 360,
        "averune/tools/todos.py": 80,
        "averune/tools/agents.py": 90,
    }

    for relative_path, max_lines in budgets.items():
        line_count = len((root / relative_path).read_text(encoding="utf-8").splitlines())
        assert line_count <= max_lines, f"{relative_path} has {line_count} lines, budget is {max_lines}"
