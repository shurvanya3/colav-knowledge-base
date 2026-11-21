"""Автотесты всех 8 механизмов фреймовой модели (КТ3)."""
from __future__ import annotations

from pathlib import Path
import shutil
import sys

import pytest

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from frame_engine import FrameEngine
from kb_store import KnowledgeBaseStore


KB_SOURCE = Path(__file__).resolve().parent.parent / "kb"


@pytest.fixture()
def temp_engine(tmp_path: Path) -> FrameEngine:
    kb_copy = tmp_path / "kb"
    shutil.copytree(KB_SOURCE, kb_copy)
    store = KnowledgeBaseStore(kb_copy)
    return FrameEngine(store)


def test_01_volumes_and_hierarchy_depth(temp_engine: FrameEngine) -> None:
    stats = temp_engine.get_statistics()
    assert stats["prototypes_object"] >= 10
    assert stats["prototypes_role"] >= 2
    assert stats["situations"] >= 3
    assert stats["instances"] >= 15
    assert stats["hierarchy_depth"] >= 3


def test_02_owlrl_inheritance_and_usro(temp_engine: FrameEngine) -> None:
    card = temp_engine.get_frame_card("http://colav.org/kb#InstCameraFront")
    slot_map = {s["slot_id"]: s for s in card["slots"]}
    assert "slotEntityId" in slot_map
    assert slot_map["slotEntityId"]["inheritance"] == "U"
    assert slot_map["slotFrameRateHz"]["inheritance"] == "R"
    assert slot_map["slotResolutionWidth"]["inheritance"] == "S"
    assert card["created_at"] != "—"
    assert card["updated_by"] != "—"


def test_03_shacl_validation_and_rollback(temp_engine: FrameEngine) -> None:
    conforms, _ = temp_engine.validate_shacl()
    assert conforms is True

    # Нарушение диапазона R для slotTtcSec (minInclusive 0.05)
    ok, msg, uri = temp_engine.add_or_update_instance(
        label="Некорректное наблюдение",
        class_uri_str="http://colav.org/kb#ObstacleObservationFrame",
        slot_values={
            "http://colav.org/kb#slotEntityId": "OBS-BAD",
            "http://colav.org/kb#slotTtcSec": "0.001",
            "http://colav.org/kb#slotSectorRisk": "15.0",
        },
    )
    assert ok is False
    assert uri is None
    assert "SHACL" in msg


def test_04_daemon_if_added(temp_engine: FrameEngine) -> None:
    ok, _, uri = temp_engine.add_or_update_instance(
        label="Наблюдение: дрон-нарушитель",
        class_uri_str="http://colav.org/kb#ObstacleObservationFrame",
        slot_values={
            "http://colav.org/kb#slotEntityId": "OBS-99",
            "http://colav.org/kb#slotTtcSec": "1.0",
            "http://colav.org/kb#slotSectorRisk": "60.0",
        },
    )
    assert ok is True
    assert uri is not None
    card = temp_engine.get_frame_card(uri, trigger_if_needed=False)
    slot_map = {s["slot_id"]: s for s in card["slots"]}
    assert float(slot_map["slotInvTtc"]["value"]) == pytest.approx(1.0, rel=1e-3)
    assert slot_map["slotRiskLevel"]["value"] == "CRITICAL"


def test_05_daemon_if_needed(temp_engine: FrameEngine) -> None:
    card = temp_engine.get_frame_card("http://colav.org/kb#InstOpticalFlowNode", trigger_if_needed=True)
    slot_map = {s["slot_id"]: s for s in card["slots"]}
    assert slot_map["slotFpsBudgetOk"]["value"] in ("True", "true")


def test_06_daemon_if_removed(temp_engine: FrameEngine) -> None:
    # InstCameraFront используется модулями InstOpticalFlowNode и InstDetectorNode
    ok, _, dangling = temp_engine.delete_frame("http://colav.org/kb#InstCameraFront", cascade=False)
    assert ok is False
    assert len(dangling) >= 1

    ok_casc, _, _ = temp_engine.delete_frame("http://colav.org/kb#InstCameraFront", cascade=True)
    assert ok_casc is True


def test_07_attached_procedure_and_sparql(temp_engine: FrameEngine) -> None:
    res = temp_engine.execute_attached_procedure("proc_calc_inv_ttc", "http://colav.org/kb#InstObsTree")
    assert res["slot"] == "slotInvTtc"
    assert res["value"] is not None

    rows = temp_engine.run_sparql(
        """SELECT ?label ?ttc WHERE {
          ?obs a colav:ObstacleObservationFrame ;
               rdfs:label ?label ;
               colav:slotTtcSec ?ttc .
        }"""
    )
    assert len(rows) >= 4


def test_08_bidirectional_semnet_frames_link(temp_engine: FrameEngine) -> None:
    concept = temp_engine.get_linked_concept("http://colav.org/kb#MonoCameraFrame")
    assert concept == "http://colav.org/kb#MonoCamera"
    frames = temp_engine.get_linked_frames("http://colav.org/kb#MonoCamera")
    assert "http://colav.org/kb#MonoCameraFrame" in frames
