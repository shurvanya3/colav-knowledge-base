"""Собственные алгоритмы поиска пути (BFS и DFS) и анализа иерархии графа."""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple


Neighbor = Tuple[str, str, str]  # (target_uri, relation_label, direction)


@dataclass
class PathStep:
    """Один шаг найденного маршрута между понятиями."""

    from_uri: str
    relation_label: str
    direction: str  # "->" или "<-"
    to_uri: str


@dataclass
class SearchResult:
    """Результат работы алгоритма поиска пути (BFS или DFS)."""

    algorithm: str
    found: bool
    start_uri: str
    goal_uri: str
    path_nodes: List[str]
    path_steps: List[PathStep]
    visit_order: List[str]

    @property
    def visited_count(self) -> int:
        """Количество посещённых вершин в процессе обхода."""
        return len(self.visit_order)

    @property
    def path_length(self) -> int:
        """Число рёбер в найденном пути."""
        return len(self.path_steps)


def build_adjacency(
    edges: List[dict],
    labels_by_uri: Dict[str, str],
    bidirectional: bool = True,
) -> Dict[str, List[Neighbor]]:
    """Строит детерминированный список смежности по рёбрам семантической сети."""
    adj: Dict[str, List[Neighbor]] = {}
    for edge in edges:
        subj = edge["subject"]
        obj = edge["object"]
        rel_label = edge["predicate_label"]
        inv_label = edge.get("inverse_label") or f"обратное к «{rel_label}»"

        adj.setdefault(subj, []).append((obj, rel_label, "->"))
        adj.setdefault(obj, [])
        if bidirectional:
            adj[obj].append((subj, inv_label, "<-"))

    for node_uri, neighbors in adj.items():
        neighbors.sort(key=lambda item: (labels_by_uri.get(item[0], item[0]), item[1], item[2]))
    return adj


def _reconstruct_path(
    start_uri: str,
    goal_uri: str,
    parent: Dict[str, Optional[Tuple[str, str, str]]],
) -> Tuple[List[str], List[PathStep]]:
    """Восстанавливает последовательность вершин и рёбер от старта к цели."""
    if goal_uri not in parent:
        return [], []

    nodes: List[str] = []
    steps: List[PathStep] = []
    cursor: Optional[str] = goal_uri

    while cursor is not None:
        nodes.append(cursor)
        prev = parent[cursor]
        if prev is not None:
            prev_uri, rel_label, direction = prev
            steps.append(
                PathStep(
                    from_uri=prev_uri,
                    relation_label=rel_label,
                    direction=direction,
                    to_uri=cursor,
                )
            )
            cursor = prev_uri
        else:
            cursor = None

    nodes.reverse()
    steps.reverse()
    if not nodes or nodes[0] != start_uri:
        return [], []
    return nodes, steps


def bfs_path(
    adj: Dict[str, List[Neighbor]],
    start_uri: str,
    goal_uri: str,
) -> SearchResult:
    """Поиск пути в ширину (BFS) с ручной очередью и фиксацией порядка обхода."""
    if start_uri == goal_uri:
        return SearchResult(
            algorithm="BFS",
            found=True,
            start_uri=start_uri,
            goal_uri=goal_uri,
            path_nodes=[start_uri],
            path_steps=[],
            visit_order=[start_uri],
        )

    queue: deque[str] = deque([start_uri])
    visited = {start_uri}
    parent: Dict[str, Optional[Tuple[str, str, str]]] = {start_uri: None}
    visit_order: List[str] = []

    while queue:
        current = queue.popleft()
        visit_order.append(current)
        if current == goal_uri:
            nodes, steps = _reconstruct_path(start_uri, goal_uri, parent)
            return SearchResult(
                algorithm="BFS",
                found=True,
                start_uri=start_uri,
                goal_uri=goal_uri,
                path_nodes=nodes,
                path_steps=steps,
                visit_order=visit_order,
            )

        for nxt, rel_label, direction in adj.get(current, []):
            if nxt not in visited:
                visited.add(nxt)
                parent[nxt] = (current, rel_label, direction)
                queue.append(nxt)

    return SearchResult(
        algorithm="BFS",
        found=False,
        start_uri=start_uri,
        goal_uri=goal_uri,
        path_nodes=[],
        path_steps=[],
        visit_order=visit_order,
    )


def dfs_path(
    adj: Dict[str, List[Neighbor]],
    start_uri: str,
    goal_uri: str,
) -> SearchResult:
    """Поиск пути в глубину (DFS) на явном стеке с фиксацией порядка обхода."""
    if start_uri == goal_uri:
        return SearchResult(
            algorithm="DFS",
            found=True,
            start_uri=start_uri,
            goal_uri=goal_uri,
            path_nodes=[start_uri],
            path_steps=[],
            visit_order=[start_uri],
        )

    stack: List[Tuple[str, Optional[Tuple[str, str, str]]]] = [(start_uri, None)]
    visited = set()
    parent: Dict[str, Optional[Tuple[str, str, str]]] = {}
    visit_order: List[str] = []

    while stack:
        current, came_from = stack.pop()
        if current in visited:
            continue

        visited.add(current)
        parent[current] = came_from
        visit_order.append(current)

        if current == goal_uri:
            nodes, steps = _reconstruct_path(start_uri, goal_uri, parent)
            return SearchResult(
                algorithm="DFS",
                found=True,
                start_uri=start_uri,
                goal_uri=goal_uri,
                path_nodes=nodes,
                path_steps=steps,
                visit_order=visit_order,
            )

        neighbors = adj.get(current, [])
        for nxt, rel_label, direction in reversed(neighbors):
            if nxt not in visited:
                stack.append((nxt, (current, rel_label, direction)))

    return SearchResult(
        algorithm="DFS",
        found=False,
        start_uri=start_uri,
        goal_uri=goal_uri,
        path_nodes=[],
        path_steps=[],
        visit_order=visit_order,
    )


def find_directed_cycles(nodes: List[str], directed_edges: List[Tuple[str, str]]) -> List[List[str]]:
    """Ищет циклы в ориентированном графе (например, для иерархии «является»)."""
    adj: Dict[str, List[str]] = {n: [] for n in nodes}
    for src, dst in directed_edges:
        adj.setdefault(src, []).append(dst)

    state: Dict[str, int] = {}  # 0/отсутствует — не посещён, 1 — в стеке, 2 — завершён
    stack: List[str] = []
    cycles: List[List[str]] = []
    seen_cycle_keys = set()

    def _visit(node: str) -> None:
        state[node] = 1
        stack.append(node)
        for nxt in adj.get(node, []):
            nxt_state = state.get(nxt, 0)
            if nxt_state == 0:
                _visit(nxt)
            elif nxt_state == 1 and nxt in stack:
                idx = stack.index(nxt)
                cycle = stack[idx:] + [nxt]
                key = tuple(sorted(cycle[:-1]))
                if key not in seen_cycle_keys:
                    seen_cycle_keys.add(key)
                    cycles.append(cycle)
        stack.pop()
        state[node] = 2

    for n in sorted(adj):
        if state.get(n, 0) == 0:
            _visit(n)

    return cycles


def compute_is_a_depth(concepts: List[str], is_a_edges: List[Tuple[str, str]]) -> Tuple[int, List[str]]:
    """Вычисляет максимальную глубину иерархии «является» (число уровней вершин)."""
    parents_map: Dict[str, List[str]] = {c: [] for c in concepts}
    for child, parent in is_a_edges:
        parents_map.setdefault(child, []).append(parent)

    memo: Dict[str, List[str]] = {}
    visiting = set()

    def _longest_chain(node: str) -> List[str]:
        if node in memo:
            return memo[node]
        if node in visiting:
            return [node]
        visiting.add(node)
        best_tail: List[str] = []
        for parent in parents_map.get(node, []):
            candidate = _longest_chain(parent)
            if len(candidate) > len(best_tail):
                best_tail = candidate
        visiting.remove(node)
        chain = [node] + best_tail
        memo[node] = chain
        return chain

    best_chain: List[str] = []
    for c in concepts:
        chain = _longest_chain(c)
        if len(chain) > len(best_chain):
            best_chain = chain
    return len(best_chain), best_chain
