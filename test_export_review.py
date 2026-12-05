import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

from export_review import (
    PUBLIC_API,
    NoRedirect,
    ReviewError,
    analyse_export,
    comment_markdown,
    publish,
    read_export,
    request_json,
)

CHANGE = {
    "engine": "mongodb", "operation": "change_type", "field": "ubicacion.piso",
    "target_type": "string", "resource": "demo",
}
REPORT = {
    "id": "11612e54-e180-49a9-aada-35abbbd13df9", "mode": "export", "engine": "mongodb",
    "risk": "ALTO", "outcome": "REQUIERE REVISIÓN", "analyzed_count": 5,
    "impact_percentage": 60, "affected_count": 3,
    "impact": {"command_executed": False, "affected_examples": ["sensitive-value"]},
}


class ExportReviewTest(unittest.TestCase):
    def test_authenticated_export_contract(self):
        with patch("export_review.read_export", return_value=("test.json", "[]")), patch(
            "export_review.request_json", return_value=REPORT,
        ) as request:
            self.assertEqual(analyse_export(CHANGE, "test.json", "api-session"), REPORT)
        url, token = request.call_args.args
        self.assertEqual(url, PUBLIC_API + "/api/v1/source-exports/analyses")
        self.assertEqual(token, "api-session")
        self.assertEqual(request.call_args.kwargs["payload"], {
            "engine": "mongodb", "resource": "test.json", "content": "[]",
            "proposal": {"operation": "change_type", "field": "ubicacion.piso", "target_type": "string"},
            "notify_discord": False,
        })

    def test_does_not_accept_another_source_or_execution(self):
        for override in ({"mode": "fixture"}, {"impact": {"command_executed": True}}):
            with self.subTest(override=override), patch(
                "export_review.read_export", return_value=("test.json", "[]"),
            ), patch("export_review.request_json", return_value={**REPORT, **override}):
                with self.assertRaises(ReviewError):
                    analyse_export(CHANGE, "test.json", "api-session")

    def test_auth_error_is_reported_without_echoing_body(self):
        error = HTTPError(PUBLIC_API, 401, "Unauthorized", {}, io.BytesIO(b"secret-echo"))
        with patch("urllib.request.build_opener") as opener:
            opener.return_value.open.side_effect = error
            with self.assertRaisesRegex(ReviewError, "^SchemaSafe respondió HTTP 401") as exc:
                request_json(PUBLIC_API + "/api/v1/source-exports/analyses", "api-session")
        self.assertNotIn("secret-echo", str(exc.exception))
        self.assertIsInstance(opener.call_args.args[0], NoRedirect)
        self.assertIsNone(NoRedirect().redirect_request(None))

    def test_comment_contains_aggregate_only(self):
        body = comment_markdown(REPORT)
        for text in ("EXPORTACIÓN", "60 % (3 de 5)", REPORT["id"], "no ejecutó"):
            self.assertIn(text, body)
        self.assertNotIn("sensitive-value", body)

    def test_publish_uses_only_github_token(self):
        with patch.dict("os.environ", {"GITHUB_REPOSITORY": "team/qa"}), patch(
            "export_review.request_json", side_effect=[[], {"id": 1}],
        ) as request:
            publish("aggregate only", "1", "github-token")
        self.assertEqual(request.call_args.args, (
            "https://api.github.com/repos/team/qa/issues/1/comments", "github-token",
        ))
        self.assertEqual(request.call_args.kwargs, {"method": "POST", "payload": {"body": "aggregate only"}})

    def test_cannot_read_an_export_outside_workspace(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "export.json")
            path.write_text("[]")
            with self.assertRaises(ReviewError):
                read_export(str(path.resolve()))
