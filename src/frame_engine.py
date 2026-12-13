"""Движок фреймовой модели в графе RDF: наследование U/S/R/O, owlrl, pySHACL, демоны и SPARQL."""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional, Set, Tuple

import owlrl
import pyshacl
from rdflib import Graph, Literal, Namespace, URIRef
from rdflib.namespace import OWL, RDF, RDFS, XSD

from daemons import (
    IF_ADDED_DAEMONS,
    IF_NEEDED_DAEMONS,
    check_dangling_references,
    run_attached_procedure,
)
from kb_store import COLAV, KnowledgeBaseStore, _lit_str, _slugify


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clone_graph(src: Graph) -> Graph:
    g = Graph()
    for prefix, ns in src.namespaces():
        g.bind(prefix, ns)
    for triple in src:
        g.add(triple)
    return g


def _to_typed_literal(value: Any, range_uri: Optional[URIRef]) -> Literal:
    if isinstance(value, Literal):
        return value
    if range_uri == XSD.boolean:
        if isinstance(value, bool):
            return Literal(value, datatype=XSD.boolean)
        return Literal(str(value).strip().lower() in ("true", "1", "да", "yes"), datatype=XSD.boolean)
    if range_uri == XSD.integer:
        return Literal(int(value), datatype=XSD.integer)
    if range_uri == XSD.decimal:
        return Literal(Decimal(str(value)), datatype=XSD.decimal)
    if range_uri == XSD.float:
        return Literal(float(value), datatype=XSD.float)
    return Literal(str(value))


class FrameEngine:
    """Управление фреймовой моделью поверх KnowledgeBaseStore."""

    def __init__(self, store: KnowledgeBaseStore) -> None:
        self.store = store
        self.last_shacl_report: str = "SHACL: проверка не выполнялась"
        self.last_reasoner_summary: str = "owlrl: готов"
        self.last_daemon_events: List[str] = []

    @property
    def frames_graph(self) -> Graph:
        return self.store.graph("frames")

    @property
    def shapes_graph(self) -> Graph:
        return self.store.graph("shapes")

    # ------------------------------------------------------------------
    # Ризонер owlrl и иерархия rdfs:subClassOf
    # ------------------------------------------------------------------

    def _expanded_graph(self, base_graph: Optional[Graph] = None) -> Graph:
        g = _clone_graph(base_graph or self.frames_graph)
        owlrl.DeductiveClosure(owlrl.RDFS_Semantics).expand(g)
        return g

    def get_class_ancestors(self, class_uri: URIRef, expanded: Optional[Graph] = None) -> List[URIRef]:
        """Возвращает предков класса по rdfs:subClassOf (от ближайшего к корню)."""
        g = expanded or self.frames_graph
        visited: Set[URIRef] = set()
        order: List[URIRef] = []
        queue: List[URIRef] = [URIRef(p) for p in g.objects(class_uri, RDFS.subClassOf) if isinstance(p, URIRef)]
        while queue:
            cur = queue.pop(0)
            if cur in visited or cur == class_uri or str(cur).startswith(str(OWL)) or str(cur).startswith(str(RDFS)):
                continue
            visited.add(cur)
            order.append(cur)
            for parent in g.objects(cur, RDFS.subClassOf):
                if isinstance(parent, URIRef) and parent not in visited:
                    queue.append(parent)
        return order

    def compute_hierarchy_depth(self) -> int:
        """Вычисляет максимальную глубину иерархии rdfs:subClassOf среди прототипов."""
        g = self.frames_graph
        classes = set(g.subjects(RDF.type, OWL.Class))

        def _depth(cls: URIRef, seen: Set[URIRef]) -> int:
            parents = [
                p for p in g.objects(cls, RDFS.subClassOf)
                if isinstance(p, URIRef) and p in classes and p not in seen
            ]
            if not parents:
                return 0
            return 1 + max(_depth(p, seen | {cls}) for p in parents)

        return max((_depth(c, set()) for c in classes), default=0)

    # ------------------------------------------------------------------
    # Слоты, метаданные и наследование U/S/R/O
    # ------------------------------------------------------------------

    def get_slot_definitions(self) -> Dict[str, dict]:
        g = self.frames_graph
        slots: Dict[str, dict] = {}
        for prop_type, kind in ((OWL.DatatypeProperty, "datatype"), (OWL.ObjectProperty, "object")):
            for uri in g.subjects(RDF.type, prop_type):
                label = _lit_str(g.value(uri, RDFS.label) or uri)
                domain = g.value(uri, RDFS.domain)
                rng = g.value(uri, RDFS.range)
                inh = _lit_str(g.value(uri, COLAV.inheritance) or "O")
                default_val = g.value(uri, COLAV.defaultValue)
                on_added = g.value(uri, COLAV.onAdded)
                on_removed = g.value(uri, COLAV.onRemoved)
                if_needed = g.value(uri, COLAV.ifNeeded)
                proc = g.value(uri, COLAV.attachedProcedure)
                slots[str(uri)] = {
                    "uri": str(uri),
                    "id": _lit_str(uri),
                    "label": label,
                    "kind": kind,
                    "domain": str(domain) if domain else None,
                    "range": str(rng) if rng else None,
                    "inheritance": inh,
                    "default_value": default_val,
                    "on_added": str(on_added) if on_added else None,
                    "on_removed": str(on_removed) if on_removed else None,
                    "if_needed": str(if_needed) if if_needed else None,
                    "attached_procedure": str(proc) if proc else None,
                }
        return slots

    def _is_prototype(self, uri: URIRef) -> bool:
        g = self.frames_graph
        return (uri, RDF.type, OWL.Class) in g

    def list_prototypes(self) -> List[dict]:
        g = self.frames_graph
        items: List[dict] = []
        for uri in g.subjects(RDF.type, OWL.Class):
            if (uri, RDF.type, COLAV.RolePrototype) in g:
                kind = "role"
            elif (uri, RDF.type, COLAV.SituationFrame) in g:
                kind = "situation"
            else:
                kind = "prototype"
            parents = [_lit_str(p) for p in g.objects(uri, RDFS.subClassOf) if isinstance(p, URIRef)]
            items.append(
                {
                    "uri": str(uri),
                    "id": _lit_str(uri),
                    "label": _lit_str(g.value(uri, RDFS.label) or uri),
                    "kind": kind,
                    "parents": parents,
                }
            )
        items.sort(key=lambda x: (x["kind"], x["label"]))
        return items

    def list_instances(self) -> List[dict]:
        g = self.frames_graph
        classes = set(g.subjects(RDF.type, OWL.Class))
        items: List[dict] = []
        seen: Set[str] = set()
        for s, _, o in g.triples((None, RDF.type, None)):
            if isinstance(s, URIRef) and isinstance(o, URIRef) and o in classes and s not in classes:
                if str(s) in seen:
                    continue
                seen.add(str(s))
                items.append(
                    {
                        "uri": str(s),
                        "id": _lit_str(s),
                        "label": _lit_str(g.value(s, RDFS.label) or s),
                        "class_uri": str(o),
                        "class_label": _lit_str(g.value(o, RDFS.label) or o),
                    }
                )
        items.sort(key=lambda x: (x["class_label"], x["label"]))
        return items

    def get_frame_card(self, frame_uri_str: str, trigger_if_needed: bool = True) -> dict:
        """Возвращает карточку фрейма с собственными и унаследованными слотами (U/S/R/O)."""
        uri = URIRef(frame_uri_str)
        g = self.frames_graph
        expanded = self._expanded_graph(g)
        slot_defs = self.get_slot_definitions()

        is_proto = self._is_prototype(uri)
        if is_proto:
            direct_classes = [uri]
            ancestors = self.get_class_ancestors(uri, expanded)
            class_chain = [uri] + ancestors
            kind = "prototype"
            if (uri, RDF.type, COLAV.RolePrototype) in g:
                kind = "role"
            elif (uri, RDF.type, COLAV.SituationFrame) in g:
                kind = "situation"
        else:
            direct_classes = [
                c for c in g.objects(uri, RDF.type)
                if isinstance(c, URIRef) and (c, RDF.type, OWL.Class) in g
            ]
            ancestors = []
            for dc in direct_classes:
                for anc in self.get_class_ancestors(dc, expanded):
                    if anc not in ancestors:
                        ancestors.append(anc)
            class_chain = direct_classes + ancestors
            kind = "instance"

        class_chain_strs = {str(c) for c in class_chain}
        slots_out: List[dict] = []
        daemon_events: List[str] = []

        for slot_uri_str, sdef in slot_defs.items():
            domain_str = sdef["domain"]
            if domain_str and domain_str not in class_chain_strs:
                # Проверяем также прямые значения на экземпляре
                if not list(g.objects(uri, URIRef(slot_uri_str))):
                    continue

            slot_uri = URIRef(slot_uri_str)
            direct_vals = list(g.objects(uri, slot_uri))
            method = "прямое значение"
            source = "собственный"
            val_display: Any = None

            if direct_vals:
                val_display = ", ".join(_lit_str(v) for v in direct_vals)
            elif not is_proto and trigger_if_needed and sdef["if_needed"]:
                fn = IF_NEEDED_DAEMONS.get(sdef["if_needed"])
                if fn is not None:
                    computed = fn(g, uri)
                    if computed is not None:
                        val_display = str(computed)
                        method = f"демон IF-NEEDED ({sdef['if_needed']})"
                        source = f"вычислено для {_lit_str(uri)}"
                        daemon_events.append(f"IF-NEEDED({sdef['if_needed']}): {sdef['id']} = {computed}")
                        self.store.save_graph("frames")

            if val_display is None and sdef["default_value"] is not None:
                val_display = _lit_str(sdef["default_value"])
                method = "по умолчанию (defaultValue)"
                dom_label = _lit_str(g.value(URIRef(domain_str), RDFS.label) or domain_str) if domain_str else "прототип"
                source = f"унаследовано от {dom_label}"

            if val_display is None:
                val_display = "—"
                method = "не задано"
                if domain_str and domain_str not in {str(c) for c in direct_classes}:
                    dom_label = _lit_str(g.value(URIRef(domain_str), RDFS.label) or domain_str)
                    source = f"унаследовано от {dom_label}"

            daemon_tags: List[str] = []
            if sdef["on_added"]:
                daemon_tags.append(f"IF-ADDED: {sdef['on_added']}")
            if sdef["if_needed"]:
                daemon_tags.append(f"IF-NEEDED: {sdef['if_needed']}")
            if sdef["on_removed"]:
                daemon_tags.append(f"IF-REMOVED: {sdef['on_removed']}")
            if sdef["attached_procedure"]:
                daemon_tags.append(f"PROC: {sdef['attached_procedure']}")

            slots_out.append(
                {
                    "slot_uri": slot_uri_str,
                    "slot_id": sdef["id"],
                    "slot_label": sdef["label"],
                    "value": val_display,
                    "value_type": _lit_str(sdef["range"]) if sdef["range"] else "Any",
                    "inheritance": sdef["inheritance"],
                    "source": source,
                    "method": method,
                    "daemon": "; ".join(daemon_tags) if daemon_tags else "—",
                }
            )

        if daemon_events:
            self.last_daemon_events = daemon_events

        linked_concept = self.get_linked_concept(frame_uri_str)
        return {
            "uri": str(uri),
            "id": _lit_str(uri),
            "label": _lit_str(g.value(uri, RDFS.label) or uri),
            "kind": kind,
            "classes": [_lit_str(c) for c in direct_classes],
            "ancestors": [_lit_str(a) for a in ancestors],
            "created_at": _lit_str(g.value(uri, COLAV.createdAt) or "—"),
            "updated_by": _lit_str(g.value(uri, COLAV.updatedBy) or "—"),
            "maps_to_concept": linked_concept,
            "slots": slots_out,
        }

    # ------------------------------------------------------------------
    # Валидация SHACL
    # ------------------------------------------------------------------

    def validate_shacl(self, candidate_graph: Optional[Graph] = None) -> Tuple[bool, str]:
        data_g = candidate_graph or self.frames_graph
        conforms, _, results_text = pyshacl.validate(
            data_g,
            shacl_graph=self.shapes_graph,
            inference="rdfs",
            abort_on_first=False,
        )
        self.last_shacl_report = "SHACL: валидация пройдена успешно" if conforms else results_text
        return bool(conforms), results_text

    # ------------------------------------------------------------------
    # CRUD с валидацией SHACL, демонами IF-ADDED / IF-REMOVED и откатом
    # ------------------------------------------------------------------

    def add_or_update_instance(
        self,
        label: str,
        class_uri_str: str,
        slot_values: Dict[str, Any],
        instance_uri_str: Optional[str] = None,
        author: str = "ShIA",
    ) -> Tuple[bool, str, Optional[str]]:
        """Создаёт или обновляет фрейм-экземпляр с проверкой SHACL и запуском IF-ADDED."""
        candidate = _clone_graph(self.frames_graph)
        inst_uri = URIRef(instance_uri_str) if instance_uri_str else COLAV[f"Inst{_slugify(label)}"]
        cls_uri = URIRef(class_uri_str)
        slot_defs = self.get_slot_definitions()

        if (inst_uri, RDF.type, cls_uri) not in candidate:
            candidate.add((inst_uri, RDF.type, cls_uri))
        candidate.remove((inst_uri, RDFS.label, None))
        candidate.add((inst_uri, RDFS.label, Literal(label, lang="ru")))

        if candidate.value(inst_uri, COLAV.createdAt) is None:
            candidate.add((inst_uri, COLAV.createdAt, Literal(_now_iso(), datatype=XSD.dateTime)))
        candidate.remove((inst_uri, COLAV.updatedBy, None))
        candidate.add((inst_uri, COLAV.updatedBy, Literal(author)))

        daemon_logs: List[str] = []
        for slot_uri_str, raw_val in slot_values.items():
            if raw_val is None or str(raw_val).strip() == "":
                continue
            slot_uri = URIRef(slot_uri_str)
            sdef = slot_defs.get(slot_uri_str, {})
            candidate.remove((inst_uri, slot_uri, None))
            if sdef.get("kind") == "object":
                candidate.add((inst_uri, slot_uri, URIRef(str(raw_val))))
            else:
                rng = URIRef(sdef["range"]) if sdef.get("range") else None
                candidate.add((inst_uri, slot_uri, _to_typed_literal(raw_val, rng)))

            if sdef.get("on_added") and sdef["on_added"] in IF_ADDED_DAEMONS:
                logs = IF_ADDED_DAEMONS[sdef["on_added"]](candidate, inst_uri, slot_uri, raw_val)
                daemon_logs.extend(logs)

        conforms, report = self.validate_shacl(candidate)
        if not conforms:
            return False, f"Нарушение SHACL (изменения отменены):\n{report}", None

        # Фиксируем изменения в основном графе
        fg = self.frames_graph
        fg.remove((None, None, None))
        for triple in candidate:
            fg.add(triple)
        self.store.save_graph("frames")
        self.last_daemon_events = daemon_logs
        self.last_reasoner_summary = f"owlrl: глубина иерархии {self.compute_hierarchy_depth()}"
        return True, "Экземпляр успешно сохранён и прошёл проверку SHACL.", str(inst_uri)

    def add_prototype(
        self,
        label: str,
        parent_class_uri_str: str,
        kind: str = "prototype",
        maps_to_concept_uri: Optional[str] = None,
        author: str = "ShIA",
    ) -> Tuple[bool, str, Optional[str]]:
        """Добавляет новый фрейм-прототип в иерархию rdfs:subClassOf."""
        fg = self.frames_graph
        proto_uri = COLAV[f"{_slugify(label)}Frame"]
        fg.add((proto_uri, RDF.type, OWL.Class))
        if kind == "role":
            fg.add((proto_uri, RDF.type, COLAV.RolePrototype))
        elif kind == "situation":
            fg.add((proto_uri, RDF.type, COLAV.SituationFrame))
        else:
            fg.add((proto_uri, RDF.type, COLAV.FramePrototype))

        fg.add((proto_uri, RDFS.subClassOf, URIRef(parent_class_uri_str)))
        fg.add((proto_uri, RDFS.label, Literal(label, lang="ru")))
        fg.add((proto_uri, COLAV.createdAt, Literal(_now_iso(), datatype=XSD.dateTime)))
        fg.add((proto_uri, COLAV.updatedBy, Literal(author)))
        if maps_to_concept_uri:
            fg.add((proto_uri, COLAV.mapsToConcept, URIRef(maps_to_concept_uri)))

        self.store.save_graph("frames")
        self.last_reasoner_summary = f"owlrl: глубина иерархии {self.compute_hierarchy_depth()}"
        return True, f"Прототип «{label}» добавлен.", str(proto_uri)

    def delete_frame(self, frame_uri_str: str, cascade: bool = False) -> Tuple[bool, str, List[Tuple[str, str, str]]]:
        """Удаляет фрейм с вызовом демона IF-REMOVED для поиска висячих ссылок."""
        fg = self.frames_graph
        target = URIRef(frame_uri_str)
        dangling = check_dangling_references(fg, target)
        if dangling and not cascade:
            self.last_daemon_events = [f"IF-REMOVED: обнаружено висячих ссылок: {len(dangling)}"]
            return False, "Удаление заблокировано: обнаружены висячие ссылки.", dangling

        if cascade:
            for s, p, o in list(fg.triples((None, None, target))):
                fg.remove((s, p, o))
        fg.remove((target, None, None))
        self.store.save_graph("frames")
        self.last_daemon_events = [f"IF-REMOVED: удалён { _lit_str(target) } (cascade={cascade})"]
        return True, "Фрейм удалён.", dangling

    # ------------------------------------------------------------------
    # Присоединённые процедуры, SPARQL и связь semnet <-> frames
    # ------------------------------------------------------------------

    def execute_attached_procedure(self, proc_name: str, instance_uri_str: str) -> Dict[str, Any]:
        res = run_attached_procedure(proc_name, self.frames_graph, URIRef(instance_uri_str))
        self.store.save_graph("frames")
        self.last_daemon_events = [f"PROC({proc_name}): {res.get('slot')} = {res.get('value')}"]
        return res

    def run_sparql(self, query_str: str) -> List[Dict[str, str]]:
        qres = self.frames_graph.query(query_str)
        vars_list = [str(v) for v in qres.vars] if qres.vars else []
        rows: List[Dict[str, str]] = []
        for row in qres:
            rows.append({v: _lit_str(row[idx]) for idx, v in enumerate(vars_list)})
        return rows

    def get_linked_concept(self, frame_uri_str: str) -> Optional[str]:
        uri = URIRef(frame_uri_str)
        fg = self.frames_graph
        concept = fg.value(uri, COLAV.mapsToConcept)
        if concept:
            return str(concept)
        for cls in fg.objects(uri, RDF.type):
            if isinstance(cls, URIRef):
                c2 = fg.value(cls, COLAV.mapsToConcept)
                if c2:
                    return str(c2)
        return None

    def get_linked_frames(self, concept_uri_str: str) -> List[str]:
        concept_uri = URIRef(concept_uri_str)
        fg = self.frames_graph
        sn = self.store.graph("semnet")
        found: Set[str] = set()
        for s in fg.subjects(COLAV.mapsToConcept, concept_uri):
            found.add(str(s))
        for o in sn.objects(concept_uri, COLAV.correspondsToFrame):
            found.add(str(o))
        return sorted(found)

    def find_frames_by_concept(self, concept_uri_str: str) -> List[dict]:
        """Возвращает метаданные фреймов (id, label, uri), связанных с понятием."""
        fg = self.frames_graph
        results: List[dict] = []
        for frame_uri_str in self.get_linked_frames(concept_uri_str):
            uri = URIRef(frame_uri_str)
            local_id = frame_uri_str.rsplit("#", 1)[-1].rsplit("/", 1)[-1]
            lbl = _lit_str(fg.value(uri, RDFS.label)) or local_id
            results.append({"uri": frame_uri_str, "id": local_id, "label": lbl})
        return results

    def get_frames_graph_data(self) -> Tuple[List[dict], List[dict]]:
        """Возвращает узлы и рёбра для визуализации сети фреймов."""
        g = self.frames_graph
        nodes: List[dict] = []
        edges: List[dict] = []

        for p in self.list_prototypes():
            nodes.append({"id": p["uri"], "label": p["label"], "kind": p["kind"]})
            for parent_uri in g.objects(URIRef(p["uri"]), RDFS.subClassOf):
                if isinstance(parent_uri, URIRef):
                    edges.append({"source": p["uri"], "target": str(parent_uri), "label": "subClassOf"})

        for inst in self.list_instances():
            nodes.append({"id": inst["uri"], "label": inst["label"], "kind": "instance"})
            edges.append({"source": inst["uri"], "target": inst["class_uri"], "label": "rdf:type"})
            for s, p, o in g.triples((URIRef(inst["uri"]), None, None)):
                if isinstance(o, URIRef) and p != RDF.type and p != COLAV.mapsToConcept:
                    edges.append({"source": str(s), "target": str(o), "label": _lit_str(p)})

        return nodes, edges

    def get_statistics(self) -> Dict[str, int]:
        protos = self.list_prototypes()
        insts = self.list_instances()
        return {
            "prototypes_object": sum(1 for p in protos if p["kind"] == "prototype"),
            "prototypes_role": sum(1 for p in protos if p["kind"] == "role"),
            "situations": sum(1 for p in protos if p["kind"] == "situation"),
            "instances": len(insts),
            "slots": len(self.get_slot_definitions()),
            "hierarchy_depth": self.compute_hierarchy_depth(),
        }
