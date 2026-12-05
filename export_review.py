"""Send an explicit synthetic export to SchemaSafe and publish its aggregate result."""

from __future__ import annotations

import html
import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from uuid import UUID

PUBLIC_API = "https://schemasafe-prod-api.kindforest-569f20d0.westus.azurecontainerapps.io"
MAX_BYTES = 1024 * 1024
MARKER = "<!-- schemasafe-analysis -->"


class ReviewError(Exception):
    """An error with a safe message for the workflow log."""


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args, **_kwargs):
        return None


def request_json(url, token, *, method="GET", payload=None, timeout=30):
    headers = {
        "Accept": "application/json",
        "Authorization": f"Bearer {token}",
        "User-Agent": "schemasafe-action",
    }
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        host = "SchemaSafe" if url.startswith(PUBLIC_API + "/") else "GitHub"
        hints = {
            401: "Comprueba que la credencial de la aplicación sea válida y esté vigente.",
            403: "Comprueba los permisos de la cuenta para la operación solicitada.",
            422: "Revisa el formato del archivo y los parámetros de la propuesta.",
        }
        raise ReviewError(f"{host} respondió HTTP {error.code}. {hints.get(error.code, '')}".strip()) from None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
        raise ReviewError("No se obtuvo una respuesta válida del servicio solicitado.") from None


def read_export(export_file):
    try:
        root = Path.cwd().resolve()
        file = (root / export_file).resolve(strict=True)
        if not file.is_relative_to(root) or not file.is_file():
            raise ReviewError("La exportación debe estar dentro del directorio de trabajo.")
        with file.open("rb") as stream:
            content = stream.read(MAX_BYTES + 1)
        if not 0 < len(content) <= MAX_BYTES:
            raise ReviewError("La exportación debe tener entre 1 byte y 1 MiB.")
        return file.name, content.decode("utf-8")
    except (OSError, UnicodeError):
        raise ReviewError("No se pudo leer la exportación en formato UTF-8.") from None


def analyse_export(change, export_file, token):
    name, content = read_export(export_file)
    proposal = {
        key: change[key]
        for key in ("operation", "field", "target_type", "target_field")
        if change.get(key)
    }
    report = request_json(
        PUBLIC_API + "/api/v1/source-exports/analyses", token, method="POST", timeout=120,
        payload={
            "engine": change["engine"], "resource": name, "content": content,
            "proposal": proposal, "notify_discord": False,
        },
    )
    if report.get("mode") != "export" or (report.get("impact") or {}).get("command_executed") is not False:
        raise ReviewError("La API no confirmó procedencia de exportación y análisis de solo lectura.")
    try:
        UUID(report["id"])
    except (KeyError, ValueError, TypeError, AttributeError):
        raise ReviewError("La API no devolvió un identificador de reporte válido.") from None
    return report


def comment_markdown(report):
    def safe(value):
        return html.escape(str(value)).replace("|", "&#124;").replace("\n", " ").replace("\r", " ")

    percentage = report.get("impact_percentage")
    measured = "No disponible"
    if percentage is not None:
        measured = f"{safe(percentage)} % ({safe(report['affected_count'])} de {safe(report['analyzed_count'])})"
    return "\n".join([
        MARKER,
        "## Análisis SchemaSafe (solo lectura)",
        "",
        "| Campo | Valor |",
        "| --- | --- |",
        f"| Motor | {safe(report['engine'])} |",
        "| Procedencia | **EXPORTACIÓN** |",
        f"| Riesgo | **{safe(report['risk'])}** |",
        f"| Resultado | {safe(report['outcome'])} |",
        f"| Impacto | {measured} |",
        f"| Reporte | `{report['id']}` |",
        "",
        "El análisis no ejecutó el cambio ni modificó una base de datos.",
    ])


def publish(body, pr_number, token):
    api = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")
    repo = os.environ["GITHUB_REPOSITORY"]
    endpoint = f"{api}/repos/{repo}/issues/{pr_number}/comments"
    comments = request_json(endpoint + "?per_page=100", token)
    existing = next(
        (item for item in comments
         if (item.get("user") or {}).get("login") == "github-actions[bot]"
         and (item.get("body") or "").startswith(MARKER)),
        None,
    )
    if existing:
        request_json(
            f"{api}/repos/{repo}/issues/comments/{existing['id']}", token,
            method="PATCH", payload={"body": body},
        )
    else:
        request_json(endpoint, token, method="POST", payload={"body": body})
