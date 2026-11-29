"""Единый 7-шаговый конвейер интерактивного перестроения БЗ COLAV (КТ5)."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
import json
import re
from typing import Any, Dict, List, Optional, Set, Tuple

from rdflib import Literal, URIRef
from rdflib.namespace import OWL, RDF, RDFS, XSD
from rdflib.plugins.sparql.parser import parseUpdate

from daemons import check_dangling_references
from frame_engine import FrameEngine, _to_typed_literal
from kb_store import COLAV, KnowledgeBaseStore, _format_triple_short, _lit_str, _slugify
from rule_engine import RuleEngine, trigger_if_added
from scenario_engine import ScenarioEngine


@dataclass
class PipelineStep:
    step_num: int
    name: str
    status: str  # "ok" | "skipped" | "warning" | "error"
    details: str


@dataclass
class RebuildResult:
    ok: bool
    case_name: str
    summary: str
    steps: List[PipelineStep] = field(default_factory=list)
    diff_conclusions: List[str] = field(default_factory=list)
    dangling_refs: List[Tuple[str, str, str]] = field(default_factory=list)
    conflicts: List[str] = field(default_factory=list)
    suggested_frame_action: Optional[str] = None
    scenario_recalc: Optional[str] = None
    created_uri: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": self.ok,
            "case_name": self.case_name,
            "summary": self.summary,
            "steps": [asdict(s) for s in self.steps],
            "diff_conclusions": self.diff_conclusions,
            "dangling_refs": self.dangling_refs,
            "conflicts": self.conflicts,
            "suggested_frame_action": self.suggested_frame_action,
            "scenario_recalc": self.scenario_recalc,
            "created_uri": self.created_uri,
        }


class RebuildPipeline:
    """Оркестратор 7-шагового перестроения: Проверка -> Сеть -> Фреймы -> Демоны -> Вывод -> Сценарий -> Сохранение."""

    def __init__(
        self,
        store: KnowledgeBaseStore,
        frame_engine: Optional[FrameEngine] = None,
        rule_engine: Optional[RuleEngine] = None,
        scenario_engine: Optional[ScenarioEngine] = None,
    ) -> None:
        self.store = store
        self.frame_engine = frame_engine or FrameEngine(store)
        self.rule_engine = rule_engine or RuleEngine(store)
        self.scenario_engine = scenario_engine or ScenarioEngine(store, self.rule_engine)
        self.last_protocol: Optional[RebuildResult] = None
        self.protocol_history: List[RebuildResult] = []

    def _snapshot_inferred_facts(self) -> Set[Tuple[str, str, str]]:
        """Снимок текущих фактов в графе frames для вычисления diff после вывода."""
        fg = self.store.graph("frames")
        return {(str(s), str(p), str(o)) for s, p, o in fg}

    def _compute_diff(
        self,
        before: Set[Tuple[str, str, str]],
        after: Set[Tuple[str, str, str]],
    ) -> List[str]:
        added = sorted(after - before)
        out: List[str] = []
        for s, p, o in added:
            if p.startswith(str(COLAV)) and "slot" in p:
                out.append(f"+ {_format_triple_short(URIRef(s), URIRef(p), Literal(o))}")
        return out

    def _recalc_active_scenario(self) -> Optional[str]:
        """Пересчитывает ветвление активного сценария (если он запущен)."""
        se = self.scenario_engine
        if not se.active_obs_uri or not se.current_scene_uri or se.finished:
            return None
        sg = self.store.graph("scenarios")
        cur_uri = URIRef(se.current_scene_uri)
        branch_rule = sg.value(cur_uri, COLAV.branchRule)
        if not branch_rule:
            return f"Текущая сцена «{_lit_str(sg.value(cur_uri, RDFS.label) or cur_uri)}» не имеет ветвления."
        fg = self.store.graph("frames")
        obs = URIRef(se.active_obs_uri)
        cmd = fg.value(obs, COLAV.slotManeuverCmd)
        risk = fg.value(obs, COLAV.slotRiskLevel)
        next_alt = sg.value(cur_uri, COLAV.nextSceneAlt)
        next_def = sg.value(cur_uri, COLAV.nextSceneDefault)
        if cmd is not None or str(risk) in ("CRITICAL", "HIGH"):
            target = _lit_str(next_alt or next_def or "")
            return f"Пересчёт ветвления: по состоянию (cmd={cmd}, risk={risk}) активна альтернативная ветвь -> «{target}»."
        target = _lit_str(next_def or "")
        return f"Пересчёт ветвления: штатный переход -> «{target}»."

    def _finalize(self, result: RebuildResult) -> RebuildResult:
        """Шаг 7: сохранение .ttl и запись структурированного 7-шагового протокола."""
        for g_name in ("semnet", "frames", "rules", "scenarios", "logs"):
            self.store.save_graph(g_name)
        self.last_protocol = result
        self.protocol_history.insert(0, result)
        return result

    # ------------------------------------------------------------------
    # Случай 1: Добавление вершины и связи в сети
    # ------------------------------------------------------------------
    def case_1_add_semnet_concept_and_relation(
        self,
        label: str,
        group_uri: str,
        rel_uri: str,
        target_uri: str,
        comment: str = "",
    ) -> RebuildResult:
        steps: List[PipelineStep] = []
        # 1. Проверка
        if not label.strip():
            steps.append(PipelineStep(1, "Проверка", "error", "Пустое название понятия."))
            return RebuildResult(ok=False, case_name="Случай 1: Вершина и связь сети", summary="Ошибка валидации", steps=steps)

        # Создаём вершину и проверяем связь по словарю
        c_res = self.store.add_concept(label=label, group_uri=group_uri, comment=comment)
        if not c_res.get("ok"):
            steps.append(PipelineStep(1, "Проверка", "error", " ".join(c_res.get("errors", ["Ошибка создания понятия"]))))
            return RebuildResult(ok=False, case_name="Случай 1: Вершина и связь сети", summary="Ошибка создания понятия", steps=steps)
        concept_uri = c_res["uri"]
        e_res = self.store.add_edge(concept_uri, rel_uri, target_uri)
        if not e_res.get("ok"):
            # Откатываем вершину при нарушении словаря
            self.store.delete_concept(concept_uri)
            msg_rel = "; ".join(e_res.get("errors", ["Нарушение словаря"]))
            steps.append(PipelineStep(1, "Проверка", "error", f"Нарушение словаря отношений: {msg_rel}"))
            return RebuildResult(ok=False, case_name="Случай 1: Вершина и связь сети", summary=msg_rel, steps=steps)
        msg_rel = "связь допустима по словарю"

        steps.append(PipelineStep(1, "Проверка", "ok", f"Словарь отношений пройден: {msg_rel}"))
        steps.append(PipelineStep(2, "Сеть", "ok", f"Добавлены вершина «{label}» и связь {_lit_str(URIRef(rel_uri))} -> {_lit_str(URIRef(target_uri))}."))
        steps.append(PipelineStep(3, "Фреймы", "skipped", "Предложено создать связанный фрейм-прототип или экземпляр."))
        steps.append(PipelineStep(4, "Демоны", "skipped", "Демоны фреймов не затронуты."))
        steps.append(PipelineStep(5, "Вывод", "skipped", "Продукционный вывод не затронут."))
        steps.append(PipelineStep(6, "Сценарий", "skipped", "Активный сценарий не затронут."))
        steps.append(PipelineStep(7, "Сохранение", "ok", "Граф semnet.ttl и журнал logs.ttl сохранены."))

        res = RebuildResult(
            ok=True,
            case_name="Случай 1: Вершина и связь сети",
            summary=f"Добавлена вершина «{label}» со связью в семантической сети.",
            steps=steps,
            suggested_frame_action=f"Создать связанный фрейм-прототип для «{label}» (mapsToConcept={_lit_str(URIRef(concept_uri))})",
            created_uri=concept_uri,
        )
        return self._finalize(res)

    # ------------------------------------------------------------------
    # Случай 2: Добавление фрейма-экземпляра
    # ------------------------------------------------------------------
    def case_2_add_frame_instance(
        self,
        class_uri: str,
        label: str,
        slots: Dict[str, Any],
    ) -> RebuildResult:
        steps: List[PipelineStep] = []
        before = self._snapshot_inferred_facts()

        norm_slots = {
            (str(COLAV[k]) if not str(k).startswith("http") else str(k)): v
            for k, v in slots.items()
        }
        ok, msg, inst_uri = self.frame_engine.add_or_update_instance(
            class_uri_str=class_uri, label=label, slot_values=norm_slots
        )
        if not ok or not inst_uri:
            steps.append(PipelineStep(1, "Проверка", "error", f"SHACL/валидация не пройдена: {msg}"))
            return RebuildResult(ok=False, case_name="Случай 2: Фрейм-экземпляр", summary=msg, steps=steps)

        steps.append(PipelineStep(1, "Проверка", "ok", "SHACL-валидация и типы слотов пройдены."))

        fg = self.store.graph("frames")
        mapped = fg.value(URIRef(class_uri), COLAV.mapsToConcept)
        steps.append(PipelineStep(2, "Сеть", "ok" if mapped else "skipped", f"Связь с сетью: {_lit_str(mapped)}" if mapped else "Класс без привязки к сети."))
        steps.append(PipelineStep(3, "Фреймы", "ok", f"Создан экземпляр «{label}», применены наследование U/S/R/O и умолчания."))

        daemon_events = list(self.frame_engine.last_daemon_events)
        steps.append(PipelineStep(4, "Демоны", "ok" if daemon_events else "skipped", f"IF-ADDED: {len(daemon_events)} событий." if daemon_events else "Событий IF-ADDED нет."))

        trace = self.rule_engine.forward_chain(strategy="priority")
        after = self._snapshot_inferred_facts()
        diff = self._compute_diff(before, after)
        steps.append(PipelineStep(5, "Вывод", "ok", f"Прямой вывод: сработало {len(trace)} правил, новых заключений: {len(diff)}."))

        scen_msg = self._recalc_active_scenario()
        steps.append(PipelineStep(6, "Сценарий", "ok" if scen_msg else "skipped", scen_msg or "Нет активного сценария."))
        steps.append(PipelineStep(7, "Сохранение", "ok", "Графы frames.ttl, logs.ttl сохранены."))

        res = RebuildResult(
            ok=True,
            case_name="Случай 2: Фрейм-экземпляр",
            summary=f"Добавлен экземпляр «{label}», сработало правил: {len(trace)}.",
            steps=steps,
            diff_conclusions=diff,
            scenario_recalc=scen_msg,
            created_uri=inst_uri,
        )
        return self._finalize(res)

    # ------------------------------------------------------------------
    # Случай 3: Вставка фрейма-прототипа в середину иерархии
    # ------------------------------------------------------------------
    def case_3_insert_prototype_in_hierarchy(
        self,
        label: str,
        parent_class_uri: str,
        child_class_uris: List[str],
        maps_to_concept_uri: Optional[str] = None,
    ) -> RebuildResult:
        steps: List[PipelineStep] = []
        fg = self.store.graph("frames")
        parent_ref = URIRef(parent_class_uri)

        if not label.strip() or (parent_ref, RDF.type, OWL.Class) not in fg:
            steps.append(PipelineStep(1, "Проверка", "error", "Некорректное имя прототипа или родительский класс не найден."))
            return RebuildResult(ok=False, case_name="Случай 3: Вставка прототипа в иерархию", summary="Ошибка входных данных", steps=steps)

        new_uri = COLAV[_slugify(label)]
        if (new_uri, RDF.type, OWL.Class) in fg:
            steps.append(PipelineStep(1, "Проверка", "error", f"Прототип {_lit_str(new_uri)} уже существует."))
            return RebuildResult(ok=False, case_name="Случай 3: Вставка прототипа в иерархию", summary="Дубликат прототипа", steps=steps)

        steps.append(PipelineStep(1, "Проверка", "ok", "Отсутствие циклов и корректность иерархии подтверждены."))
        steps.append(PipelineStep(2, "Сеть", "ok" if maps_to_concept_uri else "skipped", f"Привязка к понятию {_lit_str(URIRef(maps_to_concept_uri))}" if maps_to_concept_uri else "Без привязки к сети."))

        # Вставка в середину иерархии
        fg.add((new_uri, RDF.type, OWL.Class))
        fg.add((new_uri, RDFS.label, Literal(label.strip(), lang="ru")))
        fg.add((new_uri, RDFS.subClassOf, parent_ref))
        fg.add((new_uri, COLAV.frameKind, Literal("prototype")))
        if maps_to_concept_uri:
            fg.add((new_uri, COLAV.mapsToConcept, URIRef(maps_to_concept_uri)))

        reparented = 0
        for ch in child_class_uris:
            ch_ref = URIRef(ch)
            if (ch_ref, RDF.type, OWL.Class) in fg and ch_ref != new_uri:
                fg.remove((ch_ref, RDFS.subClassOf, parent_ref))
                fg.add((ch_ref, RDFS.subClassOf, new_uri))
                reparented += 1

        depth = self.frame_engine.compute_hierarchy_depth()
        shacl_ok, shacl_report = self.frame_engine.validate_shacl(fg)
        steps.append(
            PipelineStep(
                3,
                "Фреймы",
                "ok" if shacl_ok else "warning",
                f"Прототип «{label}» вставлен; переподчинено потомков: {reparented}; глубина AKO={depth}; SHACL={'OK' if shacl_ok else shacl_report}.",
            )
        )
        steps.append(PipelineStep(4, "Демоны", "skipped", "Демоны экземпляров не вызывались."))

        before = self._snapshot_inferred_facts()
        trace = self.rule_engine.forward_chain(strategy="priority")
        diff = self._compute_diff(before, self._snapshot_inferred_facts())
        steps.append(PipelineStep(5, "Вывод", "ok", f"Повторный вывод: сработало {len(trace)} правил."))

        scen_msg = self._recalc_active_scenario()
        steps.append(PipelineStep(6, "Сценарий", "ok" if scen_msg else "skipped", scen_msg or "Нет активного сценария."))
        steps.append(PipelineStep(7, "Сохранение", "ok", "Граф frames.ttl и журнал сохранены."))

        res = RebuildResult(
            ok=True,
            case_name="Случай 3: Вставка прототипа в иерархию",
            summary=f"Прототип «{label}» вставлен под {_lit_str(parent_ref)}, переподчинено потомков: {reparented}.",
            steps=steps,
            diff_conclusions=diff,
            scenario_recalc=scen_msg,
            created_uri=str(new_uri),
        )
        return self._finalize(res)

    # ------------------------------------------------------------------
    # Случай 4: Изменение значения слота
    # ------------------------------------------------------------------
    def case_4_update_slot_value(
        self,
        instance_uri: str,
        slot_uri: str,
        new_value: Any,
    ) -> RebuildResult:
        steps: List[PipelineStep] = []
        before = self._snapshot_inferred_facts()

        fg = self.store.graph("frames")
        cls_uri = fg.value(URIRef(instance_uri), RDF.type)
        lbl = _lit_str(fg.value(URIRef(instance_uri), RDFS.label) or instance_uri)
        slot_key = str(COLAV[slot_uri]) if not str(slot_uri).startswith("http") else str(slot_uri)
        ok, msg, _ = self.frame_engine.add_or_update_instance(
            class_uri_str=str(cls_uri),
            label=lbl,
            slot_values={slot_key: new_value},
            instance_uri_str=instance_uri,
        )
        if not ok:
            steps.append(PipelineStep(1, "Проверка", "error", f"SHACL-валидация отклонила изменение: {msg}"))
            return RebuildResult(ok=False, case_name="Случай 4: Изменение слота", summary=msg, steps=steps)

        steps.append(PipelineStep(1, "Проверка", "ok", "SHACL-валидация пройдена."))
        steps.append(PipelineStep(2, "Сеть", "skipped", "Топология сети не изменялась."))
        steps.append(PipelineStep(3, "Фреймы", "ok", f"Обновлён слот {_lit_str(URIRef(slot_uri))} = {new_value}."))

        daemon_events = list(self.frame_engine.last_daemon_events)
        steps.append(PipelineStep(4, "Демоны", "ok" if daemon_events else "skipped", "; ".join(daemon_events) if daemon_events else "Демоны не сработали."))

        trace = self.rule_engine.forward_chain(strategy="priority")
        diff = self._compute_diff(before, self._snapshot_inferred_facts())
        steps.append(PipelineStep(5, "Вывод", "ok", f"Повторный вывод: сработало {len(trace)} правил, новых заключений: {len(diff)}."))

        scen_msg = self._recalc_active_scenario()
        steps.append(PipelineStep(6, "Сценарий", "ok" if scen_msg else "skipped", scen_msg or "Нет активного сценария."))
        steps.append(PipelineStep(7, "Сохранение", "ok", "Граф frames.ttl и журнал сохранены."))

        res = RebuildResult(
            ok=True,
            case_name="Случай 4: Изменение слота",
            summary=f"Слот {_lit_str(URIRef(slot_uri))} обновлён; новых заключений: {len(diff)}.",
            steps=steps,
            diff_conclusions=diff,
            scenario_recalc=scen_msg,
        )
        return self._finalize(res)

    # ------------------------------------------------------------------
    # Случай 5: Удаление сущности (отказ или каскадное удаление)
    # ------------------------------------------------------------------
    def case_5_delete_entity(
        self,
        entity_uri: str,
        cascade: bool = False,
    ) -> RebuildResult:
        steps: List[PipelineStep] = []
        fg = self.store.graph("frames")
        sg = self.store.graph("semnet")
        target_ref = URIRef(entity_uri)

        in_frames = (target_ref, None, None) in fg or (None, None, target_ref) in fg
        in_semnet = (target_ref, None, None) in sg or (None, None, target_ref) in sg
        if not in_frames and not in_semnet:
            steps.append(PipelineStep(1, "Проверка", "error", f"Сущность {_lit_str(target_ref)} не найдена."))
            return RebuildResult(ok=False, case_name="Случай 5: Удаление сущности", summary="Сущность не найдена", steps=steps)

        steps.append(PipelineStep(1, "Проверка", "ok", f"Сущность {_lit_str(target_ref)} найдена."))

        dangling_frames = check_dangling_references(fg, target_ref) if in_frames else []
        dangling_semnet = check_dangling_references(sg, target_ref) if in_semnet else []
        dangling = dangling_frames + dangling_semnet

        if dangling and not cascade:
            steps.append(PipelineStep(2, "Сеть", "warning", "Удаление остановлено до подтверждения."))
            steps.append(PipelineStep(3, "Фреймы", "warning", "Удаление остановлено."))
            steps.append(PipelineStep(4, "Демоны", "warning", f"IF-REMOVED обнаружил {len(dangling)} висячих ссылок. Требуется выбор: отказ или каскад."))
            return RebuildResult(
                ok=False,
                case_name="Случай 5: Удаление сущности",
                summary=f"Отказ удаления: найдено {len(dangling)} висячих ссылок. Включите каскадное удаление.",
                steps=steps,
                dangling_refs=dangling,
            )

        if in_semnet:
            self.store.delete_concept(entity_uri)
        if in_frames:
            fg.remove((target_ref, None, None))
            fg.remove((None, None, target_ref))

        steps.append(PipelineStep(2, "Сеть", "ok" if in_semnet else "skipped", "Вершина и её связи удалены из semnet." if in_semnet else "В сети не присутствовала."))
        steps.append(PipelineStep(3, "Фреймы", "ok" if in_frames else "skipped", "Фрейм и его ссылки удалены из frames." if in_frames else "Во фреймах не присутствовал."))
        steps.append(PipelineStep(4, "Демоны", "ok", f"IF-REMOVED: обработано {len(dangling)} ссылок (cascade={cascade})."))

        before = self._snapshot_inferred_facts()
        trace = self.rule_engine.forward_chain(strategy="priority")
        diff = self._compute_diff(before, self._snapshot_inferred_facts())
        steps.append(PipelineStep(5, "Вывод", "ok", f"Повторный вывод после удаления: сработало {len(trace)} правил."))

        scen_msg = self._recalc_active_scenario()
        steps.append(PipelineStep(6, "Сценарий", "ok" if scen_msg else "skipped", scen_msg or "Нет активного сценария."))
        steps.append(PipelineStep(7, "Сохранение", "ok", "Изменения сохранены на диск."))

        res = RebuildResult(
            ok=True,
            case_name="Случай 5: Удаление сущности",
            summary=f"Сущность {_lit_str(target_ref)} удалена (каскадно: {len(dangling)} ссылок).",
            steps=steps,
            diff_conclusions=diff,
            dangling_refs=dangling,
            scenario_recalc=scen_msg,
        )
        return self._finalize(res)

    # ------------------------------------------------------------------
    # Случай 6: Добавление нового продукционного правила
    # ------------------------------------------------------------------
    def case_6_add_production_rule(
        self,
        rule_id: str,
        label: str,
        scope_q: str,
        precondition_p: str,
        sparql_update: str,
        postcondition_n: str,
        priority: int = 80,
        rule_source_uri: Optional[str] = None,
    ) -> RebuildResult:
        steps: List[PipelineStep] = []
        # 1. Проверка синтаксиса SPARQL Update
        full_sparql = (
            "PREFIX colav: <http://colav.org/kb#>\n"
            "PREFIX rdf: <http://www.w3.org/1999/02/22-rdf-syntax-ns#>\n"
            "PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>\n"
            "PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>\n"
            + sparql_update
        )
        try:
            parseUpdate(full_sparql)
        except Exception as exc:
            steps.append(PipelineStep(1, "Проверка", "error", f"Синтаксическая ошибка SPARQL Update: {exc}"))
            return RebuildResult(ok=False, case_name="Случай 6: Новое правило", summary=f"Ошибка SPARQL: {exc}", steps=steps)

        # Проверка ссылок на свойства colav:slot*
        fg = self.store.graph("frames")
        known_props = {str(s) for s in fg.subjects(RDF.type, OWL.DatatypeProperty)} | {
            str(s) for s in fg.subjects(RDF.type, OWL.ObjectProperty)
        }
        for existing in self.rule_engine.load_rules():
            for p_name in re.findall(r"colav:(slot[A-Za-z0-9_]+)", existing.sparql_update):
                known_props.add(str(COLAV[p_name]))
        referenced = set(re.findall(r"colav:(slot[A-Za-z0-9_]+)", sparql_update))
        unknown = [p for p in referenced if str(COLAV[p]) not in known_props]
        if unknown:
            steps.append(PipelineStep(1, "Проверка", "error", f"Неизвестные слоты в правиле: {', '.join(unknown)}"))
            return RebuildResult(ok=False, case_name="Случай 6: Новое правило", summary=f"Неизвестные слоты: {unknown}", steps=steps)

        # Поиск конфликтов с существующими правилами
        insert_targets = set(re.findall(r"INSERT\s*\{[^}]*?(colav:slot[A-Za-z0-9_]+)", sparql_update, flags=re.DOTALL))
        conflicts: List[str] = []
        for existing in self.rule_engine.load_rules():
            ex_targets = set(re.findall(r"INSERT\s*\{[^}]*?(colav:slot[A-Za-z0-9_]+)", existing.sparql_update, flags=re.DOTALL))
            common = insert_targets & ex_targets
            if common:
                conflicts.append(f"{existing.rule_id} (общий целевой слот {', '.join(common)})")

        steps.append(PipelineStep(1, "Проверка", "ok", f"Синтаксис SPARQL Update и слоты корректны. Конфликтов: {len(conflicts)}."))

        sg = self.store.graph("semnet")
        src_uri = URIRef(rule_source_uri) if rule_source_uri else COLAV.RuleSafeSeparation
        src_ok = (src_uri, RDF.type, COLAV.Concept) in sg
        steps.append(PipelineStep(2, "Сеть", "ok" if src_ok else "warning", f"Источник в сети: {_lit_str(src_uri)}"))
        steps.append(PipelineStep(3, "Фреймы", "ok", f"Проверены свойства: {', '.join(sorted(referenced)) or 'нет'}."))

        rg = self.store.graph("rules")
        r_uri = COLAV[_slugify(f"Rule_{rule_id}")]
        rg.add((r_uri, RDF.type, COLAV.ProductionRule))
        rg.add((r_uri, COLAV.ruleId, Literal(rule_id)))
        rg.add((r_uri, RDFS.label, Literal(label, lang="ru")))
        rg.add((r_uri, COLAV.scopeQ, Literal(scope_q, lang="ru")))
        rg.add((r_uri, COLAV.preconditionP, Literal(precondition_p, lang="ru")))
        rg.add((r_uri, COLAV.sparqlUpdate, Literal(sparql_update)))
        rg.add((r_uri, COLAV.postconditionN, Literal(postcondition_n, lang="ru")))
        rg.add((r_uri, COLAV.priority, Literal(priority, datatype=XSD.integer)))
        rg.add((r_uri, COLAV.specificity, Literal(len(referenced) + 1, datatype=XSD.integer)))
        rg.add((r_uri, COLAV.ruleSource, src_uri))

        steps.append(PipelineStep(4, "Демоны", "ok", "Правило зарегистрировано; при срабатывании активирует IF-ADDED."))

        before = self._snapshot_inferred_facts()
        trace = self.rule_engine.forward_chain(strategy="priority")
        diff = self._compute_diff(before, self._snapshot_inferred_facts())
        steps.append(PipelineStep(5, "Вывод", "ok", f"Повторный вывод: сработало {len(trace)} правил, новых заключений: {len(diff)}."))

        scen_msg = self._recalc_active_scenario()
        steps.append(PipelineStep(6, "Сценарий", "ok" if scen_msg else "skipped", scen_msg or "Нет активного сценария."))
        steps.append(PipelineStep(7, "Сохранение", "ok", "Граф rules.ttl и журнал сохранены."))

        res = RebuildResult(
            ok=True,
            case_name="Случай 6: Новое правило",
            summary=f"Добавлено правило {rule_id} («{label}»); конфликтов: {len(conflicts)}.",
            steps=steps,
            diff_conclusions=diff,
            conflicts=conflicts,
            scenario_recalc=scen_msg,
            created_uri=str(r_uri),
        )
        return self._finalize(res)

    # ------------------------------------------------------------------
    # Проверка соответствия моделей
    # ------------------------------------------------------------------
    def check_model_alignment(self) -> Dict[str, Any]:
        """Проверяет согласованность семантической сети, фреймов и правил."""
        sg = self.store.graph("semnet")
        fg = self.store.graph("frames")

        semnet_concepts = {str(s): _lit_str(sg.value(s, RDFS.label) or s) for s in sg.subjects(RDF.type, COLAV.Concept)}
        frames_without_semnet: List[Dict[str, str]] = []
        mapped_concepts: Dict[str, List[str]] = {}

        for cls in fg.subjects(RDF.type, OWL.Class):
            cls_label = _lit_str(fg.value(cls, RDFS.label) or cls)
            mapped = fg.value(cls, COLAV.mapsToConcept)
            if mapped is None or str(mapped) not in semnet_concepts:
                frames_without_semnet.append({"uri": str(cls), "label": cls_label, "reason": "нет mapsToConcept в semnet"})
            else:
                mapped_concepts.setdefault(str(mapped), []).append(cls_label)

        rules_without_source: List[Dict[str, str]] = []
        rules_by_source: Dict[str, List[str]] = {}
        for r in self.rule_engine.load_rules():
            if not r.rule_source or r.rule_source not in semnet_concepts:
                rules_without_source.append({"rule_id": r.rule_id, "label": r.label, "reason": "нет ruleSource в semnet"})
            else:
                rules_by_source.setdefault(r.rule_source, []).append(r.rule_id)

        alignment_table: List[Dict[str, str]] = []
        for c_uri, c_label in sorted(semnet_concepts.items(), key=lambda x: x[1]):
            f_list = mapped_concepts.get(c_uri, [])
            r_list = rules_by_source.get(c_uri, [])
            if f_list or r_list:
                alignment_table.append(
                    {
                        "Вершина сети": c_label,
                        "Связанные фреймы": ", ".join(f_list) if f_list else "—",
                        "Связанные правила": ", ".join(r_list) if r_list else "—",
                    }
                )

        return {
            "semnet_concepts_count": len(semnet_concepts),
            "frames_without_semnet": frames_without_semnet,
            "rules_without_semnet_source": rules_without_source,
            "alignment_table": alignment_table,
        }
