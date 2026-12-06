from __future__ import annotations

import re
from typing import Any, Callable
import httpx

import config
from db import MacBotDB, get_db
from modes import build_system_prompt, clean_text_for_speech
from tools import OLLAMA_TOOLS, execute_tool

MAX_HISTORY_MESSAGES = 12
CJK_PATTERN = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")


class MacBotBrain:
    """Cliente assincrono para o Ollama com memoria persistente (SQLite), RAG e Tool Calling."""

    def __init__(self, db: MacBotDB | None = None) -> None:
        self.db = db or get_db()
        self.sessions: dict[str, dict[str, Any]] = {}

    def get_session(self, session_id: str = "default") -> dict[str, Any]:
        if session_id not in self.sessions:
            past = self.db.get_recent_messages(session_id, limit=MAX_HISTORY_MESSAGES)
            history = [{"role": m["role"], "content": m["content"]} for m in past]
            active_study = None
            for m in reversed(past):
                if m.get("study_id"):
                    study = self.db.get_study(int(m["study_id"]))
                    if study:
                        active_study = {
                            "id": study["id"],
                            "title": study["title"],
                            "area": study["area"],
                            "dossier_md": study.get("dossier_md", ""),
                        }
                    break
            self.sessions[session_id] = {
                "mode": "geral",
                "language": "ingles",
                "history": history,
                "mood_override": None,
                "active_study": active_study,
                "active_skill_topic": active_study["title"] if active_study else None,
            }
        return self.sessions[session_id]

    def set_mode(self, session_id: str, mode: str, language: str | None = None) -> dict[str, Any]:
        session = self.get_session(session_id)
        session["mode"] = mode
        if language:
            session["language"] = language
        return session

    def attach_study_context(self, session_id: str, study: dict[str, Any]) -> None:
        """Conecta um estudo recem-apresentado a sessao ativa para conversa imediata."""
        session = self.get_session(session_id)
        study_id = int(study["id"])
        spoken = str(study.get("spoken_text") or study.get("text") or "").strip()
        session["active_study"] = {
            "id": study_id,
            "title": str(study.get("title", study.get("topic", ""))),
            "area": str(study.get("area", "")),
            "dossier_md": str(study.get("dossier_md", "")),
        }
        if spoken:
            session["history"].append({"role": "assistant", "content": spoken})
            if len(session["history"]) > MAX_HISTORY_MESSAGES:
                del session["history"][:-MAX_HISTORY_MESSAGES]
            self.db.save_message(session_id, "assistant", spoken, study_id=study_id)
        self.db.mark_study_presented(study_id)

    async def ask(
        self,
        user_text: str,
        session_id: str = "default",
        on_mood_change: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Envia pergunta ao Ollama, executa tools (incl. RAG) e retorna resposta falavel."""
        session = self.get_session(session_id)
        session["mood_override"] = None
        history: list[dict[str, Any]] = session["history"]
        active_study = session.get("active_study")
        active_study_id = active_study["id"] if active_study else None

        history.append({"role": "user", "content": user_text})
        self.db.save_message(session_id, "user", user_text, study_id=active_study_id)

        # Mantem apenas as ultimas mensagens para preservar KV-Cache e latencia
        if len(history) > MAX_HISTORY_MESSAGES:
            del history[:-MAX_HISTORY_MESSAGES]

        rewrote_cjk = False
        async with httpx.AsyncClient(timeout=90.0) as client:
            for _ in range(4):
                sys_prompt = build_system_prompt(session["mode"], session["language"])
                messages_payload: list[dict[str, Any]] = [
                    {"role": "system", "content": sys_prompt},
                ]
                if active_study:
                    dossier_excerpt = active_study.get("dossier_md", "")[:2200]
                    messages_payload.append(
                        {
                            "role": "system",
                            "content": (
                                f"Contexto do estudo mais recente que voce apresentou "
                                f"(Estudo #{active_study['id']}: {active_study['title']} - {active_study['area']}):\n"
                                f"{dossier_excerpt}\n"
                                "Use esses fatos se o usuario comentar ou perguntar sobre este estudo. "
                                "Para detalhes de outros estudos antigos, chame search_study_memory."
                            ),
                        }
                    )
                if session["mode"] == "socratico":
                    skill_topic = session.get("active_skill_topic") or (active_study["title"] if active_study else None)
                    skill_maps = self.db.get_skill_maps(topic=skill_topic) if skill_topic else self.db.get_skill_maps()
                    if skill_maps:
                        m = skill_maps[0]
                        subs_txt = ", ".join(
                            f"{s['subskill']}={s['level']}/5"
                            + (f" (erro: {s['misconceptions']})" if s.get("misconceptions") else "")
                            for s in m["subskills"]
                        )
                        messages_payload.append(
                            {
                                "role": "system",
                                "content": (
                                    f"Estado Socratico salvo no SQLite para '{m['topic']}' "
                                    f"(geral={m['overall_pct']}%, foco_atual={m.get('current_focus')}, "
                                    f"revisao_espacada={m.get('due_review')}): {subs_txt}. "
                                    "Use esse mapa real para escolher a proxima pergunta unica e chame "
                                    "update_skill_level quando o usuario demonstrar dominio real."
                                ),
                            }
                        )
                messages_payload.extend(history)
                if rewrote_cjk:
                    messages_payload.append(
                        {
                            "role": "system",
                            "content": (
                                "ATENCAO: sua tentativa anterior usou caracteres chineses/asiaticos. "
                                "Responda AGORA exclusivamente em portugues do Brasil usando apenas alfabeto latino."
                            ),
                        }
                    )

                payload = {
                    "model": config.OLLAMA_MODEL,
                    "messages": messages_payload,
                    "tools": OLLAMA_TOOLS,
                    "stream": False,
                    "options": {"temperature": 0.65, "num_predict": 420},
                }
                resp = await client.post(f"{config.OLLAMA_URL}/api/chat", json=payload)
                resp.raise_for_status()
                msg = resp.json().get("message", {})

                tool_calls = msg.get("tool_calls") or []
                if not tool_calls:
                    raw_reply = msg.get("content", "")
                    if CJK_PATTERN.search(raw_reply) and not rewrote_cjk:
                        print("[Brain] Caracteres CJK detectados na resposta; solicitando reescrita em alfabeto latino.")
                        rewrote_cjk = True
                        continue
                    reply = clean_text_for_speech(raw_reply)
                    final_text = reply or "Desculpa, nao consegui formular uma resposta agora."
                    history.append({"role": "assistant", "content": final_text})
                    self.db.save_message(session_id, "assistant", final_text, study_id=active_study_id)
                    return {
                        "reply": final_text,
                        "mode": session["mode"],
                        "language": session["language"],
                        "mood": session.get("mood_override") or "IDLE",
                        "active_study_id": active_study_id,
                        "active_study_title": active_study["title"] if active_study else None,
                    }

                history.append(msg)
                for tc in tool_calls:
                    fn = tc.get("function", {})
                    name = fn.get("name", "")
                    args = fn.get("arguments") or {}
                    print(f"[Brain] Executando tool '{name}' com args={args}")
                    tool_result = await execute_tool(name, args, session, on_mood_change=on_mood_change)
                    history.append({"role": "tool", "content": tool_result})

        return {
            "reply": "Ops, dei uma volta grande tentando pensar nisso. Pode perguntar de novo?",
            "mode": session["mode"],
            "language": session["language"],
            "mood": session.get("mood_override") or "IDLE",
            "active_study_id": active_study_id,
            "active_study_title": active_study["title"] if active_study else None,
        }
