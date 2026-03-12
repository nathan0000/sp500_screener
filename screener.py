#!/usr/bin/env python3
"""
S&P 500 Screener with pattern detection, threading, result storage, and option chain retrieval for top symbols.
"""

import argparse
import csv
import json
import logging
import smtplib
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

from market_data import MarketDataModule
from charting import ChartGenerator
import patterns as p
from options import OptionDataModule
from config import SP500_SYMBOLS

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)


class ScreenerWorker:
    def __init__(self, symbol, client_id, host='127.0.0.1', port=4002):
        self.symbol = symbol
        self.client_id = client_id
        self.host = host
        self.port = port
        self.md = MarketDataModule(host, port, client_id)

    def scan(self, reversal_method='golden_cross', generate_charts=False):
        try:
            if not self.md.connect():
                logger.error(f"Worker {self.client_id}: cannot connect")
                return None

            df = self.md.get_historical_data(self.symbol, duration='1 Y', bar_size='1 day')
            if df is None or len(df) < 200:
                logger.warning(f"Insufficient data for {self.symbol}")
                return None

            df.sort_index(inplace=True)

            # Choose trend reversal method
            if reversal_method == 'golden_cross':
                trend_reversal = p.detect_golden_cross(df)
            elif reversal_method == 'price_ma':
                trend_reversal = p.detect_price_ma_reversal(df)
            else:
                trend_reversal = False

            result = {
                'symbol': self.symbol,
                'df': df if generate_charts else None,
                'last_close': float(df['close'].iloc[-1]),
                'last_volume': int(df['volume'].iloc[-1]),
                'date': df.index[-1].strftime('%Y-%m-%d'),
                'bullish_engulfing': p.detect_bullish_engulfing(df),
                'bearish_engulfing': p.detect_bearish_engulfing(df),
                'hammer': p.detect_hammer(df),
                'shooting_star': p.detect_shooting_star(df),
                'doji': p.detect_doji(df),
                'at_support': p.detect_support_level(df),
                'at_resistance': p.detect_resistance_level(df),
                'double_bottom': p.detect_double_bottom(df),
                'rsi_oversold': p.detect_rsi_oversold(df),
                'rsi_overbought': p.detect_rsi_overbought(df),
                'macd_bullish_cross': p.detect_macd_crossover(df),
                'macd_bearish_cross': p.detect_macd_crossunder(df),
                'ma20_50_cross_above': p.detect_ma_crossover(df, 20, 50),
                'ma20_50_cross_below': p.detect_ma_crossunder(df, 20, 50),
                'golden_cross': p.detect_ma_crossover(df, 50, 200),
                'death_cross': p.detect_ma_crossunder(df, 50, 200),
                'volume_spike': p.detect_volume_spike(df),
                'breakout': p.detect_breakout_advanced(df),
                'trend_reversal': trend_reversal,
                'support_bounce': p.detect_support_bounce(df),
                'resistance_rejection': p.detect_resistance_rejection(df),
            }
            return result
        except Exception as e:
            logger.error(f"Error scanning {self.symbol}: {e}")
            return None
        finally:
            self.md.disconnect()


class SPScreener:
    def __init__(self, host='127.0.0.1', port=4002, max_workers=5, base_client_id=100):
        self.host = host
        self.port = port
        self.max_workers = max_workers
        self.base_client_id = base_client_id
        self.chart_gen = ChartGenerator()   # <-- add this line
        self.results = []
        self.pattern_hits = {pname: [] for pname in [
            'bullish_engulfing', 'bearish_engulfing', 'hammer', 'shooting_star', 'doji',
            'at_support', 'at_resistance', 'double_bottom',
            'rsi_oversold', 'rsi_overbought', 'macd_bullish_cross', 'macd_bearish_cross',
            'ma20_50_cross_above', 'ma20_50_cross_below', 'golden_cross', 'death_cross',
            'volume_spike', 'breakout', 'trend_reversal', 'support_bounce', 'resistance_rejection'
        ]}

    def run_screen(self, symbols=None, reversal_method='golden_cross',
                   generate_charts=False, delay=0.2):
        if symbols is None:
            symbols = SP500_SYMBOLS

        self.results = []
        self.pattern_hits = {p: [] for p in self.pattern_hits}

        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            futures = {}
            for i, sym in enumerate(symbols):
                client_id = self.base_client_id + i
                worker = ScreenerWorker(sym, client_id, self.host, self.port)
                future = executor.submit(worker.scan, reversal_method, generate_charts)
                futures[future] = sym
                time.sleep(delay)

            for future in as_completed(futures):
                sym = futures[future]
                try:
                    result = future.result(timeout=60)
                    if result:
                        self.results.append(result)
                        for pname in self.pattern_hits.keys():
                            if result.get(pname, False):
                                self.pattern_hits[pname].append({
                                    'symbol': sym,
                                    'close': result['last_close'],
                                    'volume': result['last_volume'],
                                    'date': result['date']
                                })
                except Exception as e:
                    logger.error(f"Failed to process {sym}: {e}")

                if generate_charts and any(result.get(p, False) for p in self.pattern_hits.keys()):
                    triggered = [p for p in self.pattern_hits.keys() if result.get(p, False)]
                    logger.info(f"🎨 Generating chart for {sym} – patterns: {triggered}")
                    try:
                        self.chart_gen.plot_stock(result['df'], sym, triggered)
                    except Exception as e:
                        logger.error(f"❌ Chart generation failed for {sym}: {e}", exc_info=True)

                        logger.info(f"Scan completed. Processed {len(self.results)} symbols.")

    def save_csv(self, filename):
        if not self.results:
            logger.warning("No results to save.")
            return
        keys = [k for k in self.results[0].keys() if k != 'df']
        with open(filename, 'w', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=keys)
            writer.writeheader()
            for res in self.results:
                row = {k: res[k] for k in keys}
                writer.writerow(row)
        logger.info(f"Results saved to {filename}")

    def save_json(self, filename):
        if not self.results:
            logger.warning("No results to save.")
            return
        out = []
        for res in self.results:
            r = {k: v for k, v in res.items() if k != 'df'}
            # Convert numpy types
            for k, v in r.items():
                if hasattr(v, 'item'):
                    r[k] = v.item()
            out.append(r)
        with open(filename, 'w') as f:
            json.dump(out, f, indent=2)
        logger.info(f"Results saved to {filename}")

    def send_email_alert(self, recipient, smtp_server='smtp.gmail.com', port=587,
                         username=None, password=None):
        if not self.results:
            logger.info("No signals to email.")
            return

        body = f"S&P 500 Screener Results - {datetime.now().strftime('%Y-%m-%d %H:%M')}\n"
        body += "=" * 50 + "\n\n"

        for pname, hits in self.pattern_hits.items():
            if hits:
                body += f"{pname.replace('_', ' ').upper()}: {len(hits)} stocks\n"
                for h in hits[:10]:
                    body += f"  {h['symbol']} @ ${h['close']:.2f}\n"
                if len(hits) > 10:
                    body += f"  ... and {len(hits)-10} more\n"
                body += "\n"

        msg = EmailMessage()
        msg.set_content(body)
        msg['Subject'] = f"S&P 500 Screener Alert {datetime.now():%Y-%m-%d}"
        msg['From'] = username
        msg['To'] = recipient

        try:
            with smtplib.SMTP(smtp_server, port) as server:
                server.starttls()
                if username and password:
                    server.login(username, password)
                server.send_message(msg)
            logger.info(f"Email alert sent to {recipient}")
        except Exception as e:
            logger.error(f"Failed to send email: {e}")

    def get_top_symbols(self, n=3):
        signal_count = {}
        for res in self.results:
            sym = res['symbol']
            cnt = sum(1 for p in self.pattern_hits.keys() if res.get(p, False))
            if cnt > 0:
                signal_count[sym] = cnt
        top = sorted(signal_count.items(), key=lambda x: x[1], reverse=True)[:n]
        return [sym for sym, _ in top]

    def print_results(self):
        print("\n" + "=" * 70)
        print(f"S&P 500 SCREENER RESULTS - {datetime.now().strftime('%Y-%m-%d %H:%M')}")
        print("=" * 70)

        for pname, hits in self.pattern_hits.items():
            if hits:
                print(f"\n📈 {pname.replace('_', ' ').upper()}: {len(hits)} stocks")
                for h in hits[:10]:
                    print(f"  {h['symbol']}: ${h['close']:.2f}")
                if len(hits) > 10:
                    print(f"  ... and {len(hits)-10} more")

        print("\n" + "-" * 70)
        print("SYMBOLS WITH MULTIPLE SIGNALS:")
        signal_count = {}
        for res in self.results:
            sym = res['symbol']
            cnt = sum(1 for p in self.pattern_hits.keys() if res.get(p, False))
            if cnt > 0:
                signal_count[sym] = cnt
        for sym, cnt in sorted(signal_count.items(), key=lambda x: x[1], reverse=True)[:10]:
            print(f"  {sym}: {cnt} signals")


def main():
    parser = argparse.ArgumentParser(description='S&P 500 Screener')
    parser.add_argument('--method', choices=['golden_cross', 'price_ma'],
                        default='golden_cross', help='Trend reversal detection method')
    parser.add_argument('--csv', help='Output CSV file')
    parser.add_argument('--json', help='Output JSON file')
    parser.add_argument('--email', help='Email address to send alerts')
    parser.add_argument('--smtp-server', default='smtp.gmail.com', help='SMTP server')
    parser.add_argument('--smtp-port', type=int, default=587, help='SMTP port')
    parser.add_argument('--username', help='SMTP username (usually your email)')
    parser.add_argument('--password', help='SMTP password')
    parser.add_argument('--charts', action='store_true', help='Generate charts for signals (requires mplfinance)')
    parser.add_argument('--workers', type=int, default=5, help='Number of parallel threads')
    parser.add_argument('--delay', type=float, default=0.2,
                        help='Delay (seconds) between requests per thread')
    parser.add_argument('--options', action='store_true', help='Fetch option chains for top 3 symbols')
    args = parser.parse_args()

    screener = SPScreener(max_workers=args.workers)
    screener.run_screen(symbols="AAPL GOOGL MSFT AMZN META SPY".split(), reversal_method=args.method,
                        generate_charts=args.charts,
                        delay=args.delay)

    if args.csv:
        screener.save_csv(args.csv)
    if args.json:
        screener.save_json(args.json)
    if args.email:
        screener.send_email_alert(args.email, args.smtp_server, args.smtp_port,
                                  args.username, args.password)

    screener.print_results()

    if args.options:
        top_symbols = screener.get_top_symbols(3)
        if top_symbols:
            print("\n" + "=" * 70)
            print("OPTION CHAINS FOR TOP SIGNAL SYMBOLS")
            od = OptionDataModule()
            if od.connect():
                for sym in top_symbols:
                    print(f"\n{sym} (current price from screener data)")
                    params = od.get_option_params(sym)
                    if params:
                        print(f"  Expirations (first 5): {params['expirations'][:5]}")
                        print(f"  Strikes (first 10): {params['strikes'][:10]}")
                        print(f"  Total expirations: {len(params['expirations'])}, strikes: {len(params['strikes'])}")
                    else:
                        print(f"  No option parameters for {sym}")
                od.disconnect()
            else:
                print("Could not connect to option module.")
        else:
            print("No top symbols found.")


if __name__ == "__main__":
    main()