export const activeOrderStates = new Set(['quote_requested', 'preview', 'confirmed', 'submitting', 'working', 'partial', 'unknown']);

export function validatePurchase(ticker, allocation, remaining) {
  const errors = {};
  if (!/^[A-Z][A-Z0-9. -]{0,14}$/.test(ticker.trim().toUpperCase())) {
    errors.ticker = 'Enter a US stock or ETF symbol, up to 15 characters.';
  }
  if (!remaining && (!/^[0-9]{1,9}(?:\.[0-9]{1,2})?$/.test(allocation) || Number(allocation) <= 0)) {
    errors.allocation = 'Enter a positive dollar amount with at most two decimal places.';
  }
  return errors;
}

export function purchaseBlocked(data, now = Date.now() / 1000) {
  if (!data) return 'Waiting for current status.';
  if (data.automation_locked) return 'An old management change needs operator reconciliation in IBKR.';
  if (data.orders.some(order => activeOrderStates.has(order.state) ||
      (order.protocol === 2 && order.order_id != null && !order.booked))) return 'Finish the current request and its accounting/protection recovery first.';
  if (!data.agent_seen || now < data.agent_seen || now - data.agent_seen > 90) return 'Execution agent unavailable or stale. Wait for a ready update.';
  if (!data.ready) return data.agent_detail || 'Execution agent is not ready. Wait for a ready update.';
  return '';
}

export const orderLabel = state => ({
  quote_requested: 'Getting a fresh quote', preview: 'Ready to confirm', confirmed: 'Queued for execution',
  submitting: 'Checking broker response', working: 'Order working', partial: 'Partial fill — unresolved',
  unknown: 'Outcome unknown — check IBKR', filled: 'Filled', cancelled: 'Unfilled remainder cancelled',
  discarded: 'Discarded before submission', expired: 'Preview expired', rejected: 'Request rejected',
  applied: 'Completed',
}[state] || state);

export function createManualOrdersSession(onChange, fetcher = fetch) {
  let disposed = false;
  let refreshing = null;
  const emit = state => { if (!disposed) onChange(state); };
  const request = async (path = '', body) => {
    const response = await fetcher(`/api/manual-orders${path}`, {
      method: body === undefined ? 'GET' : 'POST',
      headers: { 'X-Manual-Orders': '2', 'Content-Type': 'application/json' },
      cache: 'no-store', credentials: 'same-origin',
      ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    });
    const result = await response.json();
    if (!response.ok) {
      const error = new Error(typeof result.detail === 'string' ? result.detail : 'Request rejected. Check your inputs.');
      error.status = response.status;
      throw error;
    }
    return result;
  };
  return {
    async refresh() {
      if (disposed || refreshing) return refreshing;
      refreshing = (async () => {
        try {
          const data = await request();
          if (data.protocol !== 2) throw new Error('Reload after web and executor are upgraded together.');
          emit({ data, error: '', checking: false });
        } catch (error) {
          emit({ data: null, error: error.message, checking: false });
        }
      })();
      try { await refreshing; } finally { refreshing = null; }
    },
    command: request,
    dispose() { disposed = true; },
  };
}
