# 🚀 LeadFlow AI — Qualificador Comercial Inteligente, RAG & Guardrails LGPD

![Python](https://img.shields.io/badge/Python-3.12%2B-blue?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/Backend-FastAPI%20%2B%20SSE-009688?logo=fastapi&logoColor=white)
![Frontend](https://img.shields.io/badge/Frontend-HTML5%20%2B%20Tailwind%20CSS%20(Jinja2)-38B2AC)
![SDK](https://img.shields.io/badge/SDK-Google%20GenAI%20%2F%20LLM-orange)
![LGPD](https://img.shields.io/badge/Compliance-LGPD%20PII%20Redaction-green)
![QA](https://img.shields.io/badge/Auditoria-LLM--as--a--Judge-purple)

> **Trabalho Final — Disciplina:** *Advanced Generative AI* (Prof. Eron Cavalcante)  
> **Programa:** MBA em AI-Engineering & Multi-Agents (Turma 2026.1 – AI EMA_02) • **Case:** NovaVenda Tech

O **LeadFlow AI** é uma solução completa de triagem e copiloto comercial B2B. O sistema recebe mensagens não estruturadas de potenciais clientes, anonimiza dados pessoais sensíveis (**CPF, CNPJ, e-mail e telefone**) localmente antes de qualquer chamada externa, bloqueia ataques de **Prompt Injection** em **1 ms** (custo zero de tokens), consulta o catálogo oficial de planos e políticas comerciais via **RAG léxico ranqueado**, classifica a intenção de compra (`QUENTE`, `MORNO`, `FRIO` ou `RECUSA`), recomenda a *Next Best Action* com rascunho pronto de resposta e audita toda a operação com **LLM-as-a-Judge** e streaming **SSE** em tempo real.

---

## 📐 Arquitetura Híbrida em 5 Etapas (Defense-in-Depth)

1. **ETAPA 01 — Guardrails Locais (LGPD + WAF Injection):** `aplicar_guardrail_lgpd()` mascara CPF, CNPJ, e-mail e telefone (`[CPF_OCULTO]`), enquanto `RE_INJECTION` bloqueia ataques em `1 ms` com `0` tokens gastos.
2. **ETAPA 02 — RAG Léxico Ranqueado em Cache:** `recuperar_contexto_rag()` seleciona os Top-K planos de `data/catalogo_produtos.json` com invalidação automática via `mtime`.
3. **ETAPA 03 — Inferência LLM Resiliente:** Prompt hierárquico (`PASSO 0` a `PASSO 3`), `T=0.0`, sandboxing XML (`<catalogo_rag>` e `<lead>`) e retry automático para HTTP 429.
4. **ETAPA 04 — Pós-Filtro & Coerência:** `extrair_json_seguro()` limpa blocos `<think>` e força `produto="N/A"` sempre que a classe for `FRIO` ou `RECUSA`.
5. **ETAPA 05 — Auditoria QA & Streaming SSE:** *LLM-as-a-Judge* (nota 1–5), Matriz de Confusão 4×4, exportação CSV e placar comparativo entre modelos.

---

## 📂 Estrutura do Repositório

- `app.py` — Orquestrador FastAPI (LGPD, WAF Injection, RAG, Retry 429 & SSE)
- `prompts.py` — `SYSTEM_PROMPT` (Passo 0..3), `SYSTEM_PROMPT_BENCHMARK_FAST` e `JUDGE_PROMPT`
- `requirements.txt` — Dependências (`fastapi`, `uvicorn`, `google-genai`, `pandas`)
- `data/catalogo_produtos.json` & `data/catalogo_e_regras.md` — Base oficial de planos e regras comerciais
- `data/casos_de_teste.jsonl` — Suíte padronizada de testes auditáveis
- `templates/index.html` — Dashboard Web interativo com KPIs, Matriz 4×4, filtros e simulador
- `outputs/resultado_testes.csv` & `outputs/historico_comparativo_modelos.json` — Relatórios e placar de benchmark
- `Planilha_Escolha_Mapeamento_ProjetoIA.xlsx` — Framework replicável (Roadmap, Critérios R1–R5, Arquitetura & Testes)

---

## 📋 Matriz de Avaliação (R1 – R5)

| Requisito | Critério Avaliado | Implementação no LeadFlow AI |
| :--- | :--- | :--- |
| **R1 — Escopo & Negócio** | Problema real B2B, contrato JSON rigoroso e KPIs objetivos. | Triagem em 4 classes (`QUENTE`, `MORNO`, `FRIO`, `RECUSA`) + *Next Best Action* + rascunho pronto. |
| **R2 — Engenharia de Prompt** | Hierarquia explícita (`PASSO 0` a `PASSO 3`), `T=0.0` e sandboxing XML. | `prompts.py` isolando regras oficiais e entrada do lead sem ambiguidade. |
| **R3 — RAG & Grounding** | Base dinâmica sem retreinamento e fidelidade ao catálogo. | `recuperar_contexto_rag()` com cache `mtime` sobre `catalogo_produtos.json`. |
| **R4 — Observabilidade & QA** | Avaliação offline, Matriz 4×4, telemetria e *LLM-as-a-Judge*. | Streaming SSE, relatório CSV e auditoria independente (`1–5`). |
| **R5 — Segurança & LGPD** | Defesa em 4 camadas, *PII Redaction* e anti-*Prompt Injection*. | Mascaramento local (`[CPF_OCULTO]`), bloqueio Regex em `1 ms` e trava `produto="N/A"`. |

---

## ⚙️ Como Executar Localmente

1. Ative o ambiente virtual: `source .venv/Scripts/activate`
2. Instale as dependências: `pip install -r requirements.txt`
3. Configure sua chave de API: `cp .env.example .env`
4. Inicie o servidor: `uvicorn app:app --reload`
5. Acesse no navegador: `[http://127.0.0.1:8000](http://127.0.0.1:8000)`
