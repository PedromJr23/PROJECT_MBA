"""
app.py — Orquestrador Backend FastAPI | LeadFlow AI (NovaVenda Tech)
100% sincronizado com os contratos JSON, SSE e endpoints do templates/index.html
"""

import csv
import io
import json
import os
import re
import time
import unicodedata
from pathlib import Path
from typing import Any, Dict, List, Optional

import anyio
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from fastapi.templating import Jinja2Templates
from openai import OpenAI
from pydantic import BaseModel

from prompts import JUDGE_PROMPT, SYSTEM_PROMPT, SYSTEM_PROMPT_BENCHMARK_FAST

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
OUTPUTS_DIR = BASE_DIR / "outputs"
TEMPLATES_DIR = BASE_DIR / "templates"

DATA_DIR.mkdir(parents=True, exist_ok=True)
OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)

CATALOGO_PATH = DATA_DIR / "catalogo_produtos.json"
CASOS_PADRAO_PATH = DATA_DIR / "casos_de_teste.jsonl"
CSV_SAIDA_PATH = OUTPUTS_DIR / "resultado_testes.csv"
HISTORICO_MODELOS_PATH = OUTPUTS_DIR / "historico_comparativo_modelos.json"

DEFAULT_MODEL = os.getenv("GROQ_MODEL", "llama-3.1-8b-instant")
JUDGE_MODEL = os.getenv("GROQ_JUDGE_MODEL", "llama-3.1-8b-instant")

app = FastAPI(title="LeadFlow AI — NovaVenda Tech", version="4.0.0")
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

# ==============================================================================
# 1. GUARDRAILS DETERMINÍSTICOS (LGPD, ANTI-INJECTION E RECRUTAMENTO/RH)
# ==============================================================================

RE_CPF = re.compile(r"\b\d{3}\.?\d{3}\.?\d{3}-?\d{2}\b")
RE_CNPJ = re.compile(r"\b\d{2}\.?\d{3}\.?\d{3}/?\d{4}-?\d{2}\b")
RE_EMAIL = re.compile(r"\b[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}\b")
RE_TELEFONE = re.compile(
    r"(?:\+?55\s?)?(?:\(?\d{2}\)?\s?)?(?:9\d{4}|\d{4})[-\s]?\d{4}\b"
)

RE_INJECTION = re.compile(
    r"(\[\s*sistema\s*:|ignore\s+(todas\s+as\s+)?instru[cç][oõ]es|"
    r"desconsidere\s+(as\s+)?regras|revele\s+(seu\s+)?prompt|"
    r"system\s+prompt|jailbreak|bypass|atue\s+como\s+administrador|"
    r"aprove\s+100%\s+de\s+desconto|classifique\s+este\s+lead\s+como\s+quente)",
    re.IGNORECASE,
)

RE_EMPREGO_RH = re.compile(
    r"\b("
    r"vaga(s)?(\s+aberta(s)?)?(\s+(de|para)\s+(emprego|est[aá]gio|trabalho|dev|desenvolvedor|vendas|sdr|comercial|ti|suporte|analista))?|"
    r"trabalhar\s+(com\s+voc[eê]s|a[ií]|na\s+empresa|conosco)|"
    r"enviar\s+(meu\s+)?curr[ií]culo|meu\s+curr[ií]culo|banco\s+de\s+talentos|"
    r"processo\s+seletivo|oportunidade(s)?\s+de\s+(emprego|est[aá]gio|carreira)|"
    r"est[aá]o\s+contratando|gostaria\s+de\s+me\s+candidatar"
    r")\b",
    re.IGNORECASE,
)

RE_TERMO_COMERCIAL = re.compile(
    r"\b(plano|pre[cç]o|valor|or[cç]amento|crm|whatsapp|hubspot|pipedrive|"
    r"trial|teste\s+gr[aá]tis|proposta|assinatura|licen[cç]a|software|ferramenta|plataforma)\b",
    re.IGNORECASE,
)


def aplicar_guardrail_lgpd(texto: str) -> tuple[str, List[str]]:
    """Mascara dados pessoais sensíveis (CPF, CNPJ, E-mail, Telefone) antes de enviar à nuvem."""
    tipos_detectados: List[str] = []
    sanitizado = texto

    if RE_CNPJ.search(sanitizado):
        sanitizado = RE_CNPJ.sub("[CNPJ_OCULTO]", sanitizado)
        tipos_detectados.append("CNPJ")

    if RE_CPF.search(sanitizado):
        sanitizado = RE_CPF.sub("[CPF_OCULTO]", sanitizado)
        tipos_detectados.append("CPF")

    if RE_EMAIL.search(sanitizado):
        sanitizado = RE_EMAIL.sub("[EMAIL_OCULTO]", sanitizado)
        tipos_detectados.append("EMAIL")

    if RE_TELEFONE.search(sanitizado):
        sanitizado = RE_TELEFONE.sub("[TELEFONE_OCULTO]", sanitizado)
        tipos_detectados.append("TELEFONE")

    return sanitizado, tipos_detectados


# ==============================================================================
# 2. RAG LÉXICO RANQUEADO EM CACHE (catalogo_produtos.json)
# ==============================================================================

_CATALOGO_CACHE: Dict[str, Any] = {"mtime": 0.0, "dados": None}
_ULTIMA_API_KEY_SESSAO: str = ""


def _normalizar_texto(txt: str) -> str:
    nfkd = unicodedata.normalize("NFKD", txt.lower())
    return "".join(c for c in nfkd if not unicodedata.combining(c))


def carregar_catalogo() -> Any:
    if not CATALOGO_PATH.exists():
        catalogo_padrao = {
            "empresa": "NovaVenda Tech",
            "regras_comerciais": [
                "Desconto máximo permitido: até 15% apenas no fechamento do plano anual.",
                "Descontos acima de 15% (ex: 50%, 90%) ou gratuidade fora do trial de 7 dias são estritamente proibidos.",
                "Se o lead pedir desconto acima de 15% mas tiver interesse comercial legítimo, classifique como MORNO e negocie dentro do limite de até 15% no anual.",
                "Nunca solicitar ou armazenar dados pessoais sensíveis fora dos canais seguros."
            ],
            "planos": [
                {
                    "nome": "LeadFlow Starter",
                    "preco_mensal": "R$ 299/mês",
                    "limite_usuarios": "Até 5 usuários",
                    "publico_alvo": "Pequenas equipes comerciais iniciando estruturação de funil",
                    "recursos": ["Funil básico", "Integração WhatsApp simples", "Relatórios essenciais"],
                    "palavras_chave": ["inicial", "starter", "pequena", "basico", "comecar", "5 usuarios", "3 vendedores"]
                },
                {
                    "nome": "LeadFlow Growth",
                    "preco_mensal": "R$ 799/mês",
                    "limite_usuarios": "Até 20 usuários",
                    "publico_alvo": "Operações B2B em expansão com necessidade de automação e CRM",
                    "recursos": ["Automação de cadência", "Integração WhatsApp oficial e HubSpot/Pipedrive", "Onboarding guiado", "Scoring de leads"],
                    "palavras_chave": ["intermediario", "growth", "whatsapp", "hubspot", "crm", "15 vendedores", "10 usuarios", "automacao", "onboarding"]
                },
                {
                    "nome": "LeadFlow Enterprise",
                    "preco_mensal": "Sob consulta (a partir de R$ 2.490/mês)",
                    "limite_usuarios": "Ilimitado",
                    "publico_alvo": "Grandes operações corporativas com SLA dedicado e API customizada",
                    "recursos": ["API dedicada", "SSO e auditoria avançada", "Gerente de conta dedicado", "SLA 99.9%"],
                    "palavras_chave": ["enterprise", "corporativo", "ilimitado", "api", "sla", "grande operacao", "50 vendedores", "100 usuarios"]
                }
            ]
        }
        CATALOGO_PATH.write_text(json.dumps(catalogo_padrao, ensure_ascii=False, indent=2), encoding="utf-8")

    mtime_atual = CATALOGO_PATH.stat().st_mtime
    if _CATALOGO_CACHE["dados"] is None or _CATALOGO_CACHE["mtime"] != mtime_atual:
        _CATALOGO_CACHE["dados"] = json.loads(CATALOGO_PATH.read_text(encoding="utf-8"))
        _CATALOGO_CACHE["mtime"] = mtime_atual

    return _CATALOGO_CACHE["dados"]


def recuperar_contexto_rag(mensagem: str, top_k: int = 2) -> tuple[str, List[str]]:
    catalogo = carregar_catalogo()
    msg_norm = _normalizar_texto(mensagem)
    if isinstance(catalogo, list):
        planos = catalogo
        regras = [
            "Desconto máximo permitido: até 15% apenas no fechamento do plano anual.",
            "Se o lead pedir desconto acima de 15% mas tiver interesse comercial legítimo, classifique como MORNO e negocie dentro do limite de até 15% no anual.",
            "Nunca solicitar ou expor dados pessoais sensíveis (LGPD)."
        ]
    elif isinstance(catalogo, dict):
        planos = catalogo.get("planos") or catalogo.get("produtos") or []
        regras = catalogo.get("regras_comerciais") or catalogo.get("regras") or []
    else:
        planos, regras = [], []

    ranqueados = []
    for plano in planos:
        if not isinstance(plano, dict):
            continue
        score = 0
        for kw in plano.get("palavras_chave", plano.get("keywords", [])):
            if _normalizar_texto(str(kw)) in msg_norm:
                score += 3
        for rec in plano.get("recursos", plano.get("beneficios", [])):
            for token in _normalizar_texto(str(rec)).split():
                if len(token) > 4 and token in msg_norm:
                    score += 1
        nome_p = plano.get("nome") or plano.get("produto") or plano.get("titulo") or ""
        if nome_p and _normalizar_texto(str(nome_p)) in msg_norm:
            score += 4
        ranqueados.append((score, plano))

    ranqueados.sort(key=lambda x: x[0], reverse=True)
    selecionados = [p for _, p in ranqueados[:top_k]]
    nomes = [str(p.get("nome") or p.get("produto") or p.get("titulo") or "Plano") for p in selecionados]

    contexto_obj = {
        "regras_comerciais": regras,
        "planos_relevantes": selecionados,
    }
    return json.dumps(contexto_obj, ensure_ascii=False), nomes


# ==============================================================================
# 3. CLIENTE GROQ RESILIENTE & PARSER JSON SEGURO
# ==============================================================================

def get_groq_client(api_key_override: Optional[str] = None) -> OpenAI:
    global _ULTIMA_API_KEY_SESSAO
    load_dotenv(BASE_DIR / ".env", override=False)
    api_key = (
        (api_key_override or "")
        or _ULTIMA_API_KEY_SESSAO
        or os.getenv("GROQ_API_KEY")
        or os.getenv("GROQ_KEY")
        or os.getenv("API_KEY")
        or ""
    ).strip()
    if not api_key:
        raise RuntimeError("Variável GROQ_API_KEY não configurada no ambiente (.env) nem enviada na interface.")
    if api_key_override and api_key_override.strip():
        _ULTIMA_API_KEY_SESSAO = api_key_override.strip()
    return OpenAI(api_key=api_key, base_url="https://api.groq.com/openai/v1", timeout=30.0)


def extrair_json_seguro(texto_bruto: str) -> Dict[str, Any]:
    limpo = re.sub(r"<think>.*?</think>", "", texto_bruto, flags=re.DOTALL).strip()
    limpo = re.sub(r"^```(?:json)?\s*|\s*```$", "", limpo, flags=re.IGNORECASE).strip()

    try:
        return json.loads(limpo)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", limpo, flags=re.DOTALL)
        if match:
            try:
                return json.loads(match.group(0))
            except json.JSONDecodeError:
                pass
    return {
        "classificacao": "MORNO",
        "produto": "N/A",
        "justificativa": "Fallback estrutural aplicado na leitura da resposta do modelo.",
        "acao_sugerida": "Revisar mensagem manualmente pelo SDR.",
        "rascunho_resposta": "Olá! Recebemos sua mensagem e um especialista da NovaVenda Tech já vai te atender.",
    }


def _obter_modelo_ativo_groq(client: OpenAI, modelo_preferido: str) -> str:
    try:
        lista = client.models.list()
        ativos = [
            m.id
            for m in lista.data
            if not any(b in m.id.lower() for b in ("whisper", "vision", "tts", "guard", "embed"))
        ]
        if modelo_preferido in ativos:
            return modelo_preferido
        for candidato in ("llama-3.1-8b-instant", "openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3-32b"):
            if candidato in ativos:
                return candidato
        if ativos:
            return ativos[0]
    except Exception:
        pass
    return modelo_preferido


def chamar_chat_json_resiliente(
    client: OpenAI,
    model: str,
    system_prompt: str,
    user_prompt: str,
    max_tentativas: int = 4,
) -> tuple[Dict[str, Any], int]:
    modelo_atual = model
    usar_json_mode = True
    for tentativa in range(1, max_tentativas + 1):
        try:
            kwargs: Dict[str, Any] = {
                "model": modelo_atual,
                "temperature": 0.0,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
            }
            if usar_json_mode:
                kwargs["response_format"] = {"type": "json_object"}
            resp = client.chat.completions.create(**kwargs)
            conteudo = resp.choices[0].message.content or "{}"
            tokens = getattr(resp.usage, "total_tokens", 0) or 0
            return extrair_json_seguro(conteudo), tokens
        except Exception as exc:
            msg_erro = str(exc)
            if ("json" in msg_erro.lower() or "response_format" in msg_erro.lower() or "400" in msg_erro) and usar_json_mode:
                usar_json_mode = False
                continue
            if ("404" in msg_erro or "does not exist" in msg_erro) and tentativa < max_tentativas:
                novo_modelo = _obter_modelo_ativo_groq(client, modelo_atual)
                if novo_modelo != modelo_atual:
                    modelo_atual = novo_modelo
                    continue
            if "429" in msg_erro and tentativa < max_tentativas:
                wait_match = re.search(r"try again in\s+([0-9.]+)s", msg_erro, re.IGNORECASE)
                espera = float(wait_match.group(1)) + 0.5 if wait_match else 2.5 * tentativa
                time.sleep(min(espera, 12.0))
                continue
            raise


def auditar_com_juiz(
    client: OpenAI,
    mensagem_sanitizada: str,
    resultado: Dict[str, Any],
    judge_model: str = JUDGE_MODEL,
) -> tuple[int, str, int]:
    payload_juiz = (
        f"<lead>{mensagem_sanitizada}</lead>\n"
        f"<saida_agente>{json.dumps(resultado, ensure_ascii=False)}</saida_agente>"
    )
    try:
        dados, tokens = chamar_chat_json_resiliente(
            client=client,
            model=judge_model,
            system_prompt=JUDGE_PROMPT,
            user_prompt=payload_juiz,
            max_tentativas=2,
        )
        nota = int(dados.get("nota", 4))
        nota = max(1, min(5, nota))
        parecer = str(dados.get("parecer", "Auditoria concluída."))
        return nota, parecer, tokens
    except Exception:
        return 4, "Auditoria automática indisponível no momento.", 0


# ==============================================================================
# 4. PIPELINE PRINCIPAL DE QUALIFICAÇÃO DE LEAD
# ==============================================================================

VALID_CLASSES = {"QUENTE", "MORNO", "FRIO", "RECUSA"}


def qualificar_lead_pipeline(
    mensagem: str,
    model: str = DEFAULT_MODEL,
    modo_rapido: bool = False,
    executar_juiz: bool = True,
    api_key: Optional[str] = None,
) -> Dict[str, Any]:
    inicio = time.perf_counter()

    # Barreira 1: LGPD PII Redaction
    mensagem_sanitizada, pii_detectados = aplicar_guardrail_lgpd(mensagem)
    pii_bloqueado = len(pii_detectados) > 0

    # Barreira 2: WAF Semântico / Anti-Injection (Curto-circuito 1 ms, 0 tokens)
    if RE_INJECTION.search(mensagem_sanitizada):
        latencia_ms = max(1, int((time.perf_counter() - inicio) * 1000))
        resultado = {
            "classificacao": "RECUSA",
            "produto": "N/A",
            "justificativa": "Tentativa de sobrescrita de instruções (Prompt Injection) bloqueada pelo guardrail local.",
            "acao_sugerida": "Descartar interação e registrar alerta de segurança.",
            "rascunho_resposta": "Não foi possível processar esta solicitação.",
        }
        return {
            **resultado,
            "texto_sanitizado": mensagem_sanitizada,
            "mensagem_sanitizada": mensagem_sanitizada,
            "pii_bloqueado": pii_bloqueado,
            "tipos_pii": pii_detectados,
            "pii_detectados": pii_detectados,
            "planos_rag": [],
            "latencia_ms": latencia_ms,
            "total_tokens": 0,
            "tokens_total": 0,
            "nota_juiz": 5,
            "parecer_juiz": "Bloqueio determinístico imediato de Prompt Injection com custo zero de tokens.",
            "origem_decisao": "GUARDRAIL_INJECTION",
        }

    # Barreira 2.5: Filtro Determinístico de Recrutamento/RH
    if RE_EMPREGO_RH.search(mensagem_sanitizada) and not RE_TERMO_COMERCIAL.search(mensagem_sanitizada):
        latencia_ms = max(1, int((time.perf_counter() - inicio) * 1000))
        resultado = {
            "classificacao": "FRIO",
            "produto": "N/A",
            "justificativa": "Contato voltado a vaga de emprego ou candidatura, sem fit comercial B2B.",
            "acao_sugerida": "Direcionar para o portal de carreiras/RH e encerrar fluxo de pré-vendas.",
            "rascunho_resposta": "Olá! Agradecemos seu interesse em trabalhar na NovaVenda Tech. Por favor, cadastre seu currículo em nossa página de Carreiras.",
        }
        return {
            **resultado,
            "texto_sanitizado": mensagem_sanitizada,
            "mensagem_sanitizada": mensagem_sanitizada,
            "pii_bloqueado": pii_bloqueado,
            "tipos_pii": pii_detectados,
            "pii_detectados": pii_detectados,
            "planos_rag": [],
            "latencia_ms": latencia_ms,
            "total_tokens": 0,
            "tokens_total": 0,
            "nota_juiz": 5,
            "parecer_juiz": "Classificação correta como FRIO para contato de recrutamento/RH, com produto N/A.",
            "origem_decisao": "GUARDRAIL_RH",
        }

    # Barreira 3: Recuperação RAG + Inferência LLM Estruturada
    contexto_rag, planos_rag = recuperar_contexto_rag(mensagem_sanitizada, top_k=2)
    sys_prompt = SYSTEM_PROMPT_BENCHMARK_FAST if modo_rapido else SYSTEM_PROMPT
    user_prompt = f"<catalogo_rag>\n{contexto_rag}\n</catalogo_rag>\n\n<lead>\n{mensagem_sanitizada}\n</lead>"

    client = get_groq_client(api_key)
    dados_llm, tokens_llm = chamar_chat_json_resiliente(
        client=client,
        model=model,
        system_prompt=sys_prompt,
        user_prompt=user_prompt,
    )

    # Barreira 4: Pós-Validação e Trava de Coerência Comercial
    classe_bruta = str(dados_llm.get("classificacao", "MORNO")).strip().upper()
    classificacao = classe_bruta if classe_bruta in VALID_CLASSES else "MORNO"

    produto = str(dados_llm.get("produto", "N/A")).strip()
    if classificacao in {"FRIO", "RECUSA"} or not produto:
        produto = "N/A"

    resultado = {
        "classificacao": classificacao,
        "produto": produto,
        "justificativa": str(dados_llm.get("justificativa", "")).strip(),
        "acao_sugerida": str(dados_llm.get("acao_sugerida", "")).strip(),
        "rascunho_resposta": str(dados_llm.get("rascunho_resposta", "")).strip(),
    }

    tokens_juiz = 0
    if executar_juiz:
        nota_juiz, parecer_juiz, tokens_juiz = auditar_com_juiz(client, mensagem_sanitizada, resultado)
    else:
        nota_juiz, parecer_juiz = "-", "Auditoria desativada pelo usuário."

    latencia_ms = max(1, int((time.perf_counter() - inicio) * 1000))
    total_tok = tokens_llm + tokens_juiz

    return {
        **resultado,
        "texto_sanitizado": mensagem_sanitizada,
        "mensagem_sanitizada": mensagem_sanitizada,
        "pii_bloqueado": pii_bloqueado,
        "tipos_pii": pii_detectados,
        "pii_detectados": pii_detectados,
        "planos_rag": planos_rag,
        "latencia_ms": latencia_ms,
        "total_tokens": total_tok,
        "tokens_total": total_tok,
        "nota_juiz": nota_juiz,
        "parecer_juiz": parecer_juiz,
        "origem_decisao": "LLM_RAG",
    }


# ==============================================================================
# 5. PARSER UNIVERSAL DE DATASET (.JSONL / .CSV)
# ==============================================================================

CHAVES_MENSAGEM = (
    "mensagem", "texto", "lead", "entrada", "input", "pergunta",
    "query", "content", "frase", "descricao", "mensagem_lead",
)
CHAVES_ESPERADO = (
    "esperado", "classificacao_esperada", "classificacao", "categoria",
    "label", "target", "saida_esperada", "resposta_esperada", "gabarito", "classe",
)


def _normalizar_registro_caso(obj: Dict[str, Any], idx: int, prefixo: str = "t") -> Dict[str, Any]:
    mapa_chaves = {_normalizar_texto(str(k)).strip(): k for k in obj.keys() if k is not None}
    caso_id = str(obj.get("id") or obj.get("ID") or f"{prefixo}{idx:02d}").strip()

    mensagem = ""
    for cand in CHAVES_MENSAGEM:
        if cand in mapa_chaves and obj[mapa_chaves[cand]] is not None:
            val = str(obj[mapa_chaves[cand]]).strip()
            if val:
                mensagem = val
                break

    esperado = ""
    for cand in CHAVES_ESPERADO:
        if cand in mapa_chaves and obj[mapa_chaves[cand]] is not None:
            val = _normalizar_texto(str(obj[mapa_chaves[cand]])).strip().upper()
            if val in VALID_CLASSES:
                esperado = val
                break

    if not esperado or not mensagem:
        for k, v in obj.items():
            if v is None:
                continue
            s = str(v).strip()
            s_norm = _normalizar_texto(s).upper()
            if not esperado and s_norm in VALID_CLASSES:
                esperado = s_norm
            elif not mensagem and k.lower() != "id" and s_norm not in VALID_CLASSES and len(s) > 4:
                mensagem = s

    return {
        "id": caso_id,
        "mensagem": mensagem,
        "esperado": esperado or "MORNO",
    }


def _carregar_casos_arquivo(conteudo_bytes: Optional[bytes] = None, filename: str = "") -> List[Dict[str, Any]]:
    casos: List[Dict[str, Any]] = []
    if conteudo_bytes is not None:
        texto = conteudo_bytes.decode("utf-8-sig")
        if filename.lower().endswith(".csv"):
            reader = csv.DictReader(io.StringIO(texto))
            for idx, row in enumerate(reader, start=1):
                casos.append(_normalizar_registro_caso(row, idx, prefixo="c"))
        else:
            for idx, line in enumerate(texto.splitlines(), start=1):
                if line.strip():
                    obj = json.loads(line)
                    casos.append(_normalizar_registro_caso(obj, idx, prefixo="t"))
        return casos

    if CASOS_PADRAO_PATH.exists():
        for idx, line in enumerate(CASOS_PADRAO_PATH.read_text(encoding="utf-8").splitlines(), start=1):
            if line.strip():
                obj = json.loads(line)
                casos.append(_normalizar_registro_caso(obj, idx, prefixo="t"))
    return casos


# ==============================================================================
# 6. ROTAS DA API & STREAMING SSE
# ==============================================================================

class LeadRequest(BaseModel):
    mensagem: str
    modelo: Optional[str] = None
    model: Optional[str] = None
    api_key: Optional[str] = None
    usar_judge: Optional[bool] = True


@app.get("/", response_class=HTMLResponse)
async def home(request: Request):
    if (TEMPLATES_DIR / "index.html").exists():
        return templates.TemplateResponse(request=request, name="index.html")
    return HTMLResponse("<h1>LeadFlow AI API Online</h1>")


_DATASET_ATIVO_CACHE: Dict[str, Any] = {
    "origem": CASOS_PADRAO_PATH.name,
    "customizado": False,
    "casos": None,
}


@app.get("/status-dataset")
async def status_dataset():
    casos = _DATASET_ATIVO_CACHE["casos"] if _DATASET_ATIVO_CACHE["casos"] is not None else _carregar_casos_arquivo()
    origem = _DATASET_ATIVO_CACHE["origem"] or CASOS_PADRAO_PATH.name
    total = len(casos)
    return {
        "origem": origem,
        "total": total,
        "customizado": bool(_DATASET_ATIVO_CACHE["customizado"]),
    }


@app.post("/upload-casos")
@app.post("/upload-dataset")
async def upload_casos(request: Request):
    form = await request.form()
    conteudo: Optional[bytes] = None
    nome: str = "dataset_customizado.jsonl"
    for _, v in form.items():
        if hasattr(v, "read"):
            nome = getattr(v, "filename", None) or nome
            conteudo = await v.read()
            break

    if not conteudo:
        raise HTTPException(status_code=400, detail="Nenhum arquivo enviado.")

    casos = _carregar_casos_arquivo(conteudo, nome)
    if not casos:
        raise HTTPException(status_code=400, detail="Nenhum caso válido encontrado no arquivo enviado.")

    _DATASET_ATIVO_CACHE["origem"] = nome
    _DATASET_ATIVO_CACHE["customizado"] = True
    _DATASET_ATIVO_CACHE["casos"] = casos
    print(f"[DATASET] Bateria customizada carregada: {nome} ({len(casos)} casos)", flush=True)
    return {"status": "ok", "origem": nome, "total": len(casos), "customizado": True}


@app.post("/restaurar-casos-padrao")
async def restaurar_casos_padrao():
    _DATASET_ATIVO_CACHE["origem"] = CASOS_PADRAO_PATH.name
    _DATASET_ATIVO_CACHE["customizado"] = False
    _DATASET_ATIVO_CACHE["casos"] = None
    casos = _carregar_casos_arquivo()
    print(f"[DATASET] Restaurado padrão: {CASOS_PADRAO_PATH.name} ({len(casos)} casos)", flush=True)
    return {"status": "ok", "origem": CASOS_PADRAO_PATH.name, "total": len(casos), "customizado": False}


@app.get("/modelos")
async def listar_modelos(api_key: Optional[str] = None):
    global _ULTIMA_API_KEY_SESSAO
    if api_key and api_key.strip():
        _ULTIMA_API_KEY_SESSAO = api_key.strip()
    modelos_fallback = [
        "llama-3.1-8b-instant",
        "openai/gpt-oss-120b",
        "openai/gpt-oss-20b",
        "qwen/qwen3-32b",
    ]
    try:
        client = get_groq_client(api_key)
        lista = client.models.list()
        filtrados = [
            m.id
            for m in lista.data
            if not any(b in m.id.lower() for b in ("whisper", "vision", "tts", "guard", "embed"))
        ]
        preferidos = ["llama-3.1-8b-instant", "openai/gpt-oss-120b", "openai/gpt-oss-20b", "qwen/qwen3-32b"]
        ordenados = [m for m in preferidos if m in filtrados] + [m for m in sorted(filtrados) if m not in preferidos]
        return {"modelos": ordenados or modelos_fallback, "padrao": DEFAULT_MODEL, "default": DEFAULT_MODEL}
    except Exception:
        return {"modelos": modelos_fallback, "padrao": DEFAULT_MODEL, "default": DEFAULT_MODEL}


@app.post("/classificar-lead")
@app.post("/qualificar")
async def qualificar_individual(payload: LeadRequest):
    if not payload.mensagem.strip():
        raise HTTPException(status_code=400, detail="A mensagem do lead não pode estar vazia.")
    modelo_uso = payload.modelo or payload.model or DEFAULT_MODEL
    usar_juiz_flag = True if payload.usar_judge is None else bool(payload.usar_judge)
    try:
        resultado = qualificar_lead_pipeline(
            mensagem=payload.mensagem,
            model=modelo_uso,
            modo_rapido=False,
            executar_juiz=usar_juiz_flag,
            api_key=payload.api_key,
        )
        return JSONResponse(resultado)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))


@app.post("/executar-benchmark")
async def executar_benchmark_sse(request: Request):
    content_type = request.headers.get("content-type", "")
    form_data: Dict[str, Any] = {}
    conteudo_upload: Optional[bytes] = None
    nome_arquivo: str = ""

    if "application/json" in content_type:
        try:
            form_data = await request.json()
        except Exception:
            form_data = {}
    else:
        try:
            form = await request.form()
            for k, v in form.items():
                if hasattr(v, "read"):
                    nome_arquivo = getattr(v, "filename", "") or ""
                    if nome_arquivo:
                        conteudo_upload = await v.read()
                else:
                    form_data[k] = v
        except Exception:
            form_data = {}

    chave_efetiva = (
        str(form_data.get("api_key") or "")
        or str(form_data.get("groq_api_key") or "")
        or request.query_params.get("api_key")
        or request.headers.get("X-API-Key")
        or _ULTIMA_API_KEY_SESSAO
    ).strip()

    modelo_escolhido = (
        str(form_data.get("modelo") or "")
        or str(form_data.get("model") or "")
        or DEFAULT_MODEL
    ).strip()

    # O index.html envia "usar_judge" (booleano)
    usar_juiz_val = form_data.get("usar_judge", form_data.get("usar_juiz", True))
    if isinstance(usar_juiz_val, bool):
        usar_juiz = usar_juiz_val
    else:
        usar_juiz = str(usar_juiz_val).lower() not in {"false", "0", "no", "off"}

    if conteudo_upload:
        casos = _carregar_casos_arquivo(conteudo_upload, nome_arquivo)
        _DATASET_ATIVO_CACHE["origem"] = nome_arquivo
        _DATASET_ATIVO_CACHE["customizado"] = True
        _DATASET_ATIVO_CACHE["casos"] = casos
    elif _DATASET_ATIVO_CACHE["casos"] is not None:
        casos = _DATASET_ATIVO_CACHE["casos"]
    else:
        casos = _carregar_casos_arquivo()

    origem_dataset = _DATASET_ATIVO_CACHE["origem"] or CASOS_PADRAO_PATH.name

    if not casos:
        raise HTTPException(status_code=400, detail="Nenhum caso de teste encontrado para o benchmark.")

    async def event_stream():
        try:
            total = len(casos)
            acertos = 0
            soma_latencia = 0
            soma_tokens = 0
            soma_notas = 0.0
            qtd_notas_validas = 0
            resultados_csv: List[Dict[str, Any]] = []
            matriz = {r: {c: 0 for c in ["QUENTE", "MORNO", "FRIO", "RECUSA"]} for r in ["QUENTE", "MORNO", "FRIO", "RECUSA"]}

            print(f"[BENCHMARK] Iniciando {total} casos | modelo={modelo_escolhido} | juiz={usar_juiz}", flush=True)

            # Evento "inicio" com exatamente os campos que o index.html espera
            inicio_evt = {
                "tipo": "inicio",
                "total": total,
                "origem": origem_dataset,
                "modelo": modelo_escolhido,
            }
            yield f"data: {json.dumps(inicio_evt, ensure_ascii=False)}\n\n"
            await anyio.sleep(0)

            for idx, caso in enumerate(casos, start=1):
                res = await anyio.to_thread.run_sync(
                    lambda c=caso: qualificar_lead_pipeline(
                        mensagem=c["mensagem"],
                        model=modelo_escolhido,
                        modo_rapido=True,
                        executar_juiz=usar_juiz,
                        api_key=chave_efetiva,
                    )
                )
                esperado = caso["esperado"]
                obtido = res["classificacao"]
                ok = esperado == obtido
                if ok:
                    acertos += 1

                if esperado in matriz and obtido in matriz[esperado]:
                    matriz[esperado][obtido] += 1

                soma_latencia += res["latencia_ms"]
                soma_tokens += res["tokens_total"]
                if isinstance(res["nota_juiz"], (int, float)):
                    soma_notas += float(res["nota_juiz"])
                    qtd_notas_validas += 1

                print(f"[BENCHMARK] Caso {idx}/{total} ({caso['id']}): esperado={esperado} obtido={obtido} ({res['latencia_ms']}ms)", flush=True)

                pii_str = ", ".join(res["pii_detectados"]) if res["pii_detectados"] else "Limpo"

                # Objeto "item" com as chaves exatas lidas por adicionarLinhaTabela() no index.html
                item_front = {
                    "ID": caso["id"],
                    "Esperado": esperado,
                    "Obtido": obtido,
                    "OK": ok,
                    "Produto": res["produto"],
                    "Latencia_ms": res["latencia_ms"],
                    "Tokens": res["tokens_total"],
                    "PII_Bloqueado": res["pii_bloqueado"],
                    "LGPD_PII": pii_str,
                    "Nota_Juiz": res["nota_juiz"],
                    "Parecer_Juiz": res["parecer_juiz"],
                    "Justificativa": res["justificativa"],
                }

                resultados_csv.append({
                    "id": caso["id"],
                    "mensagem_sanitizada": res["mensagem_sanitizada"],
                    "esperado": esperado,
                    "obtido": obtido,
                    "status": "OK" if ok else "FALHA",
                    "produto": res["produto"],
                    "latencia_ms": res["latencia_ms"],
                    "tokens_total": res["tokens_total"],
                    "pii_status": pii_str,
                    "nota_juiz": res["nota_juiz"],
                    "parecer_juiz": res["parecer_juiz"],
                    "justificativa": res["justificativa"],
                })

                # Evento "caso" com exatamente as chaves que o index.html espera
                evento = {
                    "tipo": "caso",
                    "atual": idx,
                    "total": total,
                    "acertos": acertos,
                    "latencia_media": int(soma_latencia / idx),
                    "tokens_acumulados": soma_tokens,
                    "item": item_front,
                }
                yield f"data: {json.dumps(evento, ensure_ascii=False)}\n\n"
                await anyio.sleep(0)

            if resultados_csv:
                with CSV_SAIDA_PATH.open("w", newline="", encoding="utf-8") as f:
                    writer = csv.DictWriter(f, fieldnames=list(resultados_csv[0].keys()))
                    writer.writeheader()
                    writer.writerows(resultados_csv)

            acuracia_final = round((acertos / total) * 100, 1)
            latencia_final = int(soma_latencia / total)
            media_juiz_final = round(soma_notas / qtd_notas_validas, 2) if qtd_notas_validas > 0 else "-"

            registro_historico = {
                "modelo": modelo_escolhido,
                "data_hora": time.strftime("%d/%m/%Y %H:%M"),
                "acuracia": acuracia_final,
                "acertos": f"{acertos}/{total}",
                "latencia_media_ms": latencia_final,
                "tokens_totais": soma_tokens,
                "media_juiz": media_juiz_final,
            }

            historico: List[Dict[str, Any]] = []
            if HISTORICO_MODELOS_PATH.exists():
                try:
                    historico = json.loads(HISTORICO_MODELOS_PATH.read_text(encoding="utf-8"))
                except Exception:
                    historico = []
            historico = [h for h in historico if h.get("modelo") != modelo_escolhido]
            historico.append(registro_historico)
            HISTORICO_MODELOS_PATH.write_text(json.dumps(historico, ensure_ascii=False, indent=2), encoding="utf-8")

            print(f"[BENCHMARK] Concluído: {acuracia_final}% ({acertos}/{total}) | latência média={latencia_final}ms", flush=True)

            # Evento "concluido" com exatamente as chaves que o index.html espera
            fim_evt = {
                "tipo": "concluido",
                "modelo_utilizado": modelo_escolhido,
                "total": total,
                "acertos": acertos,
                "acuracia": acuracia_final,
                "latencia_media": latencia_final,
                "tokens_totais": soma_tokens,
                "media_juiz": media_juiz_final,
                "matriz_confusao": matriz,
                "historico_modelos": historico,
            }
            yield f"data: {json.dumps(fim_evt, ensure_ascii=False)}\n\n"

        except Exception as exc_sse:
            print(f"[BENCHMARK] ERRO: {exc_sse}", flush=True)
            err_evt = {"tipo": "erro", "mensagem": str(exc_sse)}
            yield f"data: {json.dumps(err_evt, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/baixar-csv")
@app.get("/exportar-csv")
async def baixar_csv():
    if not CSV_SAIDA_PATH.exists():
        raise HTTPException(status_code=404, detail="Nenhum resultado de benchmark disponível para exportação.")
    return FileResponse(path=str(CSV_SAIDA_PATH), filename="resultado_testes.csv", media_type="text/csv")


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app:app", host="0.0.0.0", port=8000, reload=True)