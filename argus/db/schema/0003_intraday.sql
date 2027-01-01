INSERT INTO data_sources (source_id, name, kind, base_url) VALUES
    ('yfinance_intraday', 'Yahoo Finance intraday batch (via yfinance)', 'equity', 'https://query1.finance.yahoo.com')
ON CONFLICT DO NOTHING;

UPDATE assets
SET name = 'Space Exploration Technologies Corp.'
WHERE symbol = 'SPCX' AND asset_class = 'equity' AND exchange = 'US';
