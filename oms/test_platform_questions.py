import unittest
from io import BytesIO
from unittest.mock import patch

from fastapi import HTTPException, UploadFile
from app import platform_questions as pq, document_ai


def edge(a, b, project="default", kind="Company", batch="1"):
    def node(name):
        return dict(id=batch + name, name=name, project=project, kind=kind)

    return dict(
        left=node(a),
        right=node(b),
        id=batch,
        document=batch + ".txt",
        fingerprint=batch,
        predicate="owns",
        evidence=a + " owns " + b,
    )


class QueryTest(unittest.TestCase):
    def test_reverse_path_preserves_evidence_and_direction(self):
        steps = pq.paths([edge("A", "B"), edge("C", "b", batch="2")], "a", "C")
        self.assertEqual([s["inferred"] for s in steps], [False, True])
        self.assertEqual(steps[1]["source"], "C")
        self.assertEqual(steps[1]["evidence"], "C owns b")

    def test_isolation_and_depth(self):
        for other in [edge("B", "C", project="other"), edge("B", "C", kind="Location")]:
            self.assertFalse(pq.paths([edge("A", "B"), other], "A", "C"))
        edges = [edge(str(i), str(i + 1)) for i in range(5)]
        self.assertFalse(pq.paths(edges, "0", "5"))
        self.assertEqual(len(pq.paths(edges, "0", "4")), 4)

    def test_catalog(self):
        for resource in pq.RESOURCES:
            self.assertEqual(pq.interpret("List " + resource).resource, resource)
        self.assertEqual(pq.interpret("Count relationships by type").group, "type")
        with self.assertRaises(HTTPException):
            pq.interpret("path from " + "a" * 130 + " to B")

    def test_denied_before_interpretation(self):
        with (
            patch.object(
                pq.semantic_scope, "assert_project", side_effect=HTTPException(403)
            ),
            patch.object(pq, "infer") as model,
        ):
            with self.assertRaises(HTTPException):
                pq.platform_query(
                    pq.Request(question="anything", project="private"), None, None
                )
            model.assert_not_called()

    def test_reader(self):
        with patch("app.document_ocr.image_text", return_value="Example"):
            result = document_ai.read_document(
                UploadFile(BytesIO(b"fixture"), filename="scan.png")
            )
            self.assertEqual(result["ocrPages"], [1])
        with patch("app.document_ocr.pdf_text", return_value=("Mixed", [2])):
            result = document_ai.read_document(
                UploadFile(BytesIO(b"fixture"), filename="scan.pdf")
            )
            self.assertEqual(result["ocrPages"], [2])
