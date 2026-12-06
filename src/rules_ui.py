"""Экран Streamlit «Правила и вывод»."""
from __future__ import annotations

import streamlit as st

from kb_store import COLAV, KnowledgeBaseStore, _lit_str
from rule_engine import RuleEngine


def render_rules_tab(store: KnowledgeBaseStore, rule_engine: RuleEngine) -> None:
    with st.expander("Как пользоваться этой вкладкой", expanded=False):
        st.markdown(
            "База правил вида «Если условие, то действие». Прямой вывод сам прогоняет правила "
            "по текущим фактам и выдаёт итоговую команду. Обратный вывод работает от цели: вы задаёте "
            "гипотезу (например, «нужно ли экстренно тормозить»), а система проверяет её и спрашивает "
            "недостающие параметры."
        )
    st.subheader("База продукционных правил и механизм вывода")
    rules = rule_engine.load_rules()
    st.caption(f"Загружено правил из `kb/rules.ttl`: **{len(rules)}**")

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
    with st.expander("Добавить новое продукционное правило", expanded=False):
        if "kt5_rule_sparql" not in st.session_state:
            st.session_state["kt5_rule_sparql"] = (
                "INSERT { ?obs colav:slotSafetyMode \"LOW_VISIBILITY_GUARD\" . }\n"
                "WHERE { ?obs a colav:ObstacleObservationFrame ; colav:slotRiskLevel \"CRITICAL\" . }"
            )

        # Панель быстрой вставки SPARQL из текущей БЗ
        st.caption("Конструктор запроса SPARQL (вставка сразу в нужный блок INSERT / WHERE):")

        def _insert_into_block(query: str, block_kw: str, snippet: str, at_start: bool = False) -> str:
            """Вставляет фрагмент внутрь блока INSERT { ... } или WHERE { ... }."""
            upper = query.upper()
            idx = upper.find(block_kw)
            if idx == -1:
                return f"{query.rstrip()}\n{snippet}"
            open_b = query.find("{", idx)
            if open_b == -1:
                return f"{query.rstrip()}\n{snippet}"
            depth = 0
            close_b = -1
            for pos in range(open_b, len(query)):
                if query[pos] == "{":
                    depth += 1
                elif query[pos] == "}":
                    depth -= 1
                    if depth == 0:
                        close_b = pos
                        break
            if close_b == -1:
                return f"{query.rstrip()}\n{snippet}"
            if at_start:
                return query[: open_b + 1] + f" {snippet} " + query[open_b + 1 :].lstrip()
            before = query[:close_b].rstrip()
            sep = " " if before.endswith((".", ";", "{")) else " . "
            return before + sep + snippet + " " + query[close_b:]

        sparql_templates = {
            "Если число больше порога (например, задержка > 60 мс)": (
                "INSERT { ?x colav:slotFsmState \"DEGRADED_HUD\" . }\n"
                "WHERE { ?x colav:slotLatencyMs ?lat . FILTER(?lat > 60.0) }"
            ),
            "Если число меньше порога (например, TTC < 1.5 с)": (
                "INSERT { ?x colav:slotThreatGrade \"CRITICAL\" . }\n"
                "WHERE { ?x colav:slotTtcSec ?ttc . FILTER(?ttc < 1.5) }"
            ),
            "Если значение слота равно заданному (например, риск = CRITICAL)": (
                "INSERT { ?x colav:slotSafetyMode \"LOW_VISIBILITY_GUARD\" . }\n"
                "WHERE { ?x a colav:ObstacleObservationFrame ; colav:slotRiskLevel \"CRITICAL\" . }"
            ),
            "Если выполнены два условия сразу (И / &&)": (
                "INSERT { ?x colav:slotManeuverCmd \"HOVER_BRAKE\" . }\n"
                "WHERE { ?x colav:slotTtcSec ?ttc ; colav:slotMambaProb ?p . FILTER(?ttc < 1.5 && ?p > 0.7) }"
            ),
            "Если выполнено одно из двух условий (ИЛИ / ||)": (
                "INSERT { ?x colav:slotOperatorAlertRequired true . }\n"
                "WHERE { ?x colav:slotLatencyMs ?lat ; colav:slotTextureScore ?tex . FILTER(?lat > 60.0 || ?tex < 0.2) }"
            ),
            "Если у объекта отсутствует свойство (FILTER NOT EXISTS)": (
                "INSERT { ?x colav:slotStatus \"fallback\" . }\n"
                "WHERE { ?x a colav:SoftwareModuleFrame . FILTER NOT EXISTS { ?x colav:slotLatencyMs ?lat } }"
            ),
        }

        frame_engine = st.session_state.get("frame_engine")
        slot_options: dict[str, str] = {}
        class_options: dict[str, str] = {}
        if frame_engine:
            for p in frame_engine.list_prototypes():
                class_options[f"{p['label']} (colav:{p['id']})"] = f"colav:{p['id']}"
            from rdflib import OWL, RDF, RDFS
            for g_name in ("frames", "vocab"):
                g = store.graph(g_name)
                for prop_type in (OWL.DatatypeProperty, OWL.ObjectProperty):
                    for s in g.subjects(RDF.type, prop_type):
                        s_str = str(s)
                        if "#" in s_str:
                            local = s_str.split("#")[-1]
                            lbl = str(g.value(s, RDFS.label) or local)
                            slot_options[f"{lbl} (colav:{local})"] = f"colav:{local}"
        if not slot_options:
            slot_options = {
                "Задержка обработки (colav:slotLatencyMs)": "colav:slotLatencyMs",
                "Состояние тревоги (colav:slotFsmState)": "colav:slotFsmState",
                "Команда манёвра (colav:slotManeuverCmd)": "colav:slotManeuverCmd",
                "Время до столкновения (colav:slotTtcSec)": "colav:slotTtcSec",
                "Уровень риска (colav:slotRiskLevel)": "colav:slotRiskLevel",
            }
        if not class_options:
            class_options = {
                "Наблюдение препятствия (colav:ObstacleObservationFrame)": "colav:ObstacleObservationFrame",
                "Программный модуль (colav:SoftwareModuleFrame)": "colav:SoftwareModuleFrame",
            }

        h1, h2, h3 = st.columns(3)
        with h1:
            sel_tpl = st.selectbox("Шаблон правила", list(sparql_templates.keys()), key="sparql_tpl_sel")
            if st.button("Заменить на шаблон", width="stretch", key="btn_ins_tpl"):
                st.session_state["kt5_rule_sparql"] = sparql_templates[sel_tpl]
                st.rerun()
        with h2:
            sel_slot = st.selectbox("Слоты БЗ", list(slot_options.keys()), key="sparql_slot_sel")
            sc1, sc2 = st.columns(2)
            if sc1.button("В INSERT", width="stretch", key="btn_ins_slot_insert"):
                st.session_state["kt5_rule_sparql"] = _insert_into_block(
                    st.session_state["kt5_rule_sparql"],
                    "INSERT",
                    f'?x {slot_options[sel_slot]} "VALUE" .',
                )
                st.rerun()
            if sc2.button("В WHERE", width="stretch", key="btn_ins_slot_where"):
                st.session_state["kt5_rule_sparql"] = _insert_into_block(
                    st.session_state["kt5_rule_sparql"],
                    "WHERE",
                    f"?x {slot_options[sel_slot]} ?val .",
                )
                st.rerun()
        with h3:
            sel_cls = st.selectbox("Классы фреймов", list(class_options.keys()), key="sparql_cls_sel")
            if st.button("В WHERE (тип)", width="stretch", key="btn_ins_cls"):
                st.session_state["kt5_rule_sparql"] = _insert_into_block(
                    st.session_state["kt5_rule_sparql"],
                    "WHERE",
                    f"?x a {class_options[sel_cls]} .",
                    at_start=True,
                )
                st.rerun()

        with st.form("kt5_add_rule_form"):
            r_id = st.text_input("Идентификатор правила (например, R22)", value="R22")
            r_label = st.text_input("Название правила", value="Предупреждение при низкой освещённости")
            r_scope = st.text_input("Сфера применения (Q)", value="Наблюдение препятствия")
            r_pre = st.text_input("Условие применимости (P)", value="Высокий риск и низкая видимость")
            r_sparql = st.text_area(
                "Ядро SPARQL Update (A → B)",
                key="kt5_rule_sparql",
                height=110,
            )
            r_post = st.text_input("Постусловие (N)", value="Активация защитного режима")
            r_prio = st.number_input(
                "Приоритет (1 — низший, 100 — высокий/критический, 200 — максимальный; при конфликте побеждает правило с большим значением)",
                min_value=1,
                max_value=200,
                value=85,
            )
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
