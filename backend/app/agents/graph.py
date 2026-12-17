"""LangGraph StateGraph assembly and deterministic conditional routing for Module 5."""

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from app.agents.nodes import (
    advance_step_node,
    analyze_failure_node,
    assertion_node,
    classify_failure_node,
    cleanup_node,
    create_browser_session_node,
    evaluate_action_node,
    execute_action_node,
    finalize_execution_node,
    initialize_execution_node,
    observe_page_node,
    recovery_node,
    select_action_node,
    select_test_case_node,
    store_result_node,
    validate_action_node,
    validate_plan_node,
)
from app.agents.state import AgentOrchestrationState


def _route_after_validate_plan(state: AgentOrchestrationState) -> str:
    return "initialize_execution" if state.get("plan_valid") else "finalize_execution"


def _route_after_initialize(state: AgentOrchestrationState) -> str:
    return "finalize_execution" if state.get("cancellation_requested") else "create_browser_session"


def _route_after_create_session(state: AgentOrchestrationState) -> str:
    return "select_test_case" if state.get("browser_session_id") else "finalize_execution"


def _route_from_next_route(state: AgentOrchestrationState) -> str:
    return str(state.get("next_route") or "finalize_execution")


def build_execution_graph(
    checkpointer: BaseCheckpointSaver | None = None,
) -> CompiledStateGraph:
    """Compile the single bounded stateful Z-Test LangGraph orchestration graph."""
    builder: StateGraph = StateGraph(AgentOrchestrationState)

    builder.add_node("validate_plan", validate_plan_node)
    builder.add_node("initialize_execution", initialize_execution_node)
    builder.add_node("create_browser_session", create_browser_session_node)
    builder.add_node("select_test_case", select_test_case_node)
    builder.add_node("observe_page", observe_page_node)
    builder.add_node("select_action", select_action_node)
    builder.add_node("validate_action", validate_action_node)
    builder.add_node("execute_action", execute_action_node)
    builder.add_node("evaluate_action", evaluate_action_node)
    builder.add_node("classify_failure", classify_failure_node)
    builder.add_node("recovery", recovery_node)
    builder.add_node("advance_step", advance_step_node)
    builder.add_node("assertion", assertion_node)
    builder.add_node("store_result", store_result_node)
    builder.add_node("analyze_failure", analyze_failure_node)
    builder.add_node("finalize_execution", finalize_execution_node)
    builder.add_node("cleanup", cleanup_node)

    builder.add_edge(START, "validate_plan")
    builder.add_conditional_edges(
        "validate_plan",
        _route_after_validate_plan,
        {
            "initialize_execution": "initialize_execution",
            "finalize_execution": "finalize_execution",
        },
    )
    builder.add_conditional_edges(
        "initialize_execution",
        _route_after_initialize,
        {
            "create_browser_session": "create_browser_session",
            "finalize_execution": "finalize_execution",
        },
    )
    builder.add_conditional_edges(
        "create_browser_session",
        _route_after_create_session,
        {
            "select_test_case": "select_test_case",
            "finalize_execution": "finalize_execution",
        },
    )
    builder.add_conditional_edges(
        "select_test_case",
        _route_from_next_route,
        {
            "observe_page": "observe_page",
            "store_result": "store_result",
            "finalize_execution": "finalize_execution",
        },
    )
    builder.add_conditional_edges(
        "observe_page",
        _route_from_next_route,
        {
            "select_action": "select_action",
            "classify_failure": "classify_failure",
            "store_result": "store_result",
        },
    )
    builder.add_conditional_edges(
        "select_action",
        _route_from_next_route,
        {
            "validate_action": "validate_action",
            "assertion": "assertion",
            "store_result": "store_result",
        },
    )
    builder.add_conditional_edges(
        "validate_action",
        _route_from_next_route,
        {
            "execute_action": "execute_action",
            "classify_failure": "classify_failure",
            "store_result": "store_result",
        },
    )
    builder.add_edge("execute_action", "evaluate_action")
    builder.add_conditional_edges(
        "evaluate_action",
        _route_from_next_route,
        {
            "advance_step": "advance_step",
            "classify_failure": "classify_failure",
        },
    )
    builder.add_conditional_edges(
        "classify_failure",
        _route_from_next_route,
        {
            "recovery": "recovery",
            "store_result": "store_result",
        },
    )
    builder.add_conditional_edges(
        "recovery",
        _route_from_next_route,
        {
            "execute_action": "execute_action",
            "store_result": "store_result",
        },
    )
    builder.add_conditional_edges(
        "advance_step",
        _route_from_next_route,
        {
            "observe_page": "observe_page",
            "select_action": "select_action",
            "assertion": "assertion",
        },
    )
    builder.add_edge("assertion", "store_result")
    builder.add_conditional_edges(
        "store_result",
        _route_from_next_route,
        {
            "analyze_failure": "analyze_failure",
            "select_test_case": "select_test_case",
            "finalize_execution": "finalize_execution",
        },
    )
    builder.add_conditional_edges(
        "analyze_failure",
        _route_from_next_route,
        {
            "select_test_case": "select_test_case",
            "finalize_execution": "finalize_execution",
        },
    )
    builder.add_edge("finalize_execution", "cleanup")
    builder.add_edge("cleanup", END)

    return builder.compile(checkpointer=checkpointer)


def get_graph_mermaid(compiled: CompiledStateGraph | None = None) -> str:
    """Return a Mermaid flowchart representation of the compiled Module 5 orchestration graph."""
    target = compiled or build_execution_graph()
    return target.get_graph().draw_mermaid()

