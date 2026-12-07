"""The same persisted graph drives every requirement and every review."""

from langgraph.graph import END, START, StateGraph

from .nodes import Nodes, RunState


def build_graph(runtime, checkpointer):
    nodes = Nodes(runtime)
    graph = StateGraph(RunState)
    for name in ("planner", "clarification", "design", "prepare", "dispatch",
                 "validate", "repair", "release", "rollback"):
        graph.add_node(name, getattr(nodes, name))

    graph.add_edge(START, "planner")
    graph.add_conditional_edges("planner", lambda s: s["status"], {
        "clarification": "clarification", "design_review": "design",
    })
    graph.add_edge("clarification", "planner")
    graph.add_conditional_edges("design", lambda s: s["status"], {
        "replanning": "planner", "working": "prepare", "rejected": END,
    })
    graph.add_conditional_edges("prepare", lambda s: s["status"], {
        "working": "dispatch", "rolling_back": "rollback",
    })
    graph.add_conditional_edges("dispatch", lambda s: s["status"], {
        "working": "dispatch", "validating": "validate", "rolling_back": "rollback",
    })
    graph.add_conditional_edges("validate", lambda s: s["status"], {
        "repairing": "repair", "release_review": "release", "rolling_back": "rollback",
    })
    graph.add_conditional_edges("repair", lambda s: s["status"], {
        "validating": "validate", "rolling_back": "rollback",
    })
    graph.add_conditional_edges("release", lambda s: s["status"], {
        "replanning": "planner", "released": END, "rejected": END,
    })
    graph.add_edge("rollback", END)
    return graph.compile(checkpointer=checkpointer)
