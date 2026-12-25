"""Runs independent, explicitly parallel-safe agents concurrently and synthesizes their outputs."""
import re

from concurrent.futures import as_completed
from langchain_core.messages import AIMessage, HumanMessage
from .cancel import Pool

READS = {"chat", "qa", "search", "research"}          # they look and answer, change nothing and wait for nobody


def make_orchestrator(agents):
    by_name = {a.name: a for a in agents}

    def side_by_side(state, jobs):
        """Every part of the message to its own agent at the same time; the answers in the order asked."""
        def one(job):
            agent = by_name[job["agent"]]
            own = {**state, "messages": [*state["messages"][:-1], HumanMessage(job["text"])], "handoff_targets": [], "handoff_task": "", "_parallel_execution": True}
            try:
                messages = (agent.parallel_node or agent.node)(own).get("messages", [])
                said = str(messages[-1].content) if messages else "Không có câu trả lời."
                if "research" in by_name and job["agent"] == "chat" and (found := re.fullmatch(r"\s*`?/research\s+([^`\n]{3,300})`?[\s.]*", said)):
                    return one({"agent": "research", "text": found[1]})      # chat only named the command: run it
                return said
            except Exception as exc:
                return f"Chưa làm được: {type(exc).__name__}: {exc}"
        with Pool(max_workers=min(4, len(jobs))) as pool:
            answers = list(pool.map(one, jobs))
        body = "\n\n".join(f"**{n}. {job['text'][:1].upper()}{job['text'][1:]}**\n\n{answer.strip()}" for n, (job, answer) in enumerate(zip(jobs, answers), 1))
        return {"messages": [AIMessage(content=body, name="orchestrator")]}

    def orchestrator(state):
        if jobs := [j for j in state.get("jobs") or [] if j["agent"] in by_name and j["agent"] in READS]:
            return side_by_side(state, jobs)
        selected = [by_name[n] for n in state.get("delegated", []) if n in by_name and by_name[n].parallel_safe]
        if len(selected) < 2:
            return {"messages": [AIMessage("Không đủ agent an toàn để chạy song song. Hãy chọn một agent cụ thể.", name="orchestrator")]}
        outputs = {}
        with Pool(max_workers=min(4, len(selected))) as pool:
            futures = {pool.submit(a.parallel_node or a.node, {**state, "_parallel_execution": True}): a.name for a in selected}
            for future in as_completed(futures):
                name = futures[future]
                try:
                    result = future.result()
                    msgs = result.get("messages", [])
                    outputs[name] = str(getattr(msgs[-1], "content", msgs[-1])) if msgs else "Agent không trả nội dung."
                except Exception as exc:
                    outputs[name] = f"Agent lỗi: {type(exc).__name__}: {exc}"
        body = "\n\n".join(f"### {name}\n{outputs[name]}" for name in sorted(outputs))
        return {"messages": [AIMessage(content=body, name="orchestrator")]}
    return orchestrator
