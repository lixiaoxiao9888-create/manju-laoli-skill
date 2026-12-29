import importlib.util
import unittest
from pathlib import Path

SCRIPT = Path(__file__).parents[1] / "scripts" / "trace_audit.py"
SPEC = importlib.util.spec_from_file_location("trace_audit", SCRIPT)
trace_audit = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(trace_audit)


class TraceAuditTests(unittest.TestCase):
    def test_complete_dialogue_mapping(self):
        script = '甲：“守住门。”'
        board = '[镜头1] 甲：“守住门。”'
        feed = '[镜头1] 甲：“守住门。”'
        issues, _ = trace_audit.audit(script, board, feed)
        self.assertFalse(any(code in {"DIALOGUE_NOT_FOUND", "DIALOGUE_POSSIBLE_PARAPHRASE"} for _, code, _ in issues))

    def test_missing_dialogue_is_major(self):
        issues, _ = trace_audit.audit('甲：“守住门。”', '[镜头1] 甲看向门。', '[镜头1] 甲转身。')
        self.assertEqual(2, sum(sev == "MAJOR" and code == "DIALOGUE_NOT_FOUND" for sev, code, _ in issues))

    def test_shot_gap_is_reported(self):
        issues, _ = trace_audit.audit('', '[镜头1] A\n[镜头3] B', '')
        self.assertTrue(any(code == "SHOT_ID_GAPS" for _, code, _ in issues))

    def test_state_transition_is_review_candidate(self):
        issues, _ = trace_audit.audit('', '[镜头1] 甲把钥匙递给乙。', '')
        self.assertTrue(any(code == "STATE_CHANGE_REVIEW" for _, code, _ in issues))


if __name__ == "__main__":
    unittest.main()
