from __future__ import annotations

from datetime import datetime
from typing import Any, Callable
from urllib.parse import quote
import httpx

from db import get_db
from modes import VALID_MODES
import rag

VALID_MOODS = ("IDLE", "HAPPY", "THINKING", "AWAWA")

OLLAMA_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "get_current_datetime",
            "description": "Retorna a data atual, dia da semana e horario local exato.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_robot_mood",
            "description": (
                "Muda a expressao facial exibida na tela do robozinho. "
                "Use HAPPY quando der boas noticias ou elogios, AWAWA quando fizer uma brincadeira fofa, "
                "ou IDLE para neutro."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "mood": {
                        "type": "string",
                        "enum": list(VALID_MOODS),
                        "description": "Expressao facial desejada.",
                    }
                },
                "required": ["mood"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "switch_mode",
            "description": (
                "Alterna o modo de operacao do MacBot quando o usuario pedir para mudar de assunto/papel "
                "(ex: praticar um idioma, tirar duvidas tecnicas, modo Feynman ou conversa geral)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "mode": {
                        "type": "string",
                        "enum": list(VALID_MODES),
                        "description": "Novo modo do robo.",
                    },
                    "language": {
                        "type": "string",
                        "description": (
                            "Idioma alvo quando mode for 'idiomas' (ex: ingles, frances, espanhol, italiano, japones). "
                            "Sempre informe o idioma pedido pelo usuario."
                        ),
                    },
                },
                "required": ["mode"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "study_wikipedia_topic",
            "description": (
                "Busca um resumo factual curto na Wikipedia em portugues sobre um tema cientifico, "
                "historico ou tecnico antes de explicar ao usuario."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {
                        "type": "string",
                        "description": "Termo ou assunto a pesquisar na Wikipedia.",
                    }
                },
                "required": ["topic"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_study_memory",
            "description": (
                "Pesquisa por busca semantica (RAG) no Caderno de Estudos salvo do MacBot para "
                "relembrar detalhes tecnicos, mecanismos ou assuntos que voce estudou antes."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Pergunta, conceito ou assunto para procurar nos estudos salvos.",
                    }
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "list_recent_studies",
            "description": (
                "Lista os temas mais recentes que o MacBot estudou e salvou no Caderno de Estudos."
            ),
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_study_scope",
            "description": (
                "Altera a configuracao de quais assuntos o MacBot pode escolher nos estudos Feynman: "
                "'focus_areas' (focado nas areas configuradas: biologia, fisica, psicologia, neurociencia, "
                "computacao, astronomia) ou 'any_topic' (qualquer tema interessante do conhecimento humano)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "scope": {
                        "type": "string",
                        "enum": ["focus_areas", "any_topic"],
                        "description": "Novo escopo de descoberta de estudos.",
                    }
                },
                "required": ["scope"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "create_skill_plan",
            "description": (
                "Cria ou carrega no banco SQLite um mapa socratico de 4 a 6 sub-habilidades "
                "(niveis 0 a 5) para ensinar um assunto ao usuario ate a maestria."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {
                        "type": "string",
                        "description": "Assunto principal a dominar (ex: Sinapse, Python Async).",
                    },
                    "subskills": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Lista de 4 a 6 sub-habilidades concretas e progressivas.",
                    },
                },
                "required": ["topic", "subskills"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "update_skill_level",
            "description": (
                "Atualiza no SQLite o nivel de maestria (0 a 5) de uma sub-habilidade do usuario "
                "no modo socratico apos verificacao real."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string", "description": "Tema principal."},
                    "subskill": {"type": "string", "description": "Nome da sub-habilidade avaliada."},
                    "level": {
                        "type": "integer",
                        "description": "Nivel conquistado (0=desconhece, 1=ouviu falar, 2=acompanha, 3=faz com ajuda, 4=independente, 5=domina casos extremos).",
                    },
                    "misconception": {
                        "type": "string",
                        "description": "Opcional: anotacao curta de erro conceitual detectado para revisar depois.",
                    },
                },
                "required": ["topic", "subskill", "level"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_skill_map",
            "description": (
                "Consulta no SQLite o mapa atual de progresso socratico (niveis 0-5, percentual "
                "geral, foco atual e sub-habilidade recomendada para revisao espacada)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "topic": {
                        "type": "string",
                        "description": "Opcional: filtrar por um tema especifico.",
                    }
                },
                "required": [],
            },
        },
    },
]

DAYS_PT = (
    "segunda-feira",
    "terca-feira",
    "quarta-feira",
    "quinta-feira",
    "sexta-feira",
    "sabado",
    "domingo",
)


async def fetch_wikipedia_article(
    topic: str,
    lang: str = "pt",
    max_chars: int = 3800,
) -> dict[str, Any]:
    """Busca o artigo completo (multiplas secoes + links relacionados) na Wikipedia."""
    headers = {"User-Agent": "MacBotAIoT/1.0 (local-assistant)"}
    api_url = f"https://{lang}.wikipedia.org/w/api.php"
    search_params = {
        "action": "query",
        "list": "search",
        "srsearch": topic,
        "format": "json",
        "srlimit": 1,
    }
    async with httpx.AsyncClient(timeout=12.0, headers=headers) as client:
        resp = await client.get(api_url, params=search_params)
        resp.raise_for_status()
        results = resp.json().get("query", {}).get("search", [])
        if not results:
            return {"title": topic, "extract": "", "url": "", "links": []}

        title = results[0]["title"]
        page_params = {
            "action": "query",
            "titles": title,
            "prop": "extracts|links",
            "explaintext": 1,
            "exchars": max_chars,
            "pllimit": 45,
            "plnamespace": 0,
            "redirects": 1,
            "format": "json",
        }
        page_resp = await client.get(api_url, params=page_params)
        page_resp.raise_for_status()
        pages = page_resp.json().get("query", {}).get("pages", {})
        if not pages:
            return {"title": title, "extract": "", "url": "", "links": []}

        page_data = next(iter(pages.values()))
        resolved_title = str(page_data.get("title", title))
        extract = str(page_data.get("extract", "")).strip()
        raw_links = page_data.get("links", [])
        links = [
            str(item.get("title", "")).strip()
            for item in raw_links
            if item.get("title")
            and not str(item.get("title")).startswith(("Anexo:", "Categoria:", "Predefinição:", "Lista de"))
        ]
        url = f"https://{lang}.wikipedia.org/wiki/{quote(resolved_title.replace(' ', '_'))}"
        return {
            "title": resolved_title,
            "extract": extract,
            "url": url,
            "links": links,
        }


async def fetch_wikipedia_summary(topic: str, lang: str = "pt") -> dict[str, str]:
    """Busca um resumo factual mais rico na Wikipedia e retorna titulo + texto limpo."""
    article = await fetch_wikipedia_article(topic, lang=lang, max_chars=1400)
    return {"title": article["title"], "summary": article["extract"]}


async def fetch_wikipedia_category_members(
    category_title: str,
    lang: str = "pt",
    limit: int = 50,
) -> dict[str, list[str]]:
    """Lista artigos reais e subcategorias vivas de uma Categoria da Wikipedia."""
    headers = {"User-Agent": "MacBotAIoT/1.0 (local-assistant)"}
    api_url = f"https://{lang}.wikipedia.org/w/api.php"
    cmtitle = category_title if ":" in category_title else f"Categoria:{category_title}"
    params = {
        "action": "query",
        "list": "categorymembers",
        "cmtitle": cmtitle,
        "cmtype": "page|subcat",
        "cmlimit": limit,
        "format": "json",
    }
    async with httpx.AsyncClient(timeout=12.0, headers=headers) as client:
        resp = await client.get(api_url, params=params)
        resp.raise_for_status()
        members = resp.json().get("query", {}).get("categorymembers", [])

    skip_prefixes = ("Anexo:", "Portal:", "Predefinição:", "Wikipédia:", "Lista de", "Índice de")
    pages: list[str] = []
    subcats: list[str] = []
    for item in members:
        title = str(item.get("title", "")).strip()
        ns = int(item.get("ns", -1))
        if not title or title.startswith(skip_prefixes):
            continue
        if ns == 0:
            pages.append(title)
        elif ns == 14:
            subcats.append(title)
    return {"pages": pages, "subcategories": subcats}


async def execute_tool(
    name: str,
    arguments: dict[str, Any],
    session_state: dict[str, Any],
    on_mood_change: Callable[[str], None] | None = None,
) -> str:
    """Executa uma tool chamada pelo Ollama e retorna texto estruturado."""
    if name == "get_current_datetime":
        now = datetime.now()
        day_name = DAYS_PT[now.weekday()]
        return f"Hoje e {day_name}, {now.strftime('%d/%m/%Y')}, agora sao {now.strftime('%H:%M')}."

    if name == "set_robot_mood":
        mood = str(arguments.get("mood", "IDLE")).upper()
        if mood not in VALID_MOODS:
            mood = "IDLE"
        session_state["mood_override"] = mood
        if on_mood_change:
            on_mood_change(mood)
        return f"Expressao alterada para {mood}."

    if name == "switch_mode":
        mode = str(arguments.get("mode", "geral")).lower()
        if mode not in VALID_MODES:
            return f"Modo invalido: {mode}."
        session_state["mode"] = mode
        if mode == "idiomas" and arguments.get("language"):
            session_state["language"] = str(arguments["language"]).strip()
        return (
            f"Modo alterado para {mode}"
            + (f" (idioma: {session_state.get('language')})" if mode == "idiomas" else "")
            + "."
        )

    if name == "study_wikipedia_topic":
        topic = str(arguments.get("topic", "")).strip()
        if not topic:
            return "Nenhum topico informado."
        try:
            res = await fetch_wikipedia_summary(topic)
            if not res["summary"]:
                return f"Nao encontrei resumo na Wikipedia para '{topic}'."
            return f"Titulo: {res['title']}. Resumo: {res['summary']}"
        except Exception as exc:
            return f"Falha ao consultar Wikipedia: {exc}"

    if name == "search_study_memory":
        query = str(arguments.get("query", "")).strip()
        if not query:
            return "Nenhuma consulta informada para pesquisar no Caderno de Estudos."
        try:
            hits = await rag.search_studies(get_db(), query, top_k=4)
            if not hits:
                return f"Ainda nao encontrei anotacoes salvas sobre '{query}' no meu Caderno de Estudos."
            return rag.format_grouped_rag_context(hits)
        except Exception as exc:
            return f"Falha ao consultar o Caderno de Estudos: {exc}"

    if name == "list_recent_studies":
        studies = get_db().list_studies(limit=10)
        if not studies:
            return "Ainda nao tenho nenhum estudo salvo no Caderno de Estudos."
        lines = [
            f"- #{s['id']} {s['title']} ({s['area']}, {s['created_at'][:10]}, status={s['status']})"
            for s in studies
        ]
        return "Estudos salvos recentemente:\n" + "\n".join(lines)

    if name == "set_study_scope":
        scope = str(arguments.get("scope", "focus_areas")).strip().lower()
        if scope not in ("focus_areas", "any_topic"):
            return f"Escopo invalido: {scope}. Use 'focus_areas' ou 'any_topic'."
        cfg = get_db().set_study_config(scope=scope)
        label = (
            f"areas de foco ({', '.join(cfg['areas'])})"
            if cfg["scope"] == "focus_areas"
            else "qualquer tema interessante (aberto)"
        )
        return f"Configuracao de estudos atualizada para: {label}."

    if name == "create_skill_plan":
        topic = str(arguments.get("topic", "")).strip()
        raw_subs = arguments.get("subskills") or []
        subskills = [str(s).strip() for s in raw_subs if str(s).strip()]
        if not topic or not subskills:
            return "Informe 'topic' e uma lista de 4 a 6 'subskills'."
        active_study = session_state.get("active_study") or {}
        study_id = active_study.get("id")
        plan = get_db().upsert_skill_plan(topic, subskills, study_id=study_id)
        session_state["active_skill_topic"] = plan["topic"]
        subs_summary = ", ".join(f"{s['subskill']}={s['level']}/5" for s in plan["subskills"])
        return f"Plano socratico salvo para '{plan['topic']}' ({plan['overall_pct']}%): {subs_summary}."

    if name == "update_skill_level":
        topic = str(arguments.get("topic") or session_state.get("active_skill_topic") or "").strip()
        subskill = str(arguments.get("subskill", "")).strip()
        if not topic or not subskill:
            return "Informe 'topic' e 'subskill' para atualizar o nivel."
        try:
            level = int(arguments.get("level", 0))
        except (TypeError, ValueError):
            level = 0
        misconception = str(arguments.get("misconception", "")).strip()
        active_study = session_state.get("active_study") or {}
        updated = get_db().update_skill_level(
            topic,
            subskill,
            level,
            misconception=misconception or None,
            check_passed=(not misconception),
            study_id=active_study.get("id"),
        )
        session_state["active_skill_topic"] = updated["topic"]
        return (
            f"Nivel atualizado em '{updated['topic']}': {subskill} -> {max(0, min(5, level))}/5. "
            f"Progresso geral: {updated['overall_pct']}%. "
            f"Proximo foco sugerido: {updated.get('current_focus') or 'revisao final'}. "
            f"Revisao espacada sugerida: {updated.get('due_review') or 'nenhuma ainda'}."
        )

    if name == "get_skill_map":
        topic = str(arguments.get("topic") or session_state.get("active_skill_topic") or "").strip()
        maps = get_db().get_skill_maps(topic=topic or None)
        if not maps:
            return "Ainda nao existe nenhum mapa socratico salvo no SQLite."
        lines = []
        for m in maps[:3]:
            subs = ", ".join(f"{s['subskill']}={s['level']}/5" for s in m["subskills"])
            lines.append(
                f"Tema '{m['topic']}' ({m['overall_pct']}% | foco={m.get('current_focus')} | revisao={m.get('due_review')}): {subs}"
            )
        return "\n".join(lines)

    return f"Tool desconhecida: {name}"
