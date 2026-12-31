"""The one graph that runs every workflow.

plan -> select_agent -> [wait_for_approval] -> run_agent -> select_agent ... -> finish

A failed run_agent goes to handle_error, which leads back to it or to finish. After an
interruption, run_agent can also go back to wait_for_approval.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.runtime import Runtime

from app.agents import router
from app.agents.nodes import WorkflowNodes
from app.agents.orchestration.human_approval import wait_for_approval
from app.agents.orchestration.planning import MAX_PLAN_STEPS
from app.agents.registry import MAX_RETRIES
from app.agents.state import WorkflowState
from app.services.agent_runs import AgentRunStore, Lease

# More than the longest possible workflow: two nodes for each attempt, two before the
# first one, and planning and finishing. Only a mistake in the graph can reach it.
RECURSION_LIMIT = MAX_PLAN_STEPS * (2 * (MAX_RETRIES + 1) + 2) + 10


def build_graph(
    nodes: WorkflowNodes, runs: AgentRunStore, checkpointer: BaseCheckpointSaver
) -> CompiledStateGraph:
    """The lease is LangGraph's context, which is not saved with the state."""

    def fenced(node: Callable[[WorkflowState], Awaitable[dict[str, Any]]]) -> Any:
        """Do not let a worker that lost its lease save a state.

        LangGraph itself saves whatever a node returns, so check just before that.
        """

        async def run(state: WorkflowState, runtime: Runtime[Lease]) -> dict[str, Any]:
            changes = await node(state)
            await runs.check_lease(runtime.context)
            return changes

        return run

    graph = StateGraph(WorkflowState, context_schema=Lease)
    graph.add_node(router.PLAN, fenced(nodes.plan))
    graph.add_node(router.SELECT_AGENT, fenced(nodes.select_agent))
    graph.add_node(router.WAIT_FOR_APPROVAL, fenced(wait_for_approval))
    # Checks the lease itself, whenever it writes to the database.
    graph.add_node(router.RUN_AGENT, nodes.run_agent)
    graph.add_node(router.HANDLE_ERROR, fenced(nodes.handle_error))
    graph.add_node(router.FINISH, fenced(nodes.finish))

    graph.add_edge(START, router.PLAN)
    graph.add_conditional_edges(
        router.PLAN, router.after_plan, [router.SELECT_AGENT, router.FINISH]
    )
    graph.add_conditional_edges(
        router.SELECT_AGENT,
        router.after_select_agent,
        [router.WAIT_FOR_APPROVAL, router.RUN_AGENT, router.FINISH],
    )
    graph.add_conditional_edges(
        router.WAIT_FOR_APPROVAL,
        router.after_approval,
        [router.RUN_AGENT, router.FINISH],
    )
    graph.add_conditional_edges(
        router.RUN_AGENT,
        router.after_run_agent,
        [
            router.HANDLE_ERROR,
            router.WAIT_FOR_APPROVAL,
            router.SELECT_AGENT,
            router.FINISH,
        ],
    )
    graph.add_conditional_edges(
        router.HANDLE_ERROR, router.after_error, [router.RUN_AGENT, router.FINISH]
    )
    graph.add_edge(router.FINISH, END)
    return graph.compile(checkpointer=checkpointer)
