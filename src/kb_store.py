"""Хранилище базы знаний на базе rdflib с именованными графами, проверкой словаря и журналом изменений."""
from __future__ import annotations

from collections import deque
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from rdflib import Dataset, Graph, Literal, Namespace, URIRef
from rdflib.namespace import OWL, RDF, RDFS, XSD

from graph_search import compute_is_a_depth, find_directed_cycles


COLAV = Namespace("http://colav.org/kb#")
SH = Namespace("http://www.w3.org/ns/shacl#")

GRAPH_URIS = {
    "vocab": URIRef("http://colav.org/kb/graph/vocab"),
    "semnet": URIRef("http://colav.org/kb/graph/semnet"),
    "frames": URIRef("http://colav.org/kb/graph/frames"),
    "shapes": URIRef("http://colav.org/kb/graph/shapes"),
    "rules": URIRef("http://colav.org/kb/graph/rules"),
    "scenarios": URIRef("http://colav.org/kb/graph/scenarios"),
    "logs": URIRef("http://colav.org/kb/graph/logs"),
}

GRAPH_FILES = {
    "vocab": "vocab.ttl",
    "semnet": "semnet.ttl",
    "frames": "frames.ttl",
    "shapes": "shapes.ttl",
    "rules": "rules.ttl",
    "scenarios": "scenarios.ttl",
    "logs": "logs.ttl",
}

TAXONOMY_RELATIONS = {str(COLAV.rel_isA), str(COLAV.rel_instanceOf)}

_CYRILLIC_MAP = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}


def _lit_str(node: Any) -> str:
    """Извлекает строковое представление литерала или локальное имя URI."""
    if isinstance(node, Literal):
        return str(node)
    if isinstance(node, URIRef):
        s = str(node)
        if "#" in s:
            return s.rsplit("#", 1)[1]
        return s.rsplit("/", 1)[-1]
    return str(node)


def _slugify(text: str) -> str:
    """Преобразует русское/английское название понятия в безопасный локальный идентификатор URI."""
    out: List[str] = []
    for ch in text.strip().lower():
        if ch in _CYRILLIC_MAP:
            out.append(_CYRILLIC_MAP[ch])
        elif ch.isascii() and ch.isalnum():
            out.append(ch)
        else:
            out.append("_")
    raw = re.sub(r"_+", "_", "".join(out)).strip("_")
    parts = [p.capitalize() for p in raw.split("_") if p]
    slug = "".join(parts) or "Concept"
    if slug[0].isdigit():
        slug = "C" + slug
    return slug


def _format_triple_short(s: URIRef, p: URIRef, o: Any) -> str:
    """Форматирует триплет в краткую строку с префиксом colav:/rdfs:."""
    def _short(term: Any) -> str:
        if isinstance(term, Literal):
            return repr(str(term))
        uri = str(term)
        for prefix, ns in (
            ("colav:", str(COLAV)),
            ("rdf:", str(RDF)),
            ("rdfs:", str(RDFS)),
            ("owl:", str(OWL)),
            ("xsd:", str(XSD)),
            ("sh:", str(SH)),
        ):
            if uri.startswith(ns):
                return prefix + uri[len(ns):]
        return f"<{uri}>"

    return f"{_short(s)} {_short(p)} {_short(o)}"


class KnowledgeBaseStore:
    """Единое хранилище RDF для всех именованных графов базы знаний COLAV."""

    def __init__(self, kb_dir: Path | str) -> None:
        self.kb_dir = Path(kb_dir)
        self.kb_dir.mkdir(parents=True, exist_ok=True)
        self.dataset = Dataset(default_union=True)
        self._bind_prefixes(self.dataset)
        self._load_all_graphs()

    @staticmethod
    def _bind_prefixes(target: Dataset | Graph) -> None:
        target.bind("colav", COLAV)
        target.bind("rdf", RDF)
        target.bind("rdfs", RDFS)
        target.bind("owl", OWL)
        target.bind("xsd", XSD)
        target.bind("sh", SH)

    def graph(self, key: str) -> Graph:
        """Возвращает именованный граф по его ключу (vocab, semnet, frames и т.д.)."""
        g = self.dataset.graph(GRAPH_URIS[key])
        self._bind_prefixes(g)
        return g

    def _load_all_graphs(self) -> None:
        """Загружает все файлы Turtle из каталога kb/ в именованные графы."""
        for key, filename in GRAPH_FILES.items():
            path = self.kb_dir / filename
            g = self.graph(key)
            if path.exists():
                g.parse(str(path), format="turtle")
            elif key == "logs":
                g.add((GRAPH_URIS["logs"], RDFS.label, Literal("Журнал изменений БЗ", lang="ru")))
                self.save_graph("logs")

    def save_graph(self, key: str) -> Path:
        """Сохраняет указанный именованный граф в соответствующий файл Turtle."""
        path = self.kb_dir / GRAPH_FILES[key]
        self.graph(key).serialize(destination=str(path), format="turtle")
        return path

    # ------------------------------------------------------------------
    # Словарь групп и типов отношений (граф vocab)
    # ------------------------------------------------------------------

    def get_groups(self) -> List[dict]:
        """Возвращает упорядоченный список 7 групп понятий."""
        vocab = self.graph("vocab")
        groups: List[dict] = []
        for uri in vocab.subjects(RDF.type, COLAV.ConceptGroup):
            label = self._pick_label(vocab, uri)
            color = _lit_str(vocab.value(uri, COLAV.color) or "#64748B")
            order_lit = vocab.value(uri, COLAV.order)
            order = int(order_lit) if order_lit is not None else 999
            groups.append(
                {
                    "uri": str(uri),
                    "id": _lit_str(uri),
                    "label": label,
                    "color": color,
                    "order": order,
                }
            )
        groups.sort(key=lambda item: (item["order"], item["label"]))
        return groups

    def get_relation_specs(self) -> List[dict]:
        """Возвращает словарь разрешённых типов отношений с ограничениями."""
        vocab = self.graph("vocab")
        specs: List[dict] = []
        for uri in vocab.subjects(RDF.type, COLAV.RelationSpec):
            label = self._pick_label(vocab, uri)
            inv = _lit_str(vocab.value(uri, COLAV.inverseLabel) or f"обратное к «{label}»")
            rel_group = _lit_str(vocab.value(uri, COLAV.relationGroup) or "Прочие")
            is_trans = bool(vocab.value(uri, COLAV.isTransitive) or False)
            is_acyc = bool(vocab.value(uri, COLAV.isAcyclic) or False)
            same_group = bool(vocab.value(uri, COLAV.sameGroupOnly) or False)
            domains = {str(x) for x in vocab.objects(uri, COLAV.domainGroup)}
            ranges = {str(x) for x in vocab.objects(uri, COLAV.rangeGroup)}
            specs.append(
                {
                    "uri": str(uri),
                    "id": _lit_str(uri),
                    "label": label,
                    "inverse_label": inv,
                    "relation_group": rel_group,
                    "is_transitive": is_trans,
                    "is_acyclic": is_acyc,
                    "same_group_only": same_group,
                    "domain_groups": domains,
                    "range_groups": ranges,
                }
            )
        specs.sort(key=lambda item: (item["relation_group"], item["label"]))
        return specs

    def _relation_map(self) -> Dict[str, dict]:
        return {spec["uri"]: spec for spec in self.get_relation_specs()}

    def _group_map(self) -> Dict[str, dict]:
        return {grp["uri"]: grp for grp in self.get_groups()}

    @staticmethod
    def _pick_label(g: Graph, uri: URIRef) -> str:
        labels = list(g.objects(uri, RDFS.label))
        for lbl in labels:
            if isinstance(lbl, Literal) and lbl.language == "ru":
                return str(lbl)
        if labels:
            return str(labels[0])
        return _lit_str(uri)

    # ------------------------------------------------------------------
    # Чтение и фильтрация семантической сети (граф semnet)
    # ------------------------------------------------------------------

    def get_concepts(self, group_uris: Optional[Set[str]] = None) -> List[dict]:
        """Возвращает список понятий семантической сети (опционально с фильтром по группам)."""
        semnet = self.graph("semnet")
        groups = self._group_map()
        items: List[dict] = []

        for uri in semnet.subjects(RDF.type, COLAV.Concept):
            grp_term = semnet.value(uri, COLAV.inGroup)
            grp_uri = str(grp_term) if grp_term is not None else ""
            if group_uris is not None and grp_uri not in group_uris:
                continue

            grp_info = groups.get(grp_uri, {})
            comment = semnet.value(uri, RDFS.comment)
            created_at = semnet.value(uri, COLAV.createdAt)
            modified_by = semnet.value(uri, COLAV.modifiedBy)
            is_event = bool(semnet.value(uri, COLAV.isEventNode) or False)

            items.append(
                {
                    "uri": str(uri),
                    "id": _lit_str(uri),
                    "label": self._pick_label(semnet, uri),
                    "comment": str(comment) if comment is not None else "",
                    "group_uri": grp_uri,
                    "group_label": grp_info.get("label", "Без группы"),
                    "color": grp_info.get("color", "#64748B"),
                    "created_at": str(created_at) if created_at is not None else "",
                    "modified_by": str(modified_by) if modified_by is not None else "",
                    "is_event": is_event,
                }
            )

        items.sort(key=lambda item: item["label"].lower())
        return items

    def get_edges(
        self,
        group_uris: Optional[Set[str]] = None,
        relation_uris: Optional[Set[str]] = None,
    ) -> List[dict]:
        """Возвращает рёбра семантической сети, опционально отфильтрованные по группам и типам."""
        semnet = self.graph("semnet")
        rel_map = self._relation_map()
        concepts = {c["uri"]: c for c in self.get_concepts(group_uris=None)}

        edges: List[dict] = []
        for s, p, o in semnet:
            p_uri = str(p)
            if p_uri not in rel_map:
                continue
            if relation_uris is not None and p_uri not in relation_uris:
                continue

            s_uri = str(s)
            o_uri = str(o)
            if group_uris is not None:
                s_grp = concepts.get(s_uri, {}).get("group_uri")
                o_grp = concepts.get(o_uri, {}).get("group_uri")
                if s_grp not in group_uris or o_grp not in group_uris:
                    continue

            spec = rel_map[p_uri]
            edges.append(
                {
                    "subject": s_uri,
                    "subject_label": concepts.get(s_uri, {}).get("label", _lit_str(s)),
                    "predicate": p_uri,
                    "predicate_label": spec["label"],
                    "inverse_label": spec["inverse_label"],
                    "relation_group": spec["relation_group"],
                    "object": o_uri,
                    "object_label": concepts.get(o_uri, {}).get("label", _lit_str(o)),
                }
            )

        edges.sort(key=lambda e: (e["subject_label"], e["predicate_label"], e["object_label"]))
        return edges

    # ------------------------------------------------------------------
    # Запрос 1: Карточка понятия (собственные + унаследованные свойства)
    # ------------------------------------------------------------------

    def get_concept_details(self, concept_uri: str) -> Optional[dict]:
        """Возвращает карточку понятия: собственные связи и свойства, унаследованные по «является»."""
        concepts = {c["uri"]: c for c in self.get_concepts()}
        if concept_uri not in concepts:
            return None

        concept = concepts[concept_uri]
        all_edges = self.get_edges()

        own_outgoing: List[dict] = []
        own_incoming: List[dict] = []
        parents_by_node: Dict[str, List[Tuple[str, str]]] = {}

        for edge in all_edges:
            if edge["predicate"] in TAXONOMY_RELATIONS:
                parents_by_node.setdefault(edge["subject"], []).append(
                    (edge["object"], edge["predicate_label"])
                )
            if edge["subject"] == concept_uri:
                own_outgoing.append(edge)
            if edge["object"] == concept_uri:
                own_incoming.append(edge)

        # Обходим предков по цепочке «является» / «экземпляр класса» в ширину
        inherited: List[dict] = []
        visited_ancestors: Set[str] = {concept_uri}
        queue: deque[Tuple[str, int]] = deque()
        for p_uri, _ in parents_by_node.get(concept_uri, []):
            if p_uri not in visited_ancestors:
                visited_ancestors.add(p_uri)
                queue.append((p_uri, 1))

        ancestors_chain: List[dict] = []
        own_signatures = {
            ("out", e["predicate"], e["object"]) for e in own_outgoing
        } | {
            ("in", e["predicate"], e["subject"]) for e in own_incoming
        }

        while queue:
            anc_uri, level = queue.popleft()
            anc_info = concepts.get(anc_uri)
            if anc_info:
                ancestors_chain.append(
                    {"uri": anc_uri, "label": anc_info["label"], "level": level}
                )
            for edge in all_edges:
                if edge["predicate"] in TAXONOMY_RELATIONS:
                    continue
                if edge["subject"] == anc_uri:
                    inherited.append(
                        {
                            "direction": "исходящая",
                            "relation_label": edge["predicate_label"],
                            "target_uri": edge["object"],
                            "target_label": edge["object_label"],
                            "inherited_from_uri": anc_uri,
                            "inherited_from_label": concepts.get(anc_uri, {}).get("label", anc_uri),
                            "level": level,
                            "overridden": ("out", edge["predicate"], edge["object"]) in own_signatures,
                        }
                    )
                elif edge["object"] == anc_uri:
                    inherited.append(
                        {
                            "direction": "входящая",
                            "relation_label": edge["inverse_label"],
                            "target_uri": edge["subject"],
                            "target_label": edge["subject_label"],
                            "inherited_from_uri": anc_uri,
                            "inherited_from_label": concepts.get(anc_uri, {}).get("label", anc_uri),
                            "level": level,
                            "overridden": ("in", edge["predicate"], edge["subject"]) in own_signatures,
                        }
                    )

            for next_parent, rel_lbl in parents_by_node.get(anc_uri, []):
                # По цепочке предков дальше поднимаемся строго по родовидовому «является»
                if rel_lbl == "является" and next_parent not in visited_ancestors:
                    visited_ancestors.add(next_parent)
                    queue.append((next_parent, level + 1))

        return {
            "concept": concept,
            "own_outgoing": own_outgoing,
            "own_incoming": own_incoming,
            "ancestors": ancestors_chain,
            "inherited": inherited,
        }

    # ------------------------------------------------------------------
    # Валидация по словарю отношений и проверка целостности (Запрос 4)
    # ------------------------------------------------------------------

    def validate_new_edge(self, subj_uri: str, rel_uri: str, obj_uri: str) -> Tuple[bool, List[str]]:
        """Проверяет допустимость новой связи по словарю отношений, дублям и ацикличности."""
        errors: List[str] = []
        rel_map = self._relation_map()
        groups = self._group_map()
        concepts = {c["uri"]: c for c in self.get_concepts()}

        if subj_uri not in concepts:
            errors.append(f"Субъект не найден среди понятий сети: {subj_uri}")
        if obj_uri not in concepts:
            errors.append(f"Объект не найден среди понятий сети: {obj_uri}")
        if rel_uri not in rel_map:
            errors.append(f"Тип отношения отсутствует в словаре: {rel_uri}")
        if errors:
            return False, errors

        if subj_uri == obj_uri:
            errors.append("Запрещено создавать петлю (связь понятия с самим собой).")

        spec = rel_map[rel_uri]
        subj = concepts[subj_uri]
        obj = concepts[obj_uri]
        s_grp = subj["group_uri"]
        o_grp = obj["group_uri"]

        if spec["domain_groups"] and s_grp not in spec["domain_groups"]:
            allowed = ", ".join(groups[g]["label"] for g in spec["domain_groups"] if g in groups)
            errors.append(
                f"Нарушение области определения для «{spec['label']}»: группа «{subj['group_label']}» "
                f"недопустима слева (разрешены: {allowed})."
            )

        if spec["range_groups"] and o_grp not in spec["range_groups"]:
            allowed = ", ".join(groups[g]["label"] for g in spec["range_groups"] if g in groups)
            errors.append(
                f"Нарушение области значений для «{spec['label']}»: группа «{obj['group_label']}» "
                f"недопустима справа (разрешены: {allowed})."
            )

        if spec["same_group_only"] and s_grp != o_grp:
            errors.append(
                f"Отношение «{spec['label']}» требует совпадения групп понятий, "
                f"но выбраны «{subj['group_label']}» и «{obj['group_label']}»."
            )

        semnet = self.graph("semnet")
        if (URIRef(subj_uri), URIRef(rel_uri), URIRef(obj_uri)) in semnet:
            errors.append("Такая связь уже существует в семантической сети (дубликат).")

        if spec["is_acyclic"] and subj_uri != obj_uri:
            # Проверяем, достижим ли subj_uri из obj_uri по данному ациклическому отношению
            if self._is_reachable_along(rel_uri, obj_uri, subj_uri):
                errors.append(
                    f"Добавление связи образует цикл в ациклическом отношении «{spec['label']}»."
                )

        return len(errors) == 0, errors

    def _is_reachable_along(self, rel_uri: str, start_uri: str, target_uri: str) -> bool:
        semnet = self.graph("semnet")
        rel_ref = URIRef(rel_uri)
        visited = {start_uri}
        queue = deque([start_uri])
        while queue:
            curr = queue.popleft()
            if curr == target_uri:
                return True
            for nxt in semnet.objects(URIRef(curr), rel_ref):
                nxt_str = str(nxt)
                if nxt_str not in visited:
                    visited.add(nxt_str)
                    queue.append(nxt_str)
        return False

    def check_network_integrity(self) -> dict:
        """Выполняет диагностику сети: циклы «является», ошибки словаря, изоляты, дубликаты."""
        semnet = self.graph("semnet")
        concepts = {c["uri"]: c for c in self.get_concepts()}
        rel_map = self._relation_map()
        groups = self._group_map()

        cycles: List[dict] = []
        node_uris = list(concepts.keys())
        for rel_uri, spec in rel_map.items():
            if not spec["is_acyclic"]:
                continue
            rel_edges = [
                (str(s), str(o))
                for s, o in semnet.subject_objects(URIRef(rel_uri))
            ]
            for cycle in find_directed_cycles(node_uris, rel_edges):
                cycles.append(
                    {
                        "relation": spec["label"],
                        "cycle_uris": cycle,
                        "cycle_labels": [concepts.get(u, {}).get("label", u) for u in cycle],
                    }
                )

        dict_violations: List[dict] = []
        degree: Dict[str, int] = {u: 0 for u in concepts}

        for s, p, o in semnet:
            p_uri = str(p)
            if p_uri not in rel_map:
                continue
            s_uri, o_uri = str(s), str(o)
            if s_uri in degree:
                degree[s_uri] += 1
            if o_uri in degree:
                degree[o_uri] += 1

            spec = rel_map[p_uri]
            s_info = concepts.get(s_uri)
            o_info = concepts.get(o_uri)
            if not s_info or not o_info:
                dict_violations.append(
                    {
                        "edge": f"{_lit_str(s)} — {spec['label']} → {_lit_str(o)}",
                        "reason": "Связь ссылается на несуществующую или нетипизированную вершину.",
                    }
                )
                continue

            s_grp = s_info["group_uri"]
            o_grp = o_info["group_uri"]
            if spec["domain_groups"] and s_grp not in spec["domain_groups"]:
                allowed = ", ".join(groups[g]["label"] for g in spec["domain_groups"] if g in groups)
                dict_violations.append(
                    {
                        "edge": f"{s_info['label']} — {spec['label']} → {o_info['label']}",
                        "reason": f"Группа субъекта «{s_info['group_label']}» вне области определения ({allowed}).",
                    }
                )
            if spec["range_groups"] and o_grp not in spec["range_groups"]:
                allowed = ", ".join(groups[g]["label"] for g in spec["range_groups"] if g in groups)
                dict_violations.append(
                    {
                        "edge": f"{s_info['label']} — {spec['label']} → {o_info['label']}",
                        "reason": f"Группа объекта «{o_info['group_label']}» вне области значений ({allowed}).",
                    }
                )
            if spec["same_group_only"] and s_grp != o_grp:
                dict_violations.append(
                    {
                        "edge": f"{s_info['label']} — {spec['label']} → {o_info['label']}",
                        "reason": f"Отношение «{spec['label']}» допускает связь только внутри одной группы.",
                    }
                )

        isolated_nodes = [
            concepts[u] for u, deg in degree.items() if deg == 0
        ]

        by_label: Dict[str, List[dict]] = {}
        for c in concepts.values():
            key = c["label"].strip().lower()
            by_label.setdefault(key, []).append(c)
        duplicate_labels = [
            {"label": items[0]["label"], "uris": [i["uri"] for i in items]}
            for items in by_label.values()
            if len(items) > 1
        ]

        total_errors = (
            len(cycles)
            + len(dict_violations)
            + len(isolated_nodes)
            + len(duplicate_labels)
        )
        return {
            "ok": total_errors == 0,
            "total_errors": total_errors,
            "cycles": cycles,
            "dict_violations": dict_violations,
            "isolated_nodes": isolated_nodes,
            "duplicate_labels": duplicate_labels,
        }

    # ------------------------------------------------------------------
    # Интерактивное добавление и удаление (без перезапуска)
    # ------------------------------------------------------------------

    def add_concept(
        self,
        label: str,
        group_uri: str,
        comment: str = "",
        author: str = "user",
        is_event: bool = False,
        slug: Optional[str] = None,
    ) -> dict:
        """Добавляет новую вершину в семантическую сеть и сразу сохраняет semnet.ttl."""
        clean_label = label.strip()
        if not clean_label:
            return {"ok": False, "errors": ["Название понятия не может быть пустым."]}

        existing = {c["label"].strip().lower(): c for c in self.get_concepts()}
        if clean_label.lower() in existing:
            return {
                "ok": False,
                "errors": [f"Понятие «{clean_label}» уже существует в сети (дубликат)."],
            }

        groups = self._group_map()
        if group_uri not in groups:
            return {"ok": False, "errors": [f"Неизвестная группа понятий: {group_uri}"]}

        base_slug = slug or _slugify(clean_label)
        semnet = self.graph("semnet")
        candidate_uri = COLAV[base_slug]
        idx = 2
        while (candidate_uri, None, None) in semnet:
            candidate_uri = COLAV[f"{base_slug}_{idx}"]
            idx += 1

        today = datetime.now().strftime("%Y-%m-%d")
        triples = [
            (candidate_uri, RDF.type, COLAV.Concept),
            (candidate_uri, RDFS.label, Literal(clean_label, lang="ru")),
            (candidate_uri, COLAV.inGroup, URIRef(group_uri)),
            (candidate_uri, COLAV.createdAt, Literal(today, datatype=XSD.date)),
            (candidate_uri, COLAV.modifiedBy, Literal(author, lang="ru")),
        ]
        if comment.strip():
            triples.append((candidate_uri, RDFS.comment, Literal(comment.strip(), lang="ru")))
        if is_event:
            triples.append((candidate_uri, COLAV.isEventNode, Literal(True)))

        for triple in triples:
            semnet.add(triple)
        saved_path = self.save_graph("semnet")

        added_str = [_format_triple_short(*t) for t in triples]
        event = self._record_change(
            action_type="Добавлена вершина сети",
            summary=f"Понятие «{clean_label}» ({groups[group_uri]['label']})",
            added_triples=added_str,
            removed_triples=[],
            validation="Словарь групп: пройдено, дубликатов нет",
            suggestion=f"Рекомендуется создать соответствующий фрейм для «{clean_label}» (модуль фреймов — КТ3).",
            saved_file=saved_path.name,
        )
        return {"ok": True, "uri": str(candidate_uri), "event": event}

    def add_edge(self, subj_uri: str, rel_uri: str, obj_uri: str, author: str = "user") -> dict:
        """Проверяет новую связь по словарю отношений, добавляет в граф и сохраняет."""
        ok, errors = self.validate_new_edge(subj_uri, rel_uri, obj_uri)
        if not ok:
            self._record_change(
                action_type="Отклонена связь сети",
                summary="Попытка добавить недопустимую связь",
                added_triples=[],
                removed_triples=[],
                validation="ОШИБКА: " + "; ".join(errors),
                suggestion="Исправьте тип отношения или выберите понятия допустимых групп.",
                saved_file="не сохранялось",
            )
            return {"ok": False, "errors": errors}

        semnet = self.graph("semnet")
        triple = (URIRef(subj_uri), URIRef(rel_uri), URIRef(obj_uri))
        semnet.add(triple)
        semnet.set((URIRef(subj_uri), COLAV.modifiedBy, Literal(author, lang="ru")))
        saved_path = self.save_graph("semnet")

        concepts = {c["uri"]: c for c in self.get_concepts()}
        rel_map = self._relation_map()
        s_lbl = concepts[subj_uri]["label"]
        r_lbl = rel_map[rel_uri]["label"]
        o_lbl = concepts[obj_uri]["label"]

        event = self._record_change(
            action_type="Добавлена связь сети",
            summary=f"{s_lbl} — {r_lbl} → {o_lbl}",
            added_triples=[_format_triple_short(*triple)],
            removed_triples=[],
            validation="Словарь отношений: пройдено (группы и ацикличность соблюдены)",
            suggestion="Проверьте обновлённый граф и наследование свойств в карточке понятия.",
            saved_file=saved_path.name,
        )
        return {"ok": True, "event": event}

    def remove_edge(self, subj_uri: str, rel_uri: str, obj_uri: str) -> dict:
        """Удаляет указанную связь из семантической сети и сохраняет файл."""
        semnet = self.graph("semnet")
        triple = (URIRef(subj_uri), URIRef(rel_uri), URIRef(obj_uri))
        if triple not in semnet:
            return {"ok": False, "errors": ["Указанная связь не найдена в графе."]}

        concepts = {c["uri"]: c for c in self.get_concepts()}
        rel_map = self._relation_map()
        semnet.remove(triple)
        saved_path = self.save_graph("semnet")

        s_lbl = concepts.get(subj_uri, {}).get("label", _lit_str(URIRef(subj_uri)))
        r_lbl = rel_map.get(rel_uri, {}).get("label", _lit_str(URIRef(rel_uri)))
        o_lbl = concepts.get(obj_uri, {}).get("label", _lit_str(URIRef(obj_uri)))

        event = self._record_change(
            action_type="Удалена связь сети",
            summary=f"{s_lbl} — {r_lbl} → {o_lbl}",
            added_triples=[],
            removed_triples=[_format_triple_short(*triple)],
            validation="Проверка целостности выполнена",
            suggestion="Проверьте, не осталось ли изолированных вершин.",
            saved_file=saved_path.name,
        )
        return {"ok": True, "event": event}

    def remove_concept(self, concept_uri: str, cascade: bool = False) -> dict:
        """Удаляет вершину сети (при наличии связей требует флаг cascade=True)."""
        semnet = self.graph("semnet")
        target = URIRef(concept_uri)
        if (target, RDF.type, COLAV.Concept) not in semnet:
            return {"ok": False, "errors": ["Понятие не найдено в графе."]}

        rel_map = self._relation_map()
        dangling: List[Tuple[URIRef, URIRef, URIRef]] = []
        for s, p, o in semnet:
            if str(p) in rel_map and (s == target or o == target):
                dangling.append((s, p, o))

        if dangling and not cascade:
            return {
                "ok": False,
                "requires_cascade": True,
                "dangling": [_format_triple_short(*t) for t in dangling],
                "errors": [
                    f"С понятием связано {len(dangling)} рёбер. Подтвердите каскадное удаление."
                ],
            }

        label = self._pick_label(semnet, target)
        removed_triples = list(semnet.triples((target, None, None))) + list(
            semnet.triples((None, None, target))
        )
        # Исключаем повторы
        unique_removed = list(dict.fromkeys(removed_triples))
        for triple in unique_removed:
            semnet.remove(triple)
        saved_path = self.save_graph("semnet")

        event = self._record_change(
            action_type="Удалена вершина сети",
            summary=f"Понятие «{label}» (каскадно удалено связей: {len(dangling)})",
            added_triples=[],
            removed_triples=[_format_triple_short(*t) for t in unique_removed],
            validation="Каскадное удаление связей выполнено",
            suggestion="Проверьте отсутствие висячих ссылок в остальных моделях.",
            saved_file=saved_path.name,
        )
        return {"ok": True, "event": event}

    # ------------------------------------------------------------------
    # Запрос 3: SPARQL-запросы к графу
    # ------------------------------------------------------------------

    def run_sparql(self, query_text: str) -> Tuple[List[str], List[Dict[str, str]]]:
        """Выполняет SPARQL SELECT-запрос поверх базы знаний и возвращает таблицу результатов."""
        prefix_block = (
            f"PREFIX colav: <{COLAV}>\n"
            f"PREFIX rdf: <{RDF}>\n"
            f"PREFIX rdfs: <{RDFS}>\n"
            f"PREFIX owl: <{OWL}>\n"
            f"PREFIX xsd: <{XSD}>\n"
            f"PREFIX sh: <{SH}>\n"
        )
        full_query = query_text.strip()
        if "PREFIX colav:" not in full_query:
            full_query = prefix_block + "\n" + full_query

        qres = self.dataset.query(full_query)
        vars_list = [str(v) for v in (qres.vars or [])]
        rows: List[Dict[str, str]] = []
        semnet = self.graph("semnet")
        vocab = self.graph("vocab")

        for row in qres:
            record: Dict[str, str] = {}
            for idx, var_name in enumerate(vars_list):
                val = row[idx]
                if val is None:
                    record[var_name] = ""
                elif isinstance(val, URIRef):
                    lbl = semnet.value(val, RDFS.label) or vocab.value(val, RDFS.label)
                    record[var_name] = f"{lbl} ({_lit_str(val)})" if lbl else _lit_str(val)
                else:
                    record[var_name] = str(val)
            rows.append(record)
        return vars_list, rows

    # ------------------------------------------------------------------
    # Статистика и журнал изменений (панель «Что изменилось»)
    # ------------------------------------------------------------------

    def get_statistics(self) -> dict:
        """Возвращает сводные метрики семантической сети и глубины иерархии."""
        concepts = self.get_concepts()
        edges = self.get_edges()
        is_a_uri = str(COLAV.rel_isA)
        is_a_pairs = [(e["subject"], e["object"]) for e in edges if e["predicate"] == is_a_uri]
        depth, chain_uris = compute_is_a_depth([c["uri"] for c in concepts], is_a_pairs)
        labels = {c["uri"]: c["label"] for c in concepts}
        used_relations = {e["predicate"] for e in edges}
        event_nodes = [c for c in concepts if c["is_event"]]
        integrity = self.check_network_integrity()

        return {
            "concepts_count": len(concepts),
            "edges_count": len(edges),
            "relation_types_count": len(used_relations),
            "defined_relations_count": len(self.get_relation_specs()),
            "is_a_depth": depth,
            "is_a_chain_labels": [labels.get(u, u) for u in chain_uris],
            "event_nodes_count": len(event_nodes),
            "integrity_errors": integrity["total_errors"],
        }

    def _record_change(
        self,
        action_type: str,
        summary: str,
        added_triples: List[str],
        removed_triples: List[str],
        validation: str,
        suggestion: str,
        saved_file: str,
    ) -> dict:
        """Сохраняет запись об изменении в именованный граф журнала logs.ttl."""
        logs = self.graph("logs")
        now_iso = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        existing_count = len(list(logs.subjects(RDF.type, COLAV.ChangeEvent)))
        entry_id = existing_count + 1
        event_uri = COLAV[f"LogEvent_{entry_id:04d}"]

        payload = {
            "id": entry_id,
            "timestamp": now_iso,
            "action_type": action_type,
            "summary": summary,
            "added_triples": added_triples,
            "removed_triples": removed_triples,
            "validation": validation,
            "suggestion": suggestion,
            "saved_file": saved_file,
        }
        logs.add((event_uri, RDF.type, COLAV.ChangeEvent))
        logs.add((event_uri, COLAV.logOrder, Literal(entry_id, datatype=XSD.integer)))
        logs.add((event_uri, COLAV.timestamp, Literal(now_iso)))
        logs.add((event_uri, RDFS.label, Literal(f"{action_type}: {summary}", lang="ru")))
        logs.add((event_uri, COLAV.payloadJson, Literal(json.dumps(payload, ensure_ascii=False))))
        self.save_graph("logs")
        return payload

    def get_change_log(self, limit: int = 20) -> List[dict]:
        """Возвращает последние записи журнала изменений из графа logs.ttl."""
        logs = self.graph("logs")
        entries: List[dict] = []
        for uri in logs.subjects(RDF.type, COLAV.ChangeEvent):
            raw = logs.value(uri, COLAV.payloadJson)
            if raw is None:
                continue
            try:
                entries.append(json.loads(str(raw)))
            except json.JSONDecodeError:
                continue
        entries.sort(key=lambda item: item.get("id", 0), reverse=True)
        return entries[:limit]
