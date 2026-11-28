"""Движок продукционных правил (прямой и обратный вывод, разрешение конфликтов, объяснения)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from rdflib import Graph, Literal, Namespace, URIRef
from rdflib.namespace import RDF, RDFS, XSD

from daemons import IF_ADDED_DAEMONS
from kb_store import COLAV, KnowledgeBaseStore, _format_triple_short, _lit_str


def trigger_if_added(fg: Graph, subj: URIRef, pred: URIRef, val: Any) -> List[str]:
    """Запускает зарегистрированные IF-ADDED демоны для слота."""
    events: List[str] = []
    daemon_name = fg.value(pred, COLAV.onAdded)
    if daemon_name is not None:
        fn = IF_ADDED_DAEMONS.get(str(daemon_name))
        if fn:
            events.extend(fn(fg, subj, pred, val))
    elif pred in (COLAV.slotTtcSec, COLAV.slotSectorRisk):
        events.extend(IF_ADDED_DAEMONS["recalc_inv_ttc_and_risk"](fg, subj, pred, val))
    elif pred == COLAV.slotLatencyMs:
        events.extend(IF_ADDED_DAEMONS["recalc_fps_and_risk"](fg, subj, pred, val))
    return events


@dataclass
class RuleSpec:
    uri: str
    rule_id: str
    label: str
    scope_q: str
    precondition_p: str
    sparql_update: str
    postcondition_n: str
    priority: int
    specificity: int
    rule_source: str
    conflicts_with: List[str] = field(default_factory=list)


@dataclass
class InferenceStep:
    iteration: int
    rule_id: str
    rule_label: str
    added_triples: List[str]
    daemon_events: List[str]
    conflict_resolved: Optional[str] = None


@dataclass
class BackwardQuestion:
    slot_uri: str
    slot_name: str
    question_text: str
    why_asked: str
    target_rule_id: str


@dataclass
class BackwardResult:
    proved: bool
    goal_desc: str
    chain: List[str]
    questions: List[BackwardQuestion]
    explanation: str


class RuleEngine:
    """Собственная реализация прямого и обратного вывода над графом RDF."""

    def __init__(self, store: KnowledgeBaseStore) -> None:
        self.store = store
        self.provenance: Dict[Tuple[str, str, str], str] = {}
        self.trace: List[InferenceStep] = []
        self.conflict_log: List[str] = []
        self.last_questions: List[BackwardQuestion] = []

    def load_rules(self) -> List[RuleSpec]:
        """Загружает все продукционные правила из именованного графа rules."""
        rg = self.store.graph("rules")
        rules: List[RuleSpec] = []
        for r_uri in rg.subjects(RDF.type, COLAV.ProductionRule):
            rule_id = _lit_str(rg.value(r_uri, COLAV.ruleId) or r_uri)
            label = _lit_str(rg.value(r_uri, RDFS.label) or rule_id)
            scope_q = _lit_str(rg.value(r_uri, COLAV.scopeQ) or "")
            pre_p = _lit_str(rg.value(r_uri, COLAV.preconditionP) or "")
            sparql_upd = _lit_str(rg.value(r_uri, COLAV.sparqlUpdate) or "")
            post_n = _lit_str(rg.value(r_uri, COLAV.postconditionN) or "")
            prio_raw = rg.value(r_uri, COLAV.priority)
            spec_raw = rg.value(r_uri, COLAV.specificity)
            src_raw = rg.value(r_uri, COLAV.ruleSource)
            conflicts = [str(c) for c in rg.objects(r_uri, COLAV.conflictsWith)]
            rules.append(
                RuleSpec(
                    uri=str(r_uri),
                    rule_id=rule_id,
                    label=label,
                    scope_q=scope_q,
                    precondition_p=pre_p,
                    sparql_update=sparql_upd,
                    postcondition_n=post_n,
                    priority=int(prio_raw) if prio_raw is not None else 50,
                    specificity=int(spec_raw) if spec_raw is not None else 1,
                    rule_source=str(src_raw) if src_raw else "",
                    conflicts_with=conflicts,
                )
            )
        rules.sort(key=lambda r: r.rule_id)
        return rules

    @staticmethod
    def _extract_where_select(sparql_update: str) -> Optional[str]:
        """Преобразует SPARQL INSERT { ... } WHERE { ... } в SELECT * WHERE { ... } для проверки применимости."""
        m = re.search(r"WHERE\s*\{(.*)\}\s*$", sparql_update, flags=re.IGNORECASE | re.DOTALL)
        if not m:
            return None
        prefix_match = re.match(r"(.*?)(?=INSERT\s*\{)", sparql_update, flags=re.IGNORECASE | re.DOTALL)
        prefixes = prefix_match.group(1) if prefix_match else "PREFIX colav: <http://colav.org/kb#>\n"
        return f"{prefixes}\nSELECT * WHERE {{{m.group(1)}}}"

    @staticmethod
    def _extract_insert_pattern(sparql_update: str) -> Tuple[Optional[str], Optional[str]]:
        """Извлекает (предикат, значение) из блока INSERT { ?x colav:pred val . }."""
        m = re.search(r"INSERT\s*\{([^}]+)\}", sparql_update, flags=re.IGNORECASE | re.DOTALL)
        if not m:
            return None, None
        body = m.group(1).strip()
        pm = re.search(r"colav:(\w+)\s+([^\s.;]+)", body)
        if not pm:
            return None, None
        return pm.group(1), pm.group(2).strip('"')

    def _is_rule_applicable(self, fg: Graph, rule: RuleSpec) -> bool:
        select_q = self._extract_where_select(rule.sparql_update)
        if not select_q:
            return False
        try:
            rows = list(fg.query(select_q))
            return len(rows) > 0
        except Exception:
            return False

    def _select_rule(self, applicable: List[RuleSpec], strategy: str) -> Tuple[RuleSpec, Optional[str]]:
        """Выбирает правило из конфликтного набора согласно стратегии."""
        if len(applicable) == 1:
            return applicable[0], None

        # Проверяем явные или неявные конфликты (одинаковый целевой слот)
        conflict_note: Optional[str] = None
        if strategy == "specificity":
            ordered = sorted(applicable, key=lambda r: (r.specificity, r.priority), reverse=True)
        elif strategy == "novelty":
            ordered = sorted(applicable, key=lambda r: (r.priority, r.rule_id), reverse=True)
        else:  # priority (по умолчанию)
            ordered = sorted(applicable, key=lambda r: (r.priority, r.specificity), reverse=True)

        winner = ordered[0]
        losers = [r.rule_id for r in ordered[1:] if r.uri in winner.conflicts_with or winner.uri in r.conflicts_with]
        if losers:
            conflict_note = (
                f"Конфликт [{winner.rule_id} vs {', '.join(losers)}] "
                f"разрешён по стратегии '{strategy}' в пользу {winner.rule_id} (приоритет {winner.priority})"
            )
            self.conflict_log.append(conflict_note)
        return winner, conflict_note

    def forward_chain(
        self,
        strategy: str = "priority",
        max_iters: int = 25,
        goal_pred: Optional[str] = None,
        goal_val: Optional[str] = None,
        goal_subject: Optional[URIRef] = None,
    ) -> List[InferenceStep]:
        """Прямой вывод от данных до исчерпания правил или достижения цели."""
        fg = self.store.graph("frames")
        rules = self.load_rules()
        self.trace = []
        self.conflict_log = []
        fired_rules: Set[str] = set()

        for it in range(1, max_iters + 1):
            if goal_pred and goal_val:
                pred_uri = COLAV[goal_pred] if not goal_pred.startswith("http") else URIRef(goal_pred)
                for _, _, o in fg.triples((goal_subject, pred_uri, None)):
                    if _lit_str(o) == goal_val:
                        return self.trace

            applicable = [r for r in rules if r.rule_id not in fired_rules and self._is_rule_applicable(fg, r)]
            if not applicable:
                break

            chosen, conflict_note = self._select_rule(applicable, strategy)
            fired_rules.add(chosen.rule_id)

            before = set(fg)
            fg.update(chosen.sparql_update)
            after = set(fg)
            new_triples = sorted(after - before, key=lambda t: str(t))

            added_strs: List[str] = []
            daemon_events: List[str] = []
            for s, p, o in new_triples:
                t_key = (str(s), str(p), str(o))
                self.provenance[t_key] = chosen.rule_id
                added_strs.append(_format_triple_short(s, p, o))
                if isinstance(s, URIRef) and isinstance(p, URIRef):
                    daemon_events.extend(trigger_if_added(fg, s, p, o))

            self.trace.append(
                InferenceStep(
                    iteration=it,
                    rule_id=chosen.rule_id,
                    rule_label=chosen.label,
                    added_triples=added_strs,
                    daemon_events=daemon_events,
                    conflict_resolved=conflict_note,
                )
            )

        if self.trace:
            self.store.save_graph("frames")
            self.store._record_change(
                action_type="Прямой вывод (КТ4)",
                summary=f"Сработало правил: {len(self.trace)}, конфликтов: {len(self.conflict_log)}",
                added_triples=[t for step in self.trace for t in step.added_triples],
                removed_triples=[],
                validation="OK",
                suggestion="",
                saved_file="frames.ttl",
            )
        return self.trace

    def backward_chain(
        self,
        subject_uri: str,
        goal_pred: str,
        goal_val: str,
        provided_facts: Optional[Dict[str, Any]] = None,
    ) -> BackwardResult:
        """Обратный вывод от гипотезы с выявлением недостающих слотов и генерацией вопросов."""
        fg = self.store.graph("frames")
        subj = URIRef(subject_uri) if subject_uri.startswith("http") else COLAV[subject_uri]
        pred = COLAV[goal_pred] if not goal_pred.startswith("http") else URIRef(goal_pred)

        # Проверяем, не доказана ли гипотеза уже в графе
        for _, _, o in fg.triples((subj, pred, None)):
            if _lit_str(o).lower() == str(goal_val).lower():
                return BackwardResult(
                    proved=True,
                    goal_desc=f"{_lit_str(subj)}.{goal_pred} == {goal_val}",
                    chain=[f"Факт уже присутствует в графе: {_lit_str(subj)}.{goal_pred} = {goal_val}"],
                    questions=[],
                    explanation=self.explain_how(str(subj), str(pred), str(o)),
                )

        rules = self.load_rules()
        matching_rules = []
        for r in rules:
            ins_p, ins_v = self._extract_insert_pattern(r.sparql_update)
            if ins_p == goal_pred and (ins_v is None or ins_v.lower() == str(goal_val).lower()):
                matching_rules.append(r)

        if not matching_rules:
            return BackwardResult(
                proved=False,
                goal_desc=f"{_lit_str(subj)}.{goal_pred} == {goal_val}",
                chain=[],
                questions=[],
                explanation=f"Нет правил, порождающих {goal_pred} = {goal_val}.",
            )

        target_rule = sorted(matching_rules, key=lambda r: r.priority, reverse=True)[0]
        # Ищем требуемые слоты в WHERE-блоке правила
        where_slots = re.findall(r"colav:(slot\w+)", target_rule.sparql_update.split("WHERE")[-1])
        missing_questions: List[BackwardQuestion] = []
        chain: List[str] = [f"Цель: доказать {_lit_str(subj)}.{goal_pred} = {goal_val} через правило {target_rule.rule_id}"]

        for slot_name in dict.fromkeys(where_slots):
            if slot_name == goal_pred:
                continue
            slot_uri = COLAV[slot_name]
            val = fg.value(subj, slot_uri)
            if val is None and provided_facts and slot_name in provided_facts:
                val = Literal(provided_facts[slot_name])
                fg.add((subj, slot_uri, val))
            if val is None:
                missing_questions.append(
                    BackwardQuestion(
                        slot_uri=str(slot_uri),
                        slot_name=slot_name,
                        question_text=f"Введите значение слота {slot_name} для {_lit_str(subj)}:",
                        why_asked=(
                            f"Слот {slot_name} необходим для проверки условия правила {target_rule.rule_id} "
                            f"({target_rule.label}) при доказательстве гипотезы {goal_pred} = {goal_val}."
                        ),
                        target_rule_id=target_rule.rule_id,
                    )
                )
            else:
                chain.append(f"Подтверждён факт: {_lit_str(subj)}.{slot_name} = {_lit_str(val)}")

        self.last_questions = missing_questions
        if missing_questions:
            return BackwardResult(
                proved=False,
                goal_desc=f"{_lit_str(subj)}.{goal_pred} == {goal_val}",
                chain=chain,
                questions=missing_questions,
                explanation="Для завершения доказательства требуются ответы пользователя на недостающие слоты.",
            )

        # Все слоты есть — запускаем прямой вывод для фиксации заключения
        self.forward_chain(goal_pred=goal_pred, goal_val=goal_val, goal_subject=subj)
        proved_now = any(_lit_str(o).lower() == str(goal_val).lower() for _, _, o in fg.triples((subj, pred, None)))
        return BackwardResult(
            proved=proved_now,
            goal_desc=f"{_lit_str(subj)}.{goal_pred} == {goal_val}",
            chain=chain + ([f"Правило {target_rule.rule_id} успешно сработало."] if proved_now else []),
            questions=[],
            explanation=self.explain_how(str(subj), str(pred), str(goal_val)) if proved_now else "Условие правила не выполнено.",
        )

    def explain_how(self, subject_uri: str, pred_uri: str, obj_val: str) -> str:
        """Объяснение «Как получено?»: правило-источник и цепочка вывода."""
        for (s, p, o), r_id in self.provenance.items():
            if s == subject_uri and p == pred_uri and _lit_str(Literal(o)) == _lit_str(Literal(obj_val)):
                step = next((st for st in self.trace if st.rule_id == r_id), None)
                if step:
                    return f"Получено по правилу {r_id} ({step.rule_label}) на итерации {step.iteration}."
                return f"Получено по правилу {r_id}."
        return "Исходный факт базы знаний (задан пользователем или загружен из frames.ttl)."

    def explain_why(self, slot_name: str) -> str:
        """Объяснение «Зачем задан вопрос?»."""
        for q in self.last_questions:
            if q.slot_name == slot_name:
                return q.why_asked
        return f"Слот {slot_name} используется для проверки условий продукционных правил."

    def export_trace_text(self) -> str:
        lines = ["=== Трасса прямого вывода COLAV ==="]
        for st in self.trace:
            lines.append(f"[{st.iteration}] {st.rule_id}: {st.rule_label}")
            for t in st.added_triples:
                lines.append(f"   + {t}")
            for d in st.daemon_events:
                lines.append(f"   ~ {d}")
            if st.conflict_resolved:
                lines.append(f"   ! {st.conflict_resolved}")
        return "\n".join(lines)

    def export_trace_json(self) -> str:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "steps": [asdict(s) for s in self.trace],
            "conflicts": self.conflict_log,
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)
