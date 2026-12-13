"""Веб-приложение базы знаний COLAV: семантическая сеть и RDF-хранилище."""
from __future__ import annotations

from pathlib import Path
import sys
from typing import Dict, List, Optional, Set, Tuple

import streamlit as st
from streamlit_agraph import Config, Edge, Node, agraph

SRC_DIR = Path(__file__).resolve().parent
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from graph_search import SearchResult, bfs_path, build_adjacency, dfs_path
from frame_engine import FrameEngine
from frames_ui import render_frames_tab
from kb_store import COLAV, KnowledgeBaseStore
from rebuild_pipeline import RebuildPipeline
from rule_engine import RuleEngine
from rules_ui import render_rules_tab
from scenario_engine import ScenarioEngine
from scenarios_ui import render_scenarios_tab


PROJECT_ROOT = Path(__file__).resolve().parent.parent
KB_DIR = PROJECT_ROOT / "kb"

SPARQL_PRESETS: Dict[str, str] = {
    "Роли, участвующие в процессах вокруг объекта «Команда экстренного торможения»": """SELECT ?roleLabel ?processLabel ?objLabel
WHERE {
  ?role a colav:Concept ;
        colav:inGroup colav:RoleGroup ;
        rdfs:label ?roleLabel ;
        colav:rel_performs ?process .
  ?process rdfs:label ?processLabel ;
           colav:rel_creates ?obj .
  ?obj rdfs:label ?objLabel .
  FILTER(CONTAINS(LCASE(STR(?objLabel)), "торможен"))
}""",
    "Модули, автоматизирующие процессы под действием нормативных правил": """SELECT ?ruleLabel ?moduleLabel ?processLabel
WHERE {
  ?rule a colav:Concept ;
        colav:inGroup colav:RuleLimitGroup ;
        rdfs:label ?ruleLabel ;
        colav:rel_regulates ?module .
  ?module a colav:Concept ;
          colav:inGroup colav:SystemModuleGroup ;
          rdfs:label ?moduleLabel ;
          colav:rel_automates ?process .
  ?process rdfs:label ?processLabel .
}""",
    "Участники N-арного события «Оценка угрозы столкновения в кадре»": """SELECT ?direction ?relLabel ?entityLabel ?groupLabel
WHERE {
  BIND(colav:CollisionThreatAssessment AS ?event)
  {
    ?event ?rel ?entity .
    ?rel rdfs:label ?relLabel .
    BIND("исходящая" AS ?direction)
  } UNION {
    ?entity ?rel ?event .
    ?rel rdfs:label ?relLabel .
    BIND("входящая" AS ?direction)
  }
  ?entity rdfs:label ?entityLabel ;
          colav:inGroup ?grp .
  ?grp rdfs:label ?groupLabel .
}
ORDER BY ?direction ?relLabel""",
    "Все транзитивные предки понятия «Монокулярная курсовая камера» (является+)": """SELECT ?ancestorLabel ?comment
WHERE {
  colav:MonoCamera colav:rel_isA+ ?ancestor .
  ?ancestor rdfs:label ?ancestorLabel .
  OPTIONAL { ?ancestor rdfs:comment ?comment }
}""",
}


def _get_store() -> KnowledgeBaseStore:
    if "kb_store" not in st.session_state:
        st.session_state["kb_store"] = KnowledgeBaseStore(KB_DIR)
    return st.session_state["kb_store"]


def _get_frame_engine(store: KnowledgeBaseStore) -> FrameEngine:
    if "frame_engine" not in st.session_state:
        st.session_state["frame_engine"] = FrameEngine(store)
    return st.session_state["frame_engine"]


def _get_rule_engine(store: KnowledgeBaseStore) -> RuleEngine:
    if "rule_engine" not in st.session_state:
        st.session_state["rule_engine"] = RuleEngine(store)
    return st.session_state["rule_engine"]


def _get_scenario_engine(store: KnowledgeBaseStore, rule_engine: RuleEngine) -> ScenarioEngine:
    if "scenario_engine" not in st.session_state:
        st.session_state["scenario_engine"] = ScenarioEngine(store, rule_engine)
    return st.session_state["scenario_engine"]


def _get_pipeline(
    store: KnowledgeBaseStore,
    frame_engine: FrameEngine,
    rule_engine: RuleEngine,
    scenario_engine: ScenarioEngine,
) -> RebuildPipeline:
    if "rebuild_pipeline" not in st.session_state:
        st.session_state["rebuild_pipeline"] = RebuildPipeline(
            store, frame_engine, rule_engine, scenario_engine
        )
    return st.session_state["rebuild_pipeline"]


def _format_search_summary(result: SearchResult, labels: Dict[str, str]) -> str:
    if not result.found:
        return "Путь не найден."
    parts: List[str] = [labels.get(result.path_nodes[0], result.path_nodes[0])]
    for step in result.path_steps:
        arrow = f"—[{step.relation_label}]→" if step.direction == "->" else f"←[{step.relation_label}]—"
        parts.append(arrow)
        parts.append(labels.get(step.to_uri, step.to_uri))
    return " ".join(parts)


def _render_change_panel(
    store: KnowledgeBaseStore,
    frame_engine: Optional[FrameEngine] = None,
    rule_engine: Optional[RuleEngine] = None,
    scenario_engine: Optional[ScenarioEngine] = None,
) -> None:
    """Отрисовывает постоянную правую панель «Что изменилось»."""
    st.subheader("Что изменилось")
    if frame_engine is not None:
        st.caption(f"Ризонер: {frame_engine.last_reasoner_summary}")
        st.caption(f"Валидация: {frame_engine.last_shacl_report}")
        if frame_engine.last_daemon_events:
            st.markdown("**Сработавшие демоны / процедуры:**")
            for ev in frame_engine.last_daemon_events:
                st.code(ev, language="text")
    if rule_engine is not None and rule_engine.trace:
        st.markdown(f"**Трасса вывода ({len(rule_engine.trace)} шагов):**")
        for step in rule_engine.trace[-5:]:
            st.caption(f"• [{step.iteration}] {step.rule_id}: {', '.join(step.added_triples)}")
    if scenario_engine is not None and scenario_engine.step_logs:
        last_sc = scenario_engine.step_logs[-1]
        st.markdown(f"**Сценарий (шаг {last_sc.step_num}):** {last_sc.scene_label}")
        st.caption(last_sc.transition_reason)
    events = store.get_change_log(limit=15)
    if not events:
        st.info(
            "Изменений в этой сессии пока не было. Добавьте вершину или связь, "
            "чтобы увидеть перестроение графа и запись в базу Turtle."
        )
        return

    latest = events[0]
    if "Отклонена" in latest["action_type"]:
        st.error(f"**{latest['action_type']}**: {latest['summary']}")
    else:
        st.success(f"**{latest['action_type']}**: {latest['summary']}")

    st.caption(f"Время: {latest['timestamp']} | Файл БЗ: `{latest['saved_file']}`")
    st.markdown(f"**Проверка:** {latest['validation']}")
    st.markdown(f"**Следующий шаг:** {latest['suggestion']}")

    if latest.get("added_triples"):
        st.markdown("**Добавлены триплеты:**")
        st.code("\n".join("+ " + t for t in latest["added_triples"]), language="turtle")
    if latest.get("removed_triples"):
        st.markdown("**Удалены триплеты:**")
        st.code("\n".join("- " + t for t in latest["removed_triples"]), language="turtle")

    if len(events) > 1:
        with st.expander(f"Журнал предыдущих изменений ({len(events) - 1})"):
            for entry in events[1:]:
                st.markdown(
                    f"- **{entry['id']}. {entry['action_type']}** — {entry['summary']} "
                    f"(`{entry['saved_file']}`, {entry['timestamp']})"
                )


def _wrap_label(text: str, max_len: int = 18) -> str:
    """Переносит длинные подписи узлов по словам для компактного отображения."""
    words = text.split()
    if not words:
        return text
    lines: List[str] = []
    current = words[0]
    for w in words[1:]:
        if len(current) + 1 + len(w) <= max_len:
            current += " " + w
        else:
            lines.append(current)
            current = w
    lines.append(current)
    return "\n".join(lines)


def _select_compact_subgraph(
    concepts: List[dict],
    edges: List[dict],
    center_uri: Optional[str],
    highlighted_nodes: Set[str],
    max_nodes: int = 12,
) -> Tuple[List[dict], List[dict]]:
    """Выбирает компактный подграф (10–12 узлов) вокруг выбранного понятия."""
    if len(concepts) <= max_nodes:
        return concepts, edges

    by_uri = {c["uri"]: c for c in concepts}
    adj: Dict[str, List[str]] = {c["uri"]: [] for c in concepts}
    for e in edges:
        s, o = e["subject"], e["object"]
        if s in adj and o in adj:
            adj[s].append(o)
            adj[o].append(s)

    seeds: List[str] = []
    if center_uri and center_uri in by_uri:
        seeds.append(center_uri)
    for u in highlighted_nodes:
        if u in by_uri and u not in seeds:
            seeds.append(u)
    if not seeds and concepts:
        seeds.append(concepts[0]["uri"])

    selected: List[str] = []
    seen: Set[str] = set()
    queue: List[str] = []
    for s in seeds:
        if s not in seen:
            seen.add(s)
            queue.append(s)
            selected.append(s)

    idx = 0
    while idx < len(queue) and len(selected) < max_nodes:
        cur = queue[idx]
        idx += 1
        for nxt in adj.get(cur, []):
            if nxt not in seen:
                seen.add(nxt)
                queue.append(nxt)
                selected.append(nxt)
                if len(selected) >= max_nodes:
                    break

    selected_set = set(selected)
    sub_concepts = [c for c in concepts if c["uri"] in selected_set]
    sub_edges = [
        e for e in edges if e["subject"] in selected_set and e["object"] in selected_set
    ]
    return sub_concepts, sub_edges


def _render_semantic_graph(
    concepts: List[dict],
    edges: List[dict],
    highlighted_nodes: Set[str],
    highlighted_edges: Set[Tuple[str, str]],
    hierarchical: bool,
    show_edge_labels: bool,
) -> Optional[str]:
    """Строит и отображает интерактивный граф семантической сети через streamlit-agraph."""
    nodes: List[Node] = []
    for c in concepts:
        uri = c["uri"]
        is_hl = uri in highlighted_nodes
        shape = "diamond" if c["is_event"] else "box"
        size = 28 if (c["is_event"] or is_hl) else 20
        color = "#FACC15" if is_hl else c["color"]
        kind_tag = " [N-арное событие]" if c["is_event"] else ""
        tooltip = f"{c['label']}{kind_tag}\nГруппа: {c['group_label']}\n{c['comment']}"
        nodes.append(
            Node(
                id=uri,
                label=_wrap_label(c["label"]),
                title=tooltip,
                color=color,
                shape=shape,
                size=size,
                borderWidth=3 if is_hl else 1,
                font={"color": "#FFFFFF", "size": 13},
            )
        )

    vis_edges: List[Edge] = []
    for e in edges:
        pair = (e["subject"], e["object"])
        rev_pair = (e["object"], e["subject"])
        is_hl = pair in highlighted_edges or rev_pair in highlighted_edges
        vis_edges.append(
            Edge(
                source=e["subject"],
                target=e["object"],
                label=e["predicate_label"] if show_edge_labels else "",
                title=e["predicate_label"],
                color="#16A34A" if is_hl else "#94A3B8",
                width=4 if is_hl else 1.5,
                font={"color": "#CBD5E1", "size": 11, "strokeWidth": 0, "align": "middle"},
            )
        )

    if not nodes:
        st.warning("По текущим фильтрам не осталось ни одной вершины.")
        return None

    cfg = Config(
        width=960,
        height=660,
        directed=True,
        physics=not hierarchical,
        hierarchical=hierarchical,
    )
    return agraph(nodes=nodes, edges=vis_edges, config=cfg)


def _render_concept_card(store: KnowledgeBaseStore, concept_uri: str, labels: Dict[str, str]) -> None:
    """Отображает карточку понятия: собственные и унаследованные свойства."""
    details = store.get_concept_details(concept_uri)
    if not details:
        st.info("Выберите понятие для просмотра карточки.")
        return

    c = details["concept"]
    st.markdown(f"### {c['label']}")
    st.markdown(
        f"**Группа:** `{c['group_label']}` | **URI:** `{c['id']}` | "
        f"**Создано:** `{c['created_at'] or '—'}` | **Автор:** `{c['modified_by'] or '—'}`"
    )
    if c["is_event"]:
        st.info("Эта вершина является промежуточным событием (N-арное отношение).")
    if c["comment"]:
        st.write(c["comment"])

    if details["ancestors"]:
        chain_text = " → ".join(
            f"{a['label']} (ур. {a['level']})" for a in details["ancestors"]
        )
        st.markdown(f"**Цепочка предков (`является` / `экземпляр класса`):** {chain_text}")

    col_own, col_inh = st.columns(2)
    with col_own:
        st.markdown("**Собственные связи**")
        own_rows = []
        for e in details["own_outgoing"]:
            own_rows.append(
                {
                    "Направление": "исходящая →",
                    "Отношение": e["predicate_label"],
                    "Связанное понятие": e["object_label"],
                }
            )
        for e in details["own_incoming"]:
            own_rows.append(
                {
                    "Направление": "← входящая",
                    "Отношение": e["inverse_label"],
                    "Связанное понятие": e["subject_label"],
                }
            )
        if own_rows:
            st.dataframe(own_rows, width="stretch", hide_index=True)
        else:
            st.caption("Собственных связей нет.")

    with col_inh:
        st.markdown("**Унаследованные свойства и связи**")
        if details["inherited"]:
            inh_rows = [
                {
                    "Отношение": item["relation_label"],
                    "Связанное понятие": item["target_label"],
                    "От предка": f"{item['inherited_from_label']} (ур. {item['level']})",
                    "Статус": "дублирует своё" if item["overridden"] else "унаследовано",
                }
                for item in details["inherited"]
            ]
            st.dataframe(inh_rows, width="stretch", hide_index=True)
        else:
            st.caption("Унаследованных связей от предков нет.")

    if details["own_outgoing"]:
        with st.expander("Удалить одну из исходящих связей этого понятия"):
            edge_options = {
                f"{e['predicate_label']} → {e['object_label']}": e for e in details["own_outgoing"]
            }
            chosen = st.selectbox(
                "Выберите связь для удаления",
                options=list(edge_options.keys()),
                key=f"del_edge_sel_{c['id']}",
            )
            if st.button("Удалить выбранную связь", key=f"del_edge_btn_{c['id']}"):
                e = edge_options[chosen]
                res = store.remove_edge(e["subject"], e["predicate"], e["object"])
                if res["ok"]:
                    st.rerun()
                else:
                    st.error("; ".join(res["errors"]))

    fe = _get_frame_engine(store)
    linked_preview = fe.find_frames_by_concept(concept_uri)
    btn_label = (
        f"Перейти к связанному фрейму: {linked_preview[0]['label']}"
        if linked_preview
        else "Перейти к связанному фрейму"
    )
    if st.button(btn_label, key=f"goto_frame_{c['id']}"):
        if linked_preview:
            first = linked_preview[0]
            st.session_state["pending_frame_select"] = first["uri"]
            st.info(
                f"Выбран связанный фрейм: **{first['label']}** (`{first['id']}`). "
                "Переключитесь на вкладку **«Фреймы»** для просмотра."
            )
        else:
            st.info("Для этого понятия пока нет связанного фрейма (`colav:mapsToConcept`).")


def _render_edit_forms(store: KnowledgeBaseStore, groups: List[dict], concepts: List[dict], rel_specs: List[dict]) -> None:
    """Формы интерактивного добавления/удаления вершин и связей без перезапуска."""
    col1, col2, col3 = st.columns(3)

    with col1:
        st.markdown("#### Добавить вершину")
        with st.form("add_concept_form", clear_on_submit=True):
            new_label = st.text_input("Название понятия")
            grp_labels = {g["label"]: g["uri"] for g in groups}
            chosen_grp = st.selectbox("Группа понятий", options=list(grp_labels.keys()))
            new_comment = st.text_area("Определение (своими словами)", height=80)
            is_event = st.checkbox("Промежуточная вершина-событие (N-арная связь)")
            author = st.text_input("Автор изменения", value="ShIA")
            submitted = st.form_submit_button("Добавить вершину")
            if submitted:
                res = store.add_concept(
                    label=new_label,
                    group_uri=grp_labels[chosen_grp],
                    comment=new_comment,
                    author=author.strip() or "student",
                    is_event=is_event,
                )
                if res["ok"]:
                    st.session_state["selected_concept_uri"] = res["uri"]
                    st.rerun()
                else:
                    st.error(" ".join(res["errors"]))

    with col2:
        st.markdown("#### Добавить связь")
        concept_map = {f"{c['label']} [{c['group_label']}]": c["uri"] for c in concepts}
        rel_map = {f"{r['label']} ({r['relation_group']})": r for r in rel_specs}
        with st.form("add_edge_form"):
            subj_key = st.selectbox("Субъект (От кого)", options=list(concept_map.keys()))
            rel_key = st.selectbox("Отношение (из словаря)", options=list(rel_map.keys()))
            obj_key = st.selectbox("Объект (К кому)", options=list(concept_map.keys()))
            rel_spec = rel_map[rel_key]
            group_by_uri = {g["uri"]: g["label"] for g in groups}
            dom_txt = ", ".join(group_by_uri[u] for u in rel_spec["domain_groups"] if u in group_by_uri)
            rng_txt = ", ".join(group_by_uri[u] for u in rel_spec["range_groups"] if u in group_by_uri)
            st.caption(
                f"Правило словаря: ({dom_txt}) → ({rng_txt})"
                + (" | Только внутри одной группы" if rel_spec["same_group_only"] else "")
            )
            submitted_edge = st.form_submit_button("Проверить и добавить связь")
            if submitted_edge:
                res = store.add_edge(
                    subj_uri=concept_map[subj_key],
                    rel_uri=rel_spec["uri"],
                    obj_uri=concept_map[obj_key],
                )
                if res["ok"]:
                    st.rerun()
                else:
                    st.error("\n".join(res["errors"]))

    with col3:
        st.markdown("#### Удалить вершину")
        del_map = {c["label"]: c["uri"] for c in concepts}
        target_label = st.selectbox("Выберите понятие", options=list(del_map.keys()), key="del_concept_sel")
        target_uri = del_map[target_label]
        cascade_chk = st.checkbox("Разрешить каскадное удаление всех связей вершины", key="del_cascade_chk")
        if st.button("Удалить вершину", key="del_concept_btn"):
            res = store.remove_concept(target_uri, cascade=cascade_chk)
            if res["ok"]:
                if st.session_state.get("selected_concept_uri") == target_uri:
                    st.session_state.pop("selected_concept_uri", None)
                st.rerun()
            else:
                st.warning("\n".join(res["errors"]))
                if res.get("dangling"):
                    st.code("\n".join(res["dangling"]), language="turtle")


def _render_path_search(concepts: List[dict], edges: List[dict]) -> None:
    """Интерфейс поиска пути BFS и DFS."""
    labels_by_uri = {c["uri"]: c["label"] for c in concepts}
    concept_options = {c["label"]: c["uri"] for c in concepts}
    names = list(concept_options.keys())

    c1, c2, c3 = st.columns([2, 2, 2])
    with c1:
        default_start = names.index("Оператор БВС") if "Оператор БВС" in names else 0
        start_lbl = st.selectbox("Начальное понятие", options=names, index=default_start, key="path_start")
    with c2:
        default_goal = (
            names.index("Команда экстренного торможения")
            if "Команда экстренного торможения" in names
            else min(1, len(names) - 1)
        )
        goal_lbl = st.selectbox("Целевое понятие", options=names, index=default_goal, key="path_goal")
    with c3:
        bidir = st.radio(
            "Режим обхода графа",
            options=[True, False],
            format_func=lambda v: "С учётом обратных связей" if v else "Строго по стрелкам",
            key="path_bidir",
        )

    b1, b2, b3, b4 = st.columns(4)
    run_bfs = b1.button("Поиск в ширину (BFS)")
    run_dfs = b2.button("Поиск в глубину (DFS)")
    run_both = b3.button("Сравнить BFS и DFS")
    clear_hl = b4.button("Сбросить подсветку пути")

    if clear_hl:
        st.session_state.pop("search_results", None)
        st.session_state.pop("highlighted_nodes", None)
        st.session_state.pop("highlighted_edges", None)
        st.rerun()

    if run_bfs or run_dfs or run_both:
        adj = build_adjacency(edges, labels_by_uri, bidirectional=bidir)
        start_uri = concept_options[start_lbl]
        goal_uri = concept_options[goal_lbl]
        results: List[SearchResult] = []
        if run_bfs or run_both:
            results.append(bfs_path(adj, start_uri, goal_uri))
        if run_dfs or run_both:
            results.append(dfs_path(adj, start_uri, goal_uri))
        st.session_state["search_results"] = results

        # Подсвечиваем путь первого результата (BFS при сравнении)
        primary = results[0]
        st.session_state["highlighted_nodes"] = set(primary.path_nodes)
        st.session_state["highlighted_edges"] = {
            (step.from_uri, step.to_uri) for step in primary.path_steps
        }
        st.rerun()

    saved_results: Optional[List[SearchResult]] = st.session_state.get("search_results")
    if saved_results:
        summary_rows = [
            {
                "Алгоритм": r.algorithm,
                "Найден ли путь": "Да" if r.found else "Нет",
                "Длина пути (рёбер)": r.path_length if r.found else "—",
                "Посещено вершин": r.visited_count,
            }
            for r in saved_results
        ]
        st.dataframe(summary_rows, width="stretch", hide_index=True)

        for r in saved_results:
            with st.expander(f"Детали обхода {r.algorithm} (посещено вершин: {r.visited_count})", expanded=True):
                st.markdown(f"**Найденный путь:** {_format_search_summary(r, labels_by_uri)}")
                order_labels = [
                    f"{idx + 1}. {labels_by_uri.get(u, u)}" for idx, u in enumerate(r.visit_order)
                ]
                st.markdown("**Порядок обхода вершин:** " + " → ".join(order_labels))


def _render_sparql_panel(store: KnowledgeBaseStore) -> None:
    """Интерфейс выполнения запросов SPARQL."""
    preset_name = st.selectbox("Готовый шаблон запроса", options=list(SPARQL_PRESETS.keys()))
    query_text = st.text_area(
        "Текст запроса SPARQL (префиксы colav:, rdf:, rdfs:, owl:, xsd: подключаются автоматически)",
        value=SPARQL_PRESETS[preset_name],
        height=200,
        key=f"sparql_box_{preset_name}",
    )
    if st.button("Выполнить SPARQL-запрос"):
        try:
            cols, rows = store.run_sparql(query_text)
            st.success(f"Найдено подстановок: {len(rows)}")
            if rows:
                st.dataframe(rows, width="stretch", hide_index=True)
            else:
                st.info(f"Запрос выполнен успешно, столбцы: {', '.join(cols)}, строк: 0.")
        except Exception as exc:
            st.error(f"Ошибка синтаксиса или выполнения SPARQL: {exc}")


def _render_integrity_and_vocab(store: KnowledgeBaseStore, rel_specs: List[dict], groups: List[dict]) -> None:
    """Диагностика ошибок сети и просмотр словаря отношений."""
    report = store.check_network_integrity()
    if report["ok"]:
        st.success("Нарушений целостности семантической сети не обнаружено (0 ошибок).")
    else:
        st.error(f"Обнаружено нарушений целостности: {report['total_errors']}")

    c1, c2 = st.columns(2)
    with c1:
        st.markdown(f"**Циклы в ациклических отношениях (`является` и др.):** {len(report['cycles'])}")
        for cyc in report["cycles"]:
            st.warning(f"[{cyc['relation']}] " + " → ".join(cyc["cycle_labels"]))

        st.markdown(f"**Изолированные вершины:** {len(report['isolated_nodes'])}")
        for iso in report["isolated_nodes"]:
            st.warning(f"Вершина без связей: {iso['label']} ({iso['group_label']})")

    with c2:
        st.markdown(f"**Нарушения словаря отношений:** {len(report['dict_violations'])}")
        for v in report["dict_violations"]:
            st.warning(f"{v['edge']} — {v['reason']}")

        st.markdown(f"**Дубликаты названий понятий:** {len(report['duplicate_labels'])}")
        for dup in report["duplicate_labels"]:
            st.warning(f"Дубликат «{dup['label']}»: {', '.join(dup['uris'])}")

    with st.expander("Словарь допустимых отношений (из kb/vocab.ttl)"):
        group_by_uri = {g["uri"]: g["label"] for g in groups}
        rows = [
            {
                "Группа": r["relation_group"],
                "Прямое имя": r["label"],
                "Обратное имя": r["inverse_label"],
                "От групп": ", ".join(group_by_uri[u] for u in r["domain_groups"] if u in group_by_uri),
                "К группам": ", ".join(group_by_uri[u] for u in r["range_groups"] if u in group_by_uri),
                "Транзит.": "Да" if r["is_transitive"] else "Нет",
                "Ацикл.": "Да" if r["is_acyclic"] else "Нет",
            }
            for r in rel_specs
        ]
        st.dataframe(rows, width="stretch", hide_index=True)


def _render_semnet_tab(store: KnowledgeBaseStore) -> None:
    """Главный экран «Семантическая сеть» (взгляд бизнес-аналитика)."""
    groups = store.get_groups()
    rel_specs = store.get_relation_specs()
    all_concepts = store.get_concepts()
    all_edges = store.get_edges()
    labels_by_uri = {c["uri"]: c["label"] for c in all_concepts}

    # Блок 1: Фильтры
    group_labels = [g["label"] for g in groups]
    rel_labels = [r["label"] for r in rel_specs]
    with st.expander("Фильтры графа по типам отношений и пресеты", expanded=False):
        preset_col1, preset_col2 = st.columns(2)
        if preset_col1.button("Показать только последовательность процессов («предшествует»)"):
            st.session_state["filter_groups_pills"] = ["Бизнес-процессы и операции"]
            st.session_state["filter_rels"] = ["предшествует"]
            st.rerun()
        if preset_col2.button("Сбросить фильтры (показать всю сеть)"):
            st.session_state["filter_groups_pills"] = group_labels
            st.session_state["filter_rels"] = rel_labels
            st.rerun()

        sel_rels = st.multiselect(
            "Типы отношений",
            options=rel_labels,
            default=st.session_state.get("filter_rels", rel_labels),
            key="filter_rels",
        )

    pills_css = (
        "<style>"
        ".st-key-filter_groups_pills button[kind='pills'], "
        ".st-key-filter_groups_pills button[kind='pillsActive'] {"
        "padding: 3px 10px !important; min-height: 26px !important; height: 26px !important;"
        "border-radius: 11px !important; font-size: 14px !important; line-height: 1.2 !important; }"
        ".st-key-filter_groups_pills button[kind='pills'] p, "
        ".st-key-filter_groups_pills button[kind='pillsActive'] p {"
        "font-size: 14px !important; line-height: 1.2 !important; margin: 0 !important; }"
    )
    for idx, g in enumerate(groups, start=1):
        c_hex = g["color"]
        pills_css += (
            f".st-key-filter_groups_pills button[kind='pillsActive']:nth-of-type({idx}) {{"
            f"background-color: {c_hex}28 !important;"
            f"border-color: {c_hex} !important;"
            f"color: #F8FAFC !important; }}"
            f".st-key-filter_groups_pills button[kind='pills']:nth-of-type({idx}) {{"
            f"border-color: {c_hex}66 !important;"
            f"opacity: 0.55; }}"
        )
    pills_css += "</style>"
    st.markdown(pills_css, unsafe_allow_html=True)
    sel_groups = st.pills(
        "Группы понятий (нажмите, чтобы скрыть или показать; ◆ — N-арное событие, жёлтый — выделенный узел)",
        options=group_labels,
        default=st.session_state.get("filter_groups_pills", group_labels),
        selection_mode="multi",
        format_func=lambda lbl: f"● {lbl}",
        key="filter_groups_pills",
    )
    if sel_groups is None:
        sel_groups = []

    sel_group_uris = {g["uri"] for g in groups if g["label"] in sel_groups}
    sel_rel_uris = {r["uri"] for r in rel_specs if r["label"] in sel_rels}

    filtered_concepts = store.get_concepts(group_uris=sel_group_uris)
    filtered_edges = store.get_edges(group_uris=sel_group_uris, relation_uris=sel_rel_uris)

    highlighted_nodes: Set[str] = st.session_state.get("highlighted_nodes", set())
    highlighted_edges: Set[Tuple[str, str]] = st.session_state.get("highlighted_edges", set())

    ctrl_col1, ctrl_col2, ctrl_col3 = st.columns([2, 1, 1])
    with ctrl_col1:
        graph_mode = st.radio(
            "Режим отображения графа",
            options=["Компактный обзор (вокруг выбранного понятия)", f"Весь граф (все {len(filtered_concepts)} понятий)"],
            index=0,
            horizontal=True,
            key="semnet_graph_mode",
        )
    with ctrl_col2:
        layout_mode = st.radio(
            "Раскладка",
            options=["Свободная", "Иерархия"],
            index=0,
            horizontal=True,
            key="semnet_layout_mode",
        )
        hierarchical = layout_mode == "Иерархия"
    with ctrl_col3:
        show_edge_labels = st.checkbox("Подписи на рёбрах", value=False, key="semnet_show_edge_labels")

    if graph_mode.startswith("Компактный обзор"):
        center_uri = st.session_state.get("selected_concept_uri") or str(COLAV.MonoCamera)
        display_concepts, display_edges = _select_compact_subgraph(
            filtered_concepts, filtered_edges, center_uri, highlighted_nodes, max_nodes=12
        )
        st.caption(f"Показано узлов: {len(display_concepts)} из {len(filtered_concepts)} (окрестность выбранного понятия).")
    else:
        display_concepts, display_edges = filtered_concepts, filtered_edges
        if hierarchical and len(display_concepts) > 20:
            hierarchical = False
            st.info("Иерархическая раскладка доступна в компактном обзоре; для полного графа применена свободная раскладка.")

    clicked_id = _render_semantic_graph(
        concepts=display_concepts,
        edges=display_edges,
        highlighted_nodes=highlighted_nodes,
        highlighted_edges=highlighted_edges,
        hierarchical=hierarchical,
        show_edge_labels=show_edge_labels,
    )
    if clicked_id and clicked_id in labels_by_uri:
        st.session_state["selected_concept_uri"] = clicked_id

    # Выбор понятия для карточки
    st.divider()
    st.subheader("Карточка понятия (собственные и унаследованные свойства)")
    concept_options = {f"{c['label']} ({c['group_label']})": c["uri"] for c in all_concepts}
    uri_to_opt = {v: k for k, v in concept_options.items()}
    current_uri = st.session_state.get("selected_concept_uri")
    if current_uri not in uri_to_opt and all_concepts:
        current_uri = str(COLAV.MonoCamera) if str(COLAV.MonoCamera) in uri_to_opt else all_concepts[0]["uri"]
        st.session_state["selected_concept_uri"] = current_uri

    opt_keys = list(concept_options.keys())
    default_idx = opt_keys.index(uri_to_opt[current_uri]) if current_uri in uri_to_opt else 0
    selected_opt = st.selectbox(
        "Выберите понятие:",
        options=opt_keys,
        index=default_idx,
    )
    chosen_uri = concept_options[selected_opt]
    st.session_state["selected_concept_uri"] = chosen_uri
    _render_concept_card(store, chosen_uri, labels_by_uri)

    st.divider()
    with st.expander("Редактирование сети без перезапуска (добавление и удаление)", expanded=False):
        _render_edit_forms(store, groups, all_concepts, rel_specs)

    with st.expander("Поиск связи между двумя понятиями: BFS и DFS", expanded=False):
        _render_path_search(all_concepts, all_edges)

    with st.expander("Запрос по образцу с переменными на SPARQL", expanded=False):
        _render_sparql_panel(store)

    with st.expander("Проверка сети на ошибки и словарь отношений", expanded=False):
        _render_integrity_and_vocab(store, rel_specs, groups)


def main() -> None:
    st.set_page_config(page_title="База знаний COLAV", layout="wide")
    store = _get_store()
    frame_engine = _get_frame_engine(store)
    rule_engine = _get_rule_engine(store)
    scenario_engine = _get_scenario_engine(store, rule_engine)
    pipeline = _get_pipeline(store, frame_engine, rule_engine, scenario_engine)
    stats = store.get_statistics()

    head_left, head_right = st.columns([4, 1])
    with head_left:
        st.title("Прототип базы знаний подсистемы COLAV")
        st.caption("Подсистема визуального обнаружения препятствий и предупреждения столкновений для БВС малого класса")
    with head_right:
        if st.button("Перечитать БЗ с диска"):
            st.session_state["kb_store"] = KnowledgeBaseStore(KB_DIR)
            for k in ("shacl_report", "scenario_engine", "frame_engine", "rule_engine", "rebuild_pipeline"):
                st.session_state.pop(k, None)
            st.rerun()

    m1, m2, m3, m4, m5 = st.columns(5)
    m1.metric("Понятий", stats["concepts_count"])
    m2.metric("Связей", stats["edges_count"])
    m3.metric("Типов отношений", stats["relation_types_count"])
    m4.metric("Глубина «является»", stats["is_a_depth"])
    m5.metric("Ошибок сети", stats["integrity_errors"])

    main_col, side_col = st.columns([0.72, 0.28], gap="medium")

    with main_col:
        st.markdown(
            """<style>
            div[data-testid="stButtonGroup"] button {
                min-height: 2.8rem !important;
                padding: 0.45rem 0.9rem !important;
            }
            div[data-testid="stButtonGroup"] button p {
                font-size: 1.17rem !important;
            }
            </style>""",
            unsafe_allow_html=True,
        )
        active_tab = (
            st.segmented_control(
                "Раздел",
                options=["Семантическая сеть", "Фреймы", "Сценарии", "Правила и вывод"],
                default="Семантическая сеть",
                label_visibility="collapsed",
                width="stretch",
                key="active_tab",
            )
            or "Семантическая сеть"
        )
        st.divider()
        if active_tab == "Семантическая сеть":
            with st.expander("Как пользоваться этой вкладкой", expanded=False):
                st.markdown(
                    "Карта связей системы COLAV: модули, датчики, процессы и правила в виде графа. "
                    "Выберите понятие в списке, чтобы увидеть его карточку и ближайших соседей. "
                    "Внизу можно найти путь между двумя узлами двумя способами: **BFS** (поиск в ширину, "
                    "находит самый короткий путь) и **DFS** (поиск в глубину, идёт по одной ветке до конца)."
                )
            _render_semnet_tab(store)
        elif active_tab == "Фреймы":
            render_frames_tab(store, frame_engine)
        elif active_tab == "Сценарии":
            render_scenarios_tab(store, scenario_engine)
        elif active_tab == "Правила и вывод":
            render_rules_tab(store, rule_engine)

    with side_col:
        _render_change_panel(store, frame_engine, rule_engine, scenario_engine)
        with st.expander("Протокол перестроения", expanded=True):
            if pipeline.last_protocol:
                proto = pipeline.last_protocol
                st.markdown(f"**{proto.case_name}** — {'OK' if proto.ok else 'Отказ/Ошибка'}")
                st.caption(proto.summary)
                for s in proto.steps:
                    icon = {"ok": "🟢", "skipped": "⚪", "warning": "🟡", "error": "🔴"}.get(s.status, "⚪")
                    st.caption(f"{icon} **{s.step_num}. {s.name}:** {s.details}")
                if proto.diff_conclusions:
                    st.markdown("**Изменившиеся заключения:**")
                    for d in proto.diff_conclusions[:6]:
                        st.code(d, language="text")
            else:
                st.caption("Выполните действие перестроения (вставка прототипа, правило, удаление), чтобы увидеть протокол перестроения.")

        with st.expander("Соответствие моделей", expanded=False):
            align = pipeline.check_model_alignment()
            st.caption(
                f"Понятий сети: {align['semnet_concepts_count']} | "
                f"Фреймов без вершины: {len(align['frames_without_semnet'])} | "
                f"Правил без источника: {len(align['rules_without_semnet_source'])}"
            )
            if align["alignment_table"]:
                st.dataframe(align["alignment_table"], use_container_width=True, hide_index=True)

        if active_tab == "Семантическая сеть":
            _render_local_concept_graph(store)
        elif active_tab == "Фреймы":
            _render_local_frame_graph(frame_engine)


def _render_local_frame_graph(engine: FrameEngine) -> None:
    """Отрисовывает в правой панели локальный граф прямых связей выбранного фрейма."""
    sel_id = st.session_state.get("selected_frame_id")
    sel_uri = st.session_state.get("selected_frame_uri")
    if not sel_id and not sel_uri:
        return

    raw_nodes, raw_edges = engine.get_frames_graph_data()
    nodes_by_id = {n["id"]: n for n in raw_nodes}
    center_id = sel_id if sel_id in nodes_by_id else (sel_uri if sel_uri in nodes_by_id else None)
    if not center_id:
        return

    center = nodes_by_id[center_id]
    direct_edges = [
        e for e in raw_edges
        if e["source"] == center_id or e["target"] == center_id
    ]
    neighbor_ids = {center_id}
    for e in direct_edges:
        neighbor_ids.add(e["source"])
        neighbor_ids.add(e["target"])

    color_map = {
        "prototype": "#3B82F6",
        "role": "#10B981",
        "situation": "#EF4444",
        "instance": "#F59E0B",
    }

    with st.expander(f"Прямые связи фрейма: {center['label']}", expanded=True):
        if not direct_edges:
            st.caption("У выбранного фрейма нет прямых связей.")
            return
        nodes = []
        for nid in neighbor_ids:
            n = nodes_by_id.get(nid)
            if not n:
                continue
            is_center = nid == center_id
            color = color_map.get(n["kind"], "#64748B")
            nodes.append(
                Node(
                    id=nid,
                    label=_wrap_label(n["label"], max_len=16),
                    shape="box",
                    color=color,
                    borderWidth=4 if is_center else 1,
                    font={"color": "#FFFFFF", "size": 12},
                )
            )
        edges = [
            Edge(
                source=e["source"],
                target=e["target"],
                label=e["label"],
                color="#94A3B8",
                font={"color": "#CBD5E1", "size": 10, "strokeWidth": 0},
            )
            for e in direct_edges
        ]
        cfg = Config(width="100%", height=340, directed=True, physics=True, hierarchical=False)
        clicked = agraph(nodes=nodes, edges=edges, config=cfg)
        if clicked and clicked in nodes_by_id and clicked != center_id:
            n_clicked = nodes_by_id[clicked]
            st.session_state["frame_card_select"] = f"{n_clicked['label']} ({n_clicked['id']})"
            st.session_state["selected_frame_id"] = n_clicked["id"]
            st.rerun()


def _render_local_concept_graph(store: KnowledgeBaseStore) -> None:
    """Отрисовывает в правой панели локальный граф прямых связей выбранного понятия."""
    selected_uri = st.session_state.get("selected_concept_uri")
    if not selected_uri:
        return

    all_concepts = store.get_concepts()
    concepts_by_uri = {c["uri"]: c for c in all_concepts}
    if selected_uri not in concepts_by_uri:
        return

    center = concepts_by_uri[selected_uri]
    all_edges = store.get_edges()
    direct_edges = [
        e for e in all_edges
        if e["subject"] == selected_uri or e["object"] == selected_uri
    ]

    neighbor_uris = {selected_uri}
    for e in direct_edges:
        neighbor_uris.add(e["subject"])
        neighbor_uris.add(e["object"])

    with st.expander(f"Прямые связи понятия: {center['label']}", expanded=True):
        if not direct_edges:
            st.caption("У выбранного понятия пока нет прямых связей.")
            return

        nodes = []
        for uri in neighbor_uris:
            c = concepts_by_uri.get(uri)
            if not c:
                continue
            is_center = uri == selected_uri
            shape = "diamond" if c["is_event"] else "box"
            nodes.append(
                Node(
                    id=uri,
                    label=_wrap_label(c["label"], max_len=16),
                    shape=shape,
                    color=c["color"],
                    borderWidth=4 if is_center else 1,
                    font={"color": "#FFFFFF", "size": 12},
                )
            )

        edges = [
            Edge(
                source=e["subject"],
                target=e["object"],
                label=e["predicate_label"],
                color="#94A3B8",
                font={"color": "#CBD5E1", "size": 10, "strokeWidth": 0},
            )
            for e in direct_edges
        ]

        cfg = Config(
            width="100%",
            height=340,
            directed=True,
            physics=True,
            hierarchical=False,
        )
        clicked = agraph(nodes=nodes, edges=edges, config=cfg)
        if clicked and clicked in concepts_by_uri and clicked != selected_uri:
            st.session_state["selected_concept_uri"] = clicked
            st.rerun()


if __name__ == "__main__":
    main()
