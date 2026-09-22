"""Self-contained interactive HTML report; all chart data and Plotly bundled."""
from html import escape
import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

COLORS = ['#7284ff', '#334ddd', '#f2b35a', '#ba6a0d', '#168575', '#cf3d77']

def create_report(output, nav, tables, coverage, annual, summary):
    charts = []
    fig = make_subplots(rows=2, cols=1, shared_xaxes=True, vertical_spacing=.12,
                        subplot_titles=('Growth of $100,000 · logarithmic scale', 'Drawdown from previous peak'))
    for i, name in enumerate(nav):
        fig.add_trace(go.Scatter(x=nav.index, y=nav[name], name=name, legendgroup=name,
                                line={'color': COLORS[i], 'dash': 'dot' if 'gross' in name else 'solid'},
                                hovertemplate='%{y:$,.0f}<extra>%{fullData.name}</extra>'), row=1, col=1)
        fig.add_trace(go.Scatter(x=nav.index, y=nav[name]/nav[name].cummax()-1, name=name,
                                legendgroup=name, showlegend=False, line={'color': COLORS[i]},
                                hovertemplate='%{y:.1%}<extra>%{fullData.name}</extra>'), row=2, col=1)
    fig.update_yaxes(type='log', title_text='Portfolio value (USD)', row=1, col=1)
    fig.update_yaxes(tickformat='.0%', title_text='Drawdown (%)', row=2, col=1)
    fig.update_xaxes(title_text='Date', row=2, col=1)
    fig.update_layout(height=760, hovermode='x unified', template='plotly_white',
                      legend={'orientation':'h', 'y':1.13}, margin={'t':100, 'b':55},
                      title='Monthly momentum versus buy-and-hold benchmarks')
    charts.append(fig.to_html(full_html=False, include_plotlyjs=True))
    annual_fig = go.Figure()
    for i, name in enumerate(nav):
        if 'gross' not in name:
            annual_fig.add_bar(x=annual.index.astype(str), y=annual[name], name=name,
                               marker_color=COLORS[i], hovertemplate='%{x}: %{y:.1%}<extra>%{fullData.name}</extra>')
    annual_fig.update_layout(title='Calendar-year returns · 2026 is partial', template='plotly_white',
                             yaxis={'tickformat':'.0%', 'title':'Return'}, xaxis_title='Year',
                             legend={'orientation':'h'}, height=450)
    charts.append(annual_fig.to_html(full_html=False, include_plotlyjs=False))
    cov = make_subplots(rows=2, cols=1, shared_xaxes=True,
                        subplot_titles=('Historical members with usable trailing prices', 'Largest momentum target weight'))
    cov.add_trace(go.Scatter(x=coverage.signal_date, y=coverage.coverage, name='Data coverage',
                             line_color='#334ddd', hovertemplate='%{y:.1%}<extra>Coverage</extra>'), row=1,col=1)
    cov.add_trace(go.Scatter(x=coverage.signal_date, y=coverage.max_target_weight, name='Largest weight',
                             line_color='#ba6a0d', hovertemplate='%{y:.1%}<extra>Largest target</extra>'), row=2,col=1)
    cov.update_yaxes(tickformat='.0%', title_text='Fraction')
    cov.update_xaxes(title_text='Signal date', row=2,col=1)
    cov.update_layout(height=500, template='plotly_white', showlegend=False, hovermode='x unified')
    charts.append(cov.to_html(full_html=False, include_plotlyjs=False))
    table_html = ''
    percent = {'total_return','cagr','volatility','max_drawdown','alpha_vs_spy_annual',
               'tracking_error','positive_month_fraction','best_month','worst_month',
               'daily_var_95','daily_cvar_95','max_rebalance_weight'}
    for label, table in tables.items():
        formatted = table.copy().T
        for metric in formatted.index:
            for column in formatted:
                value = formatted.at[metric, column]
                if pd.isna(value):
                    text = '—'
                elif metric in percent:
                    text = f'{value:.2%}'
                elif isinstance(value, (float, np.floating)):
                    text = f'{value:,.2f}'
                else:
                    text = str(value)
                formatted.at[metric, column] = text
        formatted.index = formatted.index.str.replace('_', ' ').str.capitalize()
        table_html += f'<h2>{escape(label)}</h2><div class="table-scroll">{formatted.to_html(escape=True)}</div>'
    caveats = ''.join(f'<li>{escape(item)}</li>' for item in summary['caveats'])
    html = f'''<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>12-month momentum backtest</title>
<style>body{{font-family:system-ui,sans-serif;color:#1e293b;background:#f8fafc;margin:0}}
main{{max-width:1250px;margin:auto;padding:24px}}h1{{font-size:30px}}h2{{margin-top:32px}}
.notice{{background:#fff1cf;border-left:5px solid #a76b00;padding:18px;line-height:1.6}}
p,li{{line-height:1.6}}.table-scroll{{overflow:auto}}table{{border-collapse:collapse;width:100%;font-size:14px}}
th,td{{padding:10px;border-bottom:1px solid #dce2e9;text-align:right}}th:first-child{{text-align:left}}
.chart{{background:white;margin:24px 0}}a{{color:#334ddd}}code{{background:#e9eef4;padding:2px 4px}}
@media(max-width:600px){{main{{padding:12px}}h1{{font-size:24px}}}}</style></head><body><main>
<h1>12-month momentum · S&amp;P 500 selection</h1>
<div class="notice"><strong>{escape(summary['status'])}</strong><br>
Historical membership with incomplete free prices. Average eligibility coverage: {summary['average_coverage']:.1%};
minimum: {summary['minimum_coverage']:.1%}. Exclusions: {summary['exclusion_stock_months']:,} stock-months.
Held/execution price events: {summary['held_price_events']:,}. These results do not isolate momentum from data bias.</div>
<p>{summary['start']} through {summary['end']}. Rank dividend-adjusted trailing 12-month returns;
select the top 10% of eligible historical members; min–max scale selected returns, then divide by their sum.
The lowest selected stock gets zero momentum weight. Equal weighting includes every selected stock.
Trade at the next trading day's close. Net portfolios pay {summary['cost_per_side']:.2%} per dollar bought or sold.</p>
<p>Drag to zoom, hover for values, and click legend entries to compare portfolios. Double-click a chart to reset.</p>
<div class="chart">{charts[0]}</div>{table_html}<div class="chart">{charts[1]}</div><div class="chart">{charts[2]}</div>
<h2>Interpretation and limitations</h2><ul>{caveats}</ul>
<p>Sharpe: annualized mean excess daily return / excess-return standard deviation. Sortino uses daily downside
deviation around the same risk-free rate. Alpha is the annualized daily regression intercept against SPY;
it is not a causal estimate. Turnover is purchases plus sales divided by pre-trade equity.
2026 ending values continue the original investment; YTD returns use the 2025 closing value.</p>
<p><a href="equity_daily.csv">Daily equity</a> · <a href="coverage_monthly.csv">Monthly coverage</a> ·
<a href="holdings.csv">Holdings</a> · <a href="exclusions.csv">Excluded stocks</a> ·
<a href="data_events.csv">Missing-price events</a> · <a href="annual_returns.csv">Annual returns</a></p>
<p>Sources: <a href="https://github.com/chinobing/historical_sp500_constituents">Historical membership reconstruction</a>,
<a href="https://ranaroussi.github.io/yfinance/">Yahoo Finance via yfinance</a>,
<a href="https://fred.stlouisfed.org/series/DTB3">FRED DTB3</a>. Cached input hashes are in data/manifest.json.</p>
</main></body></html>'''
    (output / 'report.html').write_text(html, encoding='utf-8')
