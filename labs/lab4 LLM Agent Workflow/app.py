import streamlit as st

from lab_support.demo import EXAMPLES
from lab_support.runtime import Models, Step, settings
from tickets import ORIGIN
from workflow import run_workflow

ACTOR_ICONS = {"Defender": "🛡️", "Ticket agent": "🎟️", "Router": "🚦"}
STEP_ICONS = {
    "reasoning": "💭",
    "call": "🛠️",
    "result": "📦",
    "retry": "🔁",
}

WORKFLOW_GRAPH = """
digraph {
    graph [rankdir=TB bgcolor=transparent]
    node [shape=box style=rounded fontname="Arial"]
    edge [fontname="Arial"]
    user [label="User"]
    defender [label="Defender"]
    tickets [label="Ticket agent"]
    inventory [label="Inventory tools"]
    refusal [label="Refusal"]
    user -> defender
    defender -> tickets [label="Allow"]
    defender -> refusal [label="Block / error"]
    tickets -> inventory [dir=both]
}
"""


def show_step(step: Step):
    with st.chat_message(step.actor, avatar=ACTOR_ICONS[step.actor]):
        st.caption(step.actor)
        match step.kind:
            case "decision":
                if step.title == "Allow":
                    st.success("Allow", icon="✅")
                else:
                    st.warning("Block", icon="🚫")
                st.json(step.content)
            case "answer":
                st.markdown(step.content)
            case "error":
                st.error(f"{step.title}: {step.content}")
            case _:
                title = step.title
                if step.kind in ("call", "result"):
                    title = f"Tool {step.kind} · {title}"
                with st.expander(f"{STEP_ICONS[step.kind]} {title}", expanded=True):
                    if isinstance(step.content, dict):
                        st.json(step.content)
                    else:
                        st.markdown(step.content)


def main():
    st.set_page_config(page_title="Lab 4 · Ticket agent", page_icon="🎟️", layout="wide")
    st.title(f"Train tickets from {ORIGIN}")
    config = settings()
    chat, controls = st.columns([3, 2], gap="large")
    with controls:
        mode = st.radio(
            "Model mode", ["demo", "groq"],
            index=int(config.get("LAB_MODE") == "groq"),
            format_func={"demo": "Demo · no API calls", "groq": "Groq · live models"}.__getitem__,
            horizontal=True,
        )
        if mode == "groq":
            st.caption(f"Defender · {config.get('GROQ_DEFENDER_MODEL')}")
            st.caption(f"Ticket agent · {config.get('GROQ_TICKETS_MODEL')}")
        example = st.selectbox("Example prompt", EXAMPLES)
        use_example = st.button("Run example")
        clear = st.button("Clear chat")
        with st.container(key="workflow_graph"):
            st.html("""
                <style>
                .st-key-workflow_graph svg text,
                .st-key-workflow_graph svg .edge polygon {
                    fill: currentColor;
                }
                .st-key-workflow_graph svg .node path,
                .st-key-workflow_graph svg .edge path,
                .st-key-workflow_graph svg .edge polygon {
                    stroke: currentColor;
                }
                </style>
            """)
            st.graphviz_chart(WORKFLOW_GRAPH)

    history = st.session_state.setdefault("history", [])
    if clear:
        history.clear()
    with chat:
        prompt = st.chat_input("Ask about train tickets or a destination")
        if use_example:
            prompt = example
        if prompt:
            try:
                models = Models.load(mode, config)
            except ValueError as exc:
                st.error(str(exc))
            else:
                with st.spinner("Running the workflow…"):
                    history.append((prompt, mode, run_workflow(prompt, models)))

        for question, turn_mode, turn in history:
            with st.chat_message("user"):
                st.text(question)
                st.caption("Demo" if turn_mode == "demo" else "Groq")
            for step in turn.steps:
                show_step(step)


if __name__ == "__main__":
    main()
