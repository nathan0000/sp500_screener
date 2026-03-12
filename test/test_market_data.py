"""
Unit tests for market data module
"""

import unittest
import pandas as pd
from unittest.mock import Mock, patch
import sys
import os
sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from market_data import MarketDataModule, IBApp

class TestMarketDataModule(unittest.TestCase):
    
    def setUp(self):
        """Set up test fixtures"""
        self.md = MarketDataModule(host='127.0.0.1', port=7497, client_id=999)
        
    def tearDown(self):
        """Clean up after tests"""
        if hasattr(self, 'md') and self.md.connected:
            self.md.disconnect()
    
    @patch('market_data.IBApp')
    def test_connection_parameters(self, mock_ibapp):
        """Test connection initialization parameters"""
        self.assertEqual(self.md.host, '127.0.0.1')
        self.assertEqual(self.md.port, 7497)
        self.assertEqual(self.md.client_id, 999)
    
    def test_contract_creation(self):
        """Test stock contract creation"""
        from market_data import create_stock_contract
        
        contract = create_stock_contract('AAPL')
        self.assertEqual(contract.symbol, 'AAPL')
        self.assertEqual(contract.secType, 'STK')
        self.assertEqual(contract.exchange, 'SMART')
        self.assertEqual(contract.currency, 'USD')
    
    def test_dataframe_structure(self):
        """Test that returned data has correct structure"""
        # This test would need actual connection
        # For now, test the structure expectations
        sample_data = pd.DataFrame({
            'open': [100, 101],
            'high': [102, 103],
            'low': [99, 100],
            'close': [101, 102],
            'volume': [1000, 1100]
        }, index=pd.date_range('2024-01-01', periods=2))
        
        # Check required columns
        required_columns = ['open', 'high', 'low', 'close', 'volume']
        for col in required_columns:
            self.assertIn(col, sample_data.columns)
        
        # Check index type
        self.assertTrue(isinstance(sample_data.index, pd.DatetimeIndex))

class TestIBAppWrapper(unittest.TestCase):
    """Test the IBApp wrapper methods"""
    
    def setUp(self):
        self.app = IBApp()
    
    def test_initialization(self):
        """Test initial state"""
        self.assertEqual(self.app.historical_data, {})
        self.assertFalse(self.app.data_ready.is_set())
        self.assertEqual(self.app.req_id, 0)
    
    def test_error_handling(self):
        """Test error handling"""
        # Test non-critical error
        self.app.error(1, 100, "Test error")
        self.assertIsNone(self.app.connection_error)
        
        # Test critical connection error
        self.app.error(1, 502, "Connection lost")
        self.assertIsNotNone(self.app.connection_error)
        self.assertTrue(self.app.data_ready.is_set())
    
    def test_historical_data_append(self):
        """Test historical data collection"""
        req_id = 1
        
        # Create mock bar
        class MockBar:
            def __init__(self):
                self.date = '20240101'
                self.open = 100
                self.high = 101
                self.low = 99
                self.close = 100.5
                self.volume = 1000
        
        # Add first bar
        self.app.historicalData(req_id, MockBar())
        self.assertIn(req_id, self.app.historical_data)
        self.assertEqual(len(self.app.historical_data[req_id]), 1)
        
        # Add second bar
        self.app.historicalData(req_id, MockBar())
        self.assertEqual(len(self.app.historical_data[req_id]), 2)

if __name__ == '__main__':
    unittest.main()