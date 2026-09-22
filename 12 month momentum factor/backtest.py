"""Monthly 12-month momentum research backtest, 2006 onward.

Free data is an approximation: use --allow-incomplete to acknowledge documented
membership/identity uncertainty and missing prices. No future-price eligibility filter.
"""
from __future__ import annotations
import argparse
import json
import math
from pathlib import Path
import numpy as np
import pandas as pd


def minmax_weights(returns: pd.Series) -> pd.Series:
    spread = returns.max() - returns.min()
    if spread <= 1e-12:
        return pd.Series(1 / len(returns), index=returns.index)
    scores = (returns - returns.min()) / spread
    return scores / scores.sum()


def rebalance(values: np.ndarray, cash: float, target: np.ndarray, fee: float):
    """Solve post-cost invested equity, charging both purchases and sales."""
    before = float(values.sum() + cash)
    after = before
    for _ in range(100):
        updated = before - fee * np.abs(target * after - values).sum()
        if abs(updated - after) < 1e-9:
            after = updated
            break
        after = updated
    new_values = target * after
    traded = float(np.abs(new_values - values).sum())
    return new_values, before - after, traded / before


def load_prices(data_dir):
    members = pd.read_csv(data_dir / 'membership.csv', parse_dates=['date'])
    # Source includes multiple updates on a date. The final row in source order
    # is the end-of-day snapshot; preserve original rows in the cached input.
    members = members.drop_duplicates('date', keep='last').sort_values('date')
    prices = {}
    for path in sorted((data_dir / 'prices').glob('*.csv')):
        frame = pd.read_csv(path, parse_dates=['date'])
        if not frame.empty:
            values = frame.set_index('date').adjusted_close
            values.index = pd.to_datetime(values.index, utc=True).tz_localize(None).normalize()
            if values.index.duplicated().any() or (values <= 0).any():
                raise ValueError(f'Invalid prices in {path.name}')
            prices[path.stem] = values
    frame = pd.DataFrame(prices).sort_index()
    if not {'SPY', 'QQQ'}.issubset(frame.columns):
        raise ValueError('Both benchmark histories are required')
    # SPY defines trading sessions; never silently drop days missing QQQ.
    frame = frame.loc[frame.SPY.notna()]
    if frame.QQQ.isna().any():
        raise ValueError('QQQ has a missing benchmark session')
    return members, frame


def make_schedule(members, prices, start, end):
    calendar = prices.index
    month_ends = pd.Series(calendar, index=calendar.to_period('M')).groupby(level=0).max()
    schedule, coverage, selections, exclusions = {}, [], [], []
    columns = list(prices.columns)
    for period, signal in month_ends.items():
        next_days = calendar[calendar > signal]
        if not len(next_days):
            continue
        execution = next_days[0]
        if execution < start or execution > end:
            continue
        lookback = month_ends.get(period - 12)
        if lookback is None:
            raise ValueError(f'Insufficient warmup for {signal.date()}')
        snapshot = members.loc[members.date <= signal]
        if snapshot.empty:
            raise ValueError(f'No historical membership for {signal.date()}')
        raw = sorted(set(snapshot.iloc[-1].tickers.split(',')))
        eligible = {}
        seen = set()
        for symbol in raw:
            ticker = symbol.replace('.', '-')
            reason = None
            if ticker in seen:
                reason = 'duplicate_share_class_alias'
            seen.add(ticker)
            if ticker not in prices.columns:
                reason = 'no_downloaded_prices'
            elif pd.isna(prices.at[lookback, ticker]):
                reason = 'missing_12_month_start_price'
            elif pd.isna(prices.at[signal, ticker]):
                reason = 'missing_signal_price'
            elif prices.loc[lookback:signal, ticker].isna().any():
                reason = 'gap_in_trailing_history'
            if reason:
                exclusions.append({'signal_date': signal, 'symbol': symbol, 'reason': reason})
            else:
                eligible[ticker] = prices.at[signal, ticker] / prices.at[lookback, ticker] - 1
        ranked = pd.Series(eligible, dtype=float).rename_axis('symbol').reset_index(name='momentum')
        ranked = ranked.sort_values(['momentum', 'symbol'], ascending=[False, True])
        if ranked.empty:
            raise ValueError(f'No eligible stocks on {signal}')
        count = math.ceil(len(ranked) * .10)
        selected = ranked.head(count).set_index('symbol').momentum
        weights = minmax_weights(selected)
        schedule[execution] = {'signal': signal, 'weighted': weights,
                               'equal': pd.Series(1 / count, index=selected.index)}
        for ticker, ret in selected.items():
            selections.append({'signal_date': signal, 'execution_date': execution, 'symbol': ticker,
                               'momentum_12m': ret, 'weighted_target': weights[ticker], 'equal_target': 1/count})
        coverage.append({'signal_date': signal, 'execution_date': execution,
                         'membership_snapshot': snapshot.iloc[-1].date,
                         'members': len(raw), 'eligible': len(ranked), 'excluded': len(raw)-len(ranked),
                         'coverage': len(ranked)/len(raw), 'selected': count,
                         'positive_weight_holdings': int((weights > 0).sum()),
                         'max_target_weight': weights.max(), 'target_hhi': (weights**2).sum()})
    return schedule, pd.DataFrame(coverage), pd.DataFrame(selections), pd.DataFrame(exclusions)


def simulate(prices, schedule, start, end, initial=100000., fee=.001, missing_policy='stale'):
    """Trade after earning that day's return on OLD holdings. Then hold target units."""
    columns = list(prices.columns)
    locations = {name: i for i, name in enumerate(columns)}
    sessions = prices.loc[start:end].index
    first = sessions[0]
    prior = prices.index[prices.index < first][-1]
    names = ['Momentum gross', 'Momentum net', 'Equal weight gross', 'Equal weight net']
    values = np.zeros((4, len(columns)))
    cash = np.full(4, initial)
    last = prices.loc[prior].to_numpy().copy()
    curves = [{**{'date': prior}, **dict.fromkeys(names + ['SPY', 'QQQ'], initial)}]
    events, trades, positions = [], [], []
    gap = np.zeros(len(columns), dtype=bool)
    bench_start = prices.loc[first, ['SPY', 'QQQ']]
    for date in sessions:
        current = prices.loc[date].to_numpy()
        valid = np.isfinite(current)
        held = values.sum(axis=0) > 1e-8
        new_gaps = held & ~valid & ~gap
        for i in np.flatnonzero(new_gaps):
            events.append({'date': date, 'symbol': columns[i], 'event': 'held_price_missing',
                           'policy': missing_policy, 'last_price': last[i]})
        if new_gaps.any() and missing_policy == 'error':
            raise ValueError(f'Missing held prices on {date}: {np.array(columns)[new_gaps]}')
        multipliers = np.ones(len(columns))
        observed = valid & np.isfinite(last)
        multipliers[observed] = current[observed] / last[observed]
        values *= multipliers
        if missing_policy == 'zero':
            # Stress scenario, NOT an estimate of actual delisting proceeds.
            values[:, new_gaps] = 0
        gap = held & ~valid
        last[valid] = current[valid]
        if date in schedule:
            item = schedule[date]
            for k, name in enumerate(names):
                requested = item['weighted' if k < 2 else 'equal'].copy()
                executable = requested.index[prices.loc[date, requested.index].notna()]
                failed = requested.index.difference(executable)
                if k in (0, 2):
                    for ticker in failed:
                        events.append({'date': date, 'symbol': ticker, 'event': 'unavailable_execution_price',
                                       'policy': 'redistribute_available_selected', 'last_price': None})
                requested = requested.loc[executable]
                if requested.sum() <= 0:
                    raise ValueError(f'No executable positive targets on {date}')
                requested /= requested.sum()
                target = np.zeros(len(columns))
                for ticker, weight in requested.items():
                    target[locations[ticker]] = weight
                stale_sales = (values[k] > 1e-8) & ~valid & (target == 0)
                for i in np.flatnonzero(stale_sales):
                    events.append({'date': date, 'symbol': columns[i], 'event': 'sale_at_stale_price',
                                   'policy': name, 'last_price': last[i]})
                values[k], cost, turnover = rebalance(values[k], cash[k], target, fee if k % 2 else 0)
                cash[k] = 0
                trades.append({'date': date, 'portfolio': name, 'cost': cost,
                               'two_way_turnover': turnover, 'max_weight': target.max(),
                               'hhi': float((target**2).sum())})
                if k in (1, 3):
                    for ticker, weight in requested.items():
                        positions.append({'date': date, 'portfolio': name, 'symbol': ticker,
                                          'weight': weight, 'dollar_value': values[k, locations[ticker]]})
        row = {'date': date, **dict(zip(names, values.sum(axis=1) + cash))}
        for ticker in ['SPY', 'QQQ']:
            row[ticker] = initial * prices.at[date, ticker] / bench_start[ticker]
        curves.append(row)
    return (pd.DataFrame(curves).set_index('date'), pd.DataFrame(trades),
            pd.DataFrame(events), pd.DataFrame(positions))


def risk_free_returns(path, dates):
    frame = pd.read_csv(path)
    frame.iloc[:, 0] = pd.to_datetime(frame.iloc[:, 0])
    rates = pd.Series(pd.to_numeric(frame.DTB3, errors='coerce').to_numpy(),
                      index=pd.DatetimeIndex(frame.iloc[:, 0])).dropna().sort_index() / 100
    # Use the last observation BEFORE the previous portfolio valuation date.
    previous = pd.Series(dates, index=dates).shift(1)
    lookup = pd.DatetimeIndex(previous.iloc[1:]) - pd.Timedelta(days=1)
    lagged = rates.reindex(rates.index.union(lookup)).ffill().reindex(lookup).to_numpy()
    if not np.isfinite(lagged).all():
        raise ValueError('Risk-free coverage is incomplete')
    # DTB3 is a discount-basis quote. Approximate a 91-day bill, daily accrual.
    annual_effective = (1 / (1 - lagged * 91/360)) ** (365/91) - 1
    days = np.diff(dates.values).astype('timedelta64[D]').astype(float)
    return pd.Series((1 + annual_effective) ** (days / 365) - 1, index=dates[1:])


def metrics(nav, rf, trades):
    returns = nav.pct_change(fill_method=None).iloc[1:]
    years = (nav.index[-1] - nav.index[0]).days / 365.25
    rows = []
    monthly = nav.resample('ME').last().pct_change(fill_method=None).dropna()
    for name in nav:
        r = returns[name]
        excess = r - rf.reindex(r.index)
        drawdown = nav[name] / nav[name].cummax() - 1
        trough = drawdown.idxmin()
        peak = nav[name].loc[:trough].idxmax()
        recovery = nav[name].loc[trough:]
        recovered = recovery[recovery >= nav.at[peak, name]]
        recovery_date = recovered.index[0] if len(recovered) else None
        underwater, longest = 0, 0
        for value in drawdown:
            underwater = underwater + 1 if value < -1e-12 else 0
            longest = max(longest, underwater)
        vol = r.std(ddof=1) * np.sqrt(252)
        cagr = (nav[name].iloc[-1] / nav[name].iloc[0]) ** (1/years) - 1
        downside = np.sqrt(np.mean(np.minimum(excess, 0)**2)) * np.sqrt(252)
        benchmark = returns.SPY - rf.reindex(r.index)
        beta = excess.cov(benchmark) / benchmark.var()
        active = r - returns.SPY
        tracking = active.std(ddof=1) * np.sqrt(252)
        subset = trades.loc[trades.portfolio == name] if len(trades) else pd.DataFrame()
        rows.append({'portfolio': name, 'start': str(nav.index[0].date()), 'end': str(nav.index[-1].date()),
                     'ending_value': nav[name].iloc[-1], 'total_return': nav[name].iloc[-1]/nav[name].iloc[0]-1,
                     'cagr': cagr, 'volatility': vol,
                     'sharpe': excess.mean()/excess.std(ddof=1)*np.sqrt(252) if excess.std() else np.nan,
                     'sortino': excess.mean()*252/downside if downside else np.nan,
                     'max_drawdown': drawdown.min(), 'calmar': cagr/abs(drawdown.min()) if drawdown.min() else np.nan,
                     'drawdown_peak': str(peak.date()), 'drawdown_trough': str(trough.date()),
                     'recovery_date': str(recovery_date.date()) if recovery_date is not None else 'Not recovered',
                     'peak_to_recovery_days': (recovery_date-peak).days if recovery_date is not None else np.nan,
                     'longest_underwater_sessions': longest, 'beta_vs_spy': beta,
                     'alpha_vs_spy_annual': (excess.mean()-beta*benchmark.mean())*252,
                     'tracking_error': tracking, 'information_ratio': active.mean()*252/tracking if tracking > 1e-12 else np.nan,
                     'positive_month_fraction': (monthly[name] > 0).mean(),
                     'best_month': monthly[name].max(), 'worst_month': monthly[name].min(),
                     'daily_var_95': -r.quantile(.05), 'daily_cvar_95': -r[r <= r.quantile(.05)].mean(),
                     'annual_two_way_turnover': subset.two_way_turnover.sum()/years if len(subset) else 0,
                     'transaction_cost_dollars': subset.cost.sum() if len(subset) else 0,
                     'max_rebalance_weight': subset.max_weight.max() if len(subset) else 1})
    return pd.DataFrame(rows).set_index('portfolio')


def run(args):
    if not args.allow_incomplete:
        raise SystemExit('Free sources have unverified identities and missing data. Inspect data/download_audit.csv; pass --allow-incomplete for an explicitly approximate run.')
    args.output_dir.mkdir(parents=True, exist_ok=True)
    members, prices = load_prices(args.data_dir)
    start, requested_end = pd.Timestamp(args.start), pd.Timestamp(args.end)
    end = min(requested_end, prices.index[-1])
    if end < pd.Timestamp('2025-12-31') and start <= pd.Timestamp('2006-01-01'):
        raise ValueError('Prices do not cover the complete requested 2006-2025 experiment')
    schedule, coverage, selections, exclusions = make_schedule(members, prices, start, end)
    if not schedule:
        raise ValueError('No monthly trades in requested period')
    if prices.loc[start:end].index[0] not in schedule:
        raise ValueError('Start must be the first trading session of a month')
    nav, trades, events, positions = simulate(prices, schedule, start, end, args.initial, args.cost, args.missing_policy)
    rf = risk_free_returns(args.data_dir / 'risk_free.csv', nav.index)
    for name, frame in [('equity_daily', nav), ('coverage_monthly', coverage), ('selections', selections),
                        ('exclusions', exclusions), ('trades', trades), ('data_events', events), ('holdings', positions)]:
        frame.to_csv(args.output_dir / (name + '.csv'), index=name == 'equity_daily')
    annual = nav.resample('YE').last().pct_change(fill_method=None).dropna()
    annual.index = annual.index.year
    annual.to_csv(args.output_dir / 'annual_returns.csv', index_label='year')
    tables = {}
    for label, subset in [('2006-2025', nav.loc[:'2025-12-31']), ('2026-YTD', nav.loc['2025-12-31':])]:
        if len(subset) < 2:
            continue
        selected_trades = trades.loc[(trades.date > subset.index[0]) & (trades.date <= subset.index[-1])]
        tables[label] = metrics(subset, rf, selected_trades)
        tables[label].to_csv(args.output_dir / ('metrics_' + label + '.csv'))
        print('\nAPPROXIMATE FREE-DATA RESULTS: ' + label)
        print(tables[label][['cagr', 'sharpe', 'max_drawdown', 'ending_value']].round(4).to_string())
    summary = {'status': 'APPROXIMATION - NOT SURVIVORSHIP-BIAS-FREE',
               'start': str(nav.index[0].date()), 'end': str(nav.index[-1].date()),
               'monthly_rebalances': len(coverage), 'minimum_coverage': coverage.coverage.min(),
               'average_coverage': coverage.coverage.mean(), 'exclusion_stock_months': len(exclusions),
               'held_price_events': len(events), 'cost_per_side': args.cost,
               'missing_policy': args.missing_policy,
               'caveats': ['Historical membership is reconstructed and may have incorrect effective dates.',
                           'For duplicate membership dates, the final row in original source order is used.',
                           'Ticker identities, ticker reuse, corporate succession and delisting proceeds are not verified.',
                           'Missing historical prices exclude stocks before ranking; this can bias returns.',
                           'Missing held prices use the configured approximation; see data_events.csv.',
                           'No current-constituent substitution or future-history completeness filter is used.',
                           'Dividend-adjusted prices approximate immediate dividend reinvestment.',
                           'Benchmarks enter at the same first execution close; SPY/QQQ are buy-and-hold, no trading fees.',
                           'Treasury-bill excess returns use lagged DTB3 discount quotes and a 91-day maturity approximation.',
                           '2026 YTD CAGR and ratios are annualized from a partial year; no significance claim is made.']}
    (args.output_dir / 'summary.json').write_text(json.dumps(summary, indent=2), encoding='utf-8')
    from report import create_report
    create_report(args.output_dir, nav, tables, coverage, annual, summary)
    print('\nReport: ' + str((args.output_dir / 'report.html').resolve()))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir', type=Path, default=Path(__file__).parent / 'data')
    parser.add_argument('--output-dir', type=Path, default=Path(__file__).parent / 'reports')
    parser.add_argument('--start', default='2006-01-01')
    parser.add_argument('--end', default=pd.Timestamp.today().strftime('%Y-%m-%d'))
    parser.add_argument('--initial', type=float, default=100000.)
    parser.add_argument('--cost', type=float, default=.001)
    parser.add_argument('--allow-incomplete', action='store_true')
    parser.add_argument('--missing-policy', choices=['stale', 'zero', 'error'], default='stale')
    args = parser.parse_args()
    if args.initial <= 0 or not 0 <= args.cost < .1:
        parser.error('Initial capital must be positive and cost must be between 0 and 0.1')
    run(args)
