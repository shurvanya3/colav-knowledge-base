"""UI-компоненты вкладки «Фреймы» для приложения COLAV."""
from __future__ import annotations

from typing import Dict, List

import streamlit as st
from streamlit_agraph import Config, Edge, Node, agraph

from frame_engine import FrameEngine
from kb_store import KnowledgeBaseStore


FRAME_SPARQL_PRESETS: Dict[str, str] = {
    "Все экземпляры наблюдений препятствий с TTC и уровнем риска": """SELECT ?label ?ttc ?invTtc ?risk ?level
WHERE {
  ?obs a colav:ObstacleObservationFrame ;
       rdfs:label ?label ;
       colav:slotTtcSec ?ttc ;
       colav:slotSectorRisk ?risk ;
       colav:slotRiskLevel ?level .
  OPTIONAL { ?obs colav:slotInvTtc ?invTtc }
}
ORDER BY ?ttc""",
    "Прототипы с привязкой к семантической сети (mapsToConcept)": """SELECT ?frameLabel ?concept
WHERE {
  ?frame a owl:Class ;
         rdfs:label ?frameLabel ;
         colav:mapsToConcept ?concept .
}""",
    "Слоты с демонами и присоединёнными процедурами": """SELECT ?slotLabel ?inh ?onAdded ?ifNeeded ?onRemoved ?proc
WHERE {
  ?slot rdfs:label ?slotLabel ;
        colav:inheritance ?inh .
  OPTIONAL { ?slot colav:onAdded ?onAdded }
  OPTIONAL { ?slot colav:ifNeeded ?ifNeeded }
  OPTIONAL { ?slot colav:onRemoved ?onRemoved }
  OPTIONAL { ?slot colav:attachedProcedure ?proc }
}""",
}


def render_frames_tab(store: KnowledgeBaseStore, engine: FrameEngine) -> None:
    """Отрисовывает экран «Фреймы»."""
    with st.expander("Как пользоваться этой вкладкой", expanded=False):
        st.markdown(
            "На этой вкладке сущности системы COLAV описаны как фреймы: классы-прототипы и конкретные "
            "экземпляры с набором полей (слотов). У каждого поля заданы правила наследования от родителя "
            "и ограничения SHACL, которые не дают сохранить неверные данные. Если поменять значение слота, "
            "программа сама пересчитает зависимые поля через встроенные обработчики (демоны)."
        )
    fstats = engine.get_statistics()
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Прототипы-объекты (≥10)", fstats["prototypes_object"])
    c2.metric("Роли (≥2)", fstats["prototypes_role"])
    c3.metric("Ситуации (≥3)", fstats["situations"])
    c4.metric("Экземпляры (≥15)", fstats["instances"])
    c5.metric("Глубина AKO (≥3)", fstats["hierarchy_depth"])

    # --- Визуализация графа фреймов ---
    with st.expander("Граф сети фреймов (rdfs:subClassOf, rdf:type, объектные слоты)", expanded=True):
        raw_nodes, raw_edges = engine.get_frames_graph_data()
        color_map = {
            "prototype": "#3B82F6",
            "role": "#10B981",
            "situation": "#EF4444",
            "instance": "#F59E0B",
        }
        kind_labels = {
            "prototype": "Прототип",
            "role": "Роль",
            "situation": "Ситуация",
            "instance": "Экземпляр",
        }
        frame_kinds_order = ["prototype", "role", "situation", "instance"]
        fpills_css = (
            "<style>"
            ".st-key-frames_filter_kinds_pills button[kind='pills'], "
            ".st-key-frames_filter_kinds_pills button[kind='pillsActive'] {"
            "padding: 3px 10px !important; min-height: 26px !important; height: 26px !important;"
            "border-radius: 11px !important; font-size: 14px !important; line-height: 1.2 !important; }"
            ".st-key-frames_filter_kinds_pills button[kind='pills'] p, "
            ".st-key-frames_filter_kinds_pills button[kind='pillsActive'] p {"
            "font-size: 14px !important; line-height: 1.2 !important; margin: 0 !important; }"
        )
        for idx, k in enumerate(frame_kinds_order, start=1):
            c_hex = color_map[k]
            fpills_css += (
                f".st-key-frames_filter_kinds_pills button[kind='pillsActive']:nth-of-type({idx}) {{"
                f"background-color: {c_hex}28 !important;"
                f"border-color: {c_hex} !important;"
                f"color: #F8FAFC !important; }}"
                f".st-key-frames_filter_kinds_pills button[kind='pills']:nth-of-type({idx}) {{"
                f"border-color: {c_hex}66 !important;"
                f"opacity: 0.55; }}"
            )
        fpills_css += "</style>"
        st.markdown(fpills_css, unsafe_allow_html=True)
        sel_kinds = st.pills(
            "Типы фреймов (нажмите, чтобы скрыть или показать на графе)",
            options=frame_kinds_order,
            default=frame_kinds_order,
            selection_mode="multi",
            format_func=lambda k: f"● {kind_labels[k]}",
            key="frames_filter_kinds_pills",
        )
        sel_kinds_set = set(sel_kinds or [])
        filtered_nodes = [n for n in raw_nodes if n["kind"] in sel_kinds_set]
        visible_ids = {n["id"] for n in filtered_nodes}
        filtered_edges = [
            e for e in raw_edges if e["source"] in visible_ids and e["target"] in visible_ids
        ]

        def _wrap(text: str, max_len: int = 18) -> str:
            words = text.split()
            if not words:
                return text
            lines, cur = [], words[0]
            for w in words[1:]:
                if len(cur) + 1 + len(w) <= max_len:
                    cur += " " + w
                else:
                    lines.append(cur)
                    cur = w
            lines.append(cur)
            return "\n".join(lines)

        f_ctrl1, f_ctrl2 = st.columns(2)
        with f_ctrl1:
            frames_layout = st.radio(
                "Раскладка",
                options=["Иерархия", "Свободная"],
                index=0,
                horizontal=True,
                key="frames_layout_mode",
            )
            hierarchical = frames_layout == "Иерархия"
        with f_ctrl2:
            show_edge_labels = st.checkbox("Подписи на рёбрах", value=False, key="frames_show_edge_labels")

        all_frames = engine.list_prototypes() + engine.list_instances()
        label_to_uri = {f"{f['label']} ({f['id']})": f["uri"] for f in all_frames}
        label_to_id = {f"{f['label']} ({f['id']})": f["id"] for f in all_frames}
        lookup_to_label: dict[str, str] = {}
        for f in all_frames:
            lbl = f"{f['label']} ({f['id']})"
            lookup_to_label[f["id"]] = lbl
            lookup_to_label[f["uri"]] = lbl

        nodes = [
            Node(
                id=n["id"],
                label=_wrap(n["label"]),
                title=f"{n['label']}\nТип: {kind_labels.get(n['kind'], n['kind'])}\nID: {n['id']}",
                shape="box",
                size=22 if n["kind"] != "instance" else 16,
                color=color_map.get(n["kind"], "#64748B"),
                font={"color": "#FFFFFF", "size": 13},
            )
            for n in filtered_nodes
        ]
        edges = [
            Edge(
                source=e["source"],
                target=e["target"],
                label=e["label"] if show_edge_labels else "",
                title=e["label"],
                font={"color": "#CBD5E1", "size": 11, "strokeWidth": 0, "align": "middle"},
            )
            for e in filtered_edges
        ]
        cfg = Config(
            width=920,
            height=540,
            directed=True,
            physics=not hierarchical,
            hierarchical=hierarchical,
        )
        clicked_frame_id = agraph(nodes=nodes, edges=edges, config=cfg)

    # --- Карточка фрейма и переход к сети ---
    st.subheader("Карточка фрейма (собственные и унаследованные слоты U/S/R/O)")
    pending_uri = st.session_state.pop("pending_frame_select", None)
    if pending_uri and pending_uri in lookup_to_label:
        st.session_state["frame_card_select"] = lookup_to_label[pending_uri]
    prev_clicked = st.session_state.get("_prev_clicked_frame_id")
    if clicked_frame_id and clicked_frame_id != prev_clicked and clicked_frame_id in lookup_to_label:
        st.session_state["_prev_clicked_frame_id"] = clicked_frame_id
        st.session_state["frame_card_select"] = lookup_to_label[clicked_frame_id]
        st.rerun()
    selected_name = st.selectbox("Выберите фрейм:", list(label_to_uri.keys()), key="frame_card_select")

    if selected_name:
        st.session_state["selected_frame_uri"] = label_to_uri[selected_name]
        st.session_state["selected_frame_id"] = label_to_id[selected_name]
        card = engine.get_frame_card(label_to_uri[selected_name], trigger_if_needed=True)
        meta1, meta2, meta3 = st.columns(3)
        meta1.write(f"**Тип:** `{card['kind']}`")
        meta2.write(f"**Создан:** `{card['created_at']}`")
        meta3.write(f"**Автор:** `{card['updated_by']}`")

        if card["maps_to_concept"]:
            concept_labels = {c["uri"]: c["label"] for c in store.get_concepts()}
            c_label = concept_labels.get(card["maps_to_concept"], card["maps_to_concept"])
            st.info(f"Связь с понятием семантической сети: **{c_label}** (`{card['maps_to_concept'].split('#')[-1]}`)")
            st.session_state["selected_concept_uri"] = card["maps_to_concept"]

        if card["slots"]:
            st.dataframe(
                [
                    {
                        "Имя слота": s["slot_label"],
                        "Значение слота": s["value"],
                        "Тип": str(s["value_type"])
                        .replace("http://www.w3.org/2001/XMLSchema#", "xsd:")
                        .replace("http://colav.org/kb#", "colav:"),
                        "Насл.": s["inheritance"],
                        "Источник": s["source"],
                        "Способ получения": s["method"],
                        "Демон / Процедура": s["daemon"],
                    }
                    for s in card["slots"]
                ],
                use_container_width=True,
                hide_index=True,
            )

        if card["kind"] == "instance":
            pcol1, pcol2 = st.columns(2)
            with pcol1:
                if st.button("Выполнить proc_calc_inv_ttc", key="btn_proc_ttc"):
                    res = engine.execute_attached_procedure("proc_calc_inv_ttc", card["uri"])
                    st.success(f"Результат процедуры: {res}")
            with pcol2:
                if st.button("Выполнить proc_check_fps_budget", key="btn_proc_fps"):
                    res = engine.execute_attached_procedure("proc_check_fps_budget", card["uri"])
                    st.success(f"Результат процедуры: {res}")

    st.divider()
    # --- Формы CRUD ---
    col_add_inst, col_add_proto = st.columns(2)
    with col_add_inst:
        with st.expander("Добавить / обновить фрейм-экземпляр (с проверкой SHACL)", expanded=False):
            protos = engine.list_prototypes()
            proto_map = {p["label"]: p["uri"] for p in protos}
            inst_label = st.text_input("Название экземпляра", key="new_inst_label")
            inst_class = st.selectbox("Класс-прототип", list(proto_map.keys()), key="new_inst_class")
            inst_id = st.text_input("Идентификатор (slotEntityId)", value="OBS-NEW-01", key="new_inst_id")
            inst_ttc = st.text_input("TTC (с, диапазон 0.05..60.0)", value="1.2", key="new_inst_ttc")
            inst_risk = st.text_input("Плотность риска (%, 0..100)", value="45.0", key="new_inst_risk")
            if st.button("Сохранить экземпляр", key="btn_save_inst"):
                ok, msg, _ = engine.add_or_update_instance(
                    label=inst_label or "Новый экземпляр",
                    class_uri_str=proto_map[inst_class],
                    slot_values={
                        "http://colav.org/kb#slotEntityId": inst_id,
                        "http://colav.org/kb#slotTtcSec": inst_ttc,
                        "http://colav.org/kb#slotSectorRisk": inst_risk,
                    },
                )
                if ok:
                    st.success(msg)
                    st.rerun()
                else:
                    st.error(msg)

    with col_add_proto:
        with st.expander("Добавить фрейм-прототип в иерархию AKO", expanded=False):
            protos = engine.list_prototypes()
            proto_map = {p["label"]: p["uri"] for p in protos}
            p_label = st.text_input("Название нового прототипа", key="new_proto_label")
            p_parent = st.selectbox("Родительский класс", list(proto_map.keys()), key="new_proto_parent")
            p_kind = st.selectbox("Вид", ["prototype", "role", "situation"], key="new_proto_kind")
            if st.button("Добавить прототип", key="btn_save_proto"):
                if p_label.strip():
                    ok, msg, _ = engine.add_prototype(p_label.strip(), proto_map[p_parent], kind=p_kind)
                    if ok:
                        st.success(msg)
                        st.rerun()

    # --- Вставка прототипа в середину иерархии ---
    with st.expander("Вставка прототипа в середину иерархии", expanded=False):
        protos = engine.list_prototypes()
        proto_map = {f"{p['label']} ({p['id']})": p["uri"] for p in protos}
        if proto_map:
            new_proto_label = st.text_input("Название нового прототипа", key="kt5_proto_label")
            parent_key = st.selectbox("Родительский класс", list(proto_map.keys()), key="kt5_proto_parent")
            child_keys = st.multiselect("Переподчинить потомков", list(proto_map.keys()), key="kt5_proto_children")
            if st.button("Вставить прототип в иерархию", key="btn_insert_proto"):
                pipeline = st.session_state.get("rebuild_pipeline")
                if pipeline:
                    res = pipeline.case_3_insert_prototype_in_hierarchy(
                        label=new_proto_label,
                        parent_class_uri=proto_map[parent_key],
                        child_class_uris=[proto_map[k] for k in child_keys],
                    )
                    if res.ok:
                        st.success(res.summary)
                        st.rerun()
                    else:
                        st.error(res.summary)

    # --- Удаление с IF-REMOVED ---
    with st.expander("Удаление фрейма (демон IF-REMOVED)", expanded=False):
        del_name = st.selectbox("Фрейм для удаления", list(label_to_uri.keys()), key="del_frame_select")
        cascade = st.checkbox("Каскадное удаление висячих ссылок", value=False, key="del_cascade")
        if st.button("Удалить фрейм", key="btn_del_frame"):
            pipeline = st.session_state.get("rebuild_pipeline")
            if pipeline:
                res = pipeline.case_5_delete_entity(label_to_uri[del_name], cascade=cascade)
                if res.ok:
                    st.success(res.summary)
                    st.rerun()
                else:
                    st.warning(f"{res.summary} Найдено ссылок: {len(res.dangling_refs)}")
                    st.json(res.dangling_refs)
            else:
                ok, msg, dangling = engine.delete_frame(label_to_uri[del_name], cascade=cascade)
                if ok:
                    st.success(msg)
                    st.rerun()
                else:
                    st.warning(f"{msg} Найдено ссылок: {len(dangling)}")
                    st.json(dangling)

    # --- SPARQL к графу фреймов ---
    with st.expander("SPARQL-запросы к графу фреймов", expanded=False):
        preset_key = st.selectbox("Готовый запрос:", list(FRAME_SPARQL_PRESETS.keys()), key="frame_sparql_preset")
        query_text = st.text_area("SPARQL:", value=FRAME_SPARQL_PRESETS[preset_key], height=160, key="frame_sparql_text")
        if st.button("Выполнить SPARQL", key="btn_run_frame_sparql"):
            try:
                rows = engine.run_sparql(query_text)
                st.dataframe(rows, use_container_width=True, hide_index=True)
            except Exception as exc:
                st.error(f"Ошибка SPARQL: {exc}")
