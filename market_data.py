"""
Market Data Module for IBKR Integration
Handles connection, historical data retrieval, and real-time data
"""

import time
import threading
import pandas as pd
import numpy as np
from datetime import datetime, timedelta
from ibapi.client import EClient
from ibapi.wrapper import EWrapper
from ibapi.contract import Contract
from ibapi.common import BarData
import logging

# Set up logging
logging.basicConfig(level=logging.INFO, 
                   format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

class IBApp(EWrapper, EClient):
    """Interactive Brokers API wrapper"""
    
    def __init__(self):
        EClient.__init__(self, self)
        self.historical_data = {}
        self.data_ready = threading.Event()
        self.req_id = 0
        self.connected = False
        self.connection_error = None
        
    def error(self, reqId, errorCode, errorString, *args):
        """Handle errors from TWS/IB Gateway – accepts any number of extra args."""
        error_msg = f"Error: {errorCode} - {errorString}"
        if args:
            error_msg += f" Extra: {args}"
        logger.error(error_msg)

        # Critical connection errors
        if errorCode in [502, 504, 506, 2103, 2105]:
            self.connection_error = error_msg
            self.data_ready.set()
    
    def nextValidId(self, orderId):
        """Receives next valid order ID - indicates successful connection"""
        super().nextValidId(orderId)
        self.nextOrderId = orderId
        self.connected = True
        logger.info(f"Connected successfully. Next Order ID: {orderId}")
        
    def historicalData(self, reqId, bar: BarData):
        """Receives historical data bars"""
        if reqId not in self.historical_data:
            self.historical_data[reqId] = []
        
        self.historical_data[reqId].append({
            'date': bar.date,
            'open': bar.open,
            'high': bar.high,
            'low': bar.low,
            'close': bar.close,
            'volume': bar.volume
        })
    
    def historicalDataEnd(self, reqId, start: str, end: str):
        """Marks end of historical data reception"""
        logger.info(f"Historical data complete for reqId {reqId}")
        self.data_ready.set()

def create_stock_contract(symbol):
    """Create IBKR contract for a stock"""
    contract = Contract()
    contract.symbol = symbol
    contract.secType = 'STK'
    contract.exchange = 'SMART'
    contract.currency = 'USD'
    contract.primaryExchange = 'NASDAQ'  # or 'NYSE' - SMART will route correctly
    return contract

class MarketDataModule:
    """Main class for retrieving market data from IBKR"""
    
    def __init__(self, host='192.168.1.116', port=4002, client_id=1):
        self.host = host
        self.port = port
        self.client_id = client_id
        self.app = IBApp()
        self.connected = False
        
    def connect(self):
        """Connect to TWS/IB Gateway"""
        try:
            self.app.connect(self.host, self.port, self.client_id)
            
            # Start the socket thread
            api_thread = threading.Thread(target=self.run_loop, daemon=True)
            api_thread.start()
            
            # Wait for connection confirmation
            timeout = 10
            start_time = time.time()
            while not self.app.connected and time.time() - start_time < timeout:
                time.sleep(0.1)
            
            if self.app.connected:
                self.connected = True
                logger.info(f"Connected to IBKR at {self.host}:{self.port}")
                return True
            else:
                logger.error("Connection timeout - check TWS/IB Gateway settings")
                return False
                
        except Exception as e:
            logger.error(f"Connection failed: {e}")
            return False
    
    def run_loop(self):
        """Run the API message processing loop"""
        try:
            self.app.run()
        except Exception as e:
            logger.error(f"Error in run loop: {e}")
    
    def disconnect(self):
        """Disconnect from TWS/IB Gateway"""
        if self.connected:
            self.app.disconnect()
            self.connected = False
            logger.info("Disconnected from IBKR")
    
    def get_historical_data(self, symbol, duration='1 M', bar_size='1 day', 
                           what_to_show='TRADES', use_rth=True):
        """
        Retrieve historical data for a symbol
        
        Parameters:
        - symbol: Stock symbol
        - duration: e.g., '1 D', '1 W', '1 M', '1 Y'
        - bar_size: e.g., '1 min', '5 mins', '1 hour', '1 day'
        - what_to_show: 'TRADES', 'MIDPOINT', 'BID', 'ASK'
        - use_rth: Use Regular Trading Hours only
        """
        if not self.connected:
            logger.error("Not connected to IBKR")
            return None
        
        # Reset data ready event
        self.app.data_ready.clear()
        self.app.historical_data = {}
        
        # Create contract and request ID
        contract = create_stock_contract(symbol)
        req_id = self.app.req_id + 1
        self.app.req_id = req_id
        
        logger.info(f"Requesting historical data for {symbol} (reqId: {req_id})")
        
        # Make the request
        self.app.reqHistoricalData(
            reqId=req_id,
            contract=contract,
            endDateTime="",
            durationStr=duration,
            barSizeSetting=bar_size,
            whatToShow=what_to_show,
            useRTH=int(use_rth),
            formatDate=1,
            keepUpToDate=False,
            chartOptions=[]
        )
        
        # Wait for data with timeout
        timeout = 30  # seconds
        if not self.app.data_ready.wait(timeout=timeout):
            logger.error(f"Timeout waiting for historical data for {symbol}")
            return None
        
        # Process and return data
        if req_id in self.app.historical_data:
            data = self.app.historical_data[req_id]
            df = pd.DataFrame(data)
            
            # --- Robust date parsing for IB date strings ---
            # IB daily: "yyyyMMdd" ; intraday: "yyyyMMdd HH:mm:ss Timezone"
            # Remove any trailing timezone (e.g., " US/Eastern") if present
            if df['date'].dtype == object:  # only if it's string
                # Use regex to remove a space followed by a timezone name (letters and slashes)
                df['date'] = df['date'].str.replace(r'\s+[A-Za-z/]+$', '', regex=True)
                # Now convert to datetime (pandas will infer format)
                df['date'] = pd.to_datetime(df['date'], errors='coerce')
                # Drop any rows where date conversion failed (should not happen)
                df = df.dropna(subset=['date'])
            else:
                df['date'] = pd.to_datetime(df['date'], errors='coerce')
            
            df.set_index('date', inplace=True)
            logger.info(f"Retrieved {len(df)} bars for {symbol}")
            return df
        else:
            logger.error(f"No data received for {symbol}")
            return None
    
    def get_multiple_symbols_data(self, symbols, duration='1 M', bar_size='1 day'):
        """
        Retrieve historical data for multiple symbols
        """
        results = {}
        
        for i, symbol in enumerate(symbols):
            logger.info(f"Processing {i+1}/{len(symbols)}: {symbol}")
            
            df = self.get_historical_data(symbol, duration, bar_size)
            if df is not None and not df.empty:
                results[symbol] = df
                
            # Small delay to avoid overwhelming the API
            time.sleep(0.5)
        
        logger.info(f"Successfully retrieved data for {len(results)}/{len(symbols)} symbols")
        return results

# Test functions
def test_single_symbol():
    """Test retrieving data for a single symbol"""
    print("\n" + "="*60)
    print("TEST 1: Single Symbol Data Retrieval")
    print("="*60)
    
    md = MarketDataModule()
    
    try:
        # Connect to IBKR
        if not md.connect():
            print("❌ Failed to connect to IBKR")
            return False
        
        # Test with AAPL
        symbol = 'AAPL'
        print(f"\n📊 Retrieving data for {symbol}...")
        
        df = md.get_historical_data(symbol, duration='1 M', bar_size='1 day')
        
        if df is not None and not df.empty:
            print(f"✅ Success! Retrieved {len(df)} days of data")
            print(f"\nFirst 5 rows:")
            print(df.head())
            print(f"\nLast 5 rows:")
            print(df.tail())
            print(f"\nData statistics:")
            print(f"Date range: {df.index.min()} to {df.index.max()}")
            print(f"Close price range: ${df['close'].min():.2f} - ${df['close'].max():.2f}")
            return True
        else:
            print("❌ Failed to retrieve data")
            return False
            
    finally:
        md.disconnect()

def test_multiple_symbols():
    """Test retrieving data for multiple symbols"""
    print("\n" + "="*60)
    print("TEST 2: Multiple Symbols Data Retrieval")
    print("="*60)
    
    md = MarketDataModule()
    
    try:
        if not md.connect():
            print("❌ Failed to connect to IBKR")
            return False
        
        # Test with a small subset of symbols
        test_symbols = ['AAPL', 'MSFT', 'GOOGL']
        print(f"\n📊 Retrieving data for {len(test_symbols)} symbols: {test_symbols}")
        
        results = md.get_multiple_symbols_data(test_symbols, duration='1 M', bar_size='1 day')
        
        print(f"\n✅ Retrieved data for {len(results)} symbols")
        for symbol, df in results.items():
            print(f"\n{symbol}: {len(df)} days, Close range: ${df['close'].min():.2f} - ${df['close'].max():.2f}")
        
        return len(results) > 0
        
    finally:
        md.disconnect()

def test_error_handling():
    """Test error handling with invalid symbols"""
    print("\n" + "="*60)
    print("TEST 3: Error Handling")
    print("="*60)
    
    md = MarketDataModule()
    
    try:
        if not md.connect():
            print("❌ Failed to connect to IBKR")
            return False
        
        # Test with invalid symbol
        invalid_symbol = 'INVALID123'
        print(f"\n📊 Testing with invalid symbol: {invalid_symbol}")
        
        df = md.get_historical_data(invalid_symbol)
        
        if df is None or df.empty:
            print("✅ Correctly handled invalid symbol (returned None/empty)")
        else:
            print("❌ Unexpectedly got data for invalid symbol")
            return False
        
        # Test with different timeframes
        print(f"\n📊 Testing with different timeframes for AAPL...")
        
        timeframes = [
            ('5 D', '5 mins', '5 days of 5-min bars'),
            ('1 M', '1 hour', '1 month of hourly bars'),
            ('6 M', '1 day', '6 months of daily bars')
        ]
        
        for duration, bar_size, description in timeframes:
            print(f"\nTesting: {description}")
            df = md.get_historical_data('AAPL', duration=duration, bar_size=bar_size)
            
            if df is not None and not df.empty:
                print(f"✅ Success: {len(df)} bars retrieved")
            else:
                print(f"❌ Failed for {description}")
        
        return True
        
    finally:
        md.disconnect()

def test_connection_management():
    """Test connection and disconnection"""
    print("\n" + "="*60)
    print("TEST 4: Connection Management")
    print("="*60)
    
    md = MarketDataModule()
    
    # Test connection
    print("\n📊 Testing connection...")
    if md.connect():
        print("✅ Connected successfully")
        print(f"Connection status: {md.connected}")
    else:
        print("❌ Connection failed")
        return False
    
    # Test reconnect
    print("\n📊 Testing disconnect and reconnect...")
    md.disconnect()
    print(f"After disconnect - Connected: {md.connected}")
    
    if md.connect():
        print("✅ Reconnected successfully")
        print(f"Connection status: {md.connected}")
    else:
        print("❌ Reconnection failed")
        return False
    
    md.disconnect()
    print(f"✅ Final disconnect - Connected: {md.connected}")
    return True

def run_all_tests():
    """Run all test functions"""
    print("\n" + "🚀"*30)
    print("STARTING MARKET DATA MODULE TESTS")
    print("🚀"*30 + "\n")
    
    # Test 1: Single symbol
    test1_result = test_single_symbol()
    
    # Test 2: Multiple symbols
    test2_result = test_multiple_symbols()
    
    # Test 3: Error handling
    test3_result = test_error_handling()
    
    # Test 4: Connection management
    test4_result = test_connection_management()
    
    # Summary
    print("\n" + "="*60)
    print("TEST SUMMARY")
    print("="*60)
    print(f"Test 1 (Single Symbol): {'✅ PASS' if test1_result else '❌ FAIL'}")
    print(f"Test 2 (Multiple Symbols): {'✅ PASS' if test2_result else '❌ FAIL'}")
    print(f"Test 3 (Error Handling): {'✅ PASS' if test3_result else '❌ FAIL'}")
    print(f"Test 4 (Connection Management): {'✅ PASS' if test4_result else '❌ FAIL'}")
    
    if all([test1_result, test2_result, test3_result, test4_result]):
        print("\n🎉 ALL TESTS PASSED! Market data module is ready.")
    else:
        print("\n⚠️ Some tests failed. Please check the errors above.")

if __name__ == "__main__":
    run_all_tests()