import unittest
import numpy as np
import pandas as pd
from backtest import minmax_weights, rebalance, simulate, make_schedule, metrics


class BacktestTests(unittest.TestCase):
    def test_minmax_negative_and_ties(self):
        np.testing.assert_allclose(minmax_weights(pd.Series([-0.5,-0.3,-0.1])), [0,1/3,2/3])
        np.testing.assert_allclose(minmax_weights(pd.Series([.2,.2])), [.5,.5])

    def test_costs_self_financing(self):
        v,c,t = rebalance(np.array([0.,0.]), 100, np.array([1.,0.]), .001)
        self.assertAlmostEqual(v.sum(), 100/1.001)
        self.assertAlmostEqual(v.sum()+c, 100)
        v2,c2,t2 = rebalance(v, 0, np.array([0.,1.]), .001)
        self.assertAlmostEqual(v2.sum(), v.sum()*.999/1.001)
        self.assertAlmostEqual(c2, .001*(v.sum()+v2.sum()))

    def test_execution_timing_and_drift(self):
        dates = pd.to_datetime(['2005-12-30','2006-01-03','2006-01-04','2006-01-05'])
        p = pd.DataFrame({'A':[1,2,4,4], 'B':[1,1,1,2], 'SPY':[1,2,3,4], 'QQQ':[1,2,3,4]}, index=dates)
        w = pd.Series({'A':.5,'B':.5})
        schedule = {dates[1]:{'weighted':w,'equal':w}}
        nav,_,_,_ = simulate(p,schedule,dates[1],dates[-1],100,0)
        np.testing.assert_allclose(nav['Momentum gross'], [100,100,150,200])
        self.assertEqual(nav.SPY.iloc[1],100)  # no pre-execution return

    def test_missing_held_does_not_disappear(self):
        dates = pd.to_datetime(['2005-12-30','2006-01-03','2006-01-04'])
        p = pd.DataFrame({'A':[1,1,np.nan],'SPY':[1,1,1],'QQQ':[1,1,1]}, index=dates)
        w = pd.Series({'A':1.})
        schedule = {dates[1]:{'weighted':w,'equal':w}}
        nav,_,events,_ = simulate(p,schedule,dates[1],dates[-1],100,0)
        self.assertEqual(nav['Momentum gross'].iloc[-1],100)
        self.assertEqual(events.event.iloc[0],'held_price_missing')
        with self.assertRaises(ValueError):
            simulate(p,schedule,dates[1],dates[-1],100,0,'error')

    def test_no_future_selection_and_12_month_window(self):
        dates = pd.bdate_range('2004-12-01','2006-02-28')
        p = pd.DataFrame({'A':np.linspace(10,30,len(dates)), 'B':10.,'SPY':10.,'QQQ':10.},index=dates)
        members = pd.DataFrame({'date':[pd.Timestamp('2004-01-01')], 'tickers':['A,B']})
        a,_,sel,_ = make_schedule(members,p,pd.Timestamp('2006-01-01'),pd.Timestamp('2006-02-28'))
        altered = p.copy()
        altered.loc['2006-01-04':,'B'] = 100000
        b,_,_,_ = make_schedule(members,altered,pd.Timestamp('2006-01-01'),pd.Timestamp('2006-02-28'))
        first = min(a)
        pd.testing.assert_series_equal(a[first]['weighted'],b[first]['weighted'])
        expected = p.at[pd.Timestamp('2005-12-30'),'A']/p.at[pd.Timestamp('2004-12-31'),'A']-1
        self.assertAlmostEqual(sel.iloc[0].momentum_12m,expected)

    def test_drawdown_includes_initial_capital(self):
        d = pd.to_datetime(['2005-12-30','2006-01-03','2006-01-04','2006-01-05'])
        nav = pd.DataFrame({'SPY':[100,80,90,100]}, index=d)
        out = metrics(nav,pd.Series(0.,index=d[1:]),pd.DataFrame())
        self.assertAlmostEqual(out.loc['SPY','max_drawdown'],-.2)
        self.assertEqual(out.loc['SPY','recovery_date'],'2006-01-05')

if __name__ == '__main__':
    unittest.main()
