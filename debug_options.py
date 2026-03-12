#!/usr/bin/env python3
"""
Debug script for IBKR option data retrieval – picks a future expiration and ATM strike.
"""

import sys
import logging
from options import OptionDataModule
from market_data import MarketDataModule

logging.basicConfig(level=logging.DEBUG,
                    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

def debug_symbol(symbol):
    od = OptionDataModule(host='127.0.0.1', port=4002, client_id=999)
    if not od.connect():
        logger.error("Failed to connect to IB Gateway")
        return

    try:
        # 1. Get current stock price
        md = MarketDataModule(host='127.0.0.1', port=4002, client_id=998)
        if not md.connect():
            logger.error("Failed to connect market data")
            return
        stock_df = md.get_historical_data(symbol, duration='1 D', bar_size='1 day')
        md.disconnect()
        if stock_df is None or stock_df.empty:
            logger.error(f"No stock price for {symbol}")
            return
        current_price = stock_df['close'].iloc[-1]
        logger.info(f"Current {symbol} price: {current_price:.2f}")

        # 2. Get conId
        conId = od.get_stock_conId(symbol)
        if conId:
            logger.info(f"Resolved conId: {conId}")
        else:
            logger.error("Could not resolve conId")
            return

        # 3. Get option parameters
        logger.info("Requesting option parameters...")
        params = od.get_option_params(symbol, conId=conId, exchange='')
        if not params:
            logger.error("No parameters returned")
            return

        expirations = params['expirations']
        strikes = params['strikes']
        logger.info(f"Total expirations: {len(expirations)}, strikes: {len(strikes)}")

        # 4. Filter to future expirations (skip the nearest)
        # Sort expirations (they are strings like '20260312')
        expirations.sort()
        # Find the first expiration that is at least 7 days in the future
        # Since we don't have a date parser, we'll just skip the first 2-3 expirations
        future_expirations = expirations[2:]  # skip first two
        if not future_expirations:
            logger.error("No future expirations")
            return
        test_expiry = future_expirations[0]
        logger.info(f"Selected expiry: {test_expiry}")

        # 5. Find strike near current price
        closest_strike = min(strikes, key=lambda s: abs(s - current_price))
        logger.info(f"Selected strike: {closest_strike} (current price {current_price:.2f})")

        # 6. Build generic contract to resolve correct exchange
        generic_contract = od.build_contract(symbol, test_expiry, closest_strike, 'C',
                                             multiplier=params.get('multiplier', '100'),
                                             exchange='')
        resolved_contract = od.get_option_contract_details(generic_contract)
        if not resolved_contract:
            logger.error("Could not resolve option contract details")
            return

        logger.info(f"Resolved contract: {resolved_contract}")

        # 7. Request delta
        delta = od.get_delta_for_option(resolved_contract)
        logger.info(f"Delta = {delta}")

    finally:
        od.disconnect()

if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Usage: python debug_options.py SYMBOL")
        sys.exit(1)
    debug_symbol(sys.argv[1].upper())