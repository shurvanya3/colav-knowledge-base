"""Сквозные автотесты КТ5: 6 случаев интерактивного перестроения, 7-шаговый протокол и check_model_alignment()."""
from __future__ import annotations

from pathlib import Path
import shutil
import sys

import pytest
from rdflib import URIRef
from rdflib.namespace import RDFS

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from kb_store import COLAV, KnowledgeBaseStore
from rebuild_pipeline import RebuildPipeline


KB_SRC = Path(__file__).resolve().parent.parent / "kb"


@pytest.fixture()
def pipeline(tmp_path: Path) -> RebuildPipeline:
    kb_copy = tmp_path / "kb"
    shutil.copytree(KB_SRC, kb_copy)
    store = KnowledgeBaseStore(kb_copy)
    return RebuildPipeline(store)


def test_case_1_add_semnet_concept_and_relation(pipeline: RebuildPipeline) -> None:
    res = pipeline.case_1_add_semnet_concept_and_relation(
        label="Тепловизионный модуль",
        group_uri=str(COLAV.PhysicalObjectGroup),
        rel_uri=str(COLAV.rel_isA),
        target_uri=str(COLAV.OpticalSensor),
        comment="Инфракрасный датчик для работы в темноте",
    )
    assert res.ok
    assert len(res.steps) == 7
    assert res.suggested_frame_action is not None
    assert res.created_uri is not None


def test_case_2_add_frame_instance_with_daemons_and_diff(pipeline: RebuildPipeline) -> None:
    res = pipeline.case_2_add_frame_instance(
        class_uri=str(COLAV.ObstacleObservationFrame),
        label="Наблюдение_КТ5_Тест",
        slots={
            "slotEntityId": "OBS-KT5-01",
            "slotTtcSec": 1.2,
            "slotSectorRisk": 65.0,
        },
    )
    assert res.ok
    assert len(res.steps) == 7
    assert res.steps[3].status == "ok"  # Демоны IF-ADDED
    assert res.steps[4].status == "ok"  # Повторный вывод
    assert len(res.diff_conclusions) > 0


def test_case_3_insert_prototype_in_hierarchy(pipeline: RebuildPipeline) -> None:
    fg = pipeline.store.graph("frames")
    depth_before = pipeline.frame_engine.compute_hierarchy_depth()
    protos = pipeline.frame_engine.list_prototypes()
    parent_uri = next(p["uri"] for p in protos if "Датчик" in p["label"] or "Sensor" in p["id"])
    child_uris = [p["uri"] for p in protos if "камера" in p["label"].lower() or "Camera" in p["id"]][:1]
    res = pipeline.case_3_insert_prototype_in_hierarchy(
        label="Пассивный оптический датчик",
        parent_class_uri=parent_uri,
        child_class_uris=child_uris,
        maps_to_concept_uri=str(COLAV.OpticalSensor),
    )
    assert res.ok
    assert len(res.steps) == 7
    new_cls = URIRef(res.created_uri)
    if child_uris:
        assert (URIRef(child_uris[0]), RDFS.subClassOf, new_cls) in fg
    assert pipeline.frame_engine.compute_hierarchy_depth() >= depth_before


def test_case_4_update_slot_and_scenario_recalc(pipeline: RebuildPipeline) -> None:
    pipeline.scenario_engine.start_scenario()
    obs_uri = pipeline.scenario_engine.active_obs_uri
    assert obs_uri is not None
    from rdflib import Literal
    pipeline.store.graph("frames").add((URIRef(obs_uri), COLAV.slotEntityId, Literal("OBS-SCEN-01")))

    res = pipeline.case_4_update_slot_value(
        instance_uri=obs_uri,
        slot_uri=str(COLAV.slotTtcSec),
        new_value=1.1,
    )
    assert res.ok
    assert len(res.steps) == 7
    assert res.scenario_recalc is not None
    assert "Пересчёт ветвления" in res.scenario_recalc


def test_case_5_delete_entity_refusal_vs_cascade(pipeline: RebuildPipeline) -> None:
    # Создаём экземпляр и ссылаемся на него из другого узла
    res_add = pipeline.case_2_add_frame_instance(
        class_uri=str(COLAV.ObstacleObservationFrame),
        label="ЦельУдаления",
        slots={"slotEntityId": "OBS-DEL-01", "slotTtcSec": 3.0, "slotSectorRisk": 10.0},
    )
    assert res_add.ok and res_add.created_uri
    target_uri = res_add.created_uri
    fg = pipeline.store.graph("frames")
    fg.add((COLAV.DemoObserverRef, COLAV.slotObservedObstacle, URIRef(target_uri)))

    # 1) Отказ без каскада
    res_refuse = pipeline.case_5_delete_entity(target_uri, cascade=False)
    assert not res_refuse.ok
    assert len(res_refuse.dangling_refs) >= 1

    # 2) Каскадное удаление
    res_cascade = pipeline.case_5_delete_entity(target_uri, cascade=True)
    assert res_cascade.ok
    assert len(res_cascade.steps) == 7
    assert (URIRef(target_uri), None, None) not in fg


def test_case_6_add_production_rule_syntax_and_conflicts(pipeline: RebuildPipeline) -> None:
    # 1) Ошибка синтаксиса SPARQL
    bad = pipeline.case_6_add_production_rule(
        rule_id="R99",
        label="Битое правило",
        scope_q="Тест",
        precondition_p="Тест",
        sparql_update="INVALID SPARQL SYNTAX",
        postcondition_n="Тест",
    )
    assert not bad.ok

    # 2) Корректное правило с обнаружением конфликта по целевому слоту
    good = pipeline.case_6_add_production_rule(
        rule_id="R21",
        label="Защитный режим при критическом риске",
        scope_q="Наблюдение препятствия",
        precondition_p="Критический уровень риска",
        sparql_update=(
            'INSERT { ?obs colav:slotManeuverCmd "EMERGENCY_SHIELD" . }\n'
            'WHERE { ?obs a colav:ObstacleObservationFrame ; colav:slotRiskLevel "CRITICAL" . }'
        ),
        postcondition_n="Активация защитного режима",
        priority=95,
    )
    assert good.ok
    assert len(good.steps) == 7
    assert len(good.conflicts) > 0


def test_check_model_alignment(pipeline: RebuildPipeline) -> None:
    align = pipeline.check_model_alignment()
    assert align["semnet_concepts_count"] >= 40
    assert isinstance(align["alignment_table"], list)
    assert len(align["alignment_table"]) > 0
