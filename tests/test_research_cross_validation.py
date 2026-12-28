"""Offline tests for the research-only cross-validation gate."""

import copy
from pathlib import Path
import runpy
import unittest


ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skills/four-agent-cross-validation/current"
CHECK = runpy.run_path(str(SKILL / "scripts/check_research.py"))["check"]


class ResearchCrossValidationTest(unittest.TestCase):
    def setUp(self):
        models = ["gpt-6.2-sol", "gpt-6.3-astra", "claude-opus-5-6", "claude-sonnet-5-6"]
        drafts = []
        for label, model in zip("ABCD", models):
            url = f"https://example.org/{label}"
            drafts.append({
                "label": label,
                "effective_model": model,
                "session_id": f"draft-{label}",
                "status": "completed",
                "body": f"Frozen draft for {label}, describing evidence from {url}",
                "successful_queries": [f"independent search for {label}"],
                "successfully_opened_urls": [url],
                "cited_urls": [url],
            })
        self.packet = {
            "phase": "drafts",
            "common_input": {"question": "Which public candidates fit?", "constraints": ["user-specified scope"]},
            "drafts": drafts,
        }

    def test_moderator_shortlist_or_sources_fail_before_drafting(self):
        self.packet["phase"] = "prepare"
        self.assertEqual(CHECK(self.packet)["status"], "input_checked")
        for field in ("moderator_candidates", "sources", "queries", "moderator_conclusion"):
            with self.subTest(field=field):
                packet = copy.deepcopy(self.packet)
                packet["common_input"][field] = ["Pre-selected answer"]
                with self.assertRaisesRegex(ValueError, "outside the user's question"):
                    CHECK(packet)

    def test_every_draft_requires_success_and_open_evidence(self):
        for index in range(4):
            for field, bad_value in (
                ("status", "failed"),
                ("successful_queries", []),
                ("successful_queries", "self reported"),
                ("successfully_opened_urls", []),
                ("cited_urls", ["https://example.org/not-opened"]),
                ("effective_model", "unverified-model"),
            ):
                with self.subTest(index=index, field=field):
                    packet = copy.deepcopy(self.packet)
                    packet["drafts"][index][field] = bad_value
                    with self.assertRaises(ValueError):
                        CHECK(packet)
            packet = copy.deepcopy(self.packet)
            private_url = "http://127.0.0.1/"
            packet["drafts"][index].update(successfully_opened_urls=[private_url], cited_urls=[private_url])
            with self.assertRaisesRegex(ValueError, "non-web URL"):
                CHECK(packet)

    def test_assessment_binds_all_twelve_directions_to_original_drafts(self):
        draft_result = CHECK(self.packet)
        self.assertEqual(draft_result["status"], "ready_for_peer_review")
        frozen = draft_result["frozen_sha256"]
        reviews = []
        for draft in self.packet["drafts"]:
            label = draft["label"]
            other_drafts = {peer: digest for peer, digest in frozen.items() if peer != label}
            reviews.append({
                "reviewer": label,
                "effective_model": draft["effective_model"],
                "session_id": f"peer-{label}",
                "status": "completed",
                "received_sha256": other_drafts,
                "reviewed": list(other_drafts),
            })
        self.packet.update(phase="assessment", frozen_sha256=frozen, reviews=reviews)
        self.assertEqual(CHECK(self.packet), {"status": "ready_for_synthesis", "directions": 12})
        cases = [
            (lambda packet: packet["drafts"][0].update(body="Modified text"), "changed"),
            (lambda packet: packet["reviews"][0]["reviewed"].pop(), "three assessments"),
            (lambda packet: packet["reviews"][0]["received_sha256"].update(A=frozen["A"]), "three original"),
            (lambda packet: packet["reviews"][0]["received_sha256"].update(B=frozen["C"]), "three original"),
            (lambda packet: packet["reviews"][0].update(session_id="draft-A"), "new sessions"),
            (lambda packet: packet["reviews"][0].update(status="failed"), "did not complete"),
        ]
        for mutate, expected_error in cases:
            with self.subTest(expected_error=expected_error):
                packet = copy.deepcopy(self.packet)
                mutate(packet)
                with self.assertRaisesRegex(ValueError, expected_error):
                    CHECK(packet)

    def test_material_complete_flow_keeps_crosscheck(self):
        instructions = (SKILL / "SKILL.md").read_text(encoding="utf-8")
        self.assertIn("자료 완결형의 두 단계와 독립 조사형의 상대별 검토에는 `crosscheck`", instructions)
        self.assertIn("자료 완결형에는 이 검사기를 적용하지 않는다", instructions)
