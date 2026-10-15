from contextlib import closing
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from threading import Event
import time
import urllib.parse

import pytest
from fastapi.testclient import TestClient

from backend.app import create_app
from backend.config import Settings
from backend.storage import Database, RuleStore, SqliteOutbox
from backend.storage.monitor import MonitorStore
from backend.workers.alert_evaluation import PersistentAlertWorker
from backend.workers.monitor import BackendMonitor, SlidingWindowLimiter, _prioritized_contract, _round_near_money, expiration_open_interest_summary, open_interest_movers, render_open_interest_movers, render_open_interest_notifications, tick_items
from backend.adapters.webull.probe import HttpResponse, WebullClient, WebullCredentials


def store_at(tmp_path, retention=10_000):
    db = Database(tmp_path / "whale-rider.sqlite3")
    db.migrate()
    return MonitorStore(db, retention)


def tick(identifier, volume="1", **extra):
    return {"id": identifier, "time": "1790705205543", "price": "10", "volume": volume, "side": "B", "exchange": "X", **extra}


def until(predicate, timeout=4):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    assert predicate()


def test_retains_largest_10000_per_instrument_with_metadata_and_restart(tmp_path):
    store = store_at(tmp_path)
    settings = store.save_settings({"stock_symbols": ["aapl", "AAPL"], "option_chains": ["AAPL"]})
    assert store.ingest("stock", "AAPL", "AAPL", [tick(str(i), str(i + 1)) for i in range(10_005)]) == 10_005
    store.ingest("stock", "MSFT", "MSFT", [tick("other", "2")])
    store.ingest("option", "AAPL261218C00300000", "AAPL", [tick("option", "300")], metadata={"multiplier": "100", "strike_price": "300"}, feed_metadata={"delay_minutes": 0})
    restarted = MonitorStore(store.database)
    assert restarted.settings() == settings
    with closing(store.database.connect()) as db:
        assert db.execute("SELECT COUNT(*) FROM watched_ticks WHERE instrument='AAPL'").fetchone()[0] == 10_000
        assert db.execute("SELECT MIN(notional) FROM watched_ticks WHERE instrument='AAPL'").fetchone()[0] == 60
        assert db.execute("SELECT COUNT(*) FROM watched_ticks WHERE instrument='MSFT'").fetchone()[0] == 1
    rows = restarted.biggest(settings, [])['trades']
    assert rows[0]['notional'] == '300000'
    assert rows[0]['raw']['exchange'] == 'X'
    assert rows[0]['contract_metadata']['multiplier'] == '100'
    assert rows[0]['feed_metadata']['delay_minutes'] == 0
    assert rows[0]['observed_at'].startswith('2026-09-29')


def test_overlap_dedup_preserves_identical_print_multiplicity_and_scopes_ids(tmp_path):
    store = store_at(tmp_path)
    unidentified = tick('unused'); unidentified.pop('id')
    assert store.ingest('stock', 'AAPL', 'AAPL', [unidentified, unidentified]) == 2
    assert store.ingest('stock', 'AAPL', 'AAPL', [unidentified, unidentified]) == 0
    assert store.ingest('stock', 'AAPL', 'AAPL', [tick('one')]) == 1
    assert store.ingest('stock', 'MSFT', 'MSFT', [tick('one')]) == 1


def test_ingest_callback_receives_only_new_normalized_ticks_with_option_multiplier(tmp_path):
    store = store_at(tmp_path)
    events = []
    raw = tick('option-trade', '5')
    assert store.ingest('option', 'GME261002C00005000', 'GME', [raw], metadata={'multiplier': '100'}, on_append=events.append) == 1
    assert len(events) == 1
    assert events[0].notional == 5000
    assert events[0].price_multiplier == 100
    assert events[0].provenance.identity_reliable
    assert events[0].provenance.provider_event_id.startswith('receipt:option:GME261002C00005000:')
    assert store.ingest('option', 'GME261002C00005000', 'GME', [raw], metadata={'multiplier': '100'}, on_append=events.append) == 0
    assert len(events) == 1


def test_storage_receipts_allow_a03_to_aggregate_distinct_webull_http_ticks(tmp_path):
    store = store_at(tmp_path)
    RuleStore(store.database).create('gme-whale-stock', {
        'template': 'A03', 'asset_type': 'stock', 'universe': ['GME'],
        'minimum_quantity': '1', 'minimum_notional': '10000',
        'rolling_window_seconds': '60', 'destination_id': 'test-chat', 'expires_after_seconds': '60',
    })
    worker = PersistentAlertWorker(RuleStore(store.database), SqliteOutbox(store.database))
    rows = [tick(f'gme-{index}', volume, time=f'179138696{index}000') for index, volume in enumerate(('1200', '1100', '1000'))]

    assert store.ingest('stock', 'GME', 'GME', rows, on_append=lambda event: worker.process_event(event, now=datetime.now(UTC))) == 3

    history = SqliteOutbox(store.database).history()
    assert len(history) == 1
    assert '🔵 *gme\\-whale\\-stock*' in history[0].text
    assert '_1\\-minute aggregate' in history[0].text
    assert '*Observed\\-to\\-retrieved delay:*' in history[0].text
    fields = history[0].text.splitlines()[3:]
    assert fields[0].startswith('*Ticker:*')
    assert fields[1].startswith('*💰 Notional:')
    assert not any(line.startswith('*Side:*') for line in fields)


def test_malformed_tick_is_retained_with_raw_metadata(tmp_path):
    store = store_at(tmp_path)
    raw = {'price': '1', 'mystery_time': 'x', 'volume': '2', 'condition': ['a','b']}
    store.ingest('stock', 'AAPL', 'AAPL', [raw])
    with closing(store.database.connect()) as db:
        import json
        record = json.loads(db.execute('SELECT record_json FROM watched_ticks').fetchone()[0])
    assert record['raw'] == raw
    assert record['normalization_error']


def test_late_contract_metadata_adds_notional_without_duplicate(tmp_path):
    store = store_at(tmp_path)
    settings = store.save_settings({'option_contracts': [{'instrument_id': 'AAPL261218C00300000', 'underlying': 'AAPL'}]})
    store.ingest('option', 'AAPL261218C00300000', 'AAPL', [tick('one')], source='startup_history')
    import json
    with closing(store.database.connect()) as db:
        first = json.loads(db.execute('SELECT record_json FROM watched_ticks').fetchone()[0])
    assert first['notional'] is None
    assert store.biggest(settings, [])['trades'] == []
    store.enrich_contracts([{'instrument_id': 'AAPL261218C00300000', 'underlying': 'AAPL', 'metadata': {'multiplier':'10'}}])
    rows = store.biggest(settings, [])['trades']
    assert len(rows) == 1 and rows[0]['notional'] == '100'
    assert rows[0]['received_at'] == first['received_at']
    assert rows[0]['source_mode'] == 'startup_history'


class Client:
    def __init__(self):
        self.calls = []
        self.stock_seen = Event()

    def list_option_contracts(self, symbol, pagination_key=None):
        self.calls.append(('chain', symbol, pagination_key))
        item = {'symbol': f'{symbol}261218C00{300000 if pagination_key else 200000}', 'underlying_symbol': symbol, 'multiplier': '100'}
        return HttpResponse(200, {'data': [item], **({} if pagination_key else {'pagination_key': 'next'})})

    def get_stock_ticks(self, symbol):
        self.calls.append(('stock', symbol))
        self.stock_seen.set()
        return HttpResponse(200, {'symbol': symbol, 'result': [tick(symbol)]})

    def get_option_ticks(self, symbol):
        self.calls.append(('option', symbol))
        return HttpResponse(200, {'symbol': symbol, 'result': [tick(symbol)]})

    def get_option_snapshots(self, symbols):
        self.calls.append(('option-snapshots', tuple(symbols)))
        return HttpResponse(200, [{'symbol': symbol, 'open_interest': '123', 'quote_time': '1791452700000', 'bid': '1', 'ask': '2'} for symbol in symbols])

    def get_stock_premarket_bars(self, symbols):
        self.calls.append(('premarket', tuple(symbols)))
        return HttpResponse(200, {'result': []})


def test_backend_discovers_every_page_polls_options_only_and_applies_changes(tmp_path):
    store = store_at(tmp_path)
    settings = store.save_settings({'option_chains': ['AAPL']})
    client = Client()
    monitor = BackendMonitor(store, client, interval=.01)
    monitor.start()
    try:
        until(lambda: len([c for c in client.calls if c[0] == 'option']) >= 2)
        assert ('chain', 'AAPL', 'next') in client.calls
        assert len(monitor.resolved_options()) == 2
        until(lambda: len(store.biggest(settings, monitor.resolved_options())['trades']) == 2)
        store.save_settings({'stock_symbols': ['MSFT']})
        assert client.stock_seen.wait(2)
        assert monitor.resolved_options() == []
        assert monitor.status()['stock_symbols'] == ['MSFT']
        until(lambda: len(store.biggest(store.settings(), [])['trades']) == 1)
        assert store.biggest(store.settings(), [])['trades'][0]['ticker'] == 'MSFT'
    finally:
        threads = list(monitor._threads)
        monitor.stop()
    assert all(not thread.is_alive() for thread in threads)


def test_app_starts_from_saved_settings_without_browser_start_and_reloads(tmp_path):
    store = store_at(tmp_path)
    store.save_settings({'stock_symbols': ['AAPL']})
    settings = Settings('test', '127.0.0.1', 8787, tmp_path)
    first = Client()
    with TestClient(create_app(settings, monitor_client=first)) as api:
        assert first.stock_seen.wait(2)
        until(lambda: bool(api.get('/api/v1/market/biggest-trades').json()['trades']))
        saved = api.put('/api/v1/settings/watchlist', json={'stock_symbols': ['MSFT'], 'option_chains': ['AAPL']})
        assert saved.status_code == 200
        assert api.put('/api/v1/settings/watchlist', json={'stock_symbols': [4]}).status_code == 422
        assert api.get('/api/v1/settings/watchlist').json() == saved.json()
    second = Client()
    with TestClient(create_app(settings, monitor_client=second)) as api:
        assert second.stock_seen.wait(2)
        assert ('stock', 'MSFT') in second.calls
        assert api.get('/api/v1/settings/watchlist').json() == saved.json()


def test_history_requests_use_verified_maximums_and_v3():
    calls = []
    client = WebullClient(WebullCredentials('production', 'key', 'secret', 'token'), transport=lambda request: calls.append(request) or HttpResponse(200, {}))
    client.get_stock_ticks('AAPL')
    client.get_option_ticks('AAPL261218C00300000')
    client.get_option_snapshots(['AAPL261218C00300000', 'AAPL261218P00300000'])
    client.get_stock_premarket_bars(['AAPL', 'MSFT'])
    assert 'count=1000' in calls[0].path and 'symbol=AAPL' in calls[0].path
    assert 'count=1200' in calls[1].path and 'symbol=AAPL261218C00300000' in calls[1].path
    assert 'symbols=AAPL261218C00300000,AAPL261218P00300000' in calls[2].path
    import json
    assert calls[3].method == 'POST' and calls[3].path == '/market-data/stocks/bars/list'
    assert json.loads(calls[3].body)['trading_sessions'] == 'PRE'
    assert all(c.headers['x-version'] == 'v3' for c in calls)
    assert tick_items({'result': [tick('x')]}) == [tick('x')]


def test_option_priority_orders_active_then_round_strikes_then_oldest():
    now = datetime(2026, 10, 8, 16, tzinfo=UTC)
    contracts = [
        {'instrument_id': 'ACTIVE', 'underlying': 'GME', 'strike': '23'},
        {'instrument_id': 'ROUND', 'underlying': 'GME', 'strike': '25'},
        {'instrument_id': 'OLD', 'underlying': 'GME', 'strike': '24'},
    ]
    state = {
        'activity': {'ACTIVE': {'count': 100, 'latest': '2026-10-08T15:59:00+00:00'}, 'OLD': {'count': 1, 'latest': '2026-10-01T00:00:00+00:00'}},
        'refreshed': {}, 'underlying_prices': {'GME': '24.64'},
    }
    refreshed = {
        'ACTIVE': now - timedelta(minutes=2),
        'ROUND': now - timedelta(minutes=3),
        'OLD': now - timedelta(minutes=20),
    }
    assert _prioritized_contract(contracts, state, refreshed, now)['instrument_id'] == 'ACTIVE'
    del state['activity']['ACTIVE']
    assert _prioritized_contract(contracts, state, refreshed, now)['instrument_id'] == 'OLD'
    state['activity'].clear()
    assert _prioritized_contract(contracts, state, refreshed, now)['instrument_id'] == 'ROUND'


def test_option_polling_state_uses_persisted_activity_refresh_and_latest_stock_price(tmp_path):
    store = store_at(tmp_path)
    store.ingest('option', 'GME-C', 'GME', [tick('option-one'), tick('option-two')], metadata={'multiplier': '100'})
    store.ingest('stock', 'GME', 'GME', [tick('newer', time='1790705206000', price='24.64'), tick('older', time='1790705205000', price='20')])
    store.record_coverage('option', 'GME-C', {'last_attempt_at': '2026-10-08T15:00:00+00:00'})

    state = store.option_polling_state(['GME-C'])

    assert state['activity']['GME-C']['count'] == 2
    assert state['refreshed']['GME-C'] == '2026-10-08T15:00:00+00:00'
    assert state['underlying_prices']['GME'] == '24.64'


def test_daily_open_interest_is_persisted_once_per_contract_and_date(tmp_path):
    store = store_at(tmp_path)
    contract = {'instrument_id': 'GME261002C00025000', 'underlying': 'GME'}
    assert store.save_open_interest([contract], [{'symbol': contract['instrument_id'], 'open_interest': '120', 'quote_time': '1'}], '2026-10-08', '2026-10-08T13:45:00+00:00') == 1
    assert store.open_interest_missing([contract['instrument_id']], '2026-10-08') == []
    store.save_open_interest([contract], [{'symbol': contract['instrument_id'], 'open_interest': '125', 'quote_time': '2'}], '2026-10-08', '2026-10-08T14:45:00+00:00')
    history = store.open_interest_history(contract['instrument_id'])
    assert len(history) == 1 and history[0]['open_interest'] == 125 and history[0]['quote_time'] == '2'
    assert store.open_interest_options(['AAA-NO-HISTORY', contract['instrument_id']]) == [contract['instrument_id'], 'AAA-NO-HISTORY']
    store.save_open_interest([contract], [{'symbol': contract['instrument_id'], 'open_interest': '150'}], '2026-10-09', '2026-10-09T13:45:00+00:00')
    assert store.open_interest_catalog([contract]) == [{
        'instrument': contract['instrument_id'], 'underlying': 'GME', 'expiry': '2026-10-02', 'right': 'CALL',
        'strike': '25', 'latest_open_interest': 150, 'open_interest_change': 25, 'latest_sample_date': '2026-10-09',
    }]


def test_backend_can_collect_open_interest_for_an_explicit_date(tmp_path):
    store = store_at(tmp_path)
    store.save_settings({'option_contracts': [{'instrument_id': 'GME261002C00025000', 'underlying': 'GME'}]})
    monitor = BackendMonitor(store, Client(), interval=.01)

    result = monitor.collect_open_interest('2026-10-08')

    assert result == {'sample_date': '2026-10-08', 'requested': 1, 'saved': 1, 'remaining': 0, 'failed_batches': 0, 'notification_queued': False}
    assert store.open_interest_history('GME261002C00025000')[0]['open_interest'] == 123


def test_daily_oi_report_is_queued_when_some_contracts_are_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv('TELEGRAM_BOT_TOKEN', 'test-token')
    monkeypatch.setenv('TELEGRAM_CHAT_ID', 'test-chat')
    monkeypatch.setattr('backend.workers.monitor._new_york_time', lambda _: datetime(2026, 10, 14, 10, tzinfo=UTC))
    store = store_at(tmp_path)
    contracts = [
        {'instrument_id': 'GME261002C00025000', 'underlying': 'GME'},
        {'instrument_id': 'GME261002P00025000', 'underlying': 'GME'},
    ]
    store.save_settings({'option_contracts': contracts})
    call = {**contracts[0], 'expiry': '2026-10-02', 'right': 'CALL', 'strike': '25'}
    put = {**contracts[1], 'expiry': '2026-10-02', 'right': 'PUT', 'strike': '25'}
    store.record_option_contracts([call], '2026-10-13T13:00:00+00:00', '2026-10-13')
    store.record_option_contracts([call, put], '2026-10-14T13:00:00+00:00', '2026-10-14')

    class PartialClient(Client):
        def get_option_snapshots(self, symbols):
            return HttpResponse(200, [{'symbol': symbols[0], 'open_interest': '123', 'quote_time': '1791452700000'}])

    monitor = BackendMonitor(store, PartialClient(), interval=.01)
    today = '2026-10-14'

    result = monitor.collect_open_interest(today)

    assert result['saved'] == 1
    assert result['remaining'] == 1
    assert result['notification_queued'] is True
    messages = SqliteOutbox(store.database).history()
    assert messages
    assert 'Coverage: 1 of 2 tracked contracts; 1 unavailable for this update' in messages[-1].text.replace('\\', '')
    strike_message = next(item.text for item in messages if '*New Strikes*' in item.text)
    assert 'GME' in strike_message and 'Oct 02, 2026' in strike_message and 'PUT' in strike_message and '$25.00' in strike_message
    assert 'CALL' not in strike_message
    assert [item['instrument'] for item in store.new_option_contracts(today, (row['instrument_id'] for row in contracts))] == [contracts[1]['instrument_id']]


def test_restart_recovers_current_prices_for_oi_top_movers(tmp_path, monkeypatch):
    monkeypatch.setenv('TELEGRAM_BOT_TOKEN', 'test-token')
    monkeypatch.setenv('TELEGRAM_CHAT_ID', 'test-chat')
    monkeypatch.setattr('backend.workers.monitor._new_york_time', lambda _: datetime(2026, 10, 14, 10, tzinfo=UTC))
    store = store_at(tmp_path)
    contract = {'instrument_id': 'GME261002C00025000', 'underlying': 'GME'}
    store.save_settings({'option_contracts': [contract]})
    store.save_open_interest([contract], [{'symbol': contract['instrument_id'], 'open_interest': '100'}], '2026-10-13', '2026-10-13T14:00:00+00:00')
    store.save_open_interest([contract], [{'symbol': contract['instrument_id'], 'open_interest': '150'}], '2026-10-14', '2026-10-14T14:00:00+00:00')
    client = Client()
    monitor = BackendMonitor(store, client, interval=.01)

    result = monitor.collect_open_interest('2026-10-14')

    assert result['requested'] == 0
    assert ('option-snapshots', (contract['instrument_id'],)) in client.calls
    lead = next(item for item in SqliteOutbox(store.database).history() if 'Open interest top movers' in item.text)
    assert 'GME $25 Call expiring 10/02/2026' in lead.text
    assert '+50' in lead.text and '$7,500.00' in lead.text


def test_oi_movers_rank_positive_and_negative_estimated_notional():
    contracts = [
        {'instrument_id': 'GME261009C00025000', 'underlying': 'GME'},
        {'instrument_id': 'GME261009P00020000', 'underlying': 'GME'},
        {'instrument_id': 'GME261009C00030000', 'underlying': 'GME'},
    ]
    catalog = [
        {'instrument': contracts[0]['instrument_id'], 'open_interest_change': 100, 'latest_open_interest': 1234},
        {'instrument': contracts[1]['instrument_id'], 'open_interest_change': -200, 'latest_open_interest': 5678},
        {'instrument': contracts[2]['instrument_id'], 'open_interest_change': 20, 'latest_open_interest': 90},
    ]
    snapshots = [
        {'symbol': contracts[0]['instrument_id'], 'bid': '2', 'ask': '4'},
        {'symbol': contracts[1]['instrument_id'], 'bid': '1', 'ask': '2'},
        {'symbol': contracts[2]['instrument_id'], 'bid': '10', 'ask': '12'},
    ]
    movers = open_interest_movers(contracts, snapshots, catalog, limit=1)
    assert [item['instrument'] for item in movers] == ['GME261009C00025000', 'GME261009P00020000']
    assert movers[0]['estimated_notional'] == Decimal('30000')
    assert movers[1]['estimated_notional'] == Decimal('-30000')
    assert [item['current_open_interest'] for item in movers] == [1234, 5678]
    text = render_open_interest_movers('2026-10-09', movers)
    assert '_Estimated notional \\= OI change × current midpoint × 100_' in text
    assert all(marker not in text for marker in ('🟢', '🔴', '🔵', '🟣', '⚪'))
    table_lines = text.split('```')[1].strip('\n').splitlines()
    assert all('   ' not in line for line in table_lines)
    assert all(header in table_lines[0] for header in ('ΔOI', 'Current OI', 'Type', 'Contract', 'Mid', 'Est. Notional'))
    assert '+100' in table_lines[1] and '1,234' in table_lines[1] and 'CALL' in table_lines[1] and 'GME $25 Call expiring 10/09/2026' in table_lines[1] and '+$30,000.00' in table_lines[1]
    assert '-200' in table_lines[2] and '5,678' in table_lines[2] and 'PUT' in table_lines[2] and 'GME $20 Put expiring 10/09/2026' in table_lines[2] and '-$30,000.00' in table_lines[2]


def test_oi_notification_summarizes_every_expiration_with_max_pain():
    catalog = [
        {'underlying': 'GME', 'expiry': '2026-10-16', 'right': 'CALL', 'strike': '20', 'latest_open_interest': 100, 'open_interest_change': 10},
        {'underlying': 'GME', 'expiry': '2026-10-16', 'right': 'CALL', 'strike': '30', 'latest_open_interest': 200, 'open_interest_change': -5},
        {'underlying': 'GME', 'expiry': '2026-10-16', 'right': 'PUT', 'strike': '20', 'latest_open_interest': 50, 'open_interest_change': 7},
        {'underlying': 'GME', 'expiry': '2026-10-16', 'right': 'PUT', 'strike': '30', 'latest_open_interest': 300, 'open_interest_change': -20},
        {'underlying': 'GME', 'expiry': '2026-10-23', 'right': 'CALL', 'strike': '25', 'latest_open_interest': 40},
        {'underlying': 'GME', 'expiry': '2026-10-23', 'right': 'PUT', 'strike': '25', 'latest_open_interest': 20},
    ]

    summary = expiration_open_interest_summary(catalog, {'GME': '27.19'})

    assert [item['expiry'] for item in summary] == ['2026-10-16', '2026-10-23']
    assert summary[0] == {
        'underlying': 'GME', 'expiry': '2026-10-16', 'call_itm': 100, 'call_otm': 200,
        'call_oi_change': 5, 'put_itm': 300, 'put_otm': 50, 'put_oi_change': -13, 'max_pain': Decimal('30'),
        'put_call_ratio': Decimal('350') / Decimal('300'),
        'price_vs_max_pain': (Decimal('27.19') / Decimal('30') - 1) * 100,
    }
    text = render_open_interest_movers('2026-10-13', [], summary)
    assert '*GME open interest by expiration*' in text
    assert all(header in text for header in ('Expiration', 'C ITM', 'C OTM', 'C ΔOI', 'P ITM', 'P OTM', 'P ΔOI', 'MaxPain', 'P/C', 'Px/MP'))
    assert 'Oct 16, 2026' in text and 'Oct 23, 2026' in text
    table_lines = text.split('```')[1].strip('\n').splitlines()
    assert all('   ' not in line for line in table_lines)
    assert all(value in table_lines[1] for value in ('Oct 16, 2026', '100', '200', '+5', '300', '50', '-13', '30.00', '1.17', '-9.4%'))
    assert table_lines[2].count('—') == 2
    many_expirations = [{**summary[0], 'expiry': f'2027-{month:02d}-16'} for month in range(1, 13)] * 3
    messages = render_open_interest_notifications('2026-10-13', [], many_expirations)
    assert len(messages) == 3
    assert all(len(message) < 3900 for message in messages)
    assert sum(message.count(', 2027') for message in messages) == 36


def test_telegram_transport_requests_markdown_v2(monkeypatch):
    captured = {}

    class Response:
        def __enter__(self): return self
        def __exit__(self, *_): return None
        def read(self): return b'{"ok":true,"result":{"message_id":42}}'

    def urlopen(request, timeout):
        captured.update(urllib.parse.parse_qs(request.data.decode()))
        return Response()

    monkeypatch.setattr('backend.workers.monitor.urllib.request.urlopen', urlopen)
    message_id = BackendMonitor._telegram_transport('token')('chat', '*Readable*')

    assert message_id == '42'
    assert captured['parse_mode'] == ['MarkdownV2']
    assert captured['text'] == ['*Readable*']


def test_telegram_transport_logs_rejection_and_sends_plain_text_alert(monkeypatch, capsys):
    requests = []

    class Response:
        def __init__(self, body): self.body = body
        def __enter__(self): return self
        def __exit__(self, *_): return None
        def read(self): return self.body

    responses = iter([
        Response(b'{"ok":false,"description":"Bad Request: can not parse entities"}'),
        Response(b'{"ok":true,"result":{"message_id":43}}'),
    ])

    def urlopen(request, timeout):
        requests.append(urllib.parse.parse_qs(request.data.decode()))
        return next(responses)

    monkeypatch.setattr('backend.workers.monitor.urllib.request.urlopen', urlopen)

    with pytest.raises(PermissionError, match='can not parse entities'):
        BackendMonitor._telegram_transport('token')('chat', '*Broken')

    assert 'can not parse entities' in capsys.readouterr().out
    assert requests[0]['parse_mode'] == ['MarkdownV2']
    assert 'parse_mode' not in requests[1]
    assert requests[1]['text'][0].startswith('⚠️ Whale Rider notification delivery failed')


def test_round_strike_bands_follow_underlying_price():
    contract = lambda strike: {'strike': str(strike), 'metadata': {}}
    assert _round_near_money(contract(5), '8')
    assert _round_near_money(contract(25), '24.64')
    assert not _round_near_money(contract(24), '24.64')
    assert _round_near_money(contract(120), '125')
    assert not _round_near_money(contract(125), '125')
    assert not _round_near_money(contract(25), '100')  # outside the 50% band


def test_sliding_window_limiter_blocks_requests_beyond_internal_cap():
    stop = Event()
    limiter = SlidingWindowLimiter(2, 60, stop)
    assert limiter.acquire() and limiter.acquire()
    completed = Event()
    thread = __import__('threading').Thread(target=lambda: (limiter.acquire(), completed.set()))
    thread.start()
    assert not completed.wait(.05)
    stop.set()
    thread.join(1)
    assert completed.is_set()


@pytest.mark.parametrize('asset,instrument', [('stock', 'AAPL'), ('option', 'AAPL261218C00300000')])
@pytest.mark.parametrize('provider_ids', [True, False])
@pytest.mark.parametrize('unseen_time', ['1790705205000', '1790705205543'])
def test_restart_skips_processed_and_pruned_ticks_but_accepts_unseen_ticks(tmp_path, asset, instrument, provider_ids, unseen_time):
    store = store_at(tmp_path, retention=2)
    original = [tick('one', '1'), tick('two', '2'), tick('three', '3')]
    if not provider_ids:
        for row in original:
            row.pop('id')
    assert store.ingest(asset, instrument, 'AAPL', original, metadata={'multiplier': '100'}) == 3
    with closing(store.database.connect()) as db:
        before = [tuple(row) for row in db.execute('SELECT id,record_json FROM watched_ticks ORDER BY id')]
    restarted = MonitorStore(store.database, retention=2)
    assert restarted.has_ingestion_history(asset, instrument)
    assert restarted.ingest(asset, instrument, 'AAPL', original, metadata={'multiplier': '100'}) == 0
    with closing(store.database.connect()) as db:
        assert [tuple(row) for row in db.execute('SELECT id,record_json FROM watched_ticks ORDER BY id')] == before
        assert db.execute('SELECT COUNT(*) FROM tick_ingestion_receipts').fetchone()[0] == 3
    # A previously unseen print at the same timestamp must not be discarded by
    # a timestamp watermark. The same applies to late, older provider reports.
    unseen = tick('four', '4', time=unseen_time)
    if not provider_ids:
        unseen.pop('id')
    assert restarted.ingest(asset, instrument, 'AAPL', [*original, unseen], metadata={'multiplier': '100'}) == 1
    assert restarted.ingest(asset, instrument, 'AAPL', [*original, unseen], metadata={'multiplier': '100'}) == 0


def test_metadata_enrichment_is_not_counted_as_new_ingestion(tmp_path):
    store = store_at(tmp_path)
    assert store.ingest('option', 'AAPL-C', 'AAPL', [tick('one')]) == 1
    assert MonitorStore(store.database).ingest('option', 'AAPL-C', 'AAPL', [tick('one')], metadata={'multiplier': '100'}) == 0
    with closing(store.database.connect()) as db:
        assert db.execute('SELECT notional FROM watched_ticks').fetchone()[0] == 1000


def test_enrichment_preserves_pruned_batch_occurrence_identities(tmp_path):
    store = store_at(tmp_path, retention=2)
    raw = tick('unused'); raw.pop('id')
    assert store.ingest('option', 'AAPL-C', 'AAPL', [raw, raw, raw]) == 3
    with closing(store.database.connect()) as db:
        before = [tuple(row) for row in db.execute('SELECT id,identity FROM watched_ticks ORDER BY id')]
    restarted = MonitorStore(store.database, retention=2)
    restarted.enrich_contracts([{'instrument_id':'AAPL-C', 'underlying':'AAPL', 'metadata':{'multiplier':'100'}}])
    assert restarted.ingest('option', 'AAPL-C', 'AAPL', [raw, raw, raw], metadata={'multiplier':'100'}) == 0
    with closing(store.database.connect()) as db:
        assert [tuple(row) for row in db.execute('SELECT id,identity FROM watched_ticks ORDER BY id')] == before
        assert [row[0] for row in db.execute('SELECT notional FROM watched_ticks')] == [1000, 1000]
        assert db.execute('SELECT COUNT(*) FROM tick_ingestion_receipts').fetchone()[0] == 3


def test_receipts_and_startup_state_roll_back_if_payload_write_fails(tmp_path):
    import sqlite3
    store = store_at(tmp_path)
    with closing(store.database.connect()) as db, db:
        db.execute("CREATE TRIGGER fail_ingest BEFORE INSERT ON watched_ticks BEGIN SELECT RAISE(ABORT, 'test failure'); END")
    with pytest.raises(sqlite3.IntegrityError):
        store.ingest('stock', 'AAPL', 'AAPL', [tick('one')])
    assert not MonitorStore(store.database).has_ingestion_history('stock', 'AAPL')
    with closing(store.database.connect()) as db, db:
        assert db.execute('SELECT COUNT(*) FROM tick_ingestion_receipts').fetchone()[0] == 0
        db.execute('DROP TRIGGER fail_ingest')
    assert store.ingest('stock', 'AAPL', 'AAPL', [tick('one')]) == 1


def test_restart_catchup_does_not_repeat_initial_history(tmp_path):
    store = store_at(tmp_path)
    store.save_settings({'stock_symbols': ['AAPL']})
    first = BackendMonitor(store, Client(), interval=.01)
    first.start()
    try:
        until(lambda: bool(store.coverage()))
        assert store.coverage()[0]['ingestion_mode'] == 'startup_history'
        assert store.coverage()[0]['appended_ticks'] == 1
    finally:
        first.stop()
    second = BackendMonitor(MonitorStore(store.database), Client(), interval=.01)
    second.start()
    try:
        until(lambda: store.coverage()[0].get('ingestion_mode') == 'restart_catchup')
        assert store.coverage()[0]['appended_ticks'] == 0
    finally:
        second.stop()


def test_upgrade_seeds_receipts_and_empty_successful_history(tmp_path):
    import json
    from pathlib import Path
    old_migrations = tmp_path / 'old-migrations'
    old_migrations.mkdir()
    migrations = Path(__file__).resolve().parents[2] / 'migrations'
    for name in ('001_foundation.sql', '002_alert_rules_and_outbox.sql', '003_market_monitor.sql'):
        (old_migrations / name).write_text((migrations / name).read_text())
    database = Database(tmp_path / 'upgrade.sqlite3', old_migrations)
    database.migrate()
    with closing(database.connect()) as db, db:
        db.execute("INSERT INTO watched_ticks(asset_type,instrument,underlying,identity,record_json) VALUES('stock','AAPL','AAPL','id:one','{}')")
        db.execute('INSERT INTO monitor_coverage VALUES(?,?,?)', ('option', 'AAPL-C', json.dumps({'state':'available_window'})))
    database = Database(database.database_path)
    database.migrate()
    store = MonitorStore(database)
    assert store.has_ingestion_history('stock', 'AAPL')
    assert store.has_ingestion_history('option', 'AAPL-C')
    assert store.ingest('stock', 'AAPL', 'AAPL', [tick('one')]) == 0
