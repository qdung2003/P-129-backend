from langgraph.graph import END, START, StateGraph

from src.agents.nodes.correlate_sensors import node_correlate_sensors
from src.agents.nodes.detect_anomaly import (
    node_fusion,
    node_isolation_forest,
    node_rule_threshold,
)
from src.agents.sensor_state import SensorState


def build_sensor_graph():
    graph = StateGraph(SensorState)

    graph.add_node("rule", node_rule_threshold)
    graph.add_node("isolation_forest", node_isolation_forest)
    graph.add_node("fusion", node_fusion)
    graph.add_node("correlation", node_correlate_sensors)

    graph.add_edge(START, "rule")
    graph.add_edge("rule", "isolation_forest")
    graph.add_edge("isolation_forest", "fusion")
    graph.add_edge("fusion", "correlation")
    graph.add_edge("correlation", END)

    return graph.compile()


sensor_graph = build_sensor_graph()
