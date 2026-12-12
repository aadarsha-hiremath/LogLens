import unittest
from dataclasses import replace
from datetime import datetime

from loglens.investigation import Investigation
from loglens.model import Context, Mode, Reason, View
from loglens.sample import REQUEST, TRACE, checkout


class FixtureStateTests(unittest.TestCase):
    def setUp(self):
        self.sample = checkout()
        self.state = Investigation(self.sample.incident)
        self.symptom = next(e for e in self.sample.incident.events if "gateway timeout" in e.message)

    def test_order_and_stable_identity(self):
        self.assertEqual((self.state.count(False), self.state.count(True)), (18, 2))
        timed = self.state.page(False, 0)
        self.assertEqual([r.event.utc for r in timed], sorted(r.event.utc for r in timed))
        all_rows = timed + self.state.page(True, 0)
        self.assertEqual(len({r.event.key for r in all_rows}), 20)
        reversed_state = Investigation(replace(self.sample.incident, events=self.sample.incident.events[::-1]))
        self.assertEqual(reversed_state.page(False, 0), timed)

    def test_fixture_spans_use_actual_sample_bytes(self):
        self.assertEqual(self.symptom.key.byte_start, 777)
        self.assertEqual(self.symptom.byte_length, 228)
        for event in self.sample.incident.events:
            self.assertEqual(len(self.sample.original(event).encode()), event.byte_length)
            self.assertIn(event.message, self.sample.original(event))

    def test_find_labels_keep_serialized_reason(self):
        view = self.state.view
        self.assertEqual(self.state.reason_text(self.state.result(self.symptom.key)), "All messages")
        self.state.apply(replace(view, sources=frozenset({"payments"})))
        self.assertEqual(self.state.reason_text(self.state.result(self.symptom.key)), "Within filters")
        self.state.apply(replace(view, literal="gateway timeout"))
        result = self.state.result(self.symptom.key)
        self.assertEqual(self.state.reason_text(result), "Find match")
        self.assertEqual(tuple(map(str, result.reasons)), ("find_match",))
        self.state.apply(replace(view, literal="Gateway timeout"))
        self.assertEqual(self.state.count(False), 0)

    def test_trace_pivot_has_unplaced_match(self):
        self.state.apply(self.state.pivot(Mode.TRACE, self.symptom))
        self.assertEqual(self.state.view.identifier, TRACE)
        self.assertEqual(self.state.count(True), 1)
        self.assertTrue(all(r.reasons == (Reason.TRACE,) for r in self.state.page(False, 0)))

    def test_request_namespace_and_inclusive_bounds(self):
        view = self.state.pivot(Mode.REQUEST, self.symptom)
        self.assertEqual(view.identifier, REQUEST)
        self.assertEqual(view.namespace, "checkout")
        self.state.apply(view)
        self.assertNotIn("worker", {r.event.key.alias for r in self.state.page(False, 0)})
        start = datetime.fromisoformat("2026-01-18T10:10:13.118Z")
        end = datetime.fromisoformat("2026-01-18T10:10:13.122Z")
        self.state.apply(replace(view, start=start, end=end))
        self.assertEqual([r.event.utc for r in self.state.page(False, 0)], [start, end])
        self.assertEqual(self.state.count(True), 0)

    def test_invalid_request_bounds_leave_view_and_evidence(self):
        self.state.select(self.symptom.key, True)
        with self.assertRaisesRegex(ValueError, "namespace"):
            self.state.apply(View(mode=Mode.REQUEST, identifier=REQUEST))
        self.assertEqual(self.state.view, View())
        self.assertTrue(self.state.includes(self.symptom.key))

    def test_scope_prunes_anchor_and_keeps_eligible_evidence(self):
        view = self.state.pivot(Mode.TRACE, self.symptom)
        self.state.apply(replace(view, context=Context(self.symptom.key, 1, 2)))
        gateway = next(r.event for r in self.state.page(False, 0) if r.event.utc and r.event.utc.microsecond == 122000)
        self.state.select(gateway.key, True)
        self.state.select(self.symptom.key, True)
        self.assertEqual(self.state.result(self.symptom.key).reasons, (Reason.TRACE,))
        self.assertEqual(self.state.apply(replace(self.state.view, start=gateway.utc, end=gateway.utc)), (1, True))
        self.assertIsNone(self.state.view.context)
        self.assertEqual(self.state.selection, (self.state.result(gateway.key),))
        self.assertEqual(self.state.selection[0].reasons, (Reason.TRACE,))

    def test_source_filter_keeps_active_pivot(self):
        view = self.state.pivot(Mode.REQUEST, self.symptom)
        self.state.apply(replace(view, sources=frozenset({"payments"})))
        self.assertEqual(self.state.view.mode, Mode.REQUEST)
        self.assertTrue(all(r.event.key.alias == "payments" for r in self.state.page(False, 0)))


if __name__ == "__main__":
    unittest.main()
