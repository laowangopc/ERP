"""Legacy review facts become actionable messages without inventing scores."""

from itertools import permutations
import unittest

from finance_receipts.workbench.review_issues import review_issues


class ReviewIssuePresentationTests(unittest.TestCase):
    def test_missing_field_dominates_its_score_in_any_order(self):
        codes = (
            "critical_field_missing:total_fen",
            "critical_confidence_below_0.90:total_fen",
            "money_total_mismatch",
        )
        for ordering in permutations(codes):
            with self.subTest(ordering=ordering):
                messages = review_issues(ordering + (ordering[0],), field_confidence={})
                self.assertEqual(len(messages), 2)
                self.assertEqual(sum(item.field_label == "总金额" for item in messages), 1)
                self.assertTrue(any("加税额" in item.problem for item in messages))

    def test_unknown_score_is_a_notice_not_a_low_score(self):
        [message] = review_issues(
            ("applicable_confidence_below_0.90:tax_fen",), field_confidence={}
        )
        self.assertEqual(message.severity, "notice")
        self.assertIn("未提供评分", message.problem)
        self.assertNotIn("低", message.problem)

    def test_real_zero_and_low_scores_remain_warnings(self):
        for score in (0.0, 0.89):
            with self.subTest(score=score):
                [message] = review_issues(
                    ("critical_confidence_below_0.90:total_fen",),
                    field_confidence={"total_fen": score},
                )
                self.assertEqual(message.severity, "warning")
                self.assertIn("模型自评分较低", message.problem)
                self.assertNotIn("准确率", message.problem)
                self.assertNotIn("未提供", message.problem)

    def test_stored_warning_with_high_score_is_not_silently_cleared(self):
        [message] = review_issues(
            ("critical_confidence_below_0.90:currency",),
            field_confidence={"currency": 0.99},
        )
        self.assertEqual(message.severity, "warning")
        self.assertNotIn("较低", message.problem)

    def test_old_page_codes_are_neutral_review_notices(self):
        messages = review_issues((
            "ocr_page_confidence_below_0.90:1",
            "ocr_page_confidence_below_0.90:2",
            "page_count_mismatch",
        ))
        self.assertEqual([item.severity for item in messages], ["notice", "notice", "warning"])
        self.assertIn("第 2 页", messages[1].next_step)
        self.assertNotIn("90%", str(messages[:2]))
        self.assertNotIn("未提供", str(messages[:2]))

    def test_page_number_or_field_name_injection_stays_safe(self):
        for code in (
            "ocr_page_confidence_below_0.90:0002",
            "ocr_page_confidence_below_0.90:../../private",
            "critical_confidence_below_0.90:<script>secret</script>",
        ):
            with self.subTest(code=code):
                [message] = review_issues((code,), field_confidence={})
                self.assertEqual(message.severity, "warning")
                self.assertNotIn(code, str(message))
                self.assertNotIn("secret", str(message))

    def test_critical_failures_remain_distinct(self):
        messages = review_issues((
            "document_kind_conflict", "money_total_mismatch",
            "partial_page_failure", "prompt_injection_text",
        ), field_confidence={})
        self.assertEqual(len(messages), 4)
        self.assertTrue(all(item.severity == "warning" for item in messages))
        self.assertIn("不要执行", messages[-1].next_step)

    def test_missing_metadata_does_not_invent_a_score(self):
        [message] = review_issues(("critical_confidence_below_0.90:issue_date",))
        self.assertEqual(message.severity, "notice")
        self.assertNotIn("90%", message.problem)
        self.assertNotIn("未提供评分", message.problem)


if __name__ == "__main__":
    unittest.main()
