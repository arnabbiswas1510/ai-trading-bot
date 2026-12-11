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
  if (data.automation_locked) return 'Finish the pending management change before placing an order.';
  if (data.automated_entries_enabled) return 'Turn automated buying OFF in Trading control first.';
  if (data.orders.some(order => ['unknown', 'partial', 'submitting', 'working'].includes(order.state))) {
    return 'An order is unresolved. Check its status and IBKR; do not place a replacement.';
  }
  if (data.orders.some(order => activeOrderStates.has(order.state))) return 'Review or discard the current request first.';
  if (!data.ready || !data.agent_seen || now - data.agent_seen > 90) return 'Execution agent unavailable or stale. Wait for a ready update.';
  return '';
}

export const orderLabel = state => ({
  quote_requested: 'Getting a fresh quote', preview: 'Ready to confirm', confirmed: 'Queued for execution',
  submitting: 'Checking broker response', working: 'Order working', partial: 'Partial fill — unresolved',
  unknown: 'Outcome unknown — check IBKR', filled: 'Filled', cancelled: 'Remainder cancelled — check filled shares',
  discarded: 'Discarded before submission', expired: 'Preview expired', rejected: 'Request rejected',
  applying: 'Applying — not complete', applied: 'Completed', blocked: 'Blocked — not complete',
  superseded: 'Replaced by a newer confirmation',
}[state] || state);

export function createManualOrdersSession(onChange, fetcher = fetch) {
  let password = '';
  let generation = 0;
  let context = null;
  let disposed = false;
  let refreshing = null;
  let state = { access: null, data: null, error: '', checking: true };
  const emit = patch => {
    if (!disposed) { state = { ...state, ...patch }; onChange(state); }
  };
  const current = stamp => !disposed && stamp === generation;
  const forget = () => { password = ''; generation += 1; };
  const request = async (path = '', body, credential = '') => {
    const headers = { 'X-Manual-Orders': '1', 'Content-Type': 'application/json' };
    if (credential) {
      const bytes = new TextEncoder().encode(`:${credential}`);
      headers.Authorization = `Basic ${btoa(Array.from(bytes, byte => String.fromCharCode(byte)).join(''))}`;
    }
    const response = await fetcher(`/api/manual-orders${path}`, {
      method: body === undefined ? 'GET' : 'POST', headers, cache: 'no-store', credentials: 'same-origin',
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
  const failed = error => {
    if ([401, 403, 429].includes(error.status)) forget();
    emit({ data: null, checking: false, error: error.message });
  };
  const session = {
    get unlocked() { return Boolean(password); },
    async refresh() {
      if (disposed || refreshing) return refreshing;
      refreshing = (async () => {
        let stamp = generation;
        try {
          const access = await request('/access');
          if (!current(stamp)) return;
          const nextContext = `${access.mode}:${access.revision}`;
          if (context !== null && context !== nextContext) {
            forget();
            stamp = generation;
            emit({ data: null });
          }
          context = nextContext;
          emit({ access });
          if (access.password_required && !access.password_configured) forget();
          if (access.password_required && !password) {
            emit({ data: null, checking: false });
            return;
          }
          const data = await request('', undefined, password);
          if (!current(stamp)) return;
          if (`${data.mode.mode}:${data.mode.revision}` !== context) {
            forget();
            emit({ data: null, checking: false, access: {
              ...access, mode: data.mode.mode, revision: data.mode.revision,
              password_required: data.mode.mode === 'LIVE' || data.automation_locked,
              transition_pending: data.automation_locked,
            } });
            return;
          }
          emit({ data, checking: false, error: '' });
        } catch (error) {
          if (current(stamp)) failed(error);
        }
      })();
      try { await refreshing; } finally { refreshing = null; }
    },
    async unlock(value) {
      const stamp = generation;
      try {
        const data = await request('/unlock', {}, value);
        if (!current(stamp)) return false;
        password = value;
        generation += 1; // Ignore an older, unauthenticated status request.
        context = `${data.mode.mode}:${data.mode.revision}`;
        emit({ data, checking: false, error: '', access: {
          mode: data.mode.mode, revision: data.mode.revision, password_configured: true,
          password_required: data.mode.mode === 'LIVE' || data.automation_locked,
          transition_pending: data.automation_locked,
        } });
        return true;
      } catch (error) {
        if (current(stamp)) failed(error);
        throw error;
      }
    },
    async command(path, body) {
      const stamp = generation;
      try {
        const result = await request(path, body, password);
        return current(stamp) ? result : null;
      } catch (error) {
        if (current(stamp) && [401, 403, 429, 503].includes(error.status)) failed(error);
        throw error;
      }
    },
    lock() {
      forget();
      emit({ data: null, error: '' });
    },
    dispose() {
      forget();
      disposed = true;
    },
  };
  return session;
}
