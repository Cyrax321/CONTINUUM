"""Tests for the OpenAI Agents SDK adapter.

Tests verify the adapter without requiring openai-agents to be installed,
using mocks where necessary. When the SDK IS available, integration-style
tests exercise the actual tool wrapping and hooks.
"""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import MagicMock

import pytest

from continuum.adapters import GenericAgentAdapter
from continuum.adapters.openai import openai_agents_available
from continuum.environment import StaticProvider, capture
from continuum.models import (
    Goal,
    Progress,
    RecoveryMode,
    SemanticState,
)
from continuum.storage import SQLiteStorage


@pytest.fixture
def store() -> SQLiteStorage:
    return SQLiteStorage(":memory:")


def _module_state(module: Any) -> dict[str, Any]:
    """Snapshot a module namespace so a reload can be undone.

    ``importlib.reload`` re-executes a module into the same object but binds
    fresh class objects. Anything that took the class earlier keeps the old
    one: ``continuum.adapters`` caches the lazy export, and a test module that
    did ``from continuum.adapters import OpenAIAgentAdapter`` holds its own
    binding. The registry resolves the class when it is called, so after a
    reload it returns the new class while those holders still have the old one
    and an identity assertion sees two different objects with the same name.
    Restoring the namespace puts the original bindings back, so a reload test
    cannot leak a new class identity into the rest of the run.
    """
    return {name: value for name, value in vars(module).items() if not name.startswith("__")}


def _restore_module_state(module: Any, saved: dict[str, Any]) -> None:
    """Restore a namespace taken by :func:`_module_state`.

    Names the reload introduced are dropped; the saved ones are rebound, so the
    module object at ``sys.modules`` keeps its original class identities.
    """
    namespace = vars(module)
    for name in [key for key in namespace if not key.startswith("__")]:
        del namespace[name]
    namespace.update(saved)


# --------------------------------------------------------------------------- #
# Tests that work WITHOUT openai-agents installed
# --------------------------------------------------------------------------- #


class TestOpenAIImport:
    def test_module_imports_without_openai_agents(self) -> None:
        """The adapter module should import even without openai-agents."""
        import continuum.adapters.openai as oa

        assert hasattr(oa, "OpenAIAgentAdapter")
        assert hasattr(oa, "openai_agents_available")
        assert hasattr(oa, "ContinuumContext")

    def test_openai_agents_available_flag_is_bool(self) -> None:
        import continuum.adapters.openai as oa

        assert isinstance(oa.openai_agents_available, bool)

    def test_reload_without_openai_agents_sets_flag_and_raises(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Masking ``agents`` during reload exercises the no-SDK fallback."""
        import builtins
        import importlib
        import sys

        import continuum.adapters.openai as oa
        from continuum.adapters.registry import get_adapter

        original_class = oa.OpenAIAgentAdapter
        real_import = builtins.__import__

        def fake_import(name: str, *args: Any, **kwargs: Any) -> Any:
            if name == "agents" or name.startswith("agents."):
                raise ImportError(f"No module named {name!r}")
            return real_import(name, *args, **kwargs)

        saved_modules = {
            k: v for k, v in sys.modules.items() if k == "agents" or k.startswith("agents.")
        }
        saved_state = _module_state(oa)
        try:
            for k in list(saved_modules):
                monkeypatch.delitem(sys.modules, k, raising=False)
            monkeypatch.setattr(builtins, "__import__", fake_import)

            reloaded = importlib.reload(oa)
            assert reloaded.openai_agents_available is False
            with pytest.raises(ImportError, match=r"pip install continuum-agent\[openai\]"):
                reloaded._ensure_openai_agents()
        finally:
            monkeypatch.undo()
            sys.modules.update(saved_modules)
            _restore_module_state(oa, saved_state)

        assert oa.OpenAIAgentAdapter is original_class
        assert get_adapter("openai") is original_class


class TestEnsureOpenAIAgents:
    def test_ensure_raises_when_not_installed(self) -> None:
        """_ensure_openai_agents raises ImportError with helpful message."""
        import continuum.adapters.openai as oa

        if oa.openai_agents_available:
            pytest.skip("openai-agents is installed; cannot test missing-dep path")

        with pytest.raises(ImportError, match="pip install continuum-agent"):
            oa._ensure_openai_agents()


class TestFormatAnnotation:
    """``_format_annotation`` renders source text for an ``exec``-built wrapper (#1748).

    The wrapper's source carries the real annotations because the OpenAI Agents
    SDK derives the tool's JSON schema from them: typing every parameter
    ``Any`` drops the real types, and the SDK then emits a schema with no
    ``type`` key, which strict validators (OpenRouter) reject. Both branches
    are pure -- no SDK import is touched at call time, which is exactly why
    they can be tested without it installed.
    """

    def test_an_empty_annotation_reads_as_any(self) -> None:
        """``inspect.Parameter.empty`` is the "no annotation" sentinel.

        This is the branch that keeps a parameter untyped from landing in the
        generated source, and the one return statement with no direct test
        before (#1748).
        """
        import inspect

        from continuum.adapters.openai import _format_annotation

        assert _format_annotation(inspect.Parameter.empty) == "Any"

    def test_a_str_annotation_renders_as_source(self) -> None:
        """The rendered text must be what source code would say, not a repr."""
        from continuum.adapters.openai import _format_annotation

        assert _format_annotation(str) == "str"
        assert _format_annotation(int) == "int"

    def test_a_generic_annotation_renders_its_parameters(self) -> None:
        """A subscripted generic must keep its argument in the rendered text."""
        import sys
        from typing import Optional

        from continuum.adapters.openai import _format_annotation

        # Python 3.14 renders Optional[str] in PEP 604 form.
        expected = "str | None" if sys.version_info >= (3, 14) else "Optional[str]"
        assert _format_annotation(Optional[str]) == expected  # noqa: UP045

    def test_a_list_annotation_renders_the_inner_type(self) -> None:
        """``typing.List`` renders as written, not as the modern builtin."""
        from typing import List  # noqa: UP035

        from continuum.adapters.openai import _format_annotation

        assert _format_annotation(List[str]) == "List[str]"  # noqa: UP035, UP006


class TestContinuumContext:
    def test_to_semantic_state_minimal(self) -> None:
        from continuum.adapters.openai import ContinuumContext

        ctx = ContinuumContext(continuum_run_id="run_1")
        state = ctx.to_semantic_state()
        assert state.run_id == "run_1"
        assert state.goal.description == ""

    def test_to_semantic_state_with_goal(self) -> None:
        from continuum.adapters.openai import ContinuumContext

        ctx = ContinuumContext(continuum_run_id="run_2", goal="Process data")
        state = ctx.to_semantic_state()
        assert state.goal.description == "Process data"
        assert state.progress.completed == 0

    def test_to_semantic_state_with_metadata(self) -> None:
        from continuum.adapters.openai import ContinuumContext

        ctx = ContinuumContext(
            continuum_run_id="run_3",
            metadata={"completed_count": 50},
        )
        state = ctx.to_semantic_state()
        assert state.run_id == "run_3"


class TestExtractRunId:
    def test_extract_from_continuum_context(self) -> None:
        from continuum.adapters.openai import ContinuumContext, _extract_run_id

        ctx = ContinuumContext(continuum_run_id="run_direct")
        result = _extract_run_id(ctx)
        assert result == "run_direct"

    def test_extract_from_wrapper_with_context(self) -> None:
        from continuum.adapters.openai import ContinuumContext, _extract_run_id

        inner = ContinuumContext(continuum_run_id="run_wrapped")
        wrapper = MagicMock()
        wrapper.context = inner
        result = _extract_run_id(wrapper)
        assert result == "run_wrapped"

    def test_extract_none_from_empty_wrapper(self) -> None:
        from continuum.adapters.openai import _extract_run_id

        wrapper = MagicMock()
        wrapper.context = "not_a_continuum_context"
        result = _extract_run_id(wrapper)
        assert result is None

    def test_extract_none_from_none(self) -> None:
        from continuum.adapters.openai import _extract_run_id

        result = _extract_run_id(None)
        assert result is None

    def test_a_wrapper_without_a_context_attribute_gives_no_run_id(self) -> None:
        """An unrelated object matches neither the ``isinstance`` nor the duck-type branch.

        ``_extract_continuum_context`` answers ``None`` rather than raising for
        a context it does not recognise, because hooks run for every agent
        state change: an unrelated context type is not an error so much as a
        run that is not ours (#1748).
        """
        from continuum.adapters.openai import _extract_run_id

        assert _extract_run_id(object()) is None


class TestExtractRunIdFromToolContext:
    def test_from_tool_input_dict(self) -> None:
        from continuum.adapters.openai import _extract_run_id_from_tool_context

        ctx = MagicMock()
        ctx.tool_input = {"continuum_run_id": "run_from_input", "x": 42}
        result = _extract_run_id_from_tool_context(ctx)
        assert result == "run_from_input"

    def test_falls_back_to_agent_context(self) -> None:
        from continuum.adapters.openai import ContinuumContext, _extract_run_id_from_tool_context

        inner_ctx = ContinuumContext(continuum_run_id="run_fallback")
        ctx = MagicMock()
        ctx.tool_input = None
        ctx.context = inner_ctx
        result = _extract_run_id_from_tool_context(ctx)
        assert result == "run_fallback"

    def test_a_none_context_gives_no_run_id(self) -> None:
        """The absent-context guard, before ``tool_input`` is ever consulted (#1748)."""
        from continuum.adapters.openai import _extract_run_id_from_tool_context

        assert _extract_run_id_from_tool_context(None) is None

    def test_a_falsy_run_id_in_tool_input_falls_back(self) -> None:
        """An empty id falls through rather than claiming the empty run.

        A falsy value is absence, not a run name: on read it would otherwise
        point the side effect at a run that does not exist (#1748).
        """
        from continuum.adapters.openai import ContinuumContext, _extract_run_id_from_tool_context

        inner_ctx = ContinuumContext(continuum_run_id="run_falsy_parent")
        ctx = MagicMock()
        ctx.tool_input = {"continuum_run_id": ""}
        ctx.context = inner_ctx
        result = _extract_run_id_from_tool_context(ctx)
        assert result == "run_falsy_parent"

    def test_a_non_dict_tool_input_falls_back(self) -> None:
        """``tool_input`` is only read when it is actually a dict."""
        from continuum.adapters.openai import ContinuumContext, _extract_run_id_from_tool_context

        inner_ctx = ContinuumContext(continuum_run_id="run_nondict_parent")
        ctx = MagicMock()
        ctx.tool_input = "raw payload"
        ctx.context = inner_ctx
        result = _extract_run_id_from_tool_context(ctx)
        assert result == "run_nondict_parent"


class TestAdapterConstruction:
    def test_construction_raises_without_openai_agents(self, store: SQLiteStorage) -> None:
        """OpenAIAgentAdapter constructor requires openai-agents."""
        import continuum.adapters.openai as oa

        if oa.openai_agents_available:
            pytest.skip("openai-agents is installed")

        with pytest.raises(ImportError, match="pip install continuum-agent"):
            oa.OpenAIAgentAdapter(store)


# --------------------------------------------------------------------------- #
# Tests that mock openai-agents so we can exercise the adapter logic
# --------------------------------------------------------------------------- #


class TestWithMockedOpenAIAgents:
    """Tests that mock openai-agents availability to exercise adapter logic."""

    @pytest.fixture
    def adapter(self, store: SQLiteStorage) -> Any:
        """Create an OpenAIAgentAdapter with openai-agents mocked as available."""
        import sys
        import types

        import continuum.adapters.openai as oa

        # Mock the agents module so `from agents import RunHooks` works
        mock_agents = types.ModuleType("agents")
        mock_run_hooks = type("RunHooks", (), {})
        mock_agents.RunHooks = mock_run_hooks
        sys.modules["agents"] = mock_agents

        original = oa.openai_agents_available
        oa.openai_agents_available = True
        try:
            adapter = oa.OpenAIAgentAdapter(store)
            yield adapter
        finally:
            oa.openai_agents_available = original
            sys.modules.pop("agents", None)

    def test_isinstance_generic_adapter(self, adapter: Any) -> None:
        assert isinstance(adapter, GenericAgentAdapter)

    def test_ensure_run_exists_creates_missing_run(
        self, adapter: Any, store: SQLiteStorage
    ) -> None:
        """Regression test for issue #21.

        A fresh OpenAI agent run must be auto-provisioned. ``get_run`` raises
        ``RunNotFound`` for an absent run (it does not return ``None``), so the
        original code never reached its ``create_run`` branch and the first
        contact with a new run failed.
        """
        import types

        from continuum.models import RunStatus
        from continuum.storage import RunNotFound

        with pytest.raises(RunNotFound):
            store.get_run("run_fresh_oa")

        adapter._ensure_run_exists("run_fresh_oa", types.SimpleNamespace(name="my-agent"))

        run = store.get_run("run_fresh_oa")
        assert run.run_id == "run_fresh_oa"
        assert run.status == RunStatus.STARTED

    def test_ensure_run_exists_is_idempotent(self, adapter: Any, store: SQLiteStorage) -> None:
        """An already-existing run is left untouched, with no duplicate create."""
        import types

        from continuum.models import Run

        store.create_run(Run(run_id="run_existing_oa", goal="preexisting"))
        adapter._ensure_run_exists("run_existing_oa", types.SimpleNamespace(name="my-agent"))
        assert store.get_run("run_existing_oa").goal == "preexisting"

    def test_ensure_run_exists_does_not_duplicate_run_started_after_compaction(
        self, adapter: Any, store: SQLiteStorage
    ) -> None:
        """_ensure_run_exists must not append duplicate RUN_STARTED or wipe constraints after compaction (#1453)."""
        import types

        from continuum.events import EventType
        from continuum.models import Origin, Run
        from continuum.state.semantic import project

        run_id = "oa_compact_1"
        store.create_run(Run(run_id=run_id, goal="ship release"))
        store.append_event(
            run_id,
            EventType.RUN_STARTED,
            {"goal": "ship release", "constraints": ["no-network", "read-only"], "total": 10},
            source=Origin.HUMAN,
        )
        store.append_event(
            run_id,
            EventType.WORK_ADDED,
            {"task_id": "w1", "description": "prepare artifacts"},
            source=Origin.HUMAN,
        )
        store.compact_run(run_id)

        adapter._ensure_run_exists(run_id, types.SimpleNamespace(name="ship release"))

        events = store.read_all_events(run_id)
        run_started_events = [e for e in events if e.type is EventType.RUN_STARTED]
        assert len(run_started_events) == 1

        state = project(run_id, events)
        assert state.goal.constraints == ["no-network", "read-only"]

    def test_start_run_and_capture_restore(self, adapter: Any) -> None:
        adapter.start_run(goal="OpenAI task", run_id="run_oa_1")

        state = SemanticState(
            run_id="run_oa_1",
            goal=Goal(description="OpenAI task"),
            progress=Progress(total=10, completed=3),
        )
        adapter.capture_state("run_oa_1", state, reason="test checkpoint")

        restored = adapter.restore_state("run_oa_1")
        assert restored.run_id == "run_oa_1"
        assert restored.progress.completed == 3

    def test_create_semantic_state_default(self, adapter: Any) -> None:
        from continuum.adapters.openai import ContinuumContext

        ctx = ContinuumContext(continuum_run_id="run_oa_2", goal="Custom goal")
        state = adapter.create_semantic_state(ctx)
        assert state.run_id == "run_oa_2"
        assert state.goal.description == "Custom goal"

    def test_create_semantic_state_custom_extractor(self, store: SQLiteStorage) -> None:
        import continuum.adapters.openai as oa

        original = oa.openai_agents_available
        oa.openai_agents_available = True
        try:

            def custom_extract(ctx: oa.ContinuumContext) -> SemanticState:
                return SemanticState(
                    run_id=ctx.continuum_run_id,
                    goal=Goal(description=f"Custom: {ctx.goal}"),
                    progress=Progress(completed=99),
                )

            adapter = oa.OpenAIAgentAdapter(store, state_to_semantic=custom_extract)
            ctx = oa.ContinuumContext(continuum_run_id="custom_run", goal="test")
            state = adapter.create_semantic_state(ctx)
            assert state.progress.completed == 99
        finally:
            oa.openai_agents_available = original

    def test_assess_agent_recovery(self, adapter: Any) -> None:
        adapter.start_run(goal="Recovery test", run_id="run_oa_3")

        state = SemanticState(
            run_id="run_oa_3",
            goal=Goal(description="Recovery test"),
        )
        env = capture("run_oa_3", StaticProvider(service="v1"))
        adapter.capture_state("run_oa_3", state, environment=env)

        decision = adapter.assess_agent_recovery("run_oa_3", current_environment=env)
        assert decision.mode is RecoveryMode.RESUME
        assert decision.safe

    def test_intercept_action_deduplicates(self, adapter: Any) -> None:
        adapter.start_run(goal="Action test", run_id="run_oa_4")

        call_count = 0

        def external_call() -> dict:
            nonlocal call_count
            call_count += 1
            return {"tx_id": "abc123"}

        r1 = adapter.intercept_action(
            "run_oa_4",
            "stripe.charge",
            external_call,
            arguments={"amount": 500},
        )
        assert call_count == 1

        r2 = adapter.intercept_action(
            "run_oa_4",
            "stripe.charge",
            external_call,
            arguments={"amount": 500},
        )
        assert call_count == 1
        assert r1 == r2

    def test_create_run_hooks_returns_instance(self, adapter: Any) -> None:
        hooks = adapter.create_run_hooks()
        assert hooks is not None
        assert hasattr(hooks, "on_agent_start")
        assert hasattr(hooks, "on_agent_end")
        assert hasattr(hooks, "on_tool_start")
        assert hasattr(hooks, "on_tool_end")

    def test_create_run_hooks_with_options(self, adapter: Any) -> None:
        tool_start_calls = []
        tool_end_calls = []

        hooks = adapter.create_run_hooks(
            checkpoint_on_agent_end=False,
            checkpoint_on_tool_end=True,
            on_tool_start_fn=lambda ctx, tool: tool_start_calls.append(tool),
            on_tool_end_fn=lambda ctx, tool, result: tool_end_calls.append((tool, result)),
        )

        assert hooks is not None


# --------------------------------------------------------------------------- #
# Tests that require openai-agents to actually be installed
# --------------------------------------------------------------------------- #


@pytest.mark.skipif(
    not openai_agents_available,
    reason="openai-agents not installed",
)
class TestWithRealOpenAIAgents:
    """Integration tests that require openai-agents."""

    def test_adapter_with_real_openai_agents(self, store: SQLiteStorage) -> None:
        from continuum.adapters.openai import OpenAIAgentAdapter

        adapter = OpenAIAgentAdapter(store)
        assert isinstance(adapter, GenericAgentAdapter)

    def test_wrap_function_tool_creates_function_tool(self, store: SQLiteStorage) -> None:
        from agents import FunctionTool

        from continuum.adapters.openai import OpenAIAgentAdapter

        adapter = OpenAIAgentAdapter(store)
        adapter.start_run(goal="Tool test", run_id="run_real_oa_1")

        @adapter.wrap_function_tool("external.api_call")
        def api_call(ctx: Any, endpoint: str) -> dict:
            return {"endpoint": endpoint, "status": "ok"}

        assert isinstance(api_call, FunctionTool)

    def test_wrap_function_tool_preserves_parameters(self, store: SQLiteStorage) -> None:
        """The wrapped tool should expose the original function's parameters."""
        from continuum.adapters.openai import OpenAIAgentAdapter

        adapter = OpenAIAgentAdapter(store)

        @adapter.wrap_function_tool("api.call", name_override="my_api_call")
        def api_call(ctx: Any, endpoint: str, method: str = "GET") -> dict:
            return {"endpoint": endpoint, "method": method}

        schema = api_call.params_json_schema
        assert "endpoint" in schema["properties"]
        assert "method" in schema["properties"]
        assert api_call.name == "my_api_call"
        assert api_call.description == ""

    def test_wrap_function_tool_keeps_param_types_in_schema(self, store: SQLiteStorage) -> None:
        """The generated wrapper must preserve real type annotations, not ``Any``.

        Typing every parameter as ``Any`` (the old behaviour) produced a tool JSON
        schema with no ``type`` key, which strict schema validators such as
        OpenRouter reject. The SDK derives the schema from the first-class type
        hints, so they must survive into the wrapped function.
        """
        from continuum.adapters.openai import OpenAIAgentAdapter

        adapter = OpenAIAgentAdapter(store)

        @adapter.wrap_function_tool("api.call")
        def api_call(ctx: Any, endpoint: str, limit: int = 10) -> dict:
            return {}

        props = api_call.params_json_schema["properties"]
        assert props["endpoint"]["type"] == "string"
        assert props["limit"]["type"] == "integer"

    def test_create_run_hooks_with_real_sdk(self, store: SQLiteStorage) -> None:
        from continuum.adapters.openai import OpenAIAgentAdapter

        adapter = OpenAIAgentAdapter(store)
        hooks = adapter.create_run_hooks()
        assert hooks is not None
        assert hasattr(hooks, "on_agent_start")
        assert hasattr(hooks, "on_agent_end")
        assert hasattr(hooks, "on_tool_start")
        assert hasattr(hooks, "on_tool_end")

    def test_continuum_context_round_trip(self, store: SQLiteStorage) -> None:
        from continuum.adapters.openai import ContinuumContext, OpenAIAgentAdapter

        adapter = OpenAIAgentAdapter(store)
        ctx = ContinuumContext(
            continuum_run_id="run_ctx_1",
            goal="Test round trip",
            metadata={"completed_count": 5},
        )
        state = adapter.create_semantic_state(ctx)
        assert state.run_id == "run_ctx_1"
        assert state.goal.description == "Test round trip"

    def test_wrap_function_tool_explicit_key_deduplicates_across_drift(
        self, store: SQLiteStorage, monkeypatch: Any
    ) -> None:
        """An explicit key collapses repeated calls even when the LLM renders the
        same operation with different argument text between calls.

        The live OpenAI Agents SDK `FunctionTool` invocation path is version
        sensitive, so we stub `function_tool` to return the generated wrapper and
        drive `intercept_action` directly. This tests the forwarding behaviour
        (the relevant change) without depending on SDK internals.
        """
        import agents

        from continuum.adapters.openai import ContinuumContext, OpenAIAgentAdapter

        captured: list[str | None] = []

        def fake_function_tool(
            name_override: str | None = None, description_override: str | None = None
        ):
            def deco(fn: Any) -> Any:
                def wrapper(ctx: Any, endpoint: Any = None, **kw: Any) -> Any:
                    return fn(ctx, endpoint=endpoint, **kw)

                wrapper.__name__ = getattr(fn, "__name__", "wrapper")
                return wrapper

            return deco

        monkeypatch.setattr(agents, "function_tool", fake_function_tool)

        adapter = OpenAIAgentAdapter(store)
        run_id = "run_oa_key"
        adapter.start_run(goal="Tool key test", run_id=run_id)

        def recorder(
            run_id: str,
            action_type: str,
            action_fn: Any,
            *,
            arguments: Any = None,
            volatile: Any = (),
            scoped_to_run: bool = True,
            key: str | None = None,
            **kw: Any,
        ) -> Any:
            captured.append(key)
            return action_fn()

        adapter.intercept_action = recorder  # type: ignore[assignment]

        @adapter.wrap_function_tool("api.call", key="api:endpoint")
        def api_call(ctx: Any, endpoint: str) -> dict:
            return {"endpoint": endpoint}

        ctx = ContinuumContext(continuum_run_id=run_id, goal="k")
        api_call(ctx=ctx, endpoint="A")
        # Drifted argument text, same explicit key: still one ledger claim.
        api_call(ctx=ctx, endpoint="A totally different string")
        assert captured == ["api:endpoint", "api:endpoint"]

    def test_wrap_function_tool_key_fn_derives_key_from_args(
        self, store: SQLiteStorage, monkeypatch: Any
    ) -> None:
        import agents

        from continuum.adapters.openai import ContinuumContext, OpenAIAgentAdapter

        captured: list[str | None] = []

        def fake_function_tool(
            name_override: str | None = None, description_override: str | None = None
        ):
            def deco(fn: Any) -> Any:
                def wrapper(ctx: Any, endpoint: Any = None, **kw: Any) -> Any:
                    return fn(ctx, endpoint=endpoint, **kw)

                wrapper.__name__ = getattr(fn, "__name__", "wrapper")
                return wrapper

            return deco

        monkeypatch.setattr(agents, "function_tool", fake_function_tool)

        adapter = OpenAIAgentAdapter(store)
        run_id = "run_oa_keyfn"
        adapter.start_run(goal="Tool keyfn test", run_id=run_id)

        def recorder(
            run_id: str,
            action_type: str,
            action_fn: Any,
            *,
            arguments: Any = None,
            volatile: Any = (),
            scoped_to_run: bool = True,
            key: str | None = None,
            **kw: Any,
        ) -> Any:
            captured.append(key)
            return action_fn()

        adapter.intercept_action = recorder  # type: ignore[assignment]

        @adapter.wrap_function_tool(
            "api.call",
            key_fn=lambda ctx, endpoint: f"api:{str(endpoint).strip()}",
        )
        def api_call(ctx: Any, endpoint: str) -> dict:
            return {"endpoint": endpoint}

        ctx = ContinuumContext(continuum_run_id=run_id, goal="k")
        api_call(ctx=ctx, endpoint="O-9")
        api_call(ctx=ctx, endpoint="O-9 ")
        assert captured == ["api:O-9", "api:O-9"]

    def test_wrap_function_tool_rejects_both_key_and_key_fn(self, store: SQLiteStorage) -> None:
        from continuum.adapters.openai import OpenAIAgentAdapter

        adapter = OpenAIAgentAdapter(store)

        with pytest.raises(ValueError):

            @adapter.wrap_function_tool("api.call", key="x", key_fn=lambda ctx: "y")
            def api_call(ctx: Any, endpoint: str) -> dict:
                return {}


def test_wrap_function_tool_invocation_binds_args_and_intercepts(
    store: SQLiteStorage,
) -> None:
    """Regression test for issue #37.

    The OpenAI Agents SDK decides whether a tool takes context by inspecting
    ``__signature__``. If the wrapper's signature drops ``ctx``, the SDK invokes
    the tool with ``takes_context=False``, consuming the first real argument as
    ``ctx`` and silently bypassing CONTINUUM's idempotency interception.

    This drives the real ``on_invoke_tool`` path (no ``function_tool`` stub) so
    the SDK actually performs argument binding. The tool must receive a genuine
    ``ToolContext`` and correctly bound arguments, and a repeated identical call
    must be deduplicated by the ledger.
    """
    from agents.tool_context import ToolContext

    from continuum.actions.ledger import ActionLedger
    from continuum.adapters.openai import (
        ContinuumContext,
        OpenAIAgentAdapter,
        openai_agents_available,
    )

    if not openai_agents_available:
        pytest.skip("openai-agents not installed")

    run_id = "run_oa_37"
    adapter = OpenAIAgentAdapter(store)
    adapter.start_run(goal="issue 37", run_id=run_id)
    ledger = ActionLedger(store, run_id=run_id)

    seen_ctx: list[object] = []

    @adapter.wrap_function_tool("external.api_call")
    def api_call(ctx: Any, endpoint: str, method: str = "GET") -> dict:
        seen_ctx.append(ctx)
        return {"endpoint": endpoint, "method": method}

    payload = '{"endpoint": "https://x", "method": "POST"}'

    class FakeTC(ToolContext):
        def __init__(self) -> None:
            # Must go through ToolContext.__init__: newer openai-agents
            # versions (0.22.2+) set internal state there
            # (_function_tool_arguments, _custom_data) that on_invoke_tool
            # reads. Bypassing it with plain attribute assignment breaks
            # with AttributeError surfaced as a tool error string.
            super().__init__(
                context=ContinuumContext(continuum_run_id=run_id, goal="g"),
                tool_name="api_call",
                tool_call_id="fake-call-1",
                tool_arguments=payload,
                tool_input={"continuum_run_id": run_id},
            )

    first = asyncio.run(api_call.on_invoke_tool(FakeTC(), payload))
    second = asyncio.run(api_call.on_invoke_tool(FakeTC(), payload))

    assert first == {"endpoint": "https://x", "method": "POST"}
    assert second == {"endpoint": "https://x", "method": "POST"}
    # ctx must be a real ToolContext, never the endpoint string (the #37 failure).
    assert all(isinstance(c, ToolContext) for c in seen_ctx)
    # Two identical calls must deduplicate to a single ledger entry.
    assert len(ledger.all()) == 1


class TestRunHooksAndSemanticState:
    """Cover ContinuumRunHooks callbacks, _build_semantic_state, and provision/checkpoint paths."""

    def test_run_hooks_lifecycle_callbacks(self, store: SQLiteStorage) -> None:
        from types import SimpleNamespace

        from continuum.adapters.openai import (
            ContinuumContext,
            OpenAIAgentAdapter,
            openai_agents_available,
        )
        from continuum.events import EventType

        if not openai_agents_available:
            pytest.skip("openai-agents not installed")

        adapter = OpenAIAgentAdapter(store)
        started_tools: list[tuple[Any, Any]] = []
        ended_tools: list[tuple[Any, Any, Any]] = []

        hooks = adapter.create_run_hooks(
            checkpoint_on_agent_end=True,
            checkpoint_on_tool_end=True,
            on_tool_start_fn=lambda ctx, tool: started_tools.append((ctx, tool)),
            on_tool_end_fn=lambda ctx, tool, res: ended_tools.append((ctx, tool, res)),
        )

        run_id = "run_hooks_1"
        wrapper = SimpleNamespace(
            context=ContinuumContext(
                continuum_run_id=run_id,
                goal="hook goal",
                metadata={"completed_count": 2},
            )
        )
        agent = SimpleNamespace(name="test-agent")
        tool = SimpleNamespace(name="search")

        asyncio.run(hooks.on_agent_start(wrapper, agent))
        run = store.get_run(run_id)
        assert run.goal == "test-agent"
        events = store.read_events(run_id)
        assert [e.type for e in events] == [EventType.RUN_STARTED]

        asyncio.run(hooks.on_tool_start(wrapper, agent, tool))
        assert started_tools == [(wrapper, tool)]

        asyncio.run(hooks.on_tool_end(wrapper, agent, tool, "tool-result"))
        assert ended_tools == [(wrapper, tool, "tool-result")]
        events = store.read_events(run_id)
        assert events[-1].type == EventType.STATE_CHECKPOINTED

        asyncio.run(hooks.on_agent_end(wrapper, agent, "final-output"))
        events = store.read_events(run_id)
        checkpoint_events = [e for e in events if e.type == EventType.STATE_CHECKPOINTED]
        assert len(checkpoint_events) == 2

    def test_run_hooks_skip_agent_end_checkpoint_when_disabled(self, store: SQLiteStorage) -> None:
        from types import SimpleNamespace

        from continuum.adapters.openai import (
            ContinuumContext,
            OpenAIAgentAdapter,
            openai_agents_available,
        )
        from continuum.events import EventType

        if not openai_agents_available:
            pytest.skip("openai-agents not installed")

        adapter = OpenAIAgentAdapter(store)
        hooks = adapter.create_run_hooks(checkpoint_on_agent_end=False)

        run_id = "run_hooks_no_ckpt"
        wrapper = SimpleNamespace(context=ContinuumContext(continuum_run_id=run_id, goal="g"))
        agent = SimpleNamespace(name="agent")

        asyncio.run(hooks.on_agent_start(wrapper, agent))
        asyncio.run(hooks.on_agent_end(wrapper, agent, "done"))

        events = store.read_events(run_id)
        assert [e.type for e in events] == [EventType.RUN_STARTED]

    def test_build_semantic_state_with_and_without_context(self, store: SQLiteStorage) -> None:
        from types import SimpleNamespace

        from continuum.adapters.openai import ContinuumContext, OpenAIAgentAdapter

        adapter = OpenAIAgentAdapter(store)
        agent = SimpleNamespace(name="fallback-agent-name")

        ctx_wrapper = SimpleNamespace(
            context=ContinuumContext(
                continuum_run_id="run_sem_1",
                goal="explicit context goal",
                metadata={"completed_count": 3},
            )
        )
        state_with_ctx = adapter._build_semantic_state("run_sem_1", ctx_wrapper, agent, None)
        assert state_with_ctx.run_id == "run_sem_1"
        assert state_with_ctx.goal.description == "explicit context goal"
        assert state_with_ctx.progress.completed == 3

        state_without_ctx = adapter._build_semantic_state("run_sem_2", None, agent, None)
        assert state_without_ctx.run_id == "run_sem_2"
        assert state_without_ctx.goal.description == "fallback-agent-name"
        assert state_without_ctx.progress.completed == 0

    def test_create_semantic_state_carries_run_id_onto_extra_state(
        self, store: SQLiteStorage
    ) -> None:
        from continuum.adapters.openai import ContinuumContext, OpenAIAgentAdapter

        adapter = OpenAIAgentAdapter(store)
        ctx = ContinuumContext(continuum_run_id="run_extra_1", goal="g")
        extra = SemanticState(
            run_id="old_run_id",
            goal=Goal(description="extra goal"),
            progress=Progress(completed=5),
        )

        result = adapter.create_semantic_state(ctx, extra_state=extra)
        assert result.run_id == "run_extra_1"
        assert result.goal.description == "extra goal"
        assert result.progress.completed == 5

    def test_ensure_run_exists_fresh_live_fallback_and_non_run_started_error(
        self, store: SQLiteStorage
    ) -> None:
        from types import SimpleNamespace

        from continuum.adapters.openai import OpenAIAgentAdapter
        from continuum.events import EventType
        from continuum.models import Origin, Run, RunStatus

        adapter = OpenAIAgentAdapter(store)
        agent = SimpleNamespace(name="agent")

        # 1. Fresh run: creates run and appends RUN_STARTED.
        adapter._ensure_run_exists("run_fresh", agent)
        events = store.read_events("run_fresh")
        assert [e.type for e in events] == [EventType.RUN_STARTED]

        # 2. Existing run with empty archive and live RUN_STARTED: succeeds without duplicate.
        adapter._ensure_run_exists("run_fresh", agent)
        events = store.read_events("run_fresh")
        assert [e.type for e in events] == [EventType.RUN_STARTED]

        # 3. Existing run whose first event is not RUN_STARTED: raises ValueError.
        bad_run_id = "run_bad_first"
        store.create_run(Run(run_id=bad_run_id, goal="bad", status=RunStatus.STARTED))
        store.append_event(
            bad_run_id,
            EventType.STATE_CHECKPOINTED,
            {"checkpoint_id": "ckpt_1"},
            source=Origin.EXTERNAL_AGENT,
        )
        with pytest.raises(ValueError, match="does not begin with RUN_STARTED"):
            adapter._ensure_run_exists(bad_run_id, agent)

    def test_checkpoint_from_context_captures_state(self, store: SQLiteStorage) -> None:
        from types import SimpleNamespace

        from continuum.adapters.openai import ContinuumContext, OpenAIAgentAdapter

        adapter = OpenAIAgentAdapter(store)
        run_id = "run_ckpt_ctx"
        adapter.start_run(goal="ckpt test", run_id=run_id)
        wrapper = SimpleNamespace(
            context=ContinuumContext(
                continuum_run_id=run_id,
                goal="ckpt goal",
                metadata={"completed_count": 4},
            )
        )
        agent = SimpleNamespace(name="agent")

        ckpt = adapter._checkpoint_from_context(run_id, wrapper, agent, "out")
        assert ckpt is not None
        assert ckpt.state.goal.description == "ckpt goal"
        assert ckpt.state.progress.completed == 4

    def test_wrap_function_tool_rejects_non_ctx_first_param(self, store: SQLiteStorage) -> None:
        from continuum.adapters.openai import OpenAIAgentAdapter, openai_agents_available

        if not openai_agents_available:
            pytest.skip("openai-agents not installed")

        adapter = OpenAIAgentAdapter(store)

        with pytest.raises(ValueError, match="must have 'ctx: ToolContext' as its first parameter"):

            @adapter.wrap_function_tool("bad.tool")
            def bad_tool(x: int) -> int:
                return x


class TestContinuumRunHooksLifecycle:
    """Cover ContinuumRunHooks callbacks, _build_semantic_state, and no-SDK reload."""

    def test_run_hooks_lifecycle_callbacks_and_tool_checkpoint(self, store: SQLiteStorage) -> None:
        import asyncio
        from types import SimpleNamespace

        from continuum.adapters.openai import (
            ContinuumContext,
            OpenAIAgentAdapter,
            openai_agents_available,
        )
        from continuum.events import EventType

        if not openai_agents_available:
            pytest.skip("openai-agents not installed")

        tool_starts: list[tuple[Any, Any]] = []
        tool_ends: list[tuple[Any, Any, Any]] = []
        adapter = OpenAIAgentAdapter(store)
        hooks = adapter.create_run_hooks(
            checkpoint_on_agent_end=True,
            checkpoint_on_tool_end=True,
            on_tool_start_fn=lambda ctx, tool: tool_starts.append((ctx, tool)),
            on_tool_end_fn=lambda ctx, tool, res: tool_ends.append((ctx, tool, res)),
        )

        run_id = "run_hooks_lifecycle"
        wrapper = SimpleNamespace(
            context=ContinuumContext(
                continuum_run_id=run_id,
                goal="hooks goal",
                metadata={"completed_count": 2},
            )
        )
        agent = SimpleNamespace(name="hooks-agent")
        tool = SimpleNamespace(name="my_tool")

        async def _drive() -> None:
            await hooks.on_agent_start(wrapper, agent)
            await hooks.on_tool_start(wrapper, agent, tool)
            await hooks.on_tool_end(wrapper, agent, tool, "tool_out")
            await hooks.on_agent_end(wrapper, agent, "final_out")

        asyncio.run(_drive())

        events = store.read_events(run_id)
        types = [e.type for e in events]
        assert types[0] is EventType.RUN_STARTED
        assert types.count(EventType.STATE_CHECKPOINTED) == 2
        assert tool_starts == [(wrapper, tool)]
        assert tool_ends == [(wrapper, tool, "tool_out")]

    def test_build_semantic_state_with_and_without_context(self, store: SQLiteStorage) -> None:
        from types import SimpleNamespace

        from continuum.adapters.openai import ContinuumContext, OpenAIAgentAdapter

        adapter = OpenAIAgentAdapter(store)
        agent = SimpleNamespace(name="fallback-agent")

        state_no_ctx = adapter._build_semantic_state("run_no_ctx", None, agent, None)
        assert state_no_ctx.goal.description == "fallback-agent"
        assert state_no_ctx.progress.completed == 0

        wrapper = SimpleNamespace(
            context=ContinuumContext(
                continuum_run_id="run_with_ctx",
                goal="explicit goal",
                metadata={"completed_count": 3},
            )
        )
        state_ctx = adapter._build_semantic_state("run_with_ctx", wrapper, agent, None)
        assert state_ctx.goal.description == "explicit goal"
        assert state_ctx.progress.completed == 3

    def test_create_semantic_state_carries_run_id_onto_extra_state(
        self, store: SQLiteStorage
    ) -> None:
        from continuum.adapters.openai import ContinuumContext, OpenAIAgentAdapter
        from continuum.models import Goal, Progress, SemanticState

        adapter = OpenAIAgentAdapter(store)
        ctx = ContinuumContext(continuum_run_id="run_extra_123", goal="ctx goal")
        extra = SemanticState(
            run_id="other_run",
            goal=Goal(description="extra goal"),
            progress=Progress(completed=5),
        )
        state = adapter.create_semantic_state(ctx, extra_state=extra)
        assert state.run_id == "run_extra_123"
        assert state.goal.description == "extra goal"
        assert state.progress.completed == 5

    def test_no_sdk_reload_sets_flag_false_and_raises_hint(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import builtins
        import importlib
        import sys

        import continuum.adapters.openai as openai_mod
        from continuum.adapters.registry import get_adapter

        original_class = openai_mod.OpenAIAgentAdapter
        orig_import = builtins.__import__

        def _block_agents(name: str, *args: Any, **kwargs: Any) -> Any:
            if name == "agents" or name.startswith("agents."):
                raise ImportError("blocked agents")
            return orig_import(name, *args, **kwargs)

        saved_agents = {
            k: v for k, v in sys.modules.items() if k == "agents" or k.startswith("agents.")
        }
        saved_state = _module_state(openai_mod)
        for k in saved_agents:
            monkeypatch.delitem(sys.modules, k, raising=False)
        monkeypatch.setattr(builtins, "__import__", _block_agents)

        try:
            reloaded = importlib.reload(openai_mod)
            assert reloaded.openai_agents_available is False
            with pytest.raises(ImportError, match="pip install continuum-agent\\[openai\\]"):
                reloaded._ensure_openai_agents()
        finally:
            monkeypatch.undo()
            sys.modules.update(saved_agents)
            _restore_module_state(openai_mod, saved_state)

        assert openai_mod.OpenAIAgentAdapter is original_class
        assert get_adapter("openai") is original_class
