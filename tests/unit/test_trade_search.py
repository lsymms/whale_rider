import csv
from datetime import UTC, datetime, timedelta
import io
import json

import pytest
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.config import Settings
from backend.storage import Database
from backend.storage.monitor import MonitorStore


@pytest.fixture
def api(tmp_path):
    database = Database(tmp_path / 'whale-rider.sqlite3')
    database.migrate()
    store = MonitorStore(database)
    store.save_settings({'stock_symbols': ['AAPL', 'MSFT'], 'option_contracts': [{'instrument_id': 'AAPL-C', 'underlying': 'AAPL'}]})
    start = datetime(2026, 9, 29, 14, tzinfo=UTC)
    rows = [{'id': str(i), 'time': (start + timedelta(seconds=i)).isoformat(), 'volume': str(i), 'price': '2', 'condition': 'Auction, "X"\nvenue'} for i in range(1, 66)]
    store.ingest('stock', 'AAPL', 'AAPL', rows)
    store.ingest('stock', 'MSFT', 'MSFT', rows[:1])
    store.ingest('option', 'AAPL-C', 'AAPL', [{**rows[0], 'volume': '3'}], metadata={'multiplier': '100'})
    store.ingest('stock', 'NVDA', 'NVDA', [{**rows[0], 'volume': '100000'}])
    with TestClient(create_app(Settings('test', '127.0.0.1', 8787, tmp_path))) as client:
        yield client


def test_pagination_reaches_all_matching_trades_without_duplicates(api):
    first = api.get('/api/v1/market/biggest-trades').json()
    assert first['total'] == 67 and first['total_pages'] == 4
    assert len(first['trades']) == 20 and first['trades'][0]['instrument'] == 'AAPL-C'
    ids, quantities = [], []
    for page in range(1, 5):
        result = api.get('/api/v1/market/biggest-trades', params={'ticker': 'AAPL', 'asset_type': 'stock', 'page': page}).json()
        assert result['page'] == page and result['total'] == 65
        ids.extend(row['id'] for row in result['trades'])
        quantities.extend(int(row['quantity']) for row in result['trades'])
    assert len(ids) == len(set(ids)) == 65
    assert quantities == list(range(65, 0, -1))
    assert api.get('/api/v1/market/biggest-trades', params={'page_size': 100}).json()['total_pages'] == 1


def test_filters_combine_inclusive_ranges_and_timezone_conversion(api):
    result = api.get('/api/v1/market/biggest-trades', params={
        'ticker': 'aapl', 'asset_type': 'stock', 'instrument': 'aapl',
        'min_size': '10', 'max_size': '25', 'min_notional': '20', 'max_notional': '40',
        'observed_from': '2026-09-29T10:00:12-04:00', 'observed_to': '2026-09-29T14:00:18Z',
        'sort_by': 'size', 'sort_order': 'asc',
    })
    assert result.status_code == 200
    assert result.json()['total'] == 7
    assert [row['quantity'] for row in result.json()['trades']] == [str(i) for i in range(12, 19)]
    options = api.get('/api/v1/market/biggest-trades', params={'asset_type': 'option', 'instrument': 'AAPL-C'}).json()
    assert options['total'] == 1 and options['trades'][0]['quantity'] == '3'
    assert options['trades'][0]['notional'] == '600'


@pytest.mark.parametrize('sort_by', ['notional', 'size', 'observed_at', 'price'])
@pytest.mark.parametrize('sort_order', ['asc', 'desc'])
def test_sorting_is_deterministic(api, sort_by, sort_order):
    result = api.get('/api/v1/market/biggest-trades', params={'ticker': 'AAPL', 'asset_type': 'stock', 'sort_by': sort_by, 'sort_order': sort_order}).json()
    expected = list(range(1, 21)) if sort_order == 'asc' else list(range(65, 45, -1))
    assert [int(row['quantity']) for row in result['trades']] == expected


def test_csv_download_uses_all_filtered_pages_and_retains_metadata(api):
    filters = {'ticker': 'AAPL', 'asset_type': 'stock', 'min_size': '10', 'max_size': '20', 'sort_by': 'size', 'sort_order': 'asc', 'page': 2, 'page_size': 2}
    shown = api.get('/api/v1/market/biggest-trades', params=filters).json()
    response = api.get('/api/v1/market/trades.csv', params=filters)
    assert response.status_code == 200
    assert response.headers['content-type'].startswith('text/csv')
    assert 'attachment' in response.headers['content-disposition']
    rows = list(csv.DictReader(io.StringIO(response.text)))
    assert len(rows) == shown['total'] == 11
    assert [row['size'] for row in rows] == [str(i) for i in range(10, 21)]
    assert [row['id'] for row in rows[2:4]] == [row['id'] for row in shown['trades']]
    assert json.loads(rows[0]['tick_metadata'])['condition'] == 'Auction, "X"\nvenue'
    assert rows[0]['size_unit'] == 'shares'
    option = list(csv.DictReader(io.StringIO(api.get('/api/v1/market/trades.csv', params={'asset_type':'option'}).text)))[0]
    assert option['size_unit'] == 'contracts' and json.loads(option['contract_metadata'])['multiplier'] == '100'


@pytest.mark.parametrize('filters', [
    {'min_size': '-1'}, {'min_notional': 'NaN'}, {'max_notional': 'Infinity'},
    {'min_size': '21', 'max_size': '20'}, {'min_notional':'100', 'max_notional':'50'},
    {'observed_from': '2026-09-29T10:00:00'}, {'observed_to': 'not-a-date'},
    {'observed_from': '2026-09-30T00:00:00Z', 'observed_to': '2026-09-29T00:00:00Z'},
    {'page': 0}, {'page_size': 101}, {'sort_by': 'notional; DROP TABLE watched_ticks'},
    {'sort_order': 'sideways'}, {'asset_type': 'futures'}, {'ticker': 'NVDA'},
])
def test_invalid_queries_fail_before_json_or_csv_response(api, filters):
    assert api.get('/api/v1/market/biggest-trades', params=filters).status_code == 422
    assert api.get('/api/v1/market/trades.csv', params=filters).status_code == 422


def test_no_matches_returns_empty_page_and_header_only_csv(api):
    filters = {'min_notional': '999999999'}
    result = api.get('/api/v1/market/biggest-trades', params=filters).json()
    assert result['total'] == 0 and result['total_pages'] == 0 and result['trades'] == []
    response = api.get('/api/v1/market/trades.csv', params=filters)
    assert response.status_code == 200
    assert len(response.text.splitlines()) == 1
