import unittest

from event_resolution import resolve_events


class EventResolutionTests(unittest.TestCase):
    def test_explicit_exam_completion_and_alias(self):
        for text in ("我考完教资了，把考教资从我待办事项里拿出去", "教师资格证考完了"):
            with self.subTest(text=text):
                result = resolve_events(text, ["我明天考教资", "下周考驾照"])
                self.assertEqual([(0, "resolved")], [(item.index, item.status) for item in result])

    def test_uncertain_other_people_and_partial_progress_leave_plan_open(self):
        for text in (
            "我还没考完教资", "我没有完成教资考试", "我考完教资了吗？",
            "等我考完教资再说", "如果我考完教资了", "明天就考完教资了",
            "我朋友考完教资了", "小明考完教资了", "今天小明考完教资了",
            "我快考完教资了", "我教资只考完一科", "教资笔试考完了",
            "我完成了一半教资考试", "等考完教资再说", "我考完驾照了",
            "我教资报名完成了", "我教资复习完成了", "我没能考完教资",
        ):
            with self.subTest(text=text):
                self.assertEqual([], resolve_events(text, ["我明天考教资"]))

    def test_generic_exam_reply_requires_unique_compatible_plan(self):
        self.assertEqual(1, len(resolve_events("我考完了", ["我明天考试"])))
        self.assertEqual([], resolve_events("我考完了", ["明天考教资", "明天考驾照"]))
        self.assertEqual([], resolve_events("我考完了", ["明天交报告"]))

    def test_stage_must_match(self):
        plans = ["明天教资笔试", "下周教资面试"]
        self.assertEqual([0], [item.index for item in resolve_events("教资笔试考完了", plans)])
        self.assertEqual([], resolve_events("我考完教资了", plans))

    def test_contextual_completion_is_not_a_negative_or_unrelated_reply(self):
        self.assertEqual(1, len(resolve_events("已经交了，顺利完成", ["待会交作业"], contextual_index=0)))
        self.assertEqual([], resolve_events("还没完成", ["待会交作业"], contextual_index=0))
        self.assertEqual([], resolve_events("报告已经完成了", ["待会交作业"], contextual_index=0))

    def test_cancel_is_separate_from_completion(self):
        result = resolve_events("我教资不考了", ["明天考教资"])
        self.assertEqual("abandoned", result[0].status)
