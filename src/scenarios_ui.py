"""Экран Streamlit «Сценарии» (КТ4)."""
from __future__ import annotations

from typing import Any, Dict

import streamlit as st

from kb_store import COLAV, KnowledgeBaseStore
from scenario_engine import ScenarioEngine


def render_scenarios_tab(store: KnowledgeBaseStore, scenario_engine: ScenarioEngine) -> None:
    with st.expander("Как пользоваться этой вкладкой", expanded=False):
        st.markdown(
            "Пошаговая проверка того, как система реагирует на препятствие в полёте. Запустите прогон "
            "и нажимайте «Выполнить шаг»: на каждом этапе заполняются параметры кадра, срабатывают правила "
            "и выбирается следующая сцена (продолжить полёт, уклониться или затормозить). Если задать "
            "потерю текстуры, сценарий уйдёт в отдельную аварийную ветку."
        )
    st.subheader("Пошаговое исполнение фрейма-сценария")
    scenarios = scenario_engine.list_scenarios()
    if not scenarios:
        st.warning("В графе `kb/scenarios.ttl` не найдено ни одного сценария.")
        return

    sc_map = {s["label"]: s["uri"] for s in scenarios}
    chosen_label = st.selectbox("Выберите сценарий", options=list(sc_map.keys()))
    chosen_uri = sc_map[chosen_label]

    scenes = scenario_engine.get_scenes(chosen_uri)
    with st.expander(f"Структура сценария ({len(scenes)} сцен)", expanded=False):
        st.dataframe(
            [
                {
                    "№": sc.order,
                    "Сцена": sc.label,
                    "Нетипичная": "Да" if sc.is_atypical else "Нет",
                    "Предусловие": sc.precondition,
                    "Действие": sc.action,
                    "Условие ветвления": sc.branch_condition or "—",
                }
                for sc in scenes
            ],
            use_container_width=True,
        )

    c1, c2 = st.columns([1, 3])
    with c1:
        if st.button("Начать новый прогон", type="primary"):
            scenario_engine.start_scenario(chosen_uri)
            st.rerun()

    if not scenario_engine.current_scene_uri:
        st.info("Нажмите «Начать новый прогон», чтобы создать экземпляр сценария и пройти его по шагам.")
        return

    scene_by_uri = {s.uri: s for s in scenes}
    curr = scene_by_uri.get(scenario_engine.current_scene_uri)

    if scenario_engine.finished or curr is None:
        st.success("Исполнение сценария завершено!")
    else:
        badge = " [НЕТИПИЧНАЯ СЦЕНА]" if curr.is_atypical else ""
        st.markdown(f"### Текущая сцена: {curr.label}{badge}")
        st.caption(f"**Предусловие:** {curr.precondition}")
        st.caption(f"**Действие:** {curr.action}")

        inputs: Dict[str, Any] = {}
        if curr.required_slots:
            st.markdown("**Введите недостающие слоты для текущего шага:**")
            for slot in curr.required_slots:
                if "Clear" in slot:
                    inputs[slot] = st.checkbox(f"{slot} (коридор свободен)", value=True, key=f"sc_{curr.uri}_{slot}")
                elif "Texture" in slot or "Mamba" in slot:
                    inputs[slot] = st.number_input(slot, min_value=0.0, max_value=1.0, value=0.85, step=0.05, key=f"sc_{curr.uri}_{slot}")
                elif "Ttc" in slot:
                    inputs[slot] = st.number_input(slot, min_value=0.1, max_value=20.0, value=1.4, step=0.1, key=f"sc_{curr.uri}_{slot}")
                else:
                    inputs[slot] = st.number_input(slot, min_value=1.0, max_value=200.0, value=25.0, step=1.0, key=f"sc_{curr.uri}_{slot}")

        if st.button("Выполнить шаг сценария"):
            scenario_engine.execute_step(inputs, scenario_uri=chosen_uri)
            st.rerun()

    if scenario_engine.step_logs:
        st.divider()
        st.markdown("### Журнал выполненных шагов")
        for lg in scenario_engine.step_logs:
            st.write(f"**Шаг {lg.step_num}. {lg.scene_label}** — {lg.transition_reason}")
            if lg.fired_rules:
                st.caption(f"Сработавшие правила: {', '.join(lg.fired_rules)}")
        st.download_button(
            "Выгрузить журнал (JSON)",
            data=scenario_engine.export_log_json(),
            file_name="scenario_log.json",
            mime="application/json",
        )
