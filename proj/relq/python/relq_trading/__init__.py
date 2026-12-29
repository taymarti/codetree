"""Trading on relq: datasets, relations and a few components. relq itself knows nothing of this.

    flow = Flow("orders")                 # datasets of orders, reports and fills, and relations over them
    flow.position, flow.open, flow.exposure, flow.pnl(marks)
    work = pursue("work", targets, flow, asks)       # component: orders that bring positions to targets
    risk = gate("risk", asks, flow, limits)          # component: lets orders through, or refuses them
    broker = flow.service("broker")                  # protocol, filled by Paper(...) or a real one

Nothing here is needed to use the rest. A strategy is a relation or a component like any other, `targets` can
come from anywhere, and each part can be left out or replaced by one that writes the same datasets.
"""
from .flow import DONE, Flow
from .paper import Paper
from .parts import gate, pursue

__all__ = ["DONE", "Flow", "Paper", "gate", "pursue"]
