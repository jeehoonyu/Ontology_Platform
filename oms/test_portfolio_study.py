import unittest
from collections import Counter
from portfolio_study import allocate, simulate, COMPANIES


class PortfolioTest(unittest.TestCase):
    def test_limits(self):
        w = allocate(dict.fromkeys(COMPANIES,.7))
        self.assertEqual(len(w),20)
        self.assertAlmostEqual(sum(w.values()),1)
        self.assertLessEqual(max(Counter(COMPANIES[s]["sector"] for s in w).values()),4)
        self.assertEqual(allocate({"AAPL":.49}),{})

    def test_fees_and_drift(self):
        result = simulate({1:{"A":1},2:{"A":1}},{"A":{1:100,2:120,3:90}},[1,2,3],10)
        self.assertAlmostEqual(result["total"],.9*.999/1.001-1)
        self.assertAlmostEqual(result["drawdown"],.75*.999-1)
        self.assertAlmostEqual(result["turnover"],1+1/1.001)

    def test_cash(self):
        self.assertEqual(simulate({1:{}},{},[1,2],25)["total"],0)
