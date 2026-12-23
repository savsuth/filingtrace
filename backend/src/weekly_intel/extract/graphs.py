"""Cycles in directed graphs, as strongly connected components.

Listing every simple cycle can take exponential time on dense graphs. A strongly connected
component with more than one node, or a node with an edge to itself, is exactly where
cycles are, and is found in linear time. The algorithm is iterative (Tarjan), so long
chains do not hit Python's recursion limit.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping


def cyclic_components[T: (str, tuple[str, str])](
    edges: Mapping[T, Iterable[T]],
) -> list[tuple[T, ...]]:
    """Components that contain a cycle, each sorted, in sorted order."""
    index: dict[T, int] = {}
    low: dict[T, int] = {}
    on_stack: set[T] = set()
    stack: list[T] = []
    found: list[tuple[T, ...]] = []
    adjacent: dict[T, list[T]] = {node: sorted(edges[node]) for node in edges}
    for root in sorted(adjacent):
        if root in index:
            continue
        work: list[tuple[T, int]] = [(root, 0)]
        while work:
            node, position = work.pop()
            if position == 0:
                index[node] = low[node] = len(index)
                stack.append(node)
                on_stack.add(node)
            neighbours = adjacent.get(node, [])
            descended = False
            while position < len(neighbours):
                nxt = neighbours[position]
                position += 1
                if nxt not in index:
                    work.append((node, position))
                    work.append((nxt, 0))
                    descended = True
                    break
                if nxt in on_stack:
                    low[node] = min(low[node], index[nxt])
            if descended:
                continue
            if low[node] == index[node]:
                component: list[T] = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    component.append(member)
                    if member == node:
                        break
                if len(component) > 1 or node in neighbours:
                    found.append(tuple(sorted(component)))
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
    return sorted(found)
