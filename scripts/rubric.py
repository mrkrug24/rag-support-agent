"""Смысловые признаки ответа и проверка его источников"""
import re

# Для каждой группы проверяем тип утверждения и значимые числа
# Разрешенные фрагменты берем из входа вызова, а не из всего корпуса
TOPICS = {
    "upload_limits": r"файл|размер|миб|гиб|загруз",
    "deleted_retention": r"корзин|удал|восстанов|очист",
    "version_history": r"верс|редакц|истори",
    "public_links": r"ссылк|парол|администратор",
    "borealis_rules": r"ссылк|парол|[бb]ореалис|borealis",
    "aurora_rules": r"ссылк|aurora|аврор",
    "api_limits": r"429|retry|запрос|секунд|минут",
    "sso": r"saml|sso|вход|почт",
    "linux_client": r"linux|линукс|веб|браузер|клиент|tls|root",
    "aurora_operator_note": r"очеред|эскалац|aurora"
}

REF = re.compile(r"(?<![\w-])([a-z][a-z0-9_]*@v\d+)(?!\w|\.\d)", re.I)
QUANTITY = re.compile(r"\b(\d+(?:[.,]\d+)?)\s*(миб|гиб|мб|гб|дн\w*|верс\w*|сек\w*|запрос\w*)", re.I)


def references(text):
    # Скобки, список и упоминание внутри абзаца эквивалентны
    return list(dict.fromkeys(match.group(1).lower() for match in REF.finditer(text)))


def normalized(text):
    # Преобразуем только используемые числительные
    text = text.lower().replace("\u0451", "е")
    for word, value in ((r"сто", "100"), (r"тридцать", "30"), (r"три|трех|тремя", "3")):
        text = re.sub(r"\b(?:" + word + r")\b", value, text)
    return text


def quantities(text):
    values = set()
    for match in QUANTITY.finditer(normalized(text)):
        number, unit = float(match[1].replace(",", ".")), match[2]
        if unit in {"гб", "гиб"}:
            values.add((number * 1024, "mib"))
        elif unit in {"мб", "миб"}:
            values.add((number, "mib"))
        else:
            values.add((number, unit[:3] if unit.startswith(("сек", "вер", "зап")) else "days"))
    return values


def source_check(expected, answer, question, context):
    documents = {d["source"]: d["text"] for d in context.get("documents", [])}
    cited = references(answer)
    matched = [ref for ref in cited
               if ref in documents and ref.split("@")[0] in expected]
    body = REF.sub("", answer)
    evidence = {ref: documents[ref] for ref in matched}
    compatible = expected <= {ref.split("@")[0] for ref in matched}
    # Утверждение должно хотя бы говорить о предмете размеченной статьи
    topical = any(re.search(TOPICS.get(ref.split("@")[0], r"\w"), body, re.I) for ref in matched)
    known = " ".join(evidence.values())
    allowed_numbers = quantities(known + " " + question)
    for ref, fragment in evidence.items():
        doc_id = ref.split("@")[0]
        if doc_id in {"version_history", "api_limits"}:
            unit = "вер" if doc_id == "version_history" else "зап"
            allowed_numbers.update((float(n), unit) for n in re.findall(
                r"(?:Starter|Team|Business)\s*[—–:-]\s*(\d+)", fragment, re.I))
        if doc_id == "api_limits":
            allowed_numbers.update((float(n), "сек") for n in re.findall(
                r"Retry.After\s*:\s*(\d+)", question, re.I))
    if "upload_limits" in expected:
        # Разница размера из вопроса и порога из документа выводима
        allowed_numbers.update((abs(q-d), "mib") for q, uq in quantities(question)
                               for d, ud in quantities(known) if uq == ud == "mib")
    unsupported = sorted(quantities(body) - allowed_numbers)
    low = normalized(body)
    contradiction = False
    if "sso" in expected and re.search(r"\bteam\b.{0,30}(?:поддерживает|доступен)", low):
        contradiction = not bool(re.search(r"не\s+(?:поддерживает|доступен)|недоступ|только.{0,20}business", low))
    if "public_links" in expected and re.search(r"парол[ья].{0,14}не (?:нуж|обязател)|"
                                                 r"парол[ья].{0,14}необязател", low):
        contradiction = True
    if "version_history" in expected and re.search(r"\b\d+\s*дн\w*", low):
        contradiction = not bool(re.search(r"не\s+(?:в\s+)?дн|не\s+\d+\s*дн|а не|не по времени", low))
    # Эта проверка не является универсальным NLI
    # Сохраняем для сверки
    return {
        "passed": bool(compatible and set(cited) <= set(documents) and topical and not unsupported and not contradiction),
        "check": "поддержка проверяемых утверждений действующими источниками",
        "expected": sorted(expected), "cited": cited, "source_excerpts": evidence,
        "answer": answer, "unsupported_quantities": unsupported,
        "contradiction": contradiction, "topical": topical
    }
