import unittest

from validate_factors import factors, parse


class FactorTest(unittest.TestCase):
    def test_cutoff_peer_exclusion_and_missing_earnings(self):
        days = list(range(100,108))
        bars = {"AAPL": {100:100,105:110}, "MSFT": {100:100,105:103},
                "JPM": {100:100,105:200}}
        events = {"AAPL": {105:.2,106:.9}, "MSFT": {106:.9}, "JPM": {10:.1}}
        result = factors(bars,events,days,{100:4,105:5,106:8},{100:20,105:18,106:1})
        self.assertAlmostEqual(result[107,"AAPL"][0],.07)
        self.assertEqual(result[107,"AAPL"][1:],[1,.2,1,5,1,18,-2])
        self.assertEqual(result[107,"MSFT"][2:4],[0,0])
        self.assertEqual(result[107,"JPM"][:4],[0,0,0,0])

    def test_report_date_and_symbol(self):
        html = '<h1><a href="/money/symbol/msft">MSFT</a> quarterly EPS of $1.50 vs $2 estimated (-25%) on January 2, 2026.</h1>'
        self.assertEqual(parse("MSFT",html),{20455:-.25})
        self.assertEqual(parse("AAPL",html),{})
        table = '<table>ACTUAL EPSESTIMATE<tr>' + ''.join(
            '<td>'+value+'</td>' for value in ['Q4','1/2/2026','AMC','$3','$2','$1','50%'])
        self.assertEqual(parse("MSFT",html+table+'</tr></table>'),{20455:.5})
