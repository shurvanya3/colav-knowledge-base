"""Автотесты для этапа КТ2: RDF-хранилище, словарь отношений, наследование, BFS/DFS, SPARQL и целостность."""
from __future__ import annotations

from pathlib import Path
import shutil

import pytest

from graph_search import bfs_path, build_adjacency, dfs_path
from kb_store import COLAV, KnowledgeBaseStore


SOURCE_KB_DIR = Path(__file__).resolve().parent.parent / "kb"


@pytest.fixture()
def temp_store(tmp_path: Path) -> KnowledgeBaseStore:
    """Создаёт изолированную копию базы знаний во временной папке для тестов мутаций."""
    kb_copy = tmp_path / "kb"
    shutil.copytree(SOURCE_KB_DIR, kb_copy)
    return KnowledgeBaseStore(kb_copy)


def test_real_kb_meets_kt2_volume_and_integrity() -> None:
    """Проверяет исходную базу знаний в kb/: объём, глубину иерархии, N-арное событие и отсутствие ошибок."""
    store = KnowledgeBaseStore(SOURCE_KB_DIR)
    stats = store.get_statistics()

    assert stats["concepts_count"] >= 40
    assert stats["edges_count"] >= 60
    assert stats["relation_types_count"] >= 8
    assert stats["is_a_depth"] >= 3
    assert stats["event_nodes_count"] >= 1
    assert stats["integrity_errors"] == 0

    groups = store.get_groups()
    assert len(groups) == 7

    rel_groups = {r["relation_group"] for r in store.get_relation_specs()}
    assert {
        "Родовидовые",
        "Атрибутивные",
        "Часть – целое",
        "Функциональные",
        "Причинно-следственные",
        "Временные",
        "Нормативные",
        "Пространственные и количественные",
    }.issubset(rel_groups)


def test_concept_details_inheritance() -> None:
    """Запрос 1: карточка понятия показывает собственные и унаследованные свойства с указанием предка."""
    store = KnowledgeBaseStore(SOURCE_KB_DIR)
    details = store.get_concept_details(str(COLAV.MonoCamera))
    assert details is not None

    ancestor_labels = [a["label"] for a in details["ancestors"]]
    assert "Оптический датчик" in ancestor_labels
    assert "Датчик наблюдения" in ancestor_labels
    assert "Физический объект" in ancestor_labels

    inherited_pairs = {(i["relation_label"], i["target_label"], i["inherited_from_label"]) for i in details["inherited"]}
    assert ("имеет показатель", "Частота обработки (FPS)", "Датчик наблюдения") in inherited_pairs
    assert ("наблюдается в", "Видеопоток", "Физический объект") in inherited_pairs


def test_bfs_and_dfs_path_search() -> None:
    """Запрос 2: собственные BFS и DFS находят путь и фиксируют порядок обхода вершин."""
    store = KnowledgeBaseStore(SOURCE_KB_DIR)
    concepts = store.get_concepts()
    edges = store.get_edges()
    labels = {c["uri"]: c["label"] for c in concepts}
    adj = build_adjacency(edges, labels, bidirectional=True)

    start = str(COLAV.UAVOperator)
    goal = str(COLAV.EmergencyBrakeCommand)

    res_bfs = bfs_path(adj, start, goal)
    res_dfs = dfs_path(adj, start, goal)

    assert res_bfs.found
    assert res_dfs.found
    assert res_bfs.path_nodes[0] == start and res_bfs.path_nodes[-1] == goal
    assert res_dfs.path_nodes[0] == start and res_dfs.path_nodes[-1] == goal
    assert res_bfs.path_length <= res_dfs.path_length
    assert res_bfs.visit_order[0] == start
    assert res_dfs.visit_order[0] == start
    assert res_bfs.visited_count >= res_bfs.path_length + 1


def test_sparql_queries_return_results() -> None:
    """Запрос 3: выполнение SPARQL-запросов поверх именованных графов."""
    store = KnowledgeBaseStore(SOURCE_KB_DIR)
    cols, rows = store.run_sparql(
        """
        SELECT ?ancestorLabel WHERE {
          colav:MonoCamera colav:rel_isA+ ?ancestor .
          ?ancestor rdfs:label ?ancestorLabel .
        }
        """
    )
    assert cols == ["ancestorLabel"]
    labels = {r["ancestorLabel"] for r in rows}
    assert {"Оптический датчик", "Датчик наблюдения", "Физический объект"}.issubset(labels)


def test_filtering_processes_precedes() -> None:
    """Запрос 5: фильтрация по группе процессов и отношению «предшествует»."""
    store = KnowledgeBaseStore(SOURCE_KB_DIR)
    process_group = {str(COLAV.ProcessGroup)}
    precedes_rel = {str(COLAV.rel_precedes)}

    concepts = store.get_concepts(group_uris=process_group)
    edges = store.get_edges(group_uris=process_group, relation_uris=precedes_rel)

    assert len(concepts) >= 6
    assert len(edges) >= 5
    assert all(e["predicate"] == str(COLAV.rel_precedes) for e in edges)


def test_live_add_validate_persist_and_delete(temp_store: KnowledgeBaseStore, tmp_path: Path) -> None:
    """Добавление вершины и связи в реальном времени, валидация словаря, запрет циклов и сохранение на диск."""
    add_res = temp_store.add_concept(
        label="Тепловизионная камера",
        group_uri=str(COLAV.PhysicalObjectGroup),
        comment="Пассивный инфракрасный датчик обнаружения объектов в темноте и тумане.",
        author="tester",
    )
    assert add_res["ok"]
    new_uri = add_res["uri"]

    # Валидная связь: Тепловизионная камера -> является -> Оптический датчик
    edge_ok = temp_store.add_edge(new_uri, str(COLAV.rel_isA), str(COLAV.OpticalSensor), author="tester")
    assert edge_ok["ok"]

    # Невалидная связь по словарю: Физический объект не может выполнять «автоматизирует» над процессом
    bad_edge = temp_store.add_edge(new_uri, str(COLAV.rel_automates), str(COLAV.AutonomousFlight))
    assert not bad_edge["ok"]
    assert any("области определения" in err.lower() for err in bad_edge["errors"])

    # Невалидная связь: попытка цикла в «является» (PhysicalObject -> является -> Тепловизионная камера)
    cycle_edge = temp_store.add_edge(str(COLAV.PhysicalObject), str(COLAV.rel_isA), new_uri)
    assert not cycle_edge["ok"]
    assert any("цикл" in err.lower() for err in cycle_edge["errors"])

    # Проверяем восстановление состояния после «перезапуска» (нового экземпляра хранилища)
    reloaded = KnowledgeBaseStore(tmp_path / "kb")
    reloaded_uris = {c["uri"] for c in reloaded.get_concepts()}
    assert new_uri in reloaded_uris
    assert any(
        e["subject"] == new_uri and e["object"] == str(COLAV.OpticalSensor)
        for e in reloaded.get_edges()
    )
    assert len(reloaded.get_change_log()) >= 2

    # Удаление без каскада должно предупреждать о висячих связях
    del_warn = reloaded.remove_concept(new_uri, cascade=False)
    assert not del_warn["ok"]
    assert del_warn.get("requires_cascade") is True

    # Каскадное удаление проходит успешно
    del_ok = reloaded.remove_concept(new_uri, cascade=True)
    assert del_ok["ok"]
    assert new_uri not in {c["uri"] for c in reloaded.get_concepts()}


def test_actual_colav_wave4_5_concepts_present(temp_store: KnowledgeBaseStore) -> None:
    """Проверка наличия ключевых компонентов актуального конвейера COLAV (Волны 4-5)."""
    concepts = {c["uri"]: c for c in temp_store.get_concepts()}
    expected = [
        COLAV.HybridAlertFSM,
        COLAV.CorridorAdvisor,
        COLAV.LiveObjectPredictor,
        COLAV.CMOThinObstacleFilter,
        COLAV.OnboardProfiler,
    ]
    for uri in expected:
        uri_str = str(uri)
        assert uri_str in concepts, f"Отсутствует понятие {uri_str}"
        assert concepts[uri_str]["group_uri"] == str(COLAV.SystemModuleGroup)
        details = temp_store.get_concept_details(uri_str)
        part_of_targets = [
            edge["object"]
            for edge in details["own_outgoing"]
            if edge["predicate"] == str(COLAV.rel_partOf)
        ]
        assert str(COLAV.COLAVSubsystem) in part_of_targets
