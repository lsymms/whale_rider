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
from backend.workers.monitor import BackendMonitor, SlidingWindowLimiter, expiration_open_interest_summary, open_interest_movers, render_open_interest_movers, render_open_interest_notifications, tick_items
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


def test_option_polling_state_uses_persisted_activity_refresh_and_latest_stock_price(tmp_path):
    store = store_at(tmp_path)
    store.ingest('option', 'GME-C', 'GME', [tick('option-one', time=datetime.now(UTC).isoformat()), tick('option-two', time=datetime.now(UTC).isoformat())], metadata={'multiplier': '100'})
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
    assert len({len(line) for line in table_lines}) == 1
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
    assert len({len(line) for line in table_lines}) == 1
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


def test_option_rotation_covers_all_982_contracts_before_repeating_and_skips_trade_scan(tmp_path):
    from threading import Lock, Thread

    store = store_at(tmp_path)
    contracts = [{"instrument_id": f"GME-C{i:04}", "underlying": "GME"} for i in range(982)]
    calls, sources, checkpoints = [], [], {}
    call_lock = Lock()
    store.option_polling_state = lambda _: pytest.fail("Scheduling must not scan trades")
    store.option_polling_coverage = lambda ids: {key: value for key, value in checkpoints.items() if key in ids}
    store.has_ingestion_history = lambda *_: True
    store.record_coverage = lambda asset, identifier, value: checkpoints.update({identifier: value})

    def ingest(asset, identifier, underlying, ticks, **kwargs):
        sources.append((identifier, kwargs["source"]))
        return 0

    store.ingest = ingest

    class RotationClient:
        def get_option_ticks(self, identifier):
            with call_lock:
                calls.append(identifier)
                if len(calls) >= len(contracts) + 6:
                    monitor._stop.set()
            # A failed contract still consumes one turn and cannot block the sweep.
            return HttpResponse(500 if identifier == "GME-C0001" else 200, {"result": []})

    monitor = BackendMonitor(store, RotationClient())
    monitor.resolved_options = lambda: contracts
    monitor._option_limiter.acquire = lambda: not monitor._stop.is_set()
    monitor._started = datetime.now(UTC).isoformat()
    thread = Thread(target=monitor._poll_options)
    thread.start()
    try:
        until(lambda: len(calls) >= len(contracts) + 6, timeout=20)
    finally:
        monitor._stop.set()
        thread.join(5)
    assert not thread.is_alive()
    assert len(set(calls[:982])) == 982
    assert set(calls[:982]) == {item["instrument_id"] for item in contracts}
    assert len(set(calls[982:])) == len(calls[982:])
    assert checkpoints["GME-C0001"]["state"] == "failed"
    assert sources[0][1] == "restart_catchup"
    assert any(source == "polled" for _, source in sources)
    assert monitor._option_completed_sweeps >= 1
    assert monitor._option_sweep_seconds is not None


def test_restart_rotation_checks_never_polled_then_oldest_and_keeps_success_on_failure(tmp_path):
    from threading import Thread

    store = store_at(tmp_path)
    contracts = [{"instrument_id": name, "underlying": "GME"} for name in ("RECENT", "OLD", "NEVER")]
    old = (datetime.now(UTC) - timedelta(days=40)).isoformat()
    store.record_coverage("option", "OLD", {"state": "available_window", "last_attempt_at": old})
    store.record_coverage("option", "RECENT", {"state": "available_window", "last_attempt_at": datetime.now(UTC).isoformat()})
    calls = []

    class RestartClient:
        def get_option_ticks(self, identifier):
            calls.append(identifier)
            if len(calls) == 3:
                monitor._stop.set()
            return HttpResponse(500, {})

    monitor = BackendMonitor(store, RestartClient())
    monitor._option_workers = 1
    monitor.resolved_options = lambda: contracts
    thread = Thread(target=monitor._poll_options)
    thread.start()
    try:
        until(lambda: len(calls) == 3)
    finally:
        monitor._stop.set()
        thread.join(5)
    assert calls == ["NEVER", "OLD", "RECENT"]
    assert monitor._option_coverage["OLD"]["last_success_at"] == old
    assert monitor._option_coverage["OLD"]["state"] == "failed"


def test_option_health_reports_stale_coverage_even_when_requests_succeed(tmp_path):
    now = datetime.now(UTC)
    store = store_at(tmp_path)
    store.save_settings({"option_contracts": [{"instrument_id": "OLD", "underlying": "GME"}, {"instrument_id": "NEW", "underlying": "GME"}]})
    monitor = BackendMonitor(store, Client())
    monitor._feeds["options"].update(state="healthy", last_event_at=now.isoformat())
    monitor._option_coverage = {
        "OLD": {"state": "available_window", "last_success_at": (now - timedelta(days=54)).isoformat()},
        "NEW": {"state": "available_window", "last_success_at": now.isoformat()},
    }
    monitor._option_in_flight = {"OLD": now - timedelta(minutes=3)}
    monitor._option_request_times.extend([now - timedelta(seconds=61), now - timedelta(seconds=2)])
    monitor._option_sweep_started_at = now - timedelta(minutes=10)
    status = monitor.status()["options"]
    assert status["state"] == "degraded"
    assert status["oldest_contract"] == "OLD"
    assert status["oldest_success_age_seconds"] >= 54 * 86400
    assert status["requests_last_minute"] == 1
    assert status["stalled_workers"] == 1
    assert "overdue" in status["coverage_warning"]
    assert "behind schedule" in status["coverage_warning"]
    assert "stalled" in status["coverage_warning"]
    # Successful empty responses still count as checked coverage.
    monitor._option_coverage["OLD"] = {"state": "available_window", "last_success_at": now.isoformat(), "received_ticks": 0}
    monitor._option_in_flight.clear()
    monitor._option_sweep_started_at = now
    assert monitor._option_health({"OLD", "NEW"}, now)["coverage_warning"] is None
    assert monitor._option_health({"OLD", "NEVER"}, now)["unpolled_contracts"] == 1


def test_polling_checkpoints_do_not_read_trade_rows(tmp_path):
    store = store_at(tmp_path)
    store.record_coverage("option", "GME-C", {"state": "available_window", "last_attempt_at": datetime.now(UTC).isoformat()})
    with closing(store.database.connect()) as db, db:
        db.execute("DROP TABLE watched_ticks")
    assert list(store.option_polling_coverage(["GME-C"])) == ["GME-C"]
    assert store.option_polling_coverage([]) == {}


def test_option_restart_recovers_the_missed_gme_block_once(tmp_path):
    store = store_at(tmp_path)
    instrument = "GME290119C00032000"
    contract = {"instrument_id": instrument, "underlying": "GME", "metadata": {"multiplier": "100"}}
    # Existing ingestion receipts must survive a restart and overlap with the catch-up window.
    existing = tick("earlier", "1")
    store.ingest("option", instrument, "GME", [existing], metadata=contract["metadata"])
    RuleStore(store.database).create("gme-block", {
        "template": "A01", "asset_type": "option", "universe": ["GME"],
        "minimum_quantity": "1000", "minimum_notional": "100000",
        "destination_id": "test-chat", "expires_after_seconds": "60",
    })

    class CatchupClient:
        def get_option_ticks(self, identifier):
            assert identifier == instrument
            return HttpResponse(200, {"result": [
                {"volume": "5000", "time": "1796060834501", "price": "6.31", "side": "NS"}, existing,
            ]})

    monitor = BackendMonitor(store, CatchupClient())
    monitor._poll_one_option(contract)
    assert monitor._option_coverage[instrument]["ingestion_mode"] == "restart_catchup"
    assert monitor._option_coverage[instrument]["appended_ticks"] == 1
    monitor._poll_one_option(contract)
    assert monitor._option_coverage[instrument]["appended_ticks"] == 0
    messages = SqliteOutbox(store.database).history()
    assert len(messages) == 1
    assert "3,155,000" in messages[0].text
    assert "GME $32 Call expiring 01/19/2029" in messages[0].text


@pytest.mark.parametrize("asset,instrument", [("stock", "GME"), ("option", "GME290119C00032000")])
def test_triggered_alert_fetches_current_bid_ask_without_extra_timing_and_reuses_quote(tmp_path, asset, instrument):
    from backend.domain.market import Provenance, SourceMode, normalize_execution
    from backend.workers.telegram_markdown import escape_markdown

    store = store_at(tmp_path)
    for name in ("large", "block"):
        RuleStore(store.database).create(name, {
            "template": "A01", "asset_type": asset, "universe": ["GME"],
            "minimum_quantity": "1000", "minimum_notional": "100000",
            "destination_id": "test-chat", "expires_after_seconds": "60",
        })
    calls = []

    class Quotes:
        def fetch(self, symbol):
            calls.append(symbol)
            return HttpResponse(200, [{"symbol": symbol, "bid": "26.225", "ask": "26.235",
                "bid_size": "0", "ask_size": "25", "quote_time": "1796145552930", "delay_minutes": "0"}])

        def get_option_snapshots(self, symbols):
            assert asset == "option"
            return self.fetch(symbols[0])

        def validate_stock_symbol(self, symbol):
            assert asset == "stock"
            return self.fetch(symbol)

    monitor = BackendMonitor(store, Quotes())
    now = datetime.now(UTC)

    def event(quantity, identity):
        return normalize_execution({"instrument_id": instrument, "underlying": "GME", "asset_type": asset,
            "event_time": "2026-11-30T17:47:14.501+00:00", "quantity": quantity, "price": "26.23", "price_multiplier": "100"},
            Provenance("webull", SourceMode.POLLED, now, now, identity, identity, True))

    monitor._alert_worker.process_event(event("1", "small"), now=now)
    assert calls == []  # No snapshot request for trades that do not trigger a rule.
    results = monitor._alert_worker.process_event(event("5000", "large"), now=now)
    assert len(calls) == 1 and len(results) == 2
    for result in results:
        text = result.notification.text
        for label, value in (("Bid (current quote)", "$26.225"), ("Ask (current quote)", "$26.235"),
                             ("Bid size (current quote)", "0"), ("Ask size (current quote)", "25")):
            assert f"*{escape_markdown(label)}:* {escape_markdown(value)}" in text
        assert "*Quote context:* Current market quote, not the quote at execution" in text
        assert "*Quote time:*" not in text
        assert "*Quote retrieved:*" not in text
        assert "*Quote delay:*" not in text
        assert "*Observed:*" in text and "*Retrieved:*" in text
        assert "*Bid:* Unavailable" not in text
        assert "*Conditions:* Unavailable" in text
    # A second qualifying trade in the same polling response reuses the short-lived quote.
    monitor._alert_worker.process_event(event("5000", "another"), now=now + timedelta(seconds=61))
    assert len(calls) == 1


def test_quote_enrichment_preserves_execution_quotes_and_never_suppresses_alerts(tmp_path):
    from backend.domain.market import Provenance, SourceMode, normalize_execution

    store = store_at(tmp_path)
    RuleStore(store.database).create("large", {
        "template": "A01", "asset_type": "stock", "universe": ["GME"],
        "minimum_quantity": "1000", "minimum_notional": "100000",
        "destination_id": "test-chat", "expires_after_seconds": "60",
    })
    calls = []

    class BrokenQuotes:
        def validate_stock_symbol(self, symbol):
            calls.append(symbol)
            raise TimeoutError("upstream request failed")

    monitor = BackendMonitor(store, BrokenQuotes())
    now = datetime.now(UTC)
    event = normalize_execution({"instrument_id": "GME", "underlying": "GME", "asset_type": "stock",
        "event_time": now.isoformat(), "quantity": "5000", "price": "26.23",
        "bid": "26.22", "ask": "26.24", "bid_size": "0", "ask_size": "15"},
        Provenance("webull", SourceMode.POLLED, now, now, "hash", "id", True))
    assert monitor._enrich_alert_quote(event) == event
    assert calls == []
    from dataclasses import replace
    missing = replace(event, trade_details=())
    result = monitor._alert_worker.process_event(missing, now=now)[0]
    assert result.notification is not None
    assert "quote lookup failed" in result.notification.text
    assert calls == ["GME"]
    monitor._alert_quote_cache.clear()
    monitor._stock_snapshot_limiter.try_acquire = lambda: False
    limited = monitor._enrich_alert_quote(missing)
    assert "request limit reached" in dict(limited.trade_details)["quote_lookup"]
    assert calls == ["GME"]


def test_nonblocking_quote_limiter_respects_shared_budget_and_stop():
    stop = Event()
    limiter = SlidingWindowLimiter(1, 60, stop)
    assert limiter.try_acquire()
    assert not limiter.try_acquire()
    limiter.pause(60)
    assert not limiter.try_acquire()
    stop.set()
    assert not SlidingWindowLimiter(10, 60, stop).try_acquire()
