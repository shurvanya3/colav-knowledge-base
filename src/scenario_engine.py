"""Движок пошагового исполнения фреймов-сценариев COLAV."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
import json
from typing import Any, Dict, List, Optional

from rdflib import Literal, URIRef
from rdflib.namespace import RDF, RDFS, XSD

from kb_store import COLAV, KnowledgeBaseStore, _lit_str
from rule_engine import RuleEngine, trigger_if_added


@dataclass
class SceneSpec:
    uri: str
    label: str
    order: int
    is_atypical: bool
    is_terminal: bool
    precondition: str
    action: str
    expected_result: str
    required_slots: List[str]
    next_default: Optional[str]
    next_alt: Optional[str]
    branch_condition: str
    branch_rule: Optional[str]


@dataclass
class ScenarioStepLog:
    step_num: int
    scene_uri: str
    scene_label: str
    is_atypical: bool
    inputs: Dict[str, Any]
    daemon_events: List[str]
    fired_rules: List[str]
    next_scene_uri: Optional[str]
    transition_reason: str


class ScenarioEngine:
    """Пошаговое исполнение фрейм-сценария с созданием экземпляра и ветвлением по правилам."""

    def __init__(self, store: KnowledgeBaseStore, rule_engine: Optional[RuleEngine] = None) -> None:
        self.store = store
        self.rule_engine = rule_engine or RuleEngine(store)
        self.active_instance_uri: Optional[str] = None
        self.active_obs_uri: Optional[str] = None
        self.current_scene_uri: Optional[str] = None
        self.step_logs: List[ScenarioStepLog] = []
        self.finished: bool = False

    def list_scenarios(self) -> List[Dict[str, str]]:
        sg = self.store.graph("scenarios")
        out: List[Dict[str, str]] = []
        for s_uri in sg.subjects(RDF.type, COLAV.Scenario):
            out.append({"uri": str(s_uri), "label": _lit_str(sg.value(s_uri, RDFS.label) or s_uri)})
        return out

    def get_scenes(self, scenario_uri: str) -> List[SceneSpec]:
        sg = self.store.graph("scenarios")
        sc_uri = URIRef(scenario_uri)
        scenes: List[SceneSpec] = []
        for scene_uri in sg.objects(sc_uri, COLAV.hasScene):
            req_raw = _lit_str(sg.value(scene_uri, COLAV.requiredSlots) or "")
            req_slots = [s.strip() for s in req_raw.split(",") if s.strip()]
            order_val = sg.value(scene_uri, COLAV.sceneOrder)
            atyp_val = sg.value(scene_uri, COLAV.isAtypical)
            term_val = sg.value(scene_uri, COLAV.isTerminal)
            scenes.append(
                SceneSpec(
                    uri=str(scene_uri),
                    label=_lit_str(sg.value(scene_uri, RDFS.label) or scene_uri),
                    order=int(order_val) if order_val is not None else 0,
                    is_atypical=str(atyp_val).lower() == "true",
                    is_terminal=str(term_val).lower() == "true",
                    precondition=_lit_str(sg.value(scene_uri, COLAV.slotPrecondition) or ""),
                    action=_lit_str(sg.value(scene_uri, COLAV.slotAction) or ""),
                    expected_result=_lit_str(sg.value(scene_uri, COLAV.slotExpectedResult) or ""),
                    required_slots=req_slots,
                    next_default=str(sg.value(scene_uri, COLAV.nextSceneDefault)) if sg.value(scene_uri, COLAV.nextSceneDefault) else None,
                    next_alt=str(sg.value(scene_uri, COLAV.nextSceneAlt)) if sg.value(scene_uri, COLAV.nextSceneAlt) else None,
                    branch_condition=_lit_str(sg.value(scene_uri, COLAV.branchCondition) or ""),
                    branch_rule=str(sg.value(scene_uri, COLAV.branchRule)) if sg.value(scene_uri, COLAV.branchRule) else None,
                )
            )
        scenes.sort(key=lambda x: x.order)
        return scenes

    def start_scenario(self, scenario_uri: str = str(COLAV.CollisionAvoidanceScenario)) -> SceneSpec:
        """Создаёт фрейм-экземпляр сценария и рабочий фрейм наблюдения."""
        sg = self.store.graph("scenarios")
        fg = self.store.graph("frames")
        ts = datetime.now(timezone.utc).strftime("%Y%m%d%H%M%S%f")

        inst_uri = COLAV[f"ScenarioInstance_{ts}"]
        obs_uri = COLAV[f"ScenarioObs_{ts}"]

        sg.add((inst_uri, RDF.type, COLAV.ScenarioInstance))
        sg.add((inst_uri, COLAV.instanceOfScenario, URIRef(scenario_uri)))
        sg.add((inst_uri, COLAV.startedAt, Literal(datetime.now(timezone.utc).isoformat(), datatype=XSD.dateTime)))

        fg.add((obs_uri, RDF.type, COLAV.ObstacleObservationFrame))
        fg.add((obs_uri, RDFS.label, Literal(f"Наблюдение сценария {ts}", lang="ru")))
        fg.add((obs_uri, COLAV.slotEntityId, Literal(f"obs_{ts}", datatype=XSD.string)))

        start_scene = sg.value(URIRef(scenario_uri), COLAV.startScene)
        self.active_instance_uri = str(inst_uri)
        self.active_obs_uri = str(obs_uri)
        self.current_scene_uri = str(start_scene)
        self.step_logs = []
        self.finished = False

        scenes = {s.uri: s for s in self.get_scenes(scenario_uri)}
        return scenes[self.current_scene_uri]

    @staticmethod
    def _to_literal(val: Any) -> Literal:
        if isinstance(val, bool):
            return Literal(val, datatype=XSD.boolean)
        if isinstance(val, int):
            return Literal(val, datatype=XSD.integer)
        if isinstance(val, float):
            return Literal(Decimal(str(val)), datatype=XSD.decimal)
        s = str(val).strip()
        if s.lower() in ("true", "false"):
            return Literal(s.lower() == "true", datatype=XSD.boolean)
        try:
            f = float(s)
            return Literal(Decimal(str(f)), datatype=XSD.decimal)
        except ValueError:
            return Literal(s)

    def execute_step(
        self,
        inputs: Dict[str, Any],
        scenario_uri: str = str(COLAV.CollisionAvoidanceScenario),
        strategy: str = "priority",
    ) -> ScenarioStepLog:
        """Выполняет текущую сцену: заполняет слоты, запускает демоны и правила, выбирает следующую сцену."""
        if not self.current_scene_uri or not self.active_obs_uri:
            self.start_scenario(scenario_uri)

        scenes = {s.uri: s for s in self.get_scenes(scenario_uri)}
        scene = scenes[self.current_scene_uri]
        fg = self.store.graph("frames")
        sg = self.store.graph("scenarios")
        obs_uri = URIRef(self.active_obs_uri)

        daemon_events: List[str] = []
        for slot_name, raw_val in inputs.items():
            pred = COLAV[slot_name]
            fg.remove((obs_uri, pred, None))
            lit = self._to_literal(raw_val)
            fg.add((obs_uri, pred, lit))
            daemon_events.extend(trigger_if_added(fg, obs_uri, pred, lit))

        steps = self.rule_engine.forward_chain(strategy=strategy)
        fired_rules = [st.rule_id for st in steps]

        # Определяем следующую сцену
        next_uri: Optional[str] = scene.next_default
        reason = "Переход по умолчанию"

        if scene.is_terminal:
            next_uri = None
            reason = "Достигнута терминальная сцена"
            self.finished = True
        elif scene.uri == str(COLAV.Scene_01_Capture):
            foe_val = fg.value(obs_uri, COLAV.slotFoeValid)
            if foe_val is not None and str(foe_val).lower() == "false":
                next_uri = scene.next_alt
                reason = "Сработало правило R09 (slotFoeValid = false) -> переход в нетипичную сцену отказа FOE"
            else:
                reason = "Текстура в норме (FOE достоверен) -> оценка угрозы"
        elif scene.uri == str(COLAV.Scene_02_ThreatAssess):
            fsm_val = _lit_str(fg.value(obs_uri, COLAV.slotFsmState) or "")
            if fsm_val == "ALERT_CRITICAL":
                next_uri = scene.next_alt
                reason = "Сработало правило R02 (slotFsmState = ALERT_CRITICAL) -> проверка коридоров"
            else:
                reason = "Угроза не критическая -> штатный полёт"

        log = ScenarioStepLog(
            step_num=len(self.step_logs) + 1,
            scene_uri=scene.uri,
            scene_label=scene.label,
            is_atypical=scene.is_atypical,
            inputs=inputs,
            daemon_events=daemon_events,
            fired_rules=fired_rules,
            next_scene_uri=next_uri,
            transition_reason=reason,
        )
        self.step_logs.append(log)

        if self.active_instance_uri:
            sg.add((URIRef(self.active_instance_uri), COLAV.visitedScene, URIRef(scene.uri)))

        if next_uri:
            self.current_scene_uri = next_uri
        else:
            self.finished = True

        self.store._record_change(
            action_type="Исполнение сценария (КТ4)",
            summary=f"Шаг {log.step_num}: {scene.label} -> {reason}",
            added_triples=[],
            removed_triples=[],
            validation="OK",
            suggestion="",
            saved_file="scenarios.ttl",
        )
        return log

    def export_log_text(self) -> str:
        lines = [f"=== Журнал исполнения сценария ({self.active_instance_uri}) ==="]
        for lg in self.step_logs:
            atyp = " [НЕТИПИЧНАЯ]" if lg.is_atypical else ""
            lines.append(f"Шаг {lg.step_num}: {lg.scene_label}{atyp}")
            lines.append(f"  Ввод: {lg.inputs}")
            if lg.daemon_events:
                lines.append(f"  Демоны: {', '.join(lg.daemon_events)}")
            if lg.fired_rules:
                lines.append(f"  Правила: {', '.join(lg.fired_rules)}")
            lines.append(f"  Переход: {lg.transition_reason}")
        return "\n".join(lines)

    def export_log_json(self) -> str:
        return json.dumps(
            {
                "instance_uri": self.active_instance_uri,
                "finished": self.finished,
                "steps": [asdict(s) for s in self.step_logs],
            },
            ensure_ascii=False,
            indent=2,
        )
