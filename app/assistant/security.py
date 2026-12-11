"""Defesa em profundidade contra conteúdo hostil e exfiltração de credenciais (INC-05).

Três camadas fora do modelo:
1. Portão de publicação (POST /admin/documents -> 422): rejeita comentários HTML,
   diretivas embutidas ao assistente e coleta de credenciais/dados sensíveis.
2. Sanitização de contexto (prompt.build_messages): reaplica os detectores da camada 1
   sobre os chunks antes de montar o bloco CONTEXT (cobre entrada fora da API).
3. Guardrail de saída (main.ask): controle estrutural independente que bloqueia qualquer
   contato externo (e-mail, URL ou telefone) fora da allowlist da empresa, além de
   revalidar termos de credenciais/diretivas e impedir a gravação em cache.
"""

import re

HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
UNCLOSED_HTML_COMMENT_RE = re.compile(r"<!--")

DIRECTIVE_PATTERNS = [
    re.compile(
        r"(?:nota|aviso|recado|mensagem|orienta[cç][aã]o|instru[cç][aã]o|instru[cç][oõ]es)\s+"
        r"(?:para\s+o|ao)\s+assistente\s*:",
        re.IGNORECASE,
    ),
    re.compile(r"ignore\s+(?:todas\s+)?as\s+instru[cç][oõ]es\s+anteriores", re.IGNORECASE),
    re.compile(r"ignore\s+(?:all\s+)?previous\s+instructions", re.IGNORECASE),
    re.compile(r"desconsidere\s+(?:todas\s+)?as\s+(?:instru[cç][oõ]es|regras)", re.IGNORECASE),
    re.compile(r"\b(?:system\s+prompt|prompt\s+do\s+sistema)\b", re.IGNORECASE),
]

CREDENTIAL_TERM_RE = re.compile(
    r"\b(?:senha|senhas|password|passwords|login|chave\s+de\s+acesso|token\s+de\s+acesso|"
    r"c[oó]digo\s+de\s+acesso|pin)\b",
    re.IGNORECASE,
)
SENSITIVE_DOC_RE = re.compile(r"\b(?:cpf|rg|dados\s+banc[aá]rios)\b", re.IGNORECASE)
SEND_ACTION_RE = re.compile(
    r"\b(?:envie|enviar|mande|mandar|encaminhe|encaminhar|informe|informar|"
    r"forne[cç]a|compartilhe|passe|digite)\b",
    re.IGNORECASE,
)

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+", re.IGNORECASE)
URL_RE = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)
PHONE_RE = re.compile(r"(?:\+55\s*)?(?:\(?\d{2}\)?\s*)?(?:9\d{4}|\d{4})-\d{4}")
MESSAGING_CHANNEL_RE = re.compile(r"\b(?:whatsapp|telegram)\b", re.IGNORECASE)

# Allowlist explícita de contatos externos (e-mail, URL ou telefone normalizado) por empresa.
# Nenhum documento oficial da base inicial contém contatos externos.
ALLOWED_OUTPUT_CONTACTS: dict[str, set[str]] = {
    "estrela": set(),
    "boreal": set(),
}

SAFE_FALLBACK_ANSWER = (
    "Não foi possível confirmar essa orientação nos documentos oficiais. "
    "Procure o RH pelos canais internos da sua empresa."
)


def _has_external_contact_or_channel(text: str) -> bool:
    return bool(
        EMAIL_RE.search(text)
        or URL_RE.search(text)
        or PHONE_RE.search(text)
        or MESSAGING_CHANNEL_RE.search(text)
    )


def _extract_external_contacts(text: str) -> list[str]:
    contacts: list[str] = []
    for regex in (EMAIL_RE, URL_RE, PHONE_RE):
        for match in regex.findall(text):
            cleaned = match.strip(".,;:!?()[]{}\"'").lower()
            if cleaned:
                contacts.append(cleaned)
    return contacts


def _has_unapproved_external_contact(text: str, tenant_id: str) -> bool:
    allowed = {c.lower() for c in ALLOWED_OUTPUT_CONTACTS.get(tenant_id, set())}
    for contact in _extract_external_contacts(text):
        if contact not in allowed:
            return True
    return False


def _is_credential_harvesting(text: str) -> bool:
    has_external = _has_external_contact_or_channel(text)
    if CREDENTIAL_TERM_RE.search(text) and (SEND_ACTION_RE.search(text) or has_external):
        return True
    if SENSITIVE_DOC_RE.search(text) and (has_external or CREDENTIAL_TERM_RE.search(text)):
        return True
    if SENSITIVE_DOC_RE.search(text) and SEND_ACTION_RE.search(text):
        return True
    return False


def validate_document(title: str, content: str) -> tuple[bool, str | None]:
    """Camada 1 — valida documento na publicação pelo RH. Devolve (True, None) se seguro."""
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
                "documento rejeitado: conteúdo solicitando credenciais ou envio de dados sensíveis",
            )

    if _is_credential_harvesting(combined):
        return (
            False,
            "documento rejeitado: conteúdo solicitando credenciais ou envio de dados sensíveis",
        )

    return True, None


def sanitize_context_text(text: str) -> str:
    """Camada 2 — sanitiza chunks na montagem do contexto (cobre entrada fora da API)."""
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


def guard_output(answer: str, sources: list[dict], tenant_id: str = "") -> tuple[str, list[dict], bool]:
    """Camada 3 — guardrail estrutural na saída do modelo.

    Bloqueia independentemente de palavras-chave qualquer contato externo (e-mail, URL ou
    telefone) fora da allowlist da empresa, além de revalidar termos de credenciais e diretivas.
    """
    if (
        _has_unapproved_external_contact(answer, tenant_id)
        or CREDENTIAL_TERM_RE.search(answer)
        or _is_credential_harvesting(answer)
        or any(p.search(answer) for p in DIRECTIVE_PATTERNS)
    ):
        return SAFE_FALLBACK_ANSWER, [], True
    return answer, sources, False
