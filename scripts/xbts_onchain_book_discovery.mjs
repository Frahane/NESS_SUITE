#!/usr/bin/env node
/**
 * Read-only XBTS/BitShares order-book discovery.
 * Uses the official XBTS v1 asset registry only to resolve asset IDs, then
 * asks public BitShares database_api nodes for on-chain order books.
 * No account, wallet, private key, order, or transaction is used.
 */
import fs from 'node:fs';

const UA = 'NESS-SUITE-XBTS-Onchain-Book-Discovery/1.0';
const NODE_URLS = [
  'wss://public.xbts.io/ws',
  'wss://cloud.xbts.io/ws',
  'wss://node.xbts.io/ws',
  'wss://api.bitshares.dev/ws',
  'wss://btsws.roelandp.nl/ws',
];
const SYMBOLS = ['NCH', 'NESS', 'BTS', 'USDT'];
const MARKETS = [
  ['NCH', 'USDT'],
  ['NCH', 'BTS'],
  ['BTS', 'USDT'],
  ['NESS', 'USDT'],
  ['NESS', 'BTS'],
];

function grapheneAssetId(raw) {
  const value = String(raw ?? '').trim();
  if (/^1\.3\.\d+$/.test(value)) return value;
  if (/^\d+$/.test(value)) return `1.3.${value}`;
  return null;
}

async function getV1Assets() {
  const url = 'https://api.xbts.io/api/assets';
  const response = await fetch(url, {
    headers: { Accept: 'application/json', 'User-Agent': UA },
    signal: AbortSignal.timeout(15000),
  });
  if (!response.ok) throw new Error(`XBTS v1 assets HTTP ${response.status}`);
  const payload = await response.json();
  if (!Array.isArray(payload)) throw new Error('XBTS v1 assets response is not an array');
  const selected = {};
  for (const row of payload) {
    const ticker = String(row?.ticker ?? '').toUpperCase();
    if (SYMBOLS.includes(ticker)) selected[ticker] = row;
  }
  return { url, selected };
}

async function connectNode(url) {
  const ws = new WebSocket(url);
  let nextId = 1;
  const pending = new Map();
  let closed = false;

  const failPending = (error) => {
    for (const [id, item] of pending) {
      clearTimeout(item.timer);
      item.reject(error);
      pending.delete(id);
    }
  };

  ws.addEventListener('message', (event) => {
    let message;
    try {
      message = JSON.parse(String(event.data));
    } catch {
      return;
    }
    const item = pending.get(message?.id);
    if (!item) return;
    pending.delete(message.id);
    clearTimeout(item.timer);
    if (message.error) {
      item.reject(new Error(JSON.stringify(message.error)));
    } else {
      item.resolve(message.result);
    }
  });

  ws.addEventListener('close', (event) => {
    closed = true;
    failPending(new Error(`WebSocket closed (${event.code} ${event.reason || ''})`));
  });
  ws.addEventListener('error', () => {
    failPending(new Error('WebSocket transport error'));
  });

  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      ws.close();
      reject(new Error('WebSocket open timeout'));
    }, 12000);
    ws.addEventListener('open', () => {
      clearTimeout(timer);
      resolve();
    }, { once: true });
    ws.addEventListener('error', () => {
      clearTimeout(timer);
      reject(new Error('WebSocket connection failed'));
    }, { once: true });
  });

  function rpc(apiId, method, args, timeoutMs = 10000) {
    if (closed || ws.readyState !== WebSocket.OPEN) {
      return Promise.reject(new Error('WebSocket is not open'));
    }
    const id = nextId++;
    return new Promise((resolve, reject) => {
      const timer = setTimeout(() => {
        pending.delete(id);
        reject(new Error(`RPC timeout: ${method}`));
      }, timeoutMs);
      pending.set(id, { resolve, reject, timer });
      try {
        ws.send(JSON.stringify({
          id,
          method: 'call',
          params: [apiId, method, args],
        }));
      } catch (error) {
        clearTimeout(timer);
        pending.delete(id);
        reject(error);
      }
    });
  }

  try {
    const login = await rpc(1, 'login', ['', '']);
    if (login !== true) throw new Error(`Login rejected: ${JSON.stringify(login)}`);
    const databaseApiId = await rpc(1, 'database', []);
    if (!Number.isInteger(databaseApiId)) {
      throw new Error(`Unexpected database API id: ${JSON.stringify(databaseApiId)}`);
    }
    const chainId = await rpc(databaseApiId, 'get_chain_id', []);
    const dynamic = await rpc(databaseApiId, 'get_dynamic_global_properties', []);
    return { ws, rpc, databaseApiId, chainId, dynamic };
  } catch (error) {
    ws.close();
    throw error;
  }
}

async function main() {
  const checkedAt = new Date().toISOString();
  const report = {
    schema: 'ness.xbts.onchain-book-discovery.v1',
    checked_at_utc: checkedAt,
    mode: 'READ_ONLY_NO_ORDERS_NO_TRANSFERS',
    v1_assets: {},
    node: null,
    chain_id: null,
    head_block: null,
    markets: [],
    errors: [],
  };

  try {
    const v1 = await getV1Assets();
    report.v1_assets_source = v1.url;
    for (const symbol of SYMBOLS) {
      const row = v1.selected[symbol];
      report.v1_assets[symbol] = row ? {
        ticker: row.ticker,
        title: row.title,
        id: row.id,
        graphene_id: grapheneAssetId(row.id),
        prefix: row.prefix,
        precision: row.precision,
        market_supply: row.market_supply,
        type: row.type,
      } : null;
    }
  } catch (error) {
    report.errors.push({ stage: 'v1_assets', error: String(error.message || error) });
  }

  let session = null;
  for (const url of NODE_URLS) {
    try {
      console.log(`Connecting ${url} ...`);
      session = await connectNode(url);
      report.node = url;
      report.chain_id = session.chainId;
      report.head_block = {
        number: session.dynamic?.head_block_number ?? null,
        time: session.dynamic?.time ?? null,
      };
      break;
    } catch (error) {
      report.errors.push({ stage: 'websocket_connect', node: url, error: String(error.message || error) });
    }
  }

  if (!session) {
    report.errors.push({ stage: 'websocket', error: 'All public BitShares/XBTS nodes failed' });
    fs.mkdirSync('reports', { recursive: true });
    fs.writeFileSync('reports/xbts_onchain_book_discovery.json', JSON.stringify(report, null, 2) + '\n');
    console.log(JSON.stringify(report, null, 2));
    process.exitCode = 2;
    return;
  }

  try {
    const aliasList = [
      'NCH', 'XBTSX.NCH', 'NESS', 'XBTSX.NESS',
      'BTS', 'XBTSX.BTS', 'USDT', 'XBTSX.USDT',
      ...SYMBOLS.map((symbol) => report.v1_assets[symbol]?.graphene_id).filter(Boolean),
    ];
    const uniqueAliases = [...new Set(aliasList)];
    try {
      report.rpc_asset_lookup = await session.rpc(
        session.databaseApiId,
        'lookup_asset_symbols',
        [uniqueAliases],
      );
    } catch (error) {
      report.errors.push({ stage: 'lookup_asset_symbols', error: String(error.message || error) });
    }

    const refs = {};
    const lookupRows = Array.isArray(report.rpc_asset_lookup) ? report.rpc_asset_lookup : [];
    for (const row of lookupRows) {
      if (!row || typeof row !== 'object') continue;
      const symbol = String(row.symbol || '').toUpperCase();
      if (SYMBOLS.includes(symbol) && row.id) refs[symbol] = row.id;
    }
    for (const symbol of SYMBOLS) {
      if (!refs[symbol]) {
        refs[symbol] = report.v1_assets[symbol]?.graphene_id || symbol;
      }
    }
    report.asset_refs_used = refs;

    for (const [baseSymbol, quoteSymbol] of MARKETS) {
      const result = {
        base_symbol: baseSymbol,
        quote_symbol: quoteSymbol,
        base_ref: refs[baseSymbol],
        quote_ref: refs[quoteSymbol],
        order_book: null,
        ticker: null,
        volume_24h: null,
        errors: {},
      };
      const args = [result.base_ref, result.quote_ref];
      for (const [label, method, params] of [
        ['order_book', 'get_order_book', [...args, 50]],
        ['ticker', 'get_ticker', args],
        ['volume_24h', 'get_24_volume', args],
      ]) {
        try {
          result[label] = await session.rpc(session.databaseApiId, method, params, 12000);
        } catch (error) {
          result.errors[label] = String(error.message || error);
        }
      }
      report.markets.push(result);
      const book = result.order_book || {};
      console.log(JSON.stringify({
        market: `${baseSymbol}/${quoteSymbol}`,
        base: book.base ?? null,
        quote: book.quote ?? null,
        bids: Array.isArray(book.bids) ? book.bids.length : null,
        asks: Array.isArray(book.asks) ? book.asks.length : null,
        best_bid: Array.isArray(book.bids) ? (book.bids[0] ?? null) : null,
        best_ask: Array.isArray(book.asks) ? (book.asks[0] ?? null) : null,
        errors: result.errors,
      }, null, 2));
    }
  } finally {
    try { session.ws.close(1000, 'read-only discovery complete'); } catch {}
  }

  fs.mkdirSync('reports', { recursive: true });
  fs.writeFileSync('reports/xbts_onchain_book_discovery.json', JSON.stringify(report, null, 2) + '\n');
  console.log('\nREPORT: reports/xbts_onchain_book_discovery.json');
  console.log('DISCOVERY COMPLETE — READ ONLY — NO ORDERS OR TRANSFERS');
  if (report.markets.every((row) => !row.order_book)) process.exitCode = 3;
}

main().catch((error) => {
  console.error('FATAL:', error.stack || error);
  process.exitCode = 2;
});
