"""Download/cache public inputs. No credentials or paid services required."""
from __future__ import annotations
import argparse
import hashlib
import json
import logging
from pathlib import Path
from datetime import datetime, timezone
import time
from concurrent.futures import ThreadPoolExecutor
import pandas as pd
import requests
import yfinance as yf

MEMBERSHIP_URL = 'https://raw.githubusercontent.com/chinobing/historical_sp500_constituents/main/sp_500_historical_components.csv'
RF_URL = 'https://fred.stlouisfed.org/graph/fredgraph.csv?id=DTB3'

def download(root: Path, end: str, refresh=False):
    root.mkdir(parents=True, exist_ok=True)
    yf.set_tz_cache_location(str(root / 'yf_cache'))
    logging.getLogger('yfinance').setLevel(logging.CRITICAL)
    manifest = {'retrieved_utc': datetime.now(timezone.utc).isoformat(),
                'end_exclusive': end, 'start': '2004-12-01', 'sources': {}}
    for name, url in [('membership.csv', MEMBERSHIP_URL), ('risk_free.csv', RF_URL)]:
        path = root / name
        if refresh or not path.exists():
            response = requests.get(url, timeout=60)
            response.raise_for_status()
            path.write_bytes(response.content)
        manifest['sources'][name] = {'url': url, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}
    members = pd.read_csv(root / 'membership.csv', parse_dates=['date']).sort_values('date')
    relevant = members.loc[(members.date >= '2005-12-01') & (members.date < end)]
    prior = members.loc[members.date < '2005-12-01'].tail(1)
    symbols = sorted(set(','.join(pd.concat([prior, relevant]).tickers).split(',')) | {'SPY', 'QQQ'})
    # Only share-class punctuation is translated. Never guess successor companies.
    mapping = {s: s.replace('.', '-') for s in symbols}
    price_dir = root / 'prices'
    price_dir.mkdir(exist_ok=True)
    pending = [s for s in sorted(set(mapping.values())) if refresh or not (price_dir / (s + '.csv')).exists()]
    for offset in range(0, len(pending), 30):
        batch = pending[offset:offset+30]
        result = yf.download(batch, start='2004-12-01', end=end, auto_adjust=True,
                             progress=False, threads=6, timeout=25, group_by='ticker')
        for ticker in batch:
            try:
                values = result[ticker]['Close'].dropna()
                values = values[values > 0]
            except (KeyError, TypeError):
                values = pd.Series(dtype=float, name='Close')
            values.rename('adjusted_close').to_csv(price_dir / (ticker + '.csv'), index_label='date')
        print(f'Downloaded batch {offset+len(batch)}/{len(pending)}', flush=True)
        time.sleep(0.3)
    missing = [s for s in sorted(set(mapping.values()))
               if pd.read_csv(price_dir / (s + '.csv')).empty]
    def retry(ticker):
        try:
            result = yf.Ticker(ticker).history(start='2004-12-01', end=end,
                                               auto_adjust=True, timeout=15)
            if not result.empty:
                values = result.Close
                values.index = values.index.tz_localize(None)
                values.rename('adjusted_close').to_csv(price_dir / (ticker + '.csv'), index_label='date')
                return ticker
        except Exception:
            pass
        return None
    with ThreadPoolExecutor(max_workers=6) as pool:
        recovered = list(filter(None, pool.map(retry, missing)))
    print(f'Retried {len(missing)} missing histories; recovered {recovered}', flush=True)
    audit = []
    for symbol, provider_symbol in mapping.items():
        frame = pd.read_csv(price_dir / (provider_symbol + '.csv'))
        audit.append({'symbol': symbol, 'provider_symbol': provider_symbol, 'observations': len(frame),
                      'first_date': frame.date.iloc[0] if len(frame) else '',
                      'last_date': frame.date.iloc[-1] if len(frame) else '',
                      'identity_verified': False})
    pd.DataFrame(audit).to_csv(root / 'download_audit.csv', index=False)
    manifest['yfinance_version'] = yf.__version__
    manifest['unique_membership_symbols'] = len(symbols) - 2
    manifest['price_source'] = 'Yahoo Finance via yfinance; auto_adjust=True; daily adjusted close'
    manifest['price_file_sha256'] = {p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                                    for p in sorted(price_dir.glob('*.csv'))}
    manifest['warning'] = 'Reconstructed membership; ticker identity and delisting proceeds are not verified. Approximation only.'
    (root / 'manifest.json').write_text(json.dumps(manifest, indent=2), encoding='utf-8')
    print(f'Inputs saved to {root}', flush=True)

if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-dir', type=Path, default=Path(__file__).parent / 'data')
    parser.add_argument('--end', default=pd.Timestamp.today().strftime('%Y-%m-%d'), help='Exclusive, to omit incomplete current session')
    parser.add_argument('--refresh', action='store_true')
    args = parser.parse_args()
    download(args.data_dir, args.end, args.refresh)
