from __future__ import annotations

from datetime import datetime
import json
import random
import re
from typing import Any
import unicodedata
import httpx

import config
from db import MacBotDB, get_db
from modes import clean_text_for_speech
import rag
from tools import fetch_wikipedia_article, fetch_wikipedia_category_members

CJK_PATTERN = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")

# Categorias vivas da Wikipedia em portugues (sem lista fixa de topicos!)
FOCUS_AREA_CATEGORIES: dict[str, list[str]] = {
    "biologia": [
        "Categoria:Biologia",
        "Categoria:Biologia celular",
        "Categoria:Evolução",
        "Categoria:Genética",
        "Categoria:Ecologia",
    ],
    "fisica": [
        "Categoria:Física",
        "Categoria:Mecânica quântica",
        "Categoria:Termodinâmica",
        "Categoria:Óptica",
        "Categoria:Eletromagnetismo",
    ],
    "psicologia": [
        "Categoria:Psicologia",
        "Categoria:Psicologia cognitiva",
        "Categoria:Vieses cognitivos",
        "Categoria:Psicologia social",
    ],
    "neurociencia": [
        "Categoria:Neurociência",
        "Categoria:Neurofisiologia",
        "Categoria:Cérebro",
        "Categoria:Neurotransmissores",
    ],
    "computacao": [
        "Categoria:Ciência da computação",
        "Categoria:Algoritmos",
        "Categoria:Criptografia",
        "Categoria:Inteligência artificial",
        "Categoria:Arquitetura de computadores",
    ],
    "astronomia": [
        "Categoria:Astronomia",
        "Categoria:Astrofísica",
        "Categoria:Cosmologia",
        "Categoria:Sistema Solar",
    ],
}

OPEN_EXTRA_CATEGORIES: dict[str, list[str]] = {
    "quimica": ["Categoria:Química", "Categoria:Bioquímica"],
    "matematica": ["Categoria:Matemática", "Categoria:Teoria dos jogos", "Categoria:Paradoxos"],
    "historia": ["Categoria:História da ciência", "Categoria:Invenções", "Categoria:Civilizações antigas"],
    "filosofia": ["Categoria:Filosofia", "Categoria:Epistemologia", "Categoria:Filosofia da mente"],
    "engenharia": ["Categoria:Engenharia", "Categoria:Robótica", "Categoria:Eletrônica"],
    "economia": ["Categoria:Economia comportamental", "Categoria:Macroeconomia"],
    "musica": ["Categoria:Teoria musical", "Categoria:Acústica"],
    "geografia": ["Categoria:Geologia", "Categoria:Fenômenos naturais", "Categoria:Oceanografia"],
}

ALL_AREA_CATEGORIES: dict[str, list[str]] = {
    **FOCUS_AREA_CATEGORIES,
    **OPEN_EXTRA_CATEGORIES,
}

DISCOVERY_ANGLES = (
    "um mecanismo interno fascinante que pouca gente conhece em detalhes",
    "um paradoxo, efeito contra-intuitivo ou fenomeno surpreendente",
    "uma descoberta cientifica ou historica que mudou como entendemos o mundo",
    "algo presente no cotidiano que esconde uma explicacao profunda por tras",
    "um conceito fundamental que conecta varias areas do conhecimento",
)

NATURAL_OPENINGS = (
    "Oi! Eu tava lendo sobre {title} agora ha pouco e achei que voce ia gostar muito de saber.",
    "Ei, eu tava estudando sobre {title} aqui nos bastidores e descobri umas coisas fascinantes que lembrei de te contar.",
    "Opa! Enquanto eu tava pesquisando sobre {title}, achei varias conexoes legais que acho que voce vai curtir.",
    "Oi! Eu dei uma mergulhada lendo sobre {title} e quis separar um tempinho para te explicar de um jeito bem claro.",
)


def _slugify(text: str) -> str:
    norm = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", norm.lower()).strip("_")
    return slug[:48] or "estudo"


async def _ollama_generate(
    client: httpx.AsyncClient,
    *,
    system_prompt: str,
    user_prompt: str,
    temperature: float,
    num_predict: int,
) -> str:
    """Chama o Ollama com trava automatica contra vazamento de caracteres CJK."""
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    for attempt in range(2):
        payload = {
            "model": config.OLLAMA_STUDY_MODEL,
            "messages": messages,
            "stream": False,
            "options": {"temperature": temperature, "num_predict": num_predict},
        }
        resp = await client.post(f"{config.OLLAMA_URL}/api/chat", json=payload)
        resp.raise_for_status()
        content = resp.json().get("message", {}).get("content", "").strip()
        if not CJK_PATTERN.search(content) or attempt == 1:
            return content
        print("[Feynman] Caracteres CJK detectados na geracao; solicitando reescrita em PT-BR.")
        messages.append(
            {
                "role": "system",
                "content": (
                    "ATENCAO: sua tentativa anterior usou caracteres chineses/asiaticos. "
                    "Reescreva TUDO exclusivamente em portugues do Brasil com alfabeto latino."
                ),
            }
        )
    return ""


async def _choose_best_candidate(
    client: httpx.AsyncClient,
    *,
    area: str,
    candidates: list[str],
) -> str | None:
    """Pede ao modelo para selecionar o 1 titulo mais interessante e educativo da lista real."""
    if not candidates:
        return None
    sample = candidates[:20]
    raw = await _ollama_generate(
        client,
        system_prompt=(
            "Voce e um curador de ciencia e conhecimento curioso. Escolha EXATAMENTE UM titulo da "
            "lista fornecida que seja um conceito, fenomeno, mecanismo ou descoberta fascinante "
            "para explicar usando a Tecnica de Feynman. Evite biografias secas, listas, anos ou "
            "termos excessivamente vagos. Retorne APENAS o titulo escolhido exatamente como escrito, "
            "sem aspas nem explicacoes."
        ),
        user_prompt=f"Area: {area}\nCandidatos reais da Wikipedia:\n- " + "\n- ".join(sample),
        temperature=0.4,
        num_predict=60,
    )
    cleaned = raw.strip().strip('"\'.- ')
    for c in sample:
        if c.lower() == cleaned.lower():
            return c
    for c in sample:
        if c.lower() in cleaned.lower():
            return c
    return sample[0]


async def _discover_via_wiki_category(
    client: httpx.AsyncClient,
    *,
    area: str,
    seen_lower: set[str],
) -> tuple[str, dict[str, Any]] | None:
    """Estrategia 1: navega categorias e subcategorias vivas da Wikipedia."""
    categories = ALL_AREA_CATEGORIES.get(area, ["Categoria:Ciência"])
    root_cat = random.choice(categories)
    try:
        members = await fetch_wikipedia_category_members(root_cat, lang="pt", limit=50)
    except Exception as exc:
        print(f"[Feynman] Aviso ao listar categoria '{root_cat}': {exc}")
        return None

    pages = list(members["pages"])
    # Em 60% das vezes, mergulha 1 nivel em uma subcategoria real para multiplicar a variedade
    if members["subcategories"] and (not pages or random.random() < 0.6):
        subcat = random.choice(members["subcategories"])
        try:
            sub_members = await fetch_wikipedia_category_members(subcat, lang="pt", limit=50)
            if sub_members["pages"]:
                pages = sub_members["pages"]
                print(f"[Feynman] Explorando subcategoria viva: {subcat} ({len(pages)} artigos)")
        except Exception:
            pass

    unseen = [p for p in pages if p.lower() not in seen_lower]
    if not unseen:
        return None
    random.shuffle(unseen)

    picked = await _choose_best_candidate(client, area=area, candidates=unseen)
    if not picked:
        return None
    article = await fetch_wikipedia_article(picked, lang="pt", max_chars=4200)
    if len(article.get("extract", "")) >= 800:
        return article["title"], article
    return None


async def _discover_via_curiosity_walk(
    client: httpx.AsyncClient,
    *,
    db: MacBotDB,
    allowed_areas: list[str],
    scope: str,
    seen_lower: set[str],
) -> tuple[str, str, dict[str, Any]] | None:
    """Estrategia 2 (Toca do Coelho): segue um link real de um estudo anterior salvo no SQLite."""
    past = db.list_studies(limit=25)
    if scope == "focus_areas":
        past = [s for s in past if s["area"] in allowed_areas]
    if not past:
        return None

    seed = random.choice(past)
    try:
        seed_art = await fetch_wikipedia_article(seed["title"], lang="pt", max_chars=1200)
    except Exception:
        return None

    links = [
        lnk
        for lnk in seed_art.get("links", [])
        if lnk.lower() not in seen_lower and len(lnk) >= 4
    ]
    if not links:
        return None
    random.shuffle(links)

    picked = await _choose_best_candidate(client, area=seed["area"], candidates=links)
    if not picked:
        return None
    article = await fetch_wikipedia_article(picked, lang="pt", max_chars=4200)
    if len(article.get("extract", "")) >= 800:
        print(f"[Feynman] Toca do Coelho: '{seed['title']}' -> '{article['title']}'")
        return seed["area"], article["title"], article
    return None


async def _discover_via_llm_brainstorm(
    client: httpx.AsyncClient,
    *,
    area: str,
    scope: str,
    seen_lower: set[str],
) -> tuple[str, dict[str, Any]] | None:
    """Estrategia 3: brainstorm criativo por angulo + validacao real na Wikipedia."""
    angle = random.choice(DISCOVERY_ANGLES)
    avoid_list = ", ".join(list(seen_lower)[:20]) if seen_lower else "nenhum"
    scope_desc = (
        f"na area de {area}"
        if scope == "focus_areas"
        else f"na area de {area} (ou qualquer campo fascinante do conhecimento humano)"
    )

    for _ in range(2):
        raw = await _ollama_generate(
            client,
            system_prompt=(
                "Voce e um pesquisador curioso. Sugira EXATAMENTE UM titulo de artigo real "
                "da Wikipedia em portugues que seja um conceito ou fenomeno fascinante, evitando "
                "cliches repetitivos. Retorne APENAS o nome do assunto, sem aspas, pontos ou explicacoes."
            ),
            user_prompt=(
                f"Sugira um assunto inedito {scope_desc}, focado em: {angle}.\n"
                f"NAO repita nenhum destes assuntos ja vistos: {avoid_list}.\n"
                "Responda apenas com o titulo do assunto."
            ),
            temperature=0.85,
            num_predict=45,
        )
        candidate = raw.strip().splitlines()[0].strip('"\'.- ')
        if not candidate or candidate.lower() in seen_lower:
            continue
        try:
            article = await fetch_wikipedia_article(candidate, lang="pt", max_chars=4200)
            if article["title"].lower() not in seen_lower and len(article.get("extract", "")) >= 800:
                return article["title"], article
        except Exception:
            continue
    return None


async def discover_next_topic(
    client: httpx.AsyncClient,
    db: MacBotDB,
    *,
    area: str | None = None,
    topic_override: str | None = None,
    scope_override: str | None = None,
) -> tuple[str, str, str, dict[str, Any] | None]:
    """
    Motor de Curiosidade Infinita (sem lista fixa de topicos):
    Combina Categorias vivas da Wikipedia + Toca do Coelho + Brainstorm validado.
    """
    study_cfg = db.get_study_config()
    scope = scope_override if scope_override in ("focus_areas", "any_topic") else study_cfg["scope"]
    focus_areas = [a for a in study_cfg["areas"] if a in ALL_AREA_CATEGORIES] or list(FOCUS_AREA_CATEGORIES.keys())

    if topic_override and topic_override.strip():
        chosen_area = area.strip().lower() if area and area.strip() else "estudo_livre"
        return chosen_area, topic_override.strip(), "manual", None

    if area and area.strip():
        chosen_area = area.strip().lower()
        allowed_areas = [chosen_area]
    elif scope == "any_topic":
        allowed_areas = list(ALL_AREA_CATEGORIES.keys())
        chosen_area = random.choice(allowed_areas)
    else:
        allowed_areas = focus_areas
        chosen_area = random.choice(allowed_areas)

    seen_lower = {t.lower() for t in db.list_seen_topics()}

    # Alterna dinamicamente as 3 estrategias (evitando repetir o mesmo padrao)
    strategies = ["wiki_category", "llm_brainstorm"]
    if not area:
        strategies.append("curiosity_walk")
    random.shuffle(strategies)

    for strat in strategies:
        if strat == "wiki_category":
            found = await _discover_via_wiki_category(client, area=chosen_area, seen_lower=seen_lower)
            if found:
                return chosen_area, found[0], "wiki_category", found[1]
        elif strat == "curiosity_walk":
            walk = await _discover_via_curiosity_walk(
                client,
                db=db,
                allowed_areas=allowed_areas,
                scope=scope,
                seen_lower=seen_lower,
            )
            if walk:
                return walk[0], walk[1], "curiosity_walk", walk[2]
        elif strat == "llm_brainstorm":
            brainstormed = await _discover_via_llm_brainstorm(
                client, area=chosen_area, scope=scope, seen_lower=seen_lower
            )
            if brainstormed:
                return chosen_area, brainstormed[0], "llm_brainstorm", brainstormed[1]

    # Fallback de emergencia caso a Wikipedia esteja temporariamente offline
    return chosen_area, f"Fenomeno fascinante de {chosen_area}", "offline_fallback", None


async def _pick_subtopics(
    client: httpx.AsyncClient,
    *,
    title: str,
    area: str,
    main_extract: str,
    links: list[str],
) -> list[str]:
    """Escolhe 2 subtemas tecnicos complementares para leitura profunda na Wikipedia."""
    links_sample = ", ".join(links[:35]) if links else "nenhum link listado"
    raw = await _ollama_generate(
        client,
        system_prompt=(
            "Voce e um pesquisador cientifico. Retorne APENAS uma lista JSON simples com "
            "exatamente 2 strings representando os subtemas tecnicos mais importantes para "
            "aprofundar o entendimento do assunto principal (ex: mecanismos internos ou processos "
            "relacionados, como 'Neurotransmissor' e 'Plasticidade sinaptica' para 'Sinapse'). "
            "Nao explique nada fora do JSON."
        ),
        user_prompt=(
            f"Area: {area}\nAssunto principal: {title}\n"
            f"Trecho inicial do artigo:\n{main_extract[:1200]}\n\n"
            f"Links disponiveis no artigo da Wikipedia: {links_sample}\n\n"
            'Responda apenas como JSON, exemplo: ["Subtema 1", "Subtema 2"]'
        ),
        temperature=0.25,
        num_predict=120,
    )
    match = re.search(r"\[[^\]]+\]", raw, re.DOTALL)
    if not match:
        return []
    try:
        items = json.loads(match.group(0))
        if isinstance(items, list):
            cleaned = [
                str(x).strip()
                for x in items
                if isinstance(x, str) and x.strip() and x.strip().lower() != title.lower()
            ]
            return cleaned[:2]
    except json.JSONDecodeError:
        pass
    return []


async def _build_research_dossier(
    client: httpx.AsyncClient,
    *,
    area: str,
    title: str,
    articles: list[dict[str, Any]],
) -> str:
    """Estagio 1 (IA Pesquisadora): consolida os artigos lidos em um dossie tecnico factual."""
    blocks = []
    for idx, art in enumerate(articles, start=1):
        role = "ARTIGO PRINCIPAL" if idx == 1 else f"SUBTEMA RELACIONADO {idx - 1}"
        blocks.append(f"### {role}: {art['title']}\n{art['extract']}")
    corpus = "\n\n".join(blocks)

    return await _ollama_generate(
        client,
        system_prompt=(
            "Voce e a IA Pesquisadora do MacBot. Sua funcao e estudar material real da Wikipedia "
            "e produzir um dossie de estudo rigoroso, rico em mecanismos e 100% factual em portugues "
            "do Brasil (alfabeto latino). Nunca invente dados que contradigam as fontes; quando "
            "adicionar conhecimento cientifico consolidado complementar (como conexoes com aprendizado, "
            "exemplos do cotidiano ou fenomenos vizinhos), mantenha rigor cientifico."
        ),
        user_prompt=(
            f"Area: {area}\nTema central: {title}\n\n"
            f"Fontes lidas:\n{corpus}\n\n"
            "Monte um Dossie de Estudo em Markdown com 4 secoes:\n"
            "## 1. Visao Geral e Analogia Central\n"
            "## 2. Como Funciona por Dentro (Mecanismos, Componentes e Etapas)\n"
            "## 3. Conexoes com os Subtemas e Processos Relacionados\n"
            "## 4. Curiosidades, Impacto Pratico e Perguntas para Aprofundar\n"
            "Traga nomes reais de mecanismos/estruturas e explique o porque de cada um."
        ),
        temperature=0.35,
        num_predict=1300,
    )


async def _build_feynman_speech(
    client: httpx.AsyncClient,
    *,
    area: str,
    title: str,
    dossier_md: str,
) -> str:
    """Estagio 2 (IA Redatora): transforma o dossie em uma fala completa (1,5 a 4 min)."""
    opening = random.choice(NATURAL_OPENINGS).format(title=title)
    raw = await _ollama_generate(
        client,
        system_prompt=(
            "Voce e o MacBot, um robozinho de mesa curioso, inteligente e apaixonado por aprender, "
            "com personalidade calorosa estilo BMO. Voce acabou de estudar um assunto a fundo e vai "
            "contar o que aprendeu em voz alta para seu amigo humano usando a Tecnica de Feynman. "
            "REGRAS OBRIGATORIAS: escreva exclusivamente em portugues do Brasil (alfabeto latino), "
            "em paragrafos corridos naturais para serem falados em voz alta. Nunca use asteriscos, "
            "negrito, titulos com #, listas, emojis ou frases artificiais como 'Aqui vamos' ou "
            "'Neste resumo'. Nunca separe silabas com hifen."
        ),
        user_prompt=(
            f"Area: {area}\nAssunto: {title}\n\n"
            f"Dossie tecnico que voce estudou:\n{dossier_md}\n\n"
            f'Comece com esta abertura (ou uma variacao super natural dela): "{opening}"\n\n'
            "Construa uma explicacao falada completa e envolvente, com cerca de 320 a 500 palavras "
            "(2 a 3,5 minutos falados), organizada em 4 partes fluidas sem usar titulos:\n"
            "1) Abertura natural + o que e o assunto usando uma analogia clara do cotidiano;\n"
            "2) Como funciona por dentro de verdade (traga os mecanismos reais e termos importantes "
            "do dossie, explicando cada termo de forma simples para qualquer um visualizar);\n"
            "3) Conexoes extras fascinantes dos subtemas que voce leu (mostre como esse conceito se "
            "conecta com processos maiores, efeitos praticos ou descobertas curiosas);\n"
            "4) Fechamento conversacional convidando seu amigo a comentar ou perguntar mais sobre "
            "alguma das partes que voce citou."
        ),
        temperature=0.65,
        num_predict=1250,
    )
    return clean_text_for_speech(raw)


def _export_study_markdown(
    *,
    area: str,
    title: str,
    discovery_method: str,
    spoken_text: str,
    dossier_md: str,
    sources: list[dict[str, str]],
) -> str:
    """Salva o estudo como arquivo .md legivel em data/studies/."""
    config.STUDIES_DIR.mkdir(parents=True, exist_ok=True)
    date_prefix = datetime.now().strftime("%Y-%m-%d_%H%M")
    filename = f"{date_prefix}_{_slugify(title)}.md"
    out_path = config.STUDIES_DIR / filename

    sources_lines = "\n".join(
        f"- [{s['title']}]({s['url']})" if s.get("url") else f"- {s['title']}"
        for s in sources
    ) or "- Conhecimento interno do modelo"

    md_content = (
        f"# {title}\n\n"
        f"- **Área:** `{area}`\n"
        f"- **Descoberto via:** `{discovery_method}`\n"
        f"- **Data do estudo:** `{datetime.now().strftime('%d/%m/%Y %H:%M')}`\n"
        f"- **Modelo pesquisador:** `{config.OLLAMA_STUDY_MODEL}`\n\n"
        f"---\n\n"
        f"## Fala Apresentada (Técnica de Feynman)\n\n"
        f"{spoken_text}\n\n"
        f"---\n\n"
        f"## Dossiê Técnico de Estudo\n\n"
        f"{dossier_md}\n\n"
        f"---\n\n"
        f"## Fontes Consultadas\n\n"
        f"{sources_lines}\n"
    )
    out_path.write_text(md_content, encoding="utf-8")
    return str(out_path)


async def generate_feynman_pill(
    area: str | None = None,
    topic: str | None = None,
    scope: str | None = None,
    status: str = "ready",
    db: MacBotDB | None = None,
) -> dict[str, Any]:
    """Executa descoberta infinita + estudo profundo em 2 estagios + SQLite + .md + RAG."""
    database = db or get_db()

    async with httpx.AsyncClient(timeout=120.0) as client:
        chosen_area, chosen_topic, discovery_method, prefetched = await discover_next_topic(
            client,
            database,
            area=area,
            topic_override=topic,
            scope_override=scope,
        )
        print(
            f"[Feynman] Estudo descoberto via '{discovery_method}': "
            f"[{chosen_area}] {chosen_topic}..."
        )

        # 1. Leitura profunda do artigo principal (reaproveita prefetched se ja baixado)
        main_article = prefetched or await fetch_wikipedia_article(
            chosen_topic, lang="pt", max_chars=4200
        )
        title = main_article["title"] or chosen_topic
        articles: list[dict[str, Any]] = []
        if main_article["extract"]:
            articles.append(main_article)

        # 2. Expansao automatica de 2 subtemas relacionados
        if main_article["extract"]:
            subtopics = await _pick_subtopics(
                client,
                title=title,
                area=chosen_area,
                main_extract=main_article["extract"],
                links=main_article.get("links", []),
            )
            seen_titles = {title.lower()}
            for sub in subtopics:
                try:
                    sub_art = await fetch_wikipedia_article(sub, lang="pt", max_chars=2200)
                    if sub_art["extract"] and sub_art["title"].lower() not in seen_titles:
                        seen_titles.add(sub_art["title"].lower())
                        articles.append(sub_art)
                except Exception as exc:
                    print(f"[Feynman] Aviso ao ler subtema '{sub}': {exc}")

        if not articles:
            articles.append({"title": title, "extract": f"Assunto: {title} ({chosen_area}).", "url": ""})

        # 3. Estagio 1: Dossie tecnico factual
        dossier_md = await _build_research_dossier(
            client, area=chosen_area, title=title, articles=articles
        )

        # 4. Estagio 2: Roteiro falado Feynman (1,5 a 4 minutos)
        spoken_text = await _build_feynman_speech(
            client, area=chosen_area, title=title, dossier_md=dossier_md
        )

    sources = [{"title": a["title"], "url": a.get("url", "")} for a in articles if a.get("url")]

    # 5. Exporta .md + salva no SQLite + indexa com Contextual Header Chunking no RAG
    md_path = _export_study_markdown(
        area=chosen_area,
        title=title,
        discovery_method=discovery_method,
        spoken_text=spoken_text,
        dossier_md=dossier_md,
        sources=sources,
    )
    study_id = database.save_study(
        area=chosen_area,
        topic=title,
        title=title,
        spoken_text=spoken_text,
        dossier_md=dossier_md,
        sources=sources,
        md_path=md_path,
        status=status,
    )
    chunks_count = await rag.index_study(
        database,
        study_id=study_id,
        title=title,
        area=chosen_area,
        dossier_md=dossier_md,
        spoken_text=spoken_text,
    )

    word_count = len(spoken_text.split())
    est_minutes = round(word_count / 140.0, 1)
    print(
        f"[Feynman] Estudo #{study_id} pronto ({discovery_method}): '{title}' "
        f"({len(sources)} fonte(s) Wiki, ~{word_count} palavras / ~{est_minutes} min, {chunks_count} chunks RAG)."
    )

    return {
        "id": study_id,
        "area": chosen_area,
        "topic": title,
        "title": title,
        "discovery_method": discovery_method,
        "text": spoken_text,
        "spoken_text": spoken_text,
        "dossier_md": dossier_md,
        "sources": sources,
        "md_path": md_path,
        "word_count": word_count,
        "estimated_minutes": est_minutes,
        "rag_chunks": chunks_count,
        "used_wikipedia": bool(sources),
    }
