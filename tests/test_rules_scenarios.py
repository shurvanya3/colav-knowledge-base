"""Автотесты этапа КТ4: продукционные правила, механизм вывода и фреймы-сценарии."""
from pathlib import Path
import shutil
import sys

import pytest
from rdflib import Literal, URIRef
from rdflib.namespace import RDF, XSD

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from kb_store import COLAV, KnowledgeBaseStore
from rule_engine import RuleEngine
from scenario_engine import ScenarioEngine


@pytest.fixture()
def isolated_store(tmp_path: Path) -> KnowledgeBaseStore:
    src_kb = Path(__file__).resolve().parent.parent / "kb"
    dst_kb = tmp_path / "kb"
    shutil.copytree(src_kb, dst_kb)
    return KnowledgeBaseStore(dst_kb)


def test_01_rules_volume_and_structure(isolated_store: KnowledgeBaseStore) -> None:
    engine = RuleEngine(isolated_store)
    rules = engine.load_rules()
    assert len(rules) >= 20, f"Ожидалось >= 20 правил, получено {len(rules)}"

    semnet = isolated_store.graph("semnet")
    for r in rules:
        assert r.scope_q, f"Нет Q у {r.rule_id}"
        assert r.precondition_p, f"Нет P у {r.rule_id}"
        assert "INSERT" in r.sparql_update and "WHERE" in r.sparql_update, f"Некорректный SPARQL Update у {r.rule_id}"
        assert r.postcondition_n, f"Нет N у {r.rule_id}"
        assert r.rule_source, f"Нет источника у {r.rule_id}"
        assert (URIRef(r.rule_source), COLAV.inGroup, COLAV.RuleLimitGroup) in semnet, (
            f"Источник {r.rule_source} правила {r.rule_id} не входит в RuleLimitGroup"
        )


def test_02_forward_chaining_three_chains_and_conflict(isolated_store: KnowledgeBaseStore) -> None:
    fg = isolated_store.graph("frames")

    # Цепочка 1 + конфликт R03 vs R05
    obs1 = COLAV.TestObs1
    fg.add((obs1, RDF.type, COLAV.ObstacleObservationFrame))
    fg.add((obs1, COLAV.slotTtcSec, Literal(1.2, datatype=XSD.decimal)))
    fg.add((obs1, COLAV.slotMambaProb, Literal(0.88, datatype=XSD.decimal)))
    fg.add((obs1, COLAV.slotCorridorLeftClear, Literal(True, datatype=XSD.boolean)))

    # Цепочка 2 (латентность -> оптический поток -> профилировщик)
    comp1 = COLAV.TestComp1
    fg.add((comp1, RDF.type, COLAV.OnboardComputeFrame))
    fg.add((comp1, COLAV.slotLatencyMs, Literal(42.0, datatype=XSD.decimal)))

    # Цепочка 3 (потеря текстуры -> откат ego_motion -> failsafe)
    tel1 = COLAV.TestTel1
    fg.add((tel1, RDF.type, COLAV.TelemetryFrame))
    fg.add((tel1, COLAV.slotTextureScore, Literal(0.1, datatype=XSD.decimal)))

    engine = RuleEngine(isolated_store)
    trace = engine.forward_chain(strategy="priority")
    fired_ids = {s.rule_id for s in trace}

    # Проверка всех 3 цепочек глубиной >= 3
    assert {"R01", "R02", "R05"}.issubset(fired_ids)
    assert {"R06", "R07", "R08"}.issubset(fired_ids)
    assert {"R09", "R10", "R11"}.issubset(fired_ids)

    # Проверка разрешения конфликта R03 vs R05 в пользу R05 (HOVER_BRAKE)
    assert len(engine.conflict_log) >= 1
    assert str(fg.value(obs1, COLAV.slotManeuverCmd)) == "HOVER_BRAKE"

    # Проверка объяснения "Как получено?"
    how = engine.explain_how(str(obs1), str(COLAV.slotManeuverCmd), "HOVER_BRAKE")
    assert "R05" in how
    assert "Rule_R05" in engine.export_trace_json() or "R05" in engine.export_trace_json()


def test_03_backward_chaining_and_explanations(isolated_store: KnowledgeBaseStore) -> None:
    fg = isolated_store.graph("frames")
    obs = COLAV.TestObsBack
    fg.add((obs, RDF.type, COLAV.ObstacleObservationFrame))

    engine = RuleEngine(isolated_store)
    # 1. Без фактов — должен задать вопросы и объяснить "Зачем?"
    res1 = engine.backward_chain("TestObsBack", "slotManeuverCmd", "HOVER_BRAKE")
    assert not res1.proved
    assert len(res1.questions) >= 1
    why = engine.explain_why(res1.questions[0].slot_name)
    assert "R05" in why

    # 2. С переданными фактами — должен доказать гипотезу
    res2 = engine.backward_chain(
        "TestObsBack",
        "slotManeuverCmd",
        "HOVER_BRAKE",
        provided_facts={"slotFsmState": "ALERT_CRITICAL", "slotTtcSec": 1.1},
    )
    assert res2.proved
    assert "R05" in res2.explanation


def test_04_scenario_execution_branching_and_atypical(isolated_store: KnowledgeBaseStore) -> None:
    sc_engine = ScenarioEngine(isolated_store)
    scenes = sc_engine.get_scenes(str(COLAV.CollisionAvoidanceScenario))
    assert len(scenes) >= 5

    # Прогон 1: штатная ветка с угрозой и уклонением
    s1 = sc_engine.start_scenario()
    assert s1.uri == str(COLAV.Scene_01_Capture)
    log1 = sc_engine.execute_step({"slotTextureScore": 0.85, "slotLatencyMs": 22.0})
    assert log1.next_scene_uri == str(COLAV.Scene_02_ThreatAssess)

    log2 = sc_engine.execute_step({"slotTtcSec": 1.3, "slotMambaProb": 0.9})
    assert log2.next_scene_uri == str(COLAV.Scene_03_CorridorCheck)

    log3 = sc_engine.execute_step({"slotCorridorLeftClear": True, "slotCorridorRightClear": False})
    assert log3.next_scene_uri == str(COLAV.Scene_04_ExecuteManeuver)

    log4 = sc_engine.execute_step({})
    assert log4.next_scene_uri is None
    assert sc_engine.finished

    # Прогон 2: нетипичная сцена отказа FOE (потеря текстуры)
    sc_engine.start_scenario()
    log_fail = sc_engine.execute_step({"slotTextureScore": 0.08, "slotLatencyMs": 28.0})
    assert log_fail.next_scene_uri == str(COLAV.Scene_06_FOE_Failure)
    assert "R10" in log_fail.fired_rules or "R11" in log_fail.fired_rules
    log_atyp = sc_engine.execute_step({})
    assert log_atyp.is_atypical
    assert "Scene_06_FOE_Failure" in sc_engine.export_log_json()


def test_05_scenario_shacl_conforms_after_run(isolated_store: KnowledgeBaseStore) -> None:
    from frame_engine import FrameEngine

    sc_engine = ScenarioEngine(isolated_store)
    sc_engine.start_scenario()
    sc_engine.execute_step({"slotTextureScore": 0.85, "slotLatencyMs": 22.0})
    sc_engine.execute_step({"slotTtcSec": 1.3, "slotMambaProb": 0.9})

    fe = FrameEngine(isolated_store)
    conforms, report = fe.validate_shacl()
    assert conforms, f"SHACL validation failed after scenario run: {report}"
