"""Экран Streamlit «Правила и вывод» (КТ4)."""
from __future__ import annotations

import streamlit as st

from kb_store import COLAV, KnowledgeBaseStore, _lit_str
from rule_engine import RuleEngine


def render_rules_tab(store: KnowledgeBaseStore, rule_engine: RuleEngine) -> None:
    with st.expander("Как пользоваться этой вкладкой", expanded=False):
        st.markdown(
            "База из 21 правила вида «Если условие, то действие». Прямой вывод сам прогоняет правила "
            "по текущим фактам и выдаёт итоговую команду. Обратный вывод работает от цели: вы задаёте "
            "гипотезу (например, «нужно ли экстренно тормозить»), а система проверяет её и спрашивает "
            "недостающие параметры."
        )
    st.subheader("База продукционных правил и механизм вывода")
    rules = rule_engine.load_rules()
    st.caption(f"Загружено правил из `kb/rules.ttl`: **{len(rules)}** (цель ≥ 20)")

    with st.expander("Таблица продукционных правил <i, Q, P, A → B, N>", expanded=False):
        rows = [
            {
                "ID": r.rule_id,
                "Название": r.label,
                "Сфера (Q)": r.scope_q,
                "Условие (P)": r.precondition_p,
                "Постусловие (N)": r.postcondition_n,
                "Приоритет": r.priority,
                "Источник": _lit_str(r.rule_source),
            }
            for r in rules
        ]
        st.dataframe(rows, use_container_width=True)

    col_fwd, col_bwd = st.columns(2, gap="medium")

    with col_fwd:
        st.markdown("### Прямой вывод (от данных)")
        strategy = st.selectbox(
            "Стратегия разрешения конфликтов",
            options=["priority", "specificity", "novelty"],
            format_func=lambda s: {
                "priority": "По приоритету (priority)",
                "specificity": "По специфичности (specificity)",
                "novelty": "По новизне (novelty)",
            }[s],
        )
        if st.button("Запустить прямой вывод", type="primary"):
            trace = rule_engine.forward_chain(strategy=strategy)
            if not trace:
                st.info("Новых применимых правил не найдено (все возможные заключения уже в графе).")
            else:
                st.success(f"Вывод завершён: сработало {len(trace)} правил.")
                for step in trace:
                    with st.expander(f"Шаг {step.iteration}: {step.rule_id} — {step.rule_label}", expanded=True):
                        for t in step.added_triples:
                            st.code(f"+ {t}", language="text")
                        if step.daemon_events:
                            for d in step.daemon_events:
                                st.caption(f"Демон: {d}")
                        if step.conflict_resolved:
                            st.warning(step.conflict_resolved)

        if rule_engine.trace:
            st.download_button(
                "Экспорт трассы (JSON)",
                data=rule_engine.export_trace_json(),
                file_name="rule_trace.json",
                mime="application/json",
            )

    with col_bwd:
        st.markdown("### Обратный вывод (от гипотезы)")
        fg = store.graph("frames")
        obs_options: dict[str, str] = {"ScenarioObs_Demo": "Демо-наблюдение препятствия (ScenarioObs_Demo)"}
        for s_uri in fg.subjects(None, COLAV.ObstacleObservationFrame):
            local_name = str(s_uri).split("#")[-1].split("/")[-1]
            if local_name not in obs_options:
                lbl = fg.value(s_uri, store.RDFS_LABEL if hasattr(store, "RDFS_LABEL") else None)
                lbl_str = _lit_str(lbl) if lbl else local_name
                obs_options[local_name] = f"{lbl_str} ({local_name})" if lbl_str != local_name else local_name

        subj_input = st.selectbox(
            "Объект проверки",
            options=list(obs_options.keys()),
            format_func=lambda k: obs_options.get(k, k),
        )

        slot_labels = {
            "slotManeuverCmd": "Команда манёвра (slotManeuverCmd)",
            "slotFsmState": "Состояние тревоги (slotFsmState)",
            "slotThreatGrade": "Уровень угрозы (slotThreatGrade)",
            "slotActuatorMode": "Режим приводов (slotActuatorMode)",
            "slotSafetyMode": "Режим безопасности (slotSafetyMode)",
            "slotProfilerMode": "Режим профилировщика (slotProfilerMode)",
            "slotTtcSec": "Время до столкновения, сек (slotTtcSec)",
            "slotRiskLevel": "Уровень риска (slotRiskLevel)",
        }
        goal_pred = st.selectbox(
            "Что проверяем (параметр)",
            options=[
                "slotManeuverCmd",
                "slotFsmState",
                "slotThreatGrade",
                "slotActuatorMode",
                "slotSafetyMode",
                "slotProfilerMode",
            ],
            format_func=lambda k: slot_labels.get(k, k),
        )

        val_labels = {
            "HOVER_BRAKE": "Зависание и торможение (HOVER_BRAKE)",
            "STEER_LEFT": "Уклонение влево (STEER_LEFT)",
            "STEER_RIGHT": "Уклонение вправо (STEER_RIGHT)",
            "ALERT_CRITICAL": "Критическая тревога (ALERT_CRITICAL)",
            "NORMAL_CRUISE": "Штатный полёт (NORMAL_CRUISE)",
            "DYNAMIC_EVASION": "Динамическое уклонение (DYNAMIC_EVASION)",
            "FAILSAFE": "Аварийный режим (FAILSAFE)",
        }
        goal_val = st.selectbox(
            "Предполагаемый результат",
            options=list(val_labels.keys()),
            format_func=lambda k: val_labels.get(k, k),
        )

        if st.button("Проверить гипотезу"):
            res = rule_engine.backward_chain(subj_input, goal_pred, goal_val)
            if res.proved:
                st.success(f"Гипотеза доказана: {res.goal_desc}")
            else:
                st.warning(f"Гипотеза не доказана: {res.goal_desc}")
            st.write(res.explanation)
            for c in res.chain:
                st.caption(f"• {c}")
            if res.questions:
                st.markdown("**Недостающие данные (вопросы пользователю):**")
                for q in res.questions:
                    ru_slot = slot_labels.get(q.slot_name, q.slot_name)
                    st.info(
                        f"**Укажите параметр «{ru_slot}» для объекта {obs_options.get(subj_input, subj_input)}**\n\n"
                        f"*Зачем задан вопрос:* {q.why_asked}"
                    )

    st.divider()
    with st.expander("Добавить новое продукционное правило (КТ5)", expanded=False):
        with st.form("kt5_add_rule_form"):
            r_id = st.text_input("Идентификатор правила (например, R21)", value="R21")
            r_label = st.text_input("Название правила", value="Предупреждение при низкой освещённости")
            r_scope = st.text_input("Сфера применения (Q)", value="Наблюдение препятствия")
            r_pre = st.text_input("Условие применимости (P)", value="Высокий риск и низкая видимость")
            r_sparql = st.text_area(
                "Ядро SPARQL Update (A → B)",
                value="INSERT { ?obs colav:slotSafetyMode \"LOW_VISIBILITY_GUARD\" . }\nWHERE { ?obs a colav:ObstacleObservationFrame ; colav:slotRiskLevel \"CRITICAL\" . }",
                height=110,
            )
            r_post = st.text_input("Постусловие (N)", value="Активация защитного режима")
            r_prio = st.number_input("Приоритет", min_value=1, max_value=200, value=85)
            submitted_rule = st.form_submit_button("Проверить синтаксис, конфликты и добавить правило")
            if submitted_rule:
                pipeline = st.session_state.get("rebuild_pipeline")
                if pipeline:
                    res = pipeline.case_6_add_production_rule(
                        rule_id=r_id,
                        label=r_label,
                        scope_q=r_scope,
                        precondition_p=r_pre,
                        sparql_update=r_sparql,
                        postcondition_n=r_post,
                        priority=int(r_prio),
                    )
                    if res.ok:
                        st.success(res.summary)
                        if res.conflicts:
                            st.warning("Обнаружены потенциальные конфликты: " + "; ".join(res.conflicts))
                        st.rerun()
                    else:
                        st.error(res.summary)
