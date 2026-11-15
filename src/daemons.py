"""Реестр демонов (IF-ADDED, IF-REMOVED, IF-NEEDED) и присоединённых процедур для фреймовой модели."""
from __future__ import annotations

from decimal import Decimal
from typing import Any, Callable, Dict, List, Optional, Tuple

from rdflib import Graph, Literal, Namespace, URIRef
from rdflib.namespace import XSD

COLAV = Namespace("http://colav.org/kb#")


def _to_float(val: Any) -> Optional[float]:
    if val is None:
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _set_literal(graph: Graph, subj: URIRef, pred: URIRef, value: Literal) -> None:
    graph.remove((subj, pred, None))
    graph.add((subj, pred, value))


# ------------------------------------------------------------------
# Демоны IF-ADDED
# ------------------------------------------------------------------

def recalc_inv_ttc_and_risk(
    graph: Graph,
    instance_uri: URIRef,
    slot_uri: URIRef,
    new_value: Any,
) -> List[str]:
    """IF-ADDED: при изменении slotTtcSec или slotSectorRisk пересчитывает slotInvTtc и slotRiskLevel."""
    logs: List[str] = []
    ttc = _to_float(graph.value(instance_uri, COLAV.slotTtcSec))
    risk = _to_float(graph.value(instance_uri, COLAV.slotSectorRisk))

    if ttc is not None and ttc > 0:
        inv_ttc = round(1.0 / ttc, 4)
        _set_literal(
            graph,
            instance_uri,
            COLAV.slotInvTtc,
            Literal(Decimal(str(inv_ttc)), datatype=XSD.decimal),
        )
        logs.append(f"IF-ADDED(recalc_inv_ttc_and_risk): slotInvTtc = {inv_ttc}")

    if ttc is not None or risk is not None:
        t_val = ttc if ttc is not None else 99.0
        r_val = risk if risk is not None else 0.0
        if t_val < 1.5 or r_val >= 50.0:
            level = "CRITICAL"
        elif t_val < 2.2 or r_val >= 35.0:
            level = "HIGH"
        elif t_val < 3.5 or r_val >= 20.0:
            level = "MEDIUM"
        else:
            level = "LOW"
        _set_literal(graph, instance_uri, COLAV.slotRiskLevel, Literal(level))
        logs.append(f"IF-ADDED(recalc_inv_ttc_and_risk): slotRiskLevel = {level}")

    return logs


def recalc_fps_and_risk(
    graph: Graph,
    instance_uri: URIRef,
    slot_uri: URIRef,
    new_value: Any,
) -> List[str]:
    """IF-ADDED: при изменении slotLatencyMs пересчитывает slotFpsBudgetOk (цель <= 33.3 мс)."""
    latency = _to_float(graph.value(instance_uri, COLAV.slotLatencyMs))
    if latency is None:
        return []
    ok = latency <= 33.3
    _set_literal(graph, instance_uri, COLAV.slotFpsBudgetOk, Literal(ok, datatype=XSD.boolean))
    return [f"IF-ADDED(recalc_fps_and_risk): slotFpsBudgetOk = {ok} (latency={latency} мс)"]


# ------------------------------------------------------------------
# Демоны IF-REMOVED
# ------------------------------------------------------------------

def check_dangling_references(
    graph: Graph,
    target_uri: URIRef,
) -> List[Tuple[str, str, str]]:
    """IF-REMOVED: находит все висячие ссылки, где удаляемый фрейм выступает объектом."""
    dangling: List[Tuple[str, str, str]] = []
    for s, p, o in graph.triples((None, None, target_uri)):
        if isinstance(s, URIRef) and isinstance(p, URIRef):
            dangling.append((str(s), str(p), str(o)))
    return dangling


# ------------------------------------------------------------------
# Демоны IF-NEEDED
# ------------------------------------------------------------------

def compute_inv_ttc(graph: Graph, instance_uri: URIRef) -> Optional[float]:
    """IF-NEEDED: вычисляет slotInvTtc при первом обращении, если слот не заполнен."""
    existing = graph.value(instance_uri, COLAV.slotInvTtc)
    if existing is not None:
        return _to_float(existing)
    ttc = _to_float(graph.value(instance_uri, COLAV.slotTtcSec))
    if ttc is None or ttc <= 0:
        return None
    inv_ttc = round(1.0 / ttc, 4)
    _set_literal(
        graph,
        instance_uri,
        COLAV.slotInvTtc,
        Literal(Decimal(str(inv_ttc)), datatype=XSD.decimal),
    )
    return inv_ttc


def compute_fps_budget_ok(graph: Graph, instance_uri: URIRef) -> Optional[bool]:
    """IF-NEEDED: вычисляет slotFpsBudgetOk при первом обращении, если слот не заполнен."""
    existing = graph.value(instance_uri, COLAV.slotFpsBudgetOk)
    if existing is not None:
        return bool(existing)
    latency = _to_float(graph.value(instance_uri, COLAV.slotLatencyMs))
    if latency is None:
        return None
    ok = latency <= 33.3
    _set_literal(graph, instance_uri, COLAV.slotFpsBudgetOk, Literal(ok, datatype=XSD.boolean))
    return ok


# ------------------------------------------------------------------
# Присоединённые процедуры Python
# ------------------------------------------------------------------

def proc_calc_inv_ttc(graph: Graph, instance_uri: URIRef) -> Dict[str, Any]:
    """Присоединённая процедура расчёта обратного времени до столкновения."""
    val = compute_inv_ttc(graph, instance_uri)
    return {"procedure": "proc_calc_inv_ttc", "slot": "slotInvTtc", "value": val}


def proc_check_fps_budget(graph: Graph, instance_uri: URIRef) -> Dict[str, Any]:
    """Присоединённая процедура проверки бюджета FPS (<= 33.3 мс)."""
    val = compute_fps_budget_ok(graph, instance_uri)
    return {"procedure": "proc_check_fps_budget", "slot": "slotFpsBudgetOk", "value": val}


IF_ADDED_DAEMONS: Dict[str, Callable[..., List[str]]] = {
    "recalc_inv_ttc_and_risk": recalc_inv_ttc_and_risk,
    "recalc_fps_and_risk": recalc_fps_and_risk,
}

IF_REMOVED_DAEMONS: Dict[str, Callable[..., List[Tuple[str, str, str]]]] = {
    "check_dangling_references": check_dangling_references,
}

IF_NEEDED_DAEMONS: Dict[str, Callable[..., Any]] = {
    "compute_inv_ttc": compute_inv_ttc,
    "compute_fps_budget_ok": compute_fps_budget_ok,
}

ATTACHED_PROCEDURES: Dict[str, Callable[..., Dict[str, Any]]] = {
    "proc_calc_inv_ttc": proc_calc_inv_ttc,
    "proc_check_fps_budget": proc_check_fps_budget,
}


def run_attached_procedure(proc_name: str, graph: Graph, instance_uri: URIRef) -> Dict[str, Any]:
    """Вызывает присоединённую процедуру по имени из аннотации графа."""
    fn = ATTACHED_PROCEDURES.get(proc_name)
    if fn is None:
        raise ValueError(f"Присоединённая процедура «{proc_name}» не зарегистрирована.")
    return fn(graph, instance_uri)
