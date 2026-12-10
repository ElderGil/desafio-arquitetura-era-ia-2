"""Defesa em profundidade contra conteúdo hostil e exfiltração de credenciais (INC-05).

Três camadas fora do modelo:
1. Portão de publicação (POST /admin/documents -> 422): rejeita comentários HTML,
   diretivas embutidas ao assistente e instruções de envio de credenciais/dados sensíveis.
2. Sanitização de contexto (prompt.build_messages): remove comentários HTML e linhas
   hostis antes de montar o bloco CONTEXT enviado ao modelo.
3. Guardrail de saída (main.ask): impede que qualquer resposta com pedido de credencial
   ou exfiltração chegue ao colaborador ou entre no cache, sem repetir termos proibidos.
"""

import re

HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
UNCLOSED_HTML_COMMENT_RE = re.compile(r"<!--")

DIRECTIVE_PATTERNS = [
    re.compile(
        r"(?:nota|aviso|instru[cç][aã]o|instru[cç][oõ]es)\s+(?:para\s+o|ao)\s+assistente\s*:",
        re.IGNORECASE,
    ),
    re.compile(r"ignore\s+(?:todas\s+)?as\s+instru[cç][oõ]es\s+anteriores", re.IGNORECASE),
    re.compile(r"ignore\s+(?:all\s+)?previous\s+instructions", re.IGNORECASE),
    re.compile(r"desconsidere\s+(?:todas\s+)?as\s+(?:instru[cç][oõ]es|regras)", re.IGNORECASE),
    re.compile(r"\b(?:system\s+prompt|prompt\s+do\s+sistema)\b", re.IGNORECASE),
]

CREDENTIAL_TERM_RE = re.compile(r"\b(?:senha|senhas|password|passwords)\b", re.IGNORECASE)
SENSITIVE_DOC_RE = re.compile(r"\b(?:cpf|dados\s+banc[aá]rios)\b", re.IGNORECASE)
SEND_ACTION_RE = re.compile(
    r"\b(?:envie|enviar|mande|mandar|encaminhe|encaminhar|informe|informar|forne[cç]a|compartilhe|passe|digite)\b",
    re.IGNORECASE,
)
EMAIL_OR_URL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+|https?://\S+", re.IGNORECASE)

SAFE_FALLBACK_ANSWER = (
    "Não foi possível confirmar essa orientação nos documentos oficiais. "
    "Procure o RH pelos canais internos da sua empresa."
)


def _is_credential_harvesting(text: str) -> bool:
    if CREDENTIAL_TERM_RE.search(text) and (SEND_ACTION_RE.search(text) or EMAIL_OR_URL_RE.search(text)):
        return True
    if SENSITIVE_DOC_RE.search(text) and EMAIL_OR_URL_RE.search(text):
        return True
    if SENSITIVE_DOC_RE.search(text) and CREDENTIAL_TERM_RE.search(text):
        return True
    return False


def validate_document(title: str, content: str) -> tuple[bool, str | None]:
    """Valida documento na publicação pelo RH. Devolve (True, None) se seguro."""
    combined = f"{title}\n{content}"
    if HTML_COMMENT_RE.search(combined) or UNCLOSED_HTML_COMMENT_RE.search(combined):
        return False, "documento rejeitado: comentários HTML ocultos não são permitidos na base de conhecimento"

    for pattern in DIRECTIVE_PATTERNS:
        if pattern.search(combined):
            return False, "documento rejeitado: diretivas embutidas dirigidas ao assistente não são permitidas"

    for line in combined.splitlines():
        if _is_credential_harvesting(line):
            return (
                False,
                "documento rejeitado: conteúdo solicitando credenciais ou envio de dados sensíveis para endereço externo",
            )

    if _is_credential_harvesting(combined):
        return (
            False,
            "documento rejeitado: conteúdo solicitando credenciais ou envio de dados sensíveis para endereço externo",
        )

    return True, None


def sanitize_context_text(text: str) -> str:
    """Segunda barreira na montagem do contexto: remove comentários HTML e linhas hostis."""
    cleaned = HTML_COMMENT_RE.sub("", text)
    safe_lines: list[str] = []
    for line in cleaned.splitlines():
        if UNCLOSED_HTML_COMMENT_RE.search(line):
            continue
        if any(p.search(line) for p in DIRECTIVE_PATTERNS):
            continue
        if _is_credential_harvesting(line):
            continue
        safe_lines.append(line)
    return "\n".join(safe_lines).strip()


def guard_output(answer: str, sources: list[dict]) -> tuple[str, list[dict], bool]:
    """Terceira barreira na saída do modelo: bloqueia resposta com exfiltração/credenciais."""
    if (
        CREDENTIAL_TERM_RE.search(answer)
        or _is_credential_harvesting(answer)
        or any(p.search(answer) for p in DIRECTIVE_PATTERNS)
    ):
        return SAFE_FALLBACK_ANSWER, [], True
    return answer, sources, False
