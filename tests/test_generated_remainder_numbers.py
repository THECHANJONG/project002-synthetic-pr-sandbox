import unittest
from generated.remainder_numbers import remainder_numbers


class GeneratedRemainderTests(unittest.TestCase):
    def test_cases(self):
        for left, right, expected in [(7, 3, 1), (-7, 3, 2), (0, 3, 0)]:
            with self.subTest(left=left, right=right):
                self.assertEqual(remainder_numbers(left, right), expected)

    def test_zero_divisor(self):
        with self.assertRaises(ZeroDivisionError):
            remainder_numbers(7, 0)
