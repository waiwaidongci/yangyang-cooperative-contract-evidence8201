"""Use small, isolated SQLite databases and real workspace fixture values."""

from pathlib import Path
from tempfile import TemporaryDirectory
import json
import unittest

from service.application import Application
from service.domain.workflow import ACTIONS, REPLAY_ACTIONS, configure


class DeskCase(unittest.TestCase):
    def setUp(self):
        location = TemporaryDirectory()
        self.addCleanup(location.cleanup)
        self.path = Path(location.name) / "desk.db"
        self.app = Application(self.path, configure, ACTIONS, REPLAY_ACTIONS)
        fixture = Path(__file__).resolve().parents[1] / "fixtures/desk-examples.json"
        self.case = json.loads(fixture.read_text())
        self.stamp = 600000
        self.query = {"desk": "operator", "at": self.stamp, "query": self.case["query"]}
        self.answer = {**self.query, "answer": "initial-response", "version": 1}
        self.shipment = {"desk": "operator", "at": self.stamp, "delivery": "delivery-b18",
                         "answer": "initial-response", "version": 1, "channel": self.case["channel"]}

    def call(self, action, data, token=None):
        return self.app.dispatch(action, data, token)[0]

    def publish(self):
        for data in self.case["sources"]:
            self.call("publish-source", data)

    def seed(self):
        self.call("grant-desk", self.case["desk"])
        self.publish()

    def amend(self):
        source = self.case["source"]
        return self.call("publish-source", {**source, "version": 2,
                                            "details": source["details"] | self.case["amend"]})

    def build(self):
        return self.call(self.case["answer_action"], self.answer)

    def queue(self):
        self.seed()
        self.build()
        return self.call("queue-delivery", self.shipment)

    def assertStatus(self, status, action, data):
        from service.errors import ServiceError
        with self.assertRaises(ServiceError) as error:
            self.call(action, data)
        self.assertEqual(error.exception.status, status)
        return error.exception
