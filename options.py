"""
Option chain retrieval using reqSecDefOptParams with correct exchange.
"""

import time
import threading
import pandas as pd
import numpy as np
from ibapi.client import EClient
from ibapi.wrapper import EWrapper
from ibapi.contract import Contract
import logging

from market_data import MarketDataModule

logger = logging.getLogger(__name__)


class OptionApp(EWrapper, EClient):
    def __init__(self):
        EClient.__init__(self, self)
        self.contract_details = {}
        self.greeks = {}
        self.option_params = {}
        self.contract_details_done = threading.Event()
        self.snapshot_done = threading.Event()
        self.option_params_done = threading.Event()
        self.req_id = 0
        self.connected = False
        self.nextOrderId = None
        self.stock_conId = None

    def error(self, reqId, errorCode, errorString, *args):
        logger.error(f"Error {errorCode}: {errorString}")
        if errorCode in [502, 504, 506]:
            self.snapshot_done.set()
            self.option_params_done.set()
            self.contract_details_done.set()

    def nextValidId(self, orderId):
        self.nextOrderId = orderId
        self.connected = True
        logger.info("Connected to IBKR for options")

    def contractDetails(self, reqId, contractDetails):
        if reqId not in self.contract_details:
            self.contract_details[reqId] = []
        self.contract_details[reqId].append(contractDetails)
        if self.stock_conId is None and contractDetails.contract.conId > 0:
            self.stock_conId = contractDetails.contract.conId

    def contractDetailsEnd(self, reqId):
        self.contract_details_done.set()

    def securityDefinitionOptionParameter(self, reqId, exchange, underlyingConId,
                                          tradingClass, multiplier, expirations, strikes):
        logger.debug(f"securityDefinitionOptionParameter: reqId={reqId}, exchange={exchange}, "
                     f"expirations={len(expirations)}, strikes={len(strikes)}")
        if reqId not in self.option_params:
            self.option_params[reqId] = {
                'exchange': exchange,
                'underlyingConId': underlyingConId,
                'tradingClass': tradingClass,
                'multiplier': multiplier,
                'expirations': list(expirations),
                'strikes': list(strikes)
            }
        # If multiple exchanges, we could merge, but for now we'll just keep the first
        # (or we could combine later)

    def securityDefinitionOptionParameterEnd(self, reqId):
        logger.debug(f"securityDefinitionOptionParameterEnd for reqId {reqId}")
        self.option_params_done.set()

    def tickOptionComputation(self, reqId, tickType, tickAttrib, impliedVol, delta,
                              optPrice, pvDividend, gamma, vega, theta, undPrice):
        if reqId not in self.greeks:
            self.greeks[reqId] = {}
        self.greeks[reqId].update({
            'delta': delta,
            'gamma': gamma,
            'vega': vega,
            'theta': theta,
            'impliedVol': impliedVol,
            'optionPrice': optPrice,
            'underlyingPrice': undPrice,
        })

    def tickSnapshotEnd(self, reqId):
        self.snapshot_done.set()


class OptionDataModule:
    def __init__(self, host='127.0.0.1', port=4002, client_id=200):
        self.host = host
        self.port = port
        self.client_id = client_id
        self.app = OptionApp()
        self.connected = False

    def connect(self):
        try:
            self.app.connect(self.host, self.port, self.client_id)
            api_thread = threading.Thread(target=self.app.run, daemon=True)
            api_thread.start()

            timeout = 10
            start = time.time()
            while not self.app.connected and time.time() - start < timeout:
                time.sleep(0.1)
            self.connected = self.app.connected
            if self.connected:
                logger.info("Option module connected")
            else:
                logger.error("Option module connection timeout")
            return self.connected
        except Exception as e:
            logger.error(f"Option module connection failed: {e}")
            return False

    def disconnect(self):
        if self.connected:
            self.app.disconnect()
            self.connected = False
            logger.info("Option module disconnected")

    def get_stock_conId(self, symbol):
        contract = Contract()
        contract.symbol = symbol
        contract.secType = 'STK'
        contract.exchange = 'SMART'
        contract.currency = 'USD'

        req_id = self.app.req_id + 1
        self.app.req_id = req_id
        self.app.contract_details_done.clear()
        self.app.contract_details[req_id] = []
        self.app.stock_conId = None

        logger.info(f"Requesting contract details for {symbol} (reqId {req_id})")
        self.app.reqContractDetails(req_id, contract)

        if not self.app.contract_details_done.wait(timeout=30):
            logger.error(f"Timeout fetching contract details for {symbol}")
            return None

        conId = self.app.stock_conId
        if conId is None:
            if req_id in self.app.contract_details and self.app.contract_details[req_id]:
                conId = self.app.contract_details[req_id][0].contract.conId
        if conId:
            logger.info(f"Obtained conId {conId} for {symbol}")
            return conId
        else:
            logger.error(f"No conId found for {symbol}")
            return None

    def get_option_params(self, symbol, conId=None, exchange=''):
        """
        Retrieve option parameters. exchange can be 'CBOE', 'AMEX', 'SMART', etc.
        """
        if not self.connected:
            logger.error("Not connected")
            return None

        if conId is None:
            conId = self.get_stock_conId(symbol)
            if conId is None:
                logger.error(f"Cannot resolve conId for {symbol}")
                return None

        req_id = self.app.req_id + 1
        self.app.req_id = req_id
        self.app.option_params_done.clear()
        self.app.option_params = {}

        logger.info(f"Requesting option parameters for {symbol} (conId {conId}) on exchange {exchange} (reqId {req_id})")
        self.app.reqSecDefOptParams(req_id, symbol, exchange, 'STK', conId)

        if not self.app.option_params_done.wait(timeout=30):
            logger.error(f"Timeout fetching option parameters for {symbol} on exchange {exchange}")
            return None

        params = self.app.option_params.get(req_id)
        if not params:
            logger.error(f"No option parameters received for {symbol} on exchange {exchange}")
            return None

        logger.info(f"Received {len(params['expirations'])} expirations and {len(params['strikes'])} strikes for {symbol}")
        return params

    def build_contract(self, symbol, expiry, strike, right, multiplier='100', exchange='CBOE'):
        contract = Contract()
        contract.symbol = symbol
        contract.secType = 'OPT'
        contract.exchange = exchange
        contract.currency = 'USD'
        contract.lastTradeDateOrContractMonth = expiry
        contract.strike = strike
        contract.right = right
        contract.multiplier = multiplier
        return contract

    def get_delta_for_option(self, contract, timeout=30):
        """
        Request a snapshot for the given option contract and return its delta.
        timeout: seconds to wait for tickSnapshotEnd.
        """
        req_id = self.app.req_id + 1
        self.app.req_id = req_id
        self.app.snapshot_done.clear()
        self.app.greeks[req_id] = {}

        logger.info(f"Requesting snapshot for {contract.symbol} {contract.strike} {contract.right} (reqId {req_id})")
        self.app.reqMktData(req_id, contract, '', True, False, [])

        # Wait for tickSnapshotEnd or timeout
        if not self.app.snapshot_done.wait(timeout=timeout):
            logger.warning(f"Snapshot timeout for {contract.symbol} {contract.strike} {contract.right}")
            # Even if snapshot_done wasn't set, we might have received greeks
            if req_id in self.app.greeks and 'delta' in self.app.greeks[req_id]:
                delta = self.app.greeks[req_id]['delta']
                logger.info(f"Delta received after timeout: {delta}")
            else:
                delta = None
            self.app.cancelMktData(req_id)
            return delta

        greeks = self.app.greeks.get(req_id, {})
        self.app.cancelMktData(req_id)
        delta = greeks.get('delta')
        logger.info(f"Delta = {delta}")
        return delta

    def get_option_contract_details(self, contract):
        """
        Request contract details for an option contract.
        contract: a partially specified Contract (with exchange='').
        Returns the fully resolved Contract object or None.
        """
        req_id = self.app.req_id + 1
        self.app.req_id = req_id
        self.app.contract_details_done.clear()
        self.app.contract_details[req_id] = []

        logger.info(f"Requesting contract details for option: {contract.symbol} {contract.lastTradeDateOrContractMonth} {contract.strike} {contract.right}")
        self.app.reqContractDetails(req_id, contract)

        if not self.app.contract_details_done.wait(timeout=30):
            logger.error("Timeout fetching contract details for option")
            return None

        details = self.app.contract_details.get(req_id, [])
        if details:
            # Return the contract from the first details object
            return details[0].contract
        else:
            logger.error("No contract details returned")
            return None

    def get_options_by_delta(self, symbol, delta_targets=(0.30, 0.15, 0.10), tolerance=0.03,
                             max_expiries=3, strike_range_pct=0.2, option_exchange='CBOE'):
        # 1. Get current stock price
        md = MarketDataModule(self.host, self.port, self.client_id + 100)
        if not md.connect():
            logger.error("Cannot get stock price")
            return {}
        stock_df = md.get_historical_data(symbol, duration='1 D', bar_size='1 day')
        md.disconnect()
        if stock_df is None or stock_df.empty:
            logger.error(f"No stock price for {symbol}")
            return {}
        current_price = stock_df['close'].iloc[-1]
        logger.info(f"Current {symbol} price: {current_price:.2f}")

        # 2. Get option parameters with specified exchange
        params = self.get_option_params(symbol, exchange=option_exchange)
        if not params:
            # Try alternative exchange
            logger.info(f"Trying alternative exchange AMEX for {symbol}")
            params = self.get_option_params(symbol, exchange='AMEX')
            if not params:
                return {}

        expirations = params['expirations']
        strikes = params['strikes']
        multiplier = params.get('multiplier', '100')
        exchange = params.get('exchange', option_exchange)

        expirations.sort()
        expirations = expirations[:max_expiries]

        min_strike = current_price * (1 - strike_range_pct)
        max_strike = current_price * (1 + strike_range_pct)
        strikes = [s for s in strikes if min_strike <= s <= max_strike]

        result = {dt: [] for dt in delta_targets}
        total_combos = len(expirations) * len(strikes) * 2
        logger.info(f"Testing {total_combos} option combinations for delta")

        for expiry in expirations:
            for strike in strikes:
                for right in ['C', 'P']:
                    contract = self.build_contract(symbol, expiry, strike, right,
                                                   multiplier=multiplier, exchange=exchange)
                    delta = self.get_delta_for_option(contract)
                    if delta is None:
                        continue
                    abs_delta = abs(delta)
                    for target in delta_targets:
                        if abs(abs_delta - target) <= tolerance:
                            result[target].append({
                                'symbol': symbol,
                                'expiry': expiry,
                                'strike': strike,
                                'right': right,
                                'delta': delta,
                                'underlying_price': current_price,
                                'contract': contract
                            })
                            break
                    time.sleep(0.1)

        for target in delta_targets:
            result[target].sort(key=lambda x: abs(abs(x['delta']) - target))

        return result