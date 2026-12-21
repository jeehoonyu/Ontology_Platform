import unittest
from unittest.mock import patch

from fastapi import HTTPException
from app import document_ai as ai


class DocumentTest(unittest.TestCase):
    def setUp(self):
        self.graph = ai.Graph(document={"name":"Report","text":"Orion owns Vega. Vega supplies Mars."},
            entities=[dict(name=n,kind="Company") for n in ("Orion","Vega","Mars")],
            links=[dict(source="Orion",predicate="owns",target="Vega",evidence="Orion owns Vega."),
                   dict(source="Vega",predicate="supplies",target="Mars",evidence="Vega supplies Mars.")])

    def ask(self,q):
        return ai.ask(ai.Question(**self.graph.model_dump(),question=q))

    def test_questions(self):
        self.assertEqual(self.ask("Who supplies Mars?")["rows"][0]["source"],"Vega")
        self.assertEqual(self.ask("Who owns Vega?")["count"],1)
        self.assertEqual(self.ask("How many relationships are there?")["count"],2)
        self.assertEqual(self.ask("Count entities by type")["groups"],{"Company":3})
        self.assertEqual(self.ask("How many companies are mentioned?")["count"],3)
        with self.assertRaises(HTTPException):
            self.ask("Predict prices for these companies")

    def test_direction_and_evidence(self):
        self.graph.links[0].source="Vega"
        self.graph.links[0].target="Orion"
        self.graph.links[1].evidence="Vega supplies Mars. Extra."
        self.assertFalse(ai.ground(self.graph.document,self.graph).links)
        with self.assertRaises(HTTPException):
            ai.reviewed(self.graph)

    def test_unknown_and_duplicate(self):
        self.graph.entities.append(ai.Entity(name="Missing",kind="Company"))
        self.graph.entities.append(self.graph.entities[0])
        self.assertEqual(len(ai.ground(self.graph.document,self.graph).entities),3)
        with self.assertRaises(HTTPException):
            ai.reviewed(self.graph)

    def test_model_fallback(self):
        plan=ai.Plan(operation="list",subject="links",filter_field="target",value="Mars",group_by="predicate")
        with patch.object(ai,"infer",return_value=plan):
            self.assertEqual(self.ask("Who provides goods to Mars?")["count"],1)

    def test_model_failure(self):
        with patch.object(ai.httpx.Client,"post",side_effect=ai.httpx.ConnectError("offline")):
            with self.assertRaises(HTTPException) as context:
                ai.extract(self.graph.document)
            self.assertEqual(context.exception.status_code,503)
